"""CLI 远程层：复用已运行的常驻 Web 服务，避免重复加载 3.7 GB ASR。

契约（实测自 src/subtitle_flash/server.py，2026-11-26）：
- GET  /api/config                     → JSON 配置（含 version / engine_state）
- POST /api/upload  (multipart file)   → {"path": "<服务端绝对路径>"}
- POST /api/jobs    (JSON body)        → {"job_id": ..., "status": ...}
- GET  /api/jobs/{id}                  → job.to_dict()
- POST /api/jobs/{id}/cancel           → {"ok": true}
- PUT  /api/jobs/{id}/segments         → JSON 数组 edits，返回 {"segments": [...]}
- GET  /api/jobs/{id}/export?fmt=...   → 文件流（非 JSON）

无 CSRF、无鉴权；仍保留自适应 header 逻辑，服务端加保护时不用改 CLI。
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable

import httpx

PROBE_TIMEOUT = 2.0
REQUEST_TIMEOUT = 60.0
EXPECTED_VERSION = "0.1.0"


class RemoteError(RuntimeError):
    """服务不可用 / 版本不符 / 端点缺失 / 响应非 JSON / 超时 / 认证失败。"""


def _client(base_url: str, timeout: float = REQUEST_TIMEOUT) -> httpx.Client:
    return httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, trust_env=False)


def _port_file() -> str:
    from .cli_service import data_dir

    return str(data_dir() / ".server_port")


def resolve_server(explicit: str = "") -> str:
    """显式 URL > 环境变量 > 端口文件；端口文件不存在/非法时返回空串。"""
    if explicit:
        return explicit.rstrip("/")
    env = os.environ.get("SUBTITLE_CLI_SERVER", "").strip()
    if env:
        return env.rstrip("/")
    path = Path(_port_file())
    if not path.is_file():
        return ""
    try:
        port = int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return ""
    if not 1 <= port <= 65535:
        return ""
    return f"http://127.0.0.1:{port}"


def probe(base_url: str, timeout: float = PROBE_TIMEOUT) -> dict:
    """短超时探测：不可用 / 非 JSON / 版本不符都抛 RemoteError 触发降级。"""
    try:
        with _client(base_url, timeout=timeout) as client:
            resp = client.get("/api/config")
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - 六种降级入口统一收口
        raise RemoteError(f"无法连接常驻服务 {base_url}: {type(exc).__name__}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RemoteError(f"服务响应不是 JSON 对象: {type(payload).__name__}")
    if payload.get("version") not in (None, EXPECTED_VERSION):
        raise RemoteError(f"服务版本不符：{payload.get('version')} != {EXPECTED_VERSION}")
    return payload


def _headers(client: httpx.Client) -> dict[str, str]:
    """自适应 CSRF：若服务端后续启用 double-submit，此处自动携带。"""
    try:
        resp = client.get("/api/config")
        token = resp.headers.get("X-CSRF-Token")
        if not token and "csrf_token=" in resp.headers.get("Set-Cookie", ""):
            token = resp.headers["Set-Cookie"].split("csrf_token=", 1)[1].split(";", 1)[0]
        if token:
            return {"X-CSRF-Token": token, "Cookie": f"csrf_token={token}"}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_remote_snapshot(job: dict, source_path: str) -> dict:
    from .cli_service import _save_snapshot

    snapshot = dict(job)
    snapshot["source_path"] = source_path
    snapshot["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _save_snapshot(snapshot)
    return snapshot


def transcribe(
    base_url: str,
    source: str,
    language: str = "auto",
    timestamps: bool = True,
    poll_timeout: float = 1800.0,
    poll_interval: float = 0.2,
    progress_cb: Callable[[str, float], None] | None = None,
) -> dict:
    """上传 → 建任务 → 轮询 → 快照落盘，返回与 cli_service.transcribe 兼容结构。"""
    probe(base_url)
    with _client(base_url) as client:
        headers = _headers(client)
        with open(source, "rb") as fh:
            upload = client.post(
                "/api/upload",
                files={"file": (os.path.basename(source), fh)},
                headers=headers,
            )
        upload.raise_for_status()
        remote_path = upload.json().get("path", "")
        if not remote_path:
            raise RemoteError("POST /api/upload 未返回 path")

        created = client.post(
            "/api/jobs",
            json={"path": remote_path, "language": language, "timestamps": timestamps},
            headers=headers,
        )
        created.raise_for_status()
        job_id = created.json().get("job_id", "")
        if not job_id:
            raise RemoteError("POST /api/jobs 未返回 job_id")

        deadline = time.time() + poll_timeout
        last = ""
        while time.time() < deadline:
            resp = client.get(f"/api/jobs/{job_id}")
            resp.raise_for_status()
            job = resp.json()
            status = job.get("status", "")
            if status != last:
                last = status
                if progress_cb:
                    progress_cb(status, float(job.get("progress", 0)) or 0.0)
            if status in ("DONE", "ERROR", "CANCELLED"):
                snapshot = _save_remote_snapshot(job, os.path.abspath(source))
                if status != "DONE":
                    raise RemoteError(f"远程任务 {job_id} {status}：{job.get('error', '')}")
                return snapshot
            time.sleep(poll_interval)
        raise RemoteError(f"远程任务 {job_id} 超时（{poll_timeout:.0f}s）")


def jobs_show(base_url: str, job_id: str) -> dict:
    probe(base_url)
    with _client(base_url) as client:
        resp = client.get(f"/api/jobs/{job_id}")
    resp.raise_for_status()
    return resp.json()


def jobs_cancel(base_url: str, job_id: str) -> dict:
    probe(base_url)
    with _client(base_url) as client:
        resp = client.post(f"/api/jobs/{job_id}/cancel", headers=_headers(client))
    resp.raise_for_status()
    return resp.json()


def segments_edit(base_url: str, job_id: str, edits: list[dict]) -> dict:
    probe(base_url)
    with _client(base_url) as client:
        resp = client.put(
            f"/api/jobs/{job_id}/segments",
            json=edits,
            headers=_headers(client),
        )
    resp.raise_for_status()
    return resp.json()


def export(base_url: str, job_id: str, fmt: str, output_dir: str) -> dict:
    """GET /api/jobs/{id}/export 返回文件流；CLI 落固定目录。"""
    probe(base_url)
    with _client(base_url) as client:
        resp = client.get(f"/api/jobs/{job_id}/export", params={"fmt": fmt})
    resp.raise_for_status()
    content_type = resp.headers.get("content-type", "")
    if "json" in content_type and fmt != "json":
        raise RemoteError(f"端点返回 JSON 而非字幕流（content-type={content_type}）")
    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    disposition = resp.headers.get("content-disposition", "")
    filename = f"{job_id}.{fmt}"
    marker = "filename*=UTF-8''"
    if marker in disposition:
        from urllib.parse import unquote

        filename = unquote(disposition.split(marker, 1)[1].split(";", 1)[0])
    elif 'filename="' in disposition:
        filename = disposition.split('filename="', 1)[1].split('"', 1)[0]
    target = out_dir / os.path.basename(filename)
    target.write_bytes(resp.content)
    return {"id": job_id, "format": fmt, "path": str(target), "bytes": len(resp.content), "mode": "remote"}


__all__ = ["RemoteError", "export", "jobs_cancel", "jobs_show", "probe", "resolve_server", "segments_edit", "transcribe"]
