"""FAM-02: cross-project task store contract and SQLite reference implementation.

The protocol intentionally keeps the fields that the nine repositories already
expose through their job APIs: identity, lifecycle status, progress/stage,
timestamps, terminal error information and artifact references.  Small desktop
projects can use :class:`SQLiteTaskStore` directly; projects with an existing
database can implement :class:`TaskStore` with the same semantics.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, runtime_checkable

TASK_STATUSES = ("pending", "running", "done", "failed", "cancelled", "interrupted")
TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled", "interrupted"})
logger = logging.getLogger("family.tasks")

#: Aliases used by existing repositories.  Keeping them in one place prevents
#: the API from leaking ``error``/``canceled`` spellings on one project only.
_STATUS_ALIASES = {
    "queued": "pending",
    "ready": "pending",
    "processing": "running",
    "in_progress": "running",
    "success": "done",
    "succeeded": "done",
    "complete": "done",
    "completed": "done",
    "error": "failed",
    "failure": "failed",
    "canceled": "cancelled",
    "aborted": "cancelled",
    "timeout": "failed",
}


def normalize_status(value: Any) -> str:
    status = str(value or "pending").strip().lower()
    status = _STATUS_ALIASES.get(status, status)
    if status not in TASK_STATUSES:
        raise ValueError(f"unsupported task status: {value!r}")
    return status


def _iso(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    text = str(value).strip()
    return text or None


@dataclass
class TaskRecord:
    task_id: str
    kind: str = "task"
    status: str = "pending"
    stage: str = ""
    message: str = ""
    progress: float = 0.0
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error_code: str = ""
    error_detail: Any = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.task_id = str(self.task_id)
        if not self.task_id:
            raise ValueError("task_id is required")
        self.kind = str(self.kind or "task")
        self.status = normalize_status(self.status)
        self.progress = max(0.0, min(1.0, float(self.progress or 0.0)))
        self.created_at = _iso(self.created_at) or _iso(time.time())
        self.started_at = _iso(self.started_at)
        self.finished_at = _iso(self.finished_at)
        self.error_code = str(self.error_code or "")
        self.artifacts = list(self.artifacts or [])
        self.params = dict(self.params or {})
        self.meta = dict(self.meta or {})

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class TaskStore(Protocol):
    """Stable contract shared by the six memory-state desktop projects."""

    def upsert(self, record: TaskRecord | Mapping[str, Any]) -> TaskRecord: ...

    def get(self, task_id: str) -> TaskRecord | None: ...

    def list_page(
        self,
        offset: int = 0,
        limit: int = 50,
        *,
        status: str | None = None,
        kind: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]: ...

    def recover_running(self, reason: str = "服务重启导致任务中断") -> int: ...

    def delete(self, task_id: str) -> bool: ...

    def close(self) -> None: ...


def record_from_mapping(payload: Mapping[str, Any]) -> TaskRecord:
    """Build a record from a repository snapshot without sharing mutable state."""
    data = dict(payload)
    if "task_id" not in data:
        data["task_id"] = data.get("job_id") or data.get("id")
    if "error_detail" not in data and "error" in data:
        error = data.get("error")
        if isinstance(error, Mapping):
            data["error_detail"] = dict(error)
            data["error_code"] = str(error.get("code", data.get("error_code", "")))
            data["message"] = str(error.get("message", data.get("message", "")))
        elif error:
            data["message"] = str(error)
    if "artifacts" not in data and data.get("results") is not None:
        data["artifacts"] = list(data.get("results") or [])
    return TaskRecord(**{k: v for k, v in data.items() if k in TaskRecord.__dataclass_fields__})


class SQLiteTaskStore:
    """Thread-safe SQLite task index used as the FAM-02 default implementation."""

    SCHEMA_VERSION = 1

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                stage TEXT NOT NULL DEFAULT '',
                message TEXT NOT NULL DEFAULT '',
                progress REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                error_code TEXT NOT NULL DEFAULT '',
                error_detail TEXT,
                artifacts TEXT NOT NULL DEFAULT '[]',
                params TEXT NOT NULL DEFAULT '{}',
                meta TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
        self._conn.execute(f"PRAGMA user_version={self.SCHEMA_VERSION}")
        self._conn.commit()

    # -- helpers -----------------------------------------------------
    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)

    @staticmethod
    def _load(value: str | None, default: Any) -> Any:
        if not value:
            return default
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default

    def _row(self, row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            task_id=row["task_id"],
            kind=row["kind"],
            status=row["status"],
            stage=row["stage"],
            message=row["message"],
            progress=row["progress"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            error_code=row["error_code"],
            error_detail=self._load(row["error_detail"], None),
            artifacts=self._load(row["artifacts"], []),
            params=self._load(row["params"], {}),
            meta=self._load(row["meta"], {}),
        )

    # -- protocol ----------------------------------------------------
    def upsert(self, record: TaskRecord | Mapping[str, Any]) -> TaskRecord:
        item = record if isinstance(record, TaskRecord) else TaskRecord(**dict(record))
        with self._lock:
            previous = self._conn.execute("SELECT status FROM tasks WHERE task_id = ?", (item.task_id,)).fetchone()
            self._conn.execute(
                """
                INSERT INTO tasks (
                    task_id, kind, status, stage, message, progress, created_at,
                    started_at, finished_at, error_code, error_detail, artifacts, params, meta
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    kind=excluded.kind,
                    status=excluded.status,
                    stage=excluded.stage,
                    message=excluded.message,
                    progress=excluded.progress,
                    created_at=excluded.created_at,
                    started_at=excluded.started_at,
                    finished_at=excluded.finished_at,
                    error_code=excluded.error_code,
                    error_detail=excluded.error_detail,
                    artifacts=excluded.artifacts,
                    params=excluded.params,
                    meta=excluded.meta
                """,
                (
                    item.task_id,
                    item.kind,
                    item.status,
                    item.stage,
                    item.message,
                    item.progress,
                    item.created_at,
                    item.started_at,
                    item.finished_at,
                    item.error_code,
                    self._dump(item.error_detail) if item.error_detail is not None else None,
                    self._dump(item.artifacts),
                    self._dump(item.params),
                    self._dump(item.meta),
                ),
            )
            self._conn.commit()
        previous_status = previous["status"] if previous else None
        if previous_status != item.status:
            logger.info(
                json.dumps(
                    {
                        "event": "task.transition",
                        "task_id": item.task_id,
                        "kind": item.kind,
                        "from": previous_status,
                        "to": item.status,
                        "stage": item.stage,
                        "progress": item.progress,
                        "error_code": item.error_code,
                    },
                    ensure_ascii=False,
                )
            )
        return item

    def get(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE task_id=?", (str(task_id),)).fetchone()
        return self._row(row) if row else None

    def list_page(
        self,
        offset: int = 0,
        limit: int = 50,
        *,
        status: str | None = None,
        kind: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        offset = max(0, int(offset))
        limit = max(1, min(500, int(limit)))
        clauses: list[str] = []
        args: list[Any] = []
        if status:
            clauses.append("status=?")
            args.append(normalize_status(status))
        if kind:
            clauses.append("kind=?")
            args.append(str(kind))
        if query:
            clauses.append("(task_id LIKE ? OR message LIKE ? OR stage LIKE ?)")
            token = f"%{query}%"
            args.extend([token, token, token])
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            total = int(self._conn.execute(f"SELECT COUNT(*) FROM tasks{where}", args).fetchone()[0])
            rows = self._conn.execute(
                f"SELECT * FROM tasks{where} ORDER BY created_at DESC, task_id DESC LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
        return {
            "items": [self._row(row).to_dict() for row in rows],
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    def recover_running(self, reason: str = "服务重启导致任务中断") -> int:
        now = _iso(time.time())
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE tasks
                   SET status='interrupted', finished_at=?, error_code='TASK_INTERRUPTED',
                       message=?, progress=MIN(progress, 0.99)
                 WHERE status IN ('pending', 'running')
                """,
                (now, str(reason)),
            )
            self._conn.commit()
            return int(cursor.rowcount or 0)

    def delete(self, task_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM tasks WHERE task_id=?", (str(task_id),))
            self._conn.commit()
            return bool(cursor.rowcount)

    def close(self) -> None:
        with self._lock:
            self._conn.close()


__all__ = [
    "SQLiteTaskStore",
    "TASK_STATUSES",
    "TERMINAL_STATUSES",
    "TaskRecord",
    "TaskStore",
    "normalize_status",
    "record_from_mapping",
]
