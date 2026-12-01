"""Local web workbench (FastAPI, 127.0.0.1 only)."""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from typing import List
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .audio import SUPPORTED_EXTENSIONS, find_ffmpeg
from .engine import ModelCatalog, build_engine, models_root
from .formats import (
    SubtitleContractError,
    to_ass,
    to_json,
    to_srt,
    to_txt,
    to_vtt,
    validate_export_consistency,
    validate_subtitle_contract,
)
from .jobs import STATUS_DONE, JobRunner

ROOT = Path(__file__).resolve().parents[2]  # src/subtitle_flash/server.py -> 项目根
STATIC_DIR = str(ROOT / "static")


def data_root() -> Path:
    """用户数据根：开发态 `<仓库>/data`，安装态由桌面壳注入
    `SUBTITLE_FLASH_DATA_DIR=%LOCALAPPDATA%\\Subtitle-Flash\\data`。"""
    override = os.environ.get("SUBTITLE_FLASH_DATA_DIR")
    return Path(override) if override else ROOT / "data"


DATA_DIR = data_root()
UPLOAD_DIR = str(DATA_DIR / "uploads")

EXPORT_MEDIA_TYPES = {
    "srt": "application/x-subrip; charset=utf-8",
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
runner = JobRunner(engine)

app = FastAPI(title="Subtitle-Flash", version=__version__)


class TranscribeRequest(BaseModel):
    path: str
    language: str = "auto"
    timestamps: bool = True


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    path = os.path.join(STATIC_DIR, "index.html")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


@app.get("/api/config")
def get_config() -> dict:
    engine_status = (
        {"state": "READY", "error": None}
        if catalog.ready()
        else {"state": "NOT_READY", "error": "缺少模型权重，请按 README 下载"}
    )
    if hasattr(engine, "status"):
        try:
            engine_status = engine.status()
        except Exception:
            pass
    ffmpeg = find_ffmpeg()
    missing = catalog.missing_model_names()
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
                "present": catalog.weight_present(key),
                "role": rec.role,
            }
        )
    return {
        "version": __version__,
        "engine": engine.name if hasattr(engine, "name") else catalog.engine,
        "engine_state": engine_status.get("state"),
        "engine_error": engine_status.get("error"),
        "ready": catalog.ready(),
        "missing_weights": missing,
        "models_dir": str(models_root()),
        "data_dir": str(data_root()),
        "ffmpeg": ffmpeg,
        "ffmpeg_available": bool(ffmpeg),
        "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        "models": models,
    }


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)) -> dict:
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的格式 {ext}；仅支持 {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    dest = os.path.join(UPLOAD_DIR, os.path.basename(file.filename or "upload"))
    with open(dest, "wb") as out:
        shutil.copyfileobj(file.file, out)
    return {"path": dest}


@app.post("/api/jobs")
def create_job(req: TranscribeRequest) -> dict:
    if not os.path.isfile(req.path):
        raise HTTPException(status_code=404, detail=f"文件不存在：{req.path}")
    if req.language not in ("auto", "zh", "en"):
        raise HTTPException(status_code=400, detail="language 必须是 auto/zh/en")
    job = runner.create(req.path, req.language, bool(req.timestamps))
    return {"job_id": job.id, "status": job.status}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = runner.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job.to_dict()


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
def export(job_id: str, fmt: str = "srt") -> Response:
    job = runner.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.status != STATUS_DONE:
        raise HTTPException(status_code=409, detail="任务尚未完成，无法导出")
    fmt = fmt.lower()
    if fmt not in EXPORT_MEDIA_TYPES:
        raise HTTPException(status_code=400, detail="fmt 必须是 srt/vtt/ass/txt/json")
    try:
        segments = validate_subtitle_contract(job.segments)
    except SubtitleContractError as exc:
        raise HTTPException(status_code=422, detail=f"字幕契约校验失败：{exc}") from exc
    if fmt in ("srt", "vtt", "ass"):
        try:
            validate_export_consistency(segments, (fmt,))
        except SubtitleContractError as exc:
            raise HTTPException(status_code=422, detail=f"{fmt.upper()} 导出一致性校验失败：{exc}") from exc
    if fmt == "srt":
        body = to_srt(segments)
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
    filename = export_filename(job.source, fmt)
    return Response(
        content=body,
        media_type=EXPORT_MEDIA_TYPES[fmt],
        headers={
            "Content-Disposition": attachment_header(filename),
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.on_event("startup")
def _warn_if_ffmpeg_missing() -> None:
    if not find_ffmpeg():
        print("[subtitle-flash] 警告：未找到 FFmpeg，MP3/MP4 导入将报错；WAV 仍可用。", file=sys.stderr)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/uploads/{name}")
def get_upload(name: str) -> FileResponse:
    """安全读取上传目录中的单个文件：禁止路径穿越与子目录。"""
    if not name or os.path.basename(name) != name or "/" in name or "\\" in name or name in (".", ".."):
        raise HTTPException(status_code=400, detail="非法文件名")
    path = os.path.join(UPLOAD_DIR, name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(path)
