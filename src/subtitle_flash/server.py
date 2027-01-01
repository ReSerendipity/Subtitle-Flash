"""Local web workbench (FastAPI, 127.0.0.1 only)."""
from __future__ import annotations

import os
import re
import shutil
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .audio import AudioError, SUPPORTED_EXTENSIONS, find_ffmpeg, probe
from .engine import ModelCatalog, build_engine, models_root
from .formats import (
    SubtitleContractError,
    to_ass,
    to_json,
    to_srt,
    to_bilingual_srt,
    to_txt,
    to_vtt,
    validate_export_consistency,
    validate_subtitle_contract,
)
from .family_task_store import SQLiteTaskStore
from .family_health import install_healthz
from .family_media import ranged_file_response
from .family_security import install_local_security
from .jobs import STATUS_DONE, JobRunner
from .translation import (
    Glossary,
    TranslationError,
    build_backend,
    translate_segments,
)
from .diarization import DiarizationUnavailable

ROOT = Path(__file__).resolve().parents[2]  # src/subtitle_flash/server.py -> 项目根
STATIC_DIR = str(ROOT / "static")


def data_root() -> Path:
    """用户数据根：开发态 `<仓库>/data`，安装态由桌面壳注入
    `SUBTITLE_FLASH_DATA_DIR=%LOCALAPPDATA%\\Subtitle-Flash\\data`。"""
    override = os.environ.get("SUBTITLE_FLASH_DATA_DIR")
    return Path(override) if override else ROOT / "data"


DATA_DIR = data_root()
UPLOAD_DIR = str(DATA_DIR / "uploads")

#: 上传与任务的硬上限（SUB-01）：单个文件 4 GiB、单次任务 8 小时。
MAX_UPLOAD_BYTES = int(os.environ.get("SUBTITLE_FLASH_MAX_UPLOAD_BYTES", 4 * 1024**3))
MAX_UPLOAD_DIR_BYTES = int(
    os.environ.get("SUBTITLE_FLASH_MAX_UPLOAD_DIR_BYTES", 20 * 1024**3)
)
UPLOAD_RESERVE_BYTES = 512 * 1024**2
MAX_DURATION_SECONDS = float(os.environ.get("SUBTITLE_FLASH_MAX_DURATION_SECONDS", 8 * 3600.0))
UPLOAD_CHUNK_BYTES = 1024 * 1024

EXPORT_MEDIA_TYPES = {
    "srt": "application/x-subrip; charset=utf-8",
    "bilingual": "application/x-subrip; charset=utf-8",
    "vtt": "text/vtt; charset=utf-8",
    "ass": "text/x-ssa; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "json": "application/json",
}
_BAD_FILENAME_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def export_filename(source: str, fmt: str) -> str:
    """下载名 = 源文件主名 + 格式后缀；去掉路径与非法字符，保留中文原名。"""
    stem = os.path.splitext(os.path.basename(source or ""))[0]
    stem = _BAD_FILENAME_CHARS.sub("_", stem).strip(" .")
    if not stem:
        stem = "subtitle"
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"subtitle-{stem}"
    return f"{stem}.{fmt}"


def attachment_header(filename: str) -> str:
    """RFC 5987：ASCII 回退名 + UTF-8 百分号编码，中文文件名在各浏览器均保留。"""
    stem, ext = os.path.splitext(filename)
    ascii_stem = re.sub(
        r"[^A-Za-z0-9._-]+", "_", stem.encode("ascii", "ignore").decode()
    ).strip(" ._")
    fallback = f"{ascii_stem or 'subtitle'}{ext}"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


catalog = ModelCatalog()
engine = build_engine(catalog)
TASK_STORE = SQLiteTaskStore(DATA_DIR / "tasks.sqlite3")
runner = JobRunner(engine, task_store=TASK_STORE, state_dir=DATA_DIR / "job_records")


