"""Job orchestration: long-audio chunking, progress, cancel, segment building."""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


from .audio import AudioError, chunk_audio, decode_to_mono_16k, probe
from .engine import CANCELLATION_MESSAGE, EngineCancelled, Transcriber
from .family_task_store import SQLiteTaskStore, TaskRecord
from .formats import Segment, Word, group_words_into_segments

STATUS_PENDING = "PENDING"
STATUS_RUNNING = "RUNNING"
STATUS_DONE = "DONE"
STATUS_CANCELLED = "CANCELLED"
STATUS_ERROR = "ERROR"


class JobCancelled(Exception):
    pass


@dataclass
class Job:
    id: str
    source: str
    language: str  # "auto" | "zh" | "en"
    timestamps: bool
    status: str = STATUS_PENDING
    stage: str = ""
    progress: float = 0.0
    error: str = ""
    segments: List[Segment] = field(default_factory=list)
    words: List[Word] = field(default_factory=list)
    duration: float = 0.0
    detected_language: str = ""
    engine_name: str = ""
    vram_gb: float = 0.0
    #: 有界重试计数：分块/对齐的瞬时失败自动重试，但绝不超过 max_retries。
    retries: int = 0
    retry_log: List[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def to_dict(self, include_segments: bool = True) -> dict:
        data = {
            "id": self.id,
            "source": os.path.basename(self.source),
            "language": self.language,
            "timestamps": self.timestamps,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 4),
            "error": self.error,
            "segment_count": len(self.segments),
            "word_count": len(self.words),
            "duration": round(self.duration, 3),
            "detected_language": self.detected_language,
            "engine": self.engine_name,
            "vram_gb": self.vram_gb,
            "retries": self.retries,
            "retry_log": list(self.retry_log),
        }
        if include_segments:
            data["segments"] = [s.to_dict(include_words=True) for s in self.segments]
        return data