class WeightVerifier:
    """后台全量校验权重（SUB-02）：请求路径只读清单，不读 3.7 GB 文件。"""

    def __init__(self, model_catalog: ModelCatalog) -> None:
        self.catalog = model_catalog
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.state = "idle"
            self.checked = 0
            self.total = len(self.catalog.models)
            self.current = ""
            self.error = ""
            self.results: dict[str, str] = {}

    def status(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "checked": self.checked,
                "total": self.total,
                "current": self.current,
                "error": self.error,
                "models": dict(self.results),
            }

    def start(self) -> None:
        with self._lock:
            if self.state == "running":
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self.state = "running"
            self.checked = 0
            self.current = ""
            self.error = ""
            self.results = {}
        self._thread = threading.Thread(target=self._run, name="weight-verifier", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            for key in list(self.catalog.models):
                with self._lock:
                    self.current = self.catalog.models[key].name
                ok = self.catalog.verify_weight(key)
                with self._lock:
                    self.results[key] = "verified" if ok else self.catalog.weight_state(key)
                    self.checked += 1
            with self._lock:
                self.state = "done"
                self.current = ""
        except Exception as exc:  # noqa: BLE001 - 校验失败不得拖垮服务
            with self._lock:
                self.state = "error"
                self.error = f"{type(exc).__name__}: {exc}"


verifier = WeightVerifier(catalog)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    verifier.start()
    if not find_ffmpeg():
        print("[subtitle-flash] 警告：未找到 FFmpeg，MP3/MP4 导入将报错；WAV 仍可用。", file=sys.stderr)
    yield


app = FastAPI(title="Subtitle-Flash", version=__version__, lifespan=lifespan)
install_local_security(app)
install_healthz(app, "Subtitle-Flash", __version__, model_state="see /api/config")


class TranscribeRequest(BaseModel):
    path: str
    language: str = "auto"
    timestamps: bool = True


class TranslateRequest(BaseModel):
    target: str = "zh"
    backend: str = "glossary"
    glossary: list[dict] = []
    replacements: list[dict] = []


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    path = os.path.join(STATIC_DIR, "index.html")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


@app.get("/api/config")
def get_config() -> dict:
    engine_status = (
        {"state": "READY", "error": None}
        if catalog.ready_fast()
        else {"state": "NOT_READY", "error": "缺少模型权重，请按 README 下载"}
    )
    if hasattr(engine, "status"):
        try:
            engine_status = engine.status()
        except Exception:
            pass
    ffmpeg = find_ffmpeg()
    missing = catalog.missing_model_names_fast()
    models = []
    for key, rec in catalog.models.items():
        models.append(
            {
                "key": key,
                "name": rec.name,
                "url": rec.url,
                "code_url": rec.code_url,
                "code_license": rec.code_license,
                "weights_license": rec.weights_license,
                "weight_file": rec.weight_file,
                "weight_bytes": rec.weight_bytes,
                "weight_sha256": rec.weight_sha256,
                # SUB-02：这里只读校验清单，不在请求内做全量 SHA256
                "present": catalog.weight_state(key) != "missing",
                "verified": catalog.weight_verified(key),
                "weight_state": catalog.weight_state(key),
                "role": rec.role,
            }
        )
    return {
        "version": __version__,
        "engine": engine.name if hasattr(engine, "name") else catalog.engine,
        "engine_state": engine_status.get("state"),
        "engine_error": engine_status.get("error"),
        "ready": all(m["present"] for m in models),
        "missing_weights": missing,
        "weights_verification": verifier.status(),
        "models_dir": str(models_root()),
        "data_dir": str(data_root()),
        "ffmpeg": ffmpeg,
        "ffmpeg_available": bool(ffmpeg),
        "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        "models": models,
    }


@app.post("/api/weights/verify")
def verify_weights() -> dict:
    """手动触发后台全量校验（权重替换后可查状态）。"""
    verifier.start()
    return verifier.status()


def allowed_job_roots() -> list[Path]:
    """任务输入允许的目录：上传目录 + 显式 allowlist（环境变量）。"""
    roots = [Path(UPLOAD_DIR).resolve()]
    for raw in os.environ.get("SUBTITLE_FLASH_ALLOWED_DIRS", "").split(os.pathsep):
        raw = raw.strip()
        if not raw:
            continue
        try:
            roots.append(Path(raw).resolve())
        except OSError:
            continue
    return roots


def resolve_job_source(raw: str) -> Path:
    """SUB-01：任务输入必须落在上传目录或 allowlist 内，拒绝穿越与任意读取。"""
    if not isinstance(raw, str) or not raw.strip():
        raise HTTPException(status_code=400, detail="path 不能为空")
    if "\x00" in raw:
        raise HTTPException(status_code=400, detail="path 含非法字符")

    upload_root = os.path.realpath(UPLOAD_DIR)
    if os.path.isabs(raw):
        candidate = raw
    else:
        if any(part == ".." for part in Path(raw).parts):
            raise HTTPException(status_code=400, detail="path 不允许包含 ..")
        candidate = os.path.join(upload_root, raw)

    # 先 realpath 规范化，再用 startswith 做前缀白名单校验（规范化后的路径才可信）。
    resolved = os.path.realpath(candidate)
    for root in (os.path.realpath(str(allowed)) for allowed in allowed_job_roots()):
        if resolved.startswith(root.rstrip(os.sep) + os.sep):
            if not os.path.isfile(resolved):
                raise HTTPException(status_code=404, detail="文件不存在")
            return Path(resolved)
    # 越界路径一律 403：不再对未通过白名单的路径做 is_file 探测，避免存在性侧信道。
    raise HTTPException(status_code=403, detail="path 只能指向上传目录或显式允许的目录")


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)) -> dict:
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的格式 {ext}；仅支持 {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    existing = sum(
        item.stat().st_size
        for item in Path(UPLOAD_DIR).glob("*")
        if item.is_file()
    )
    declared = getattr(file, "size", None)
    if declared and existing + declared > MAX_UPLOAD_DIR_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"上传目录配额不足（上限 {MAX_UPLOAD_DIR_BYTES // (1024**3)} GB）",
        )
    free = shutil.disk_usage(UPLOAD_DIR).free
    if free < UPLOAD_RESERVE_BYTES:
        raise HTTPException(status_code=507, detail="磁盘剩余空间不足，无法写入上传文件")
    dest = os.path.join(UPLOAD_DIR, os.path.basename(file.filename or "upload"))
    part = f"{dest}.part"
    total = 0
    try:
        with open(part, "wb") as out:
            while True:
                block = await file.read(UPLOAD_CHUNK_BYTES)
                if not block:
                    break
                total += len(block)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件超过上限 {MAX_UPLOAD_BYTES // (1024**2)} MB",
                    )
                if existing + total > MAX_UPLOAD_DIR_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"上传目录配额不足（上限 {MAX_UPLOAD_DIR_BYTES // (1024**3)} GB）",
                    )
                out.write(block)
        os.replace(part, dest)
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
    return {"path": dest, "size": total}