class JobRunner:
    def __init__(
        self,
        engine: Transcriber,
        max_workers: int = 1,
        max_retries: int = 2,
        task_store: SQLiteTaskStore | None = None,
        state_dir: str | Path | None = None,
    ):
        self.engine = engine
        self.jobs: Dict[str, Job] = {}
        self.max_retries = max(0, max_retries)
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="subtitle")
        self._lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._store = task_store
        self._state_dir = Path(state_dir) if state_dir is not None else None
        if self._state_dir is not None:
            self._state_dir.mkdir(parents=True, exist_ok=True)
        if self._store is not None:
            self._restore_tasks()
        if self._state_dir is not None:
            self._restore_jobs()

    def _job_path(self, job_id: str) -> Path:
        return self._state_dir / f"{job_id}.json"  # type: ignore[operator]

    def _job_payload(self, job: Job) -> dict:
        return {
            "schema_version": 1,
            "id": job.id,
            "source": job.source,
            "language": job.language,
            "timestamps": job.timestamps,
            "status": job.status,
            "stage": job.stage,
            "progress": job.progress,
            "error": job.error,
            "segments": [segment.to_dict(include_words=True) for segment in job.segments],
            "words": [word.to_dict() for word in job.words],
            "duration": job.duration,
            "detected_language": job.detected_language,
            "engine_name": job.engine_name,
            "vram_gb": job.vram_gb,
            "retries": job.retries,
            "retry_log": list(job.retry_log),
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
        }

    def _persist_job(self, job: Job) -> None:
        """SUB-04：把完整任务（含词级/段级结果）原子写入 JSON，供重启恢复。"""
        if self._state_dir is None:
            return
        try:
            path = self._job_path(job.id)
            temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
            temp.write_text(
                json.dumps(self._job_payload(job), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temp.replace(path)
        except OSError:
            return

    @staticmethod
    def _job_from_payload(payload: dict) -> Job:
        from .formats import Segment, Word

        segments = [
            Segment(
                id=int(item.get("id", index + 1)),
                start=float(item.get("start", 0.0)),
                end=float(item.get("end", 0.0)),
                text=str(item.get("text", "")),
                words=[
                    Word(
                        text=str(word.get("text", "")),
                        start=float(word.get("start", 0.0)),
                        end=float(word.get("end", 0.0)),
                    )
                    for word in (item.get("words") or [])
                ],
            )
            for index, item in enumerate(payload.get("segments") or [])
        ]
        words = [
            Word(
                text=str(item.get("text", "")),
                start=float(item.get("start", 0.0)),
                end=float(item.get("end", 0.0)),
            )
            for item in (payload.get("words") or [])
        ]
        return Job(
            id=str(payload["id"]),
            source=str(payload.get("source", "")),
            language=str(payload.get("language", "auto")),
            timestamps=bool(payload.get("timestamps", True)),
            status=str(payload.get("status", STATUS_ERROR)),
            stage=str(payload.get("stage", "")),
            progress=float(payload.get("progress", 0.0) or 0.0),
            error=str(payload.get("error", "")),
            segments=segments,
            words=words,
            duration=float(payload.get("duration", 0.0) or 0.0),
            detected_language=str(payload.get("detected_language", "")),
            engine_name=str(payload.get("engine_name", "")),
            vram_gb=float(payload.get("vram_gb", 0.0) or 0.0),
            retries=int(payload.get("retries", 0) or 0),
            retry_log=[str(item) for item in (payload.get("retry_log") or [])],
            created_at=float(payload.get("created_at", time.time()) or time.time()),
            started_at=payload.get("started_at"),
            finished_at=payload.get("finished_at"),
        )

    def _restore_jobs(self) -> None:
        """恢复已落盘任务；上次遗留的 PENDING/RUNNING 明确标成中断。"""
        if self._state_dir is None:
            return
        for path in sorted(self._state_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict) or int(payload.get("schema_version", 0)) != 1:
                    continue
                job = self._job_from_payload(payload)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if job.status in (STATUS_PENDING, STATUS_RUNNING):
                job.status = STATUS_ERROR
                job.stage = "interrupted"
                job.error = "服务重启导致任务中断，请重新提交。"
                job.finished_at = job.finished_at or time.time()
                self._persist_job(job)
            self.jobs[job.id] = job

    @staticmethod
    def _task_status(status: str) -> str:
        return {
            STATUS_PENDING: "pending",
            STATUS_RUNNING: "running",
            STATUS_DONE: "done",
            STATUS_CANCELLED: "cancelled",
            STATUS_ERROR: "failed",
        }.get(status, "failed")

    def _persist(self, job: Job) -> None:
        """FAM-02：把任务状态镜像到统一 TaskStore；失败不阻断转写。"""
        self._persist_job(job)
        if self._store is None:
            return
        terminal = job.status in (STATUS_DONE, STATUS_CANCELLED, STATUS_ERROR)
        error_code = ""
        if job.status == STATUS_CANCELLED:
            error_code = "TASK_CANCELLED"
        elif job.status == STATUS_ERROR:
            error_code = "TASK_FAILED"
        try:
            self._store.upsert(
                TaskRecord(
                    task_id=job.id,
                    kind="subtitle",
                    status=self._task_status(job.status),
                    stage=job.stage,
                    message=job.error or job.stage,
                    progress=job.progress,
                    created_at=job.created_at,
                    started_at=job.started_at,
                    finished_at=job.finished_at if terminal else None,
                    error_code=error_code,
                    error_detail={"error": job.error} if job.error else None,
                    params={
                        "source": job.source,
                        "language": job.language,
                        "timestamps": job.timestamps,
                    },
                    meta={
                        "engine": job.engine_name,
                        "duration": job.duration,
                        "detected_language": job.detected_language,
                    },
                )
            )
        except Exception:  # noqa: BLE001 - persistence must not kill transcription
            return

    def _restore_tasks(self) -> None:
        """把上次进程遗留的 PENDING/RUNNING 任务标成 INTERRUPTED。"""
        if self._store is None:
            return
        self._store.recover_running("服务重启导致任务中断，请重新提交。")
        page = self._store.list_page(limit=500)
        for item in page["items"]:
            if item["status"] != "interrupted":
                continue
            job = Job(
                id=str(item["task_id"]),
                source=str(item.get("params", {}).get("source", "")),
                language=str(item.get("params", {}).get("language", "auto")),
                timestamps=bool(item.get("params", {}).get("timestamps", True)),
                status=STATUS_ERROR,
                stage="interrupted",
                error="服务重启导致任务中断，请重新提交。",
                created_at=time.time(),
                finished_at=time.time(),
            )
            self.jobs[job.id] = job

    @staticmethod
    def _chunk_variant(samples, attempt: int) -> tuple:
        """返回 (重试样本, 相对原分块的时间偏移)。

        0 原样；1 去掉首尾各 0.5 s（偏移 +0.5 s）；2 取前半段（偏移 0）。
        极短样本不足 1 s 时无法裁切，回退原样且偏移 0，避免制造空输入。
        """
        if attempt == 1:
            trim = min(int(0.5 * 16000), len(samples) // 2)
            if trim > 0:
                return samples[trim : len(samples) - trim], trim / 16000.0
        return (samples[: len(samples) // 2] if attempt == 2 else samples), 0.0

    def _bind_engine_cancel(self, job: Job) -> None:
        if hasattr(self.engine, "cancel_event"):
            self.engine.cancel_event = job.cancel_event

    def _run_chunk(self, job: Job, chunk, lang_arg: str | None):
        """转写 + 对齐整体有界重试；AudioError/取消不重试（根因明确）。"""
        last_exc: Exception | None = None
        best: tuple[str, str, list, float] | None = None
        for attempt in range(self.max_retries + 1):
            self._check_cancel(job)
            self._bind_engine_cancel(job)
            samples, retry_offset = self._chunk_variant(chunk.samples, attempt)
            if attempt:
                job.stage = f"重试分块 {chunk.index + 1}/{attempt}"
            try:
                text, lang = self.engine.transcribe_chunk(samples, lang_arg)
                self._check_cancel(job)
                words = []
                if job.timestamps and text.strip():
                    words = self.engine.align(samples, text, lang or "Chinese")
                    self._check_cancel(job)
                result = (text, lang, words, retry_offset)
                if best is None or len(text) > len(best[0]):
                    best = result
                if text.strip():
                    return result
            except (AudioError, JobCancelled, EngineCancelled):
                raise
            except Exception as exc:  # noqa: BLE001 - 瞬时失败才重试，最终仍显式报错
                last_exc = exc
                job.retries += 1
                job.retry_log.append(
                    f"分块 {chunk.index + 1} 第 {attempt + 1} 次失败：{type(exc).__name__}: {exc}"
                )
            if attempt < self.max_retries:
                job.stage = f"重试分块 {chunk.index + 1}（{attempt + 1}/{self.max_retries}）"
        if best is not None:
            return best
        raise last_exc or RuntimeError(f"分块 {chunk.index + 1} 失败且无可用结果")

    def create(self, source: str, language: str, timestamps: bool) -> Job:
        job = Job(
            id=uuid.uuid4().hex[:12],
            source=os.path.abspath(source),
            language=language,
            timestamps=timestamps,
        )
        with self._lock:
            self.jobs[job.id] = job
        self._persist(job)
        self._pool.submit(self._run, job)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def list_page(
        self,
        offset: int = 0,
        limit: int = 50,
        *,
        status: str | None = None,
        query: str | None = None,
    ) -> dict:
        if self._store is not None:
            return self._store.list_page(offset, limit, status=status, kind="subtitle", query=query)
        with self._lock:
            jobs = sorted(self.jobs.values(), key=lambda item: item.created_at, reverse=True)
        if status:
            jobs = [job for job in jobs if self._task_status(job.status) == status]
        if query:
            token = query.lower()
            jobs = [
                job
                for job in jobs
                if token in job.id.lower() or token in job.stage.lower() or token in job.error.lower()
            ]
        total = len(jobs)
        page = jobs[max(0, offset) : max(0, offset) + max(1, min(limit, 500))]
        return {
            "items": [
                {
                    "task_id": job.id,
                    "kind": "subtitle",
                    "status": self._task_status(job.status),
                    "stage": job.stage,
                    "message": job.error or job.stage,
                    "progress": round(job.progress, 4),
                    "created_at": job.created_at,
                    "started_at": job.started_at,
                    "finished_at": job.finished_at,
                    "error_code": (
                        "TASK_CANCELLED"
                        if job.status == STATUS_CANCELLED
                        else "TASK_FAILED"
                        if job.status == STATUS_ERROR
                        else ""
                    ),
                    "error_detail": {"error": job.error} if job.error else None,
                    "artifacts": [],
                    "params": {
                        "source": job.source,
                        "language": job.language,
                        "timestamps": job.timestamps,
                    },
                    "meta": {"engine": job.engine_name, "duration": job.duration},
                }
                for job in page
            ],
            "total": total,
            "offset": max(0, offset),
            "limit": max(1, min(limit, 500)),
        }

    def cancel(self, job_id: str) -> bool:
        with self._state_lock:
            job = self.jobs.get(job_id)
            if job is None or job.status not in (STATUS_PENDING, STATUS_RUNNING):
                return False
            job.cancel_event.set()
            job.stage = CANCELLATION_MESSAGE
            job.error = CANCELLATION_MESSAGE
            self._persist(job)
            return True

    def _finish(self, job: Job, status: str, error: str, stage: str) -> None:
        """在取消与终态提交的共享锁内做最终状态裁决。"""
        with self._state_lock:
            if job.cancel_event.is_set():
                status = STATUS_CANCELLED
                stage = CANCELLATION_MESSAGE
                if not error:
                    error = f"已取消：{CANCELLATION_MESSAGE}"
                job.words = []
                job.segments = []
                job.progress = min(job.progress, 0.9)
            job.stage = stage
            job.error = error
            job.status = status
            if status == STATUS_RUNNING and job.started_at is None:
                job.started_at = time.time()
            if status in (STATUS_DONE, STATUS_CANCELLED, STATUS_ERROR):
                job.finished_at = job.finished_at or time.time()
            self._persist(job)

    def _check_cancel(self, job: Job) -> None:
        if job.cancel_event.is_set():
            raise JobCancelled(CANCELLATION_MESSAGE)

    def _run(self, job: Job) -> None:
        self._finish(job, STATUS_RUNNING, "", "")
        job.engine_name = getattr(self.engine, "name", "unknown")
        try:
            self._check_cancel(job)
            info = probe(job.source)
            job.duration = info.duration
            samples, sr = decode_to_mono_16k(job.source)
            chunks = chunk_audio(samples, sr, chunk_seconds=30.0)
            if not chunks:
                self._finish(job, STATUS_ERROR, "音频为空或长度不足", job.stage)
                return

            lang_arg = None if job.language == "auto" else {"zh": "Chinese", "en": "English"}[
                job.language
            ]
            all_words: List[Word] = []
            texts: List[str] = []
            detected = ""
            total = len(chunks) * (2 if job.timestamps else 1)
            done = 0

            for chunk in chunks:
                self._check_cancel(job)
                self._bind_engine_cancel(job)
                job.stage = f"转写 {chunk.index + 1}/{len(chunks)}"
                text, lang, words, retry_offset = self._run_chunk(job, chunk, lang_arg)
                if lang:
                    detected = lang
                texts.append(text)
                done += 1
                job.progress = 0.9 * (done / total)

                if job.timestamps:
                    self._check_cancel(job)
                    for w in words:
                        all_words.append(
                            Word(
                                text=w.text,
                                start=round(w.start + chunk.offset + retry_offset, 3),
                                end=round(w.end + chunk.offset + retry_offset, 3),
                            )
                        )
                    done += 1
                    job.progress = 0.9 * (done / total)

            self._check_cancel(job)
            job.detected_language = detected
            job.words = all_words
            if job.timestamps and all_words:
                job.segments = group_words_into_segments(all_words, detected or job.language)
            else:
                full_text = "".join(texts) if (detected or "").lower().startswith("chinese") else " ".join(
                    t for t in texts if t
                )
                segs = [
                    Segment(id=1, start=0.0, end=job.duration, text=full_text.strip(), words=[])
                ] if full_text.strip() else []
                job.segments = segs
            job.progress = 1.0
            vram = getattr(self.engine, "peak_vram_gb", None)
            if callable(vram):
                job.vram_gb = vram()
            self._finish(job, STATUS_DONE, "", "done")
        except (JobCancelled, EngineCancelled):
            job.words = []
            job.segments = []
            self._finish(
                job,
                STATUS_CANCELLED,
                f"已取消：{CANCELLATION_MESSAGE}",
                CANCELLATION_MESSAGE,
            )
        except AudioError as exc:
            self._finish(job, STATUS_ERROR, f"{type(exc).__name__}: {exc}", job.stage)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._finish(job, STATUS_ERROR, f"{type(exc).__name__}: {exc}", job.stage)

    def edit_segments(self, job_id: str, edits: List[dict]) -> List[Segment]:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        with self._state_lock:
            by_id = {seg.id: seg for seg in job.segments}
            for item in edits:
                seg = by_id.get(int(item["id"]))
                if seg is None:
                    continue
                text = str(item.get("text", "")).strip()
                if text:
                    seg.text = text
            self._persist(job)
            return list(job.segments)

    def snapshot_segments(self, job_id: str) -> List[Segment]:
        """导出用快照：编辑与导出并发时拿到同一时刻的不可变副本。"""
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        with self._state_lock:
            return copy.deepcopy(list(job.segments))

    def diarize(self, job_id: str) -> dict:
        """SUB-07：调用可选本地 diarization 后端并把 speaker 写回 segments。"""
        from .diarization import DiarizationUnavailable, assign_speakers, run_backend

        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        timeline = run_backend(job.source)
        with self._state_lock:
            assigned = assign_speakers(job.segments, timeline)
            self._persist(job)
        speakers = sorted({seg.speaker for seg in job.segments if seg.speaker})
        return {
            "job_id": job.id,
            "assigned": assigned,
            "speakers": speakers,
            "timeline": timeline,
        }

    def apply_translation(self, job_id: str, translations: List[str]) -> int:
        """SUB-07/08：把译文按段序号写入 Segment.translation。"""
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        changed = 0
        with self._state_lock:
            for segment, text in zip(job.segments, translations):
                segment.translation = str(text or "").strip()
                changed += 1 if segment.translation else 0
            self._persist(job)
        return changed