@app.post("/api/jobs")
def create_job(req: TranscribeRequest) -> dict:
    source = resolve_job_source(req.path)
    if req.language not in ("auto", "zh", "en"):
        raise HTTPException(status_code=400, detail="language 必须是 auto/zh/en")
    size = source.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件超过上限 {MAX_UPLOAD_BYTES // (1024**2)} MB",
        )
    try:
        info = probe(str(source))
    except AudioError as exc:
        raise HTTPException(status_code=422, detail=f"无法读取媒体：{exc}") from exc
    if info.duration > MAX_DURATION_SECONDS:
        raise HTTPException(
            status_code=413,
            detail=f"媒体时长超过上限 {MAX_DURATION_SECONDS / 3600:.1f} 小时",
        )
    job = runner.create(str(source), req.language, bool(req.timestamps))
    return {"job_id": job.id, "status": job.status}


@app.get("/api/tasks")
def list_tasks(
    offset: int = 0,
    limit: int = 50,
    status: str | None = None,
    q: str | None = None,
) -> dict:
    """FAM-02：统一任务列表，分页/状态/关键词筛选。"""
    if offset < 0 or limit <= 0:
        raise HTTPException(status_code=400, detail="offset 必须 >= 0 且 limit > 0")
    return runner.list_page(offset=offset, limit=limit, status=status, query=q)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = runner.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    # SUB-03：任务详情只返回元数据，词级/段级数据走分页端点
    return job.to_dict(include_segments=False)


@app.get("/api/jobs/{job_id}/segments")
def get_job_segments(job_id: str, offset: int = 0, limit: int = 200) -> dict:
    job = runner.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if offset < 0 or limit <= 0:
        raise HTTPException(status_code=400, detail="offset 必须 >= 0 且 limit > 0")
    limit = min(limit, 500)
    page = job.segments[offset : offset + limit]
    return {
        "job_id": job.id,
        "total": len(job.segments),
        "offset": offset,
        "limit": limit,
        "segments": [s.to_dict(include_words=False) for s in page],
    }


@app.post("/api/jobs/{job_id}/translate")
def translate_job(job_id: str, req: TranslateRequest) -> dict:
    """SUB-08：术语表/本地命令翻译；返回副本，不改原任务。"""
    job = runner.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        glossary = Glossary.from_pairs(req.glossary)
        backend = build_backend(req.backend, glossary)
        translated = translate_segments(
            runner.snapshot_segments(job_id),
            backend=backend,
            target=req.target,
            glossary=glossary,
            replacements=req.replacements,
        )
    except TranslationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "job_id": job_id,
        "target": req.target,
        "backend": req.backend,
        "segments": [segment.to_dict(include_words=False) for segment in translated],
    }


@app.post("/api/jobs/{job_id}/diarize")
def diarize_job(job_id: str) -> dict:
    """SUB-07：可选说话人分离；未配置本地后端时明确 501，不伪造就绪。"""
    try:
        return runner.diarize(job_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")
    except DiarizationUnavailable as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc


@app.put("/api/jobs/{job_id}/translations")
def apply_translations(job_id: str, translations: List[str]) -> dict:
    try:
        changed = runner.apply_translation(job_id, translations)
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"job_id": job_id, "changed": changed}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    if not runner.cancel(job_id):
        raise HTTPException(status_code=400, detail="任务不存在或已结束")
    return {"ok": True}


@app.put("/api/jobs/{job_id}/segments")
def edit_segments(job_id: str, edits: List[dict]) -> dict:
    try:
        segs = runner.edit_segments(job_id, edits)
    except KeyError:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"segments": [s.to_dict(include_words=False) for s in segs]}


@app.get("/api/jobs/{job_id}/export")
def export(job_id: str, fmt: str = "srt", template: str = "stacked") -> Response:
    job = runner.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.status != STATUS_DONE:
        raise HTTPException(status_code=409, detail="任务尚未完成，无法导出")
    fmt = fmt.lower()
    if fmt not in EXPORT_MEDIA_TYPES:
        raise HTTPException(status_code=400, detail="fmt 必须是 srt/bilingual/vtt/ass/txt/json")
    try:
        segments = validate_subtitle_contract(runner.snapshot_segments(job_id))
    except SubtitleContractError as exc:
        raise HTTPException(status_code=422, detail=f"字幕契约校验失败：{exc}") from exc
    if fmt in ("srt", "vtt", "ass"):
        try:
            validate_export_consistency(segments, (fmt,))
        except SubtitleContractError as exc:
            raise HTTPException(status_code=422, detail=f"{fmt.upper()} 导出一致性校验失败：{exc}") from exc
    if fmt == "srt":
        body = to_srt(segments)
    elif fmt == "bilingual":
        body = to_bilingual_srt(segments, template=template)
    elif fmt == "vtt":
        body = to_vtt(segments)
    elif fmt == "ass":
        body = to_ass(segments)
    elif fmt == "txt":
        body = to_txt(segments)
    else:
        body = to_json(
            segments,
            source=os.path.basename(job.source),
            language=job.detected_language or job.language,
            engine=job.engine_name,
            extra={"duration": job.duration, "word_count": len(job.words)},
        )
    filename = export_filename(job.source, "srt" if fmt == "bilingual" else fmt)
    return Response(
        content=body,
        media_type=EXPORT_MEDIA_TYPES[fmt],
        headers={
            "Content-Disposition": attachment_header(filename),
            "X-Content-Type-Options": "nosniff",
        },
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/uploads/{name}")
def get_upload(request: Request, name: str) -> Response:
    """安全读取上传目录中的单个文件：禁止路径穿越与子目录，支持 ETag/Range。"""
    if not name or os.path.basename(name) != name or "/" in name or "\\" in name or name in (".", ".."):
        raise HTTPException(status_code=400, detail="非法文件名")
    upload_root = os.path.realpath(UPLOAD_DIR)
    path = os.path.realpath(os.path.join(upload_root, name))
    if not path.startswith(upload_root + os.sep):
        raise HTTPException(status_code=400, detail="非法文件名")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="文件不存在")
    return ranged_file_response(request, path)


# FAM-09：许可状态/接受记录；LICENSES 缺失时降级为 available=false，不阻断主流程。
from .family_licensing import register_license_routes  # noqa: E402

register_license_routes(app, Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[2] / "data" / "licenses")
