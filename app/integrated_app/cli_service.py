"""CLI 直调服务层：复用 subtitle_flash 的 engine / jobs / formats / audio。

设计约束：
- CLI 每命令独立进程，JobRunner 的内存态不可跨调用；任务快照落
  ``data/cli_jobs/<id>.json``（随 SUBTITLE_FLASH_DATA_DIR 覆盖），供
  jobs / segments / export / batch 在后续进程中读取。
- 不改动 Web 服务的内存任务表；二者通过 HTTP（cli_remote）互通。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from subtitle_flash import __version__  # noqa: E402
from subtitle_flash.audio import SUPPORTED_EXTENSIONS, find_ffmpeg  # noqa: E402
from subtitle_flash.engine import (  # noqa: E402
    ENGINE_REGISTRY,
    ModelCatalog,
    available_engines,
    build_engine,
    models_root,
)
from subtitle_flash.formats import (  # noqa: E402
    Segment,
    SubtitleContractError,
    Word,
    to_ass,
    to_json,
    to_srt,
    to_txt,
    to_vtt,
    validate_export_consistency,
    validate_subtitle_contract,
)
from subtitle_flash.jobs import STATUS_DONE  # noqa: E402

STATUS_ERROR = "ERROR"
STATUS_CANCELLED = "CANCELLED"
SUBTITLE_FORMATS = ("srt", "vtt", "ass", "txt", "json")


def expand_formats(formats: Iterable[str]) -> list[str]:
    """展开 batch 的 all，并按固定顺序去重。"""
    requested = [str(fmt).lower() for fmt in formats]
    selected = SUBTITLE_FORMATS if "all" in requested else requested
    unknown = [fmt for fmt in selected if fmt not in SUBTITLE_FORMATS]
    if unknown:
        raise ValueError("fmt 必须是 srt/vtt/ass/txt/json/all")
    return [fmt for fmt in SUBTITLE_FORMATS if fmt in selected]


ENGINES = available_engines()  # 分派表单一事实源，禁止在 CLI 里另立一份


class NotReadyError(RuntimeError):
    """缺权重 / 缺 FFmpeg：CLI 映射为退出码 3。"""

    def __init__(self, message: str, hints: list[str] | None = None):
        super().__init__(message)
        self.hints = hints or []


def data_dir() -> Path:
    override = os.environ.get("SUBTITLE_FLASH_DATA_DIR")
    return Path(override) if override else ROOT / "data"


def _jobs_dir() -> Path:
    return data_dir() / "cli_jobs"


def _catalog() -> ModelCatalog:
    return ModelCatalog()


def _build(engine: str, catalog: ModelCatalog | None = None):
    if engine not in ENGINE_REGISTRY:
        raise ValueError(f"未知引擎 {engine}；可选：{', '.join(ENGINE_REGISTRY)}")
    catalog = catalog or _catalog()
    if engine == "fake":
        return build_engine(catalog, fake_mode="ok")
    return build_engine(catalog, engine=engine)


def _require_ready(engine: str, path: str, catalog: ModelCatalog) -> None:
    if engine == "qwen" and not catalog.ready():
        missing = catalog.missing_model_names()
        raise NotReadyError(
            "引擎 NOT_READY：缺少模型权重 " + "、".join(missing),
            [
                f"把权重放到 {models_root()}\\Qwen3-ASR-0.6B\\model.safetensors 与 "
                f"{models_root()}\\Qwen3-ForcedAligner-0.6B\\model.safetensors",
                "或运行 `subtitle download models` 下载官方权重",
                "或使用 --engine fake 做契约验证（不产出真实字幕）",
            ],
        )
    ext = os.path.splitext(path)[1].lower()
    if ext and ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"不支持的格式 {ext}；仅支持 {', '.join(sorted(SUPPORTED_EXTENSIONS))}")
    if ext and ext != ".wav" and not find_ffmpeg():
        raise NotReadyError(
            "缺少 FFmpeg，无法解码 " + ext,
            [
                "安装 FFmpeg 并把 ffmpeg.exe / ffprobe.exe 放入 PATH",
                "或设置 SUBTITLE_FLASH_FFMPEG 指向 ffmpeg.exe 完整路径",
                "WAV 文件无需 FFmpeg",
            ],
        )


def _save_snapshot(snapshot: dict) -> None:
    jobs_dir = _jobs_dir()
    jobs_dir.mkdir(parents=True, exist_ok=True)
    path = jobs_dir / f"{snapshot['id']}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load_snapshot(job_id: str) -> dict:
    path = _jobs_dir() / f"{job_id}.json"
    if not path.is_file():
        raise ValueError(f"任务不存在：{job_id}（CLI 任务快照目录 {_jobs_dir()}）")
    return json.loads(path.read_text(encoding="utf-8"))


def _snapshot_from_job(job: Any, source_path: str) -> dict:
    snapshot = job.to_dict()
    snapshot["source_path"] = source_path
    snapshot["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    return snapshot


def transcribe(
    path: str,
    language: str = "auto",
    timestamps: bool = True,
    engine: str = "qwen",
    timeout: float = 1800.0,
) -> dict:
    """本地直调转写，等待任务结束并把快照落盘。"""
    from subtitle_flash.jobs import JobRunner

    source = os.path.abspath(path)
    if not os.path.isfile(source):
        raise FileNotFoundError(f"输入文件不存在：{path}")
    if language not in ("auto", "zh", "en"):
        raise ValueError("language 必须是 auto/zh/en")
    catalog = _catalog()
    _require_ready(engine, source, catalog)

    runner = JobRunner(_build(engine, catalog))
    job = runner.create(source, language, timestamps)
    deadline = time.time() + timeout
    while job.status not in (STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED):
        if time.time() > deadline:
            if runner.cancel(job.id):
                raise RuntimeError(
                    f"任务 {job.id} 超时（{timeout:.0f}s）；已请求取消，"
                    "当前 native 推理完成后生效，超时不表示推理已被立即中断"
                )
            raise RuntimeError(
                f"任务 {job.id} 超时（{timeout:.0f}s）；当前状态 {job.status}："
                f"{job.error or '无错误信息'}"
            )
        time.sleep(0.05)

    snapshot = _snapshot_from_job(job, source)
    _save_snapshot(snapshot)
    if job.status != STATUS_DONE:
        raise RuntimeError(f"任务 {job.id} {job.status}：{job.error}")
    return snapshot


def jobs_list() -> dict:
    jobs_dir = _jobs_dir()
    items: list[dict] = []
    if jobs_dir.is_dir():
        for path in sorted(jobs_dir.glob("*.json")):
            try:
                snap = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            items.append(
                {
                    "id": snap.get("id", path.stem),
                    "source": snap.get("source"),
                    "status": snap.get("status"),
                    "language": snap.get("language"),
                    "duration": snap.get("duration"),
                    "created_at": snap.get("created_at"),
                }
            )
    return {"count": len(items), "jobs": items, "store": str(jobs_dir)}


def jobs_show(job_id: str) -> dict:
    return _load_snapshot(job_id)


def jobs_cancel(job_id: str) -> dict:
    snap = _load_snapshot(job_id)
    if snap.get("status") in (STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED):
        return {"id": job_id, "status": snap["status"], "message": "任务已结束，无需取消"}
    snap["status"] = STATUS_CANCELLED
    snap["error"] = "已取消"
    _save_snapshot(snap)
    return {"id": job_id, "status": STATUS_CANCELLED, "message": "已在快照中标记取消"}


def segments_edit(job_id: str, edits: list[dict]) -> dict:
    snap = _load_snapshot(job_id)
    by_id = {int(seg["id"]): seg for seg in snap.get("segments", [])}
    changed = 0
    for item in edits:
        try:
            seg_id = int(item["id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"编辑项缺少合法 id：{item!r}") from exc
        seg = by_id.get(seg_id)
        if seg is None:
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        seg["text"] = text
        changed += 1
    for idx, seg in enumerate(snap.get("segments", []), start=1):
        seg["id"] = idx
    snap["segments"] = snap.get("segments", [])
    snap["edited"] = True
    _save_snapshot(snap)
    return {"id": job_id, "changed": changed, "segments": snap["segments"]}


def _segments_from_snapshot(snap: dict) -> list[Segment]:
    segs: list[Segment] = []
    for item in snap.get("segments", []):
        words = [Word(**w) for w in item.get("words", [])]
        segs.append(
            Segment(
                id=int(item["id"]),
                start=float(item["start"]),
                end=float(item["end"]),
                text=str(item["text"]),
                words=words,
            )
        )
    return segs


def export(job_id: str, fmt: str = "srt", output_dir: str = "output") -> dict:
    fmt = fmt.lower()
    if fmt not in SUBTITLE_FORMATS:
        raise ValueError("fmt 必须是 srt/vtt/ass/txt/json")
    snap = _load_snapshot(job_id)
    if snap.get("status") != STATUS_DONE:
        raise RuntimeError(f"任务 {job_id} 尚未完成，无法导出（status={snap.get('status')}）")
    try:
        segs = validate_subtitle_contract(_segments_from_snapshot(snap))
    except SubtitleContractError as exc:
        raise ValueError(f"字幕契约校验失败：{exc}") from exc
    if fmt in ("srt", "vtt", "ass"):
        try:
            validate_export_consistency(segs, (fmt,))
        except SubtitleContractError as exc:
            raise ValueError(f"{fmt.upper()} 导出一致性校验失败：{exc}") from exc
    if fmt == "srt":
        body = to_srt(segs)
    elif fmt == "vtt":
        body = to_vtt(segs)
    elif fmt == "ass":
        body = to_ass(segs)
    elif fmt == "txt":
        body = to_txt(segs)
    else:
        body = to_json(
            segs,
            source=os.path.basename(snap.get("source_path", "")),
            language=snap.get("detected_language") or snap.get("language", ""),
            engine=snap.get("engine", ""),
            extra={"duration": snap.get("duration"), "word_count": snap.get("word_count")},
        )
    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(snap.get("source_path", "subtitle")).stem or "subtitle"
    target = out_dir / f"{stem}.{fmt}"
    target.write_text(body, encoding="utf-8")
    return {"id": job_id, "format": fmt, "path": str(target), "bytes": target.stat().st_size}


def batch(
    inputs: Iterable[str],
    language: str = "auto",
    timestamps: bool = True,
    engine: str = "qwen",
    formats: Iterable[str] = (),
    output_dir: str = "output",
) -> dict:
    selected_formats = expand_formats(formats)
    results: list[dict] = []
    failures: list[dict] = []
    for source in inputs:
        item: dict[str, Any] = {}
        try:
            snap = transcribe(source, language=language, timestamps=timestamps, engine=engine)
            item = {
                "id": snap["id"],
                "source": snap["source_path"],
                "status": snap["status"],
            }
            try:
                validate_export_consistency(
                    _segments_from_snapshot(snap), formats=("srt", "vtt", "ass")
                )
                item["contract_check"] = {
                    "ok": True,
                    "formats": ["srt", "vtt", "ass"],
                    "reason": "",
                }
            except SubtitleContractError as exc:
                check = {"ok": False, "formats": ["srt", "vtt", "ass"], "reason": str(exc)}
                failures.append(
                    {
                        "source": source,
                        "error": f"SubtitleContractError: {exc}",
                        "contract_check": check,
                    }
                )
                continue
            exports = []
            for fmt in selected_formats:
                exports.append(export(snap["id"], fmt=fmt, output_dir=output_dir))
            if exports:
                item["exports"] = exports
            results.append(item)
        except Exception as exc:  # noqa: BLE001 - batch 汇总失败，不让单条中断
            failures.append(
                {
                    "source": source,
                    "error": f"{type(exc).__name__}: {exc}",
                    "contract_check": item.get(
                        "contract_check",
                        {"ok": False, "formats": ["srt", "vtt", "ass"], "reason": "转写未完成，未执行契约校验"},
                    ),
                }
            )
    return {
        "succeeded": len(results),
        "failed": len(failures),
        "results": results,
        "failures": failures,
        "output_dir": str(Path(output_dir).resolve()),
    }


def models_list() -> dict:
    catalog = _catalog()
    items = []
    for key, rec in catalog.models.items():
        items.append(
            {
                "key": key,
                "name": rec.name,
                "repo_id": rec.repo_id,
                "role": rec.role,
                "weight_bytes": rec.weight_bytes,
                "present": catalog.weight_present(key),
                "path": catalog.local_path(key),
            }
        )
    return {"engine": catalog.engine, "models_dir": str(models_root()), "models": items}


def models_show(key: str) -> dict:
    catalog = _catalog()
    if key not in catalog.models:
        raise ValueError(f"未知模型 {key}；可选：{', '.join(catalog.models)}")
    rec = catalog.models[key]
    weight = Path(catalog.local_path(key)) / rec.weight_file
    return {
        "key": key,
        "name": rec.name,
        "repo_id": rec.repo_id,
        "url": rec.url,
        "weight_file": rec.weight_file,
        "weight_bytes": rec.weight_bytes,
        "weight_sha256": rec.weight_sha256,
        "weight_path": str(weight),
        "present": catalog.weight_present(key),
    }


def engines() -> dict:
    return {"default": "qwen", "engines": [{"key": k, "description": v} for k, v in ENGINES.items()]}


def model_info(key: str) -> dict:
    return models_show(key)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def download(targets: Iterable[str] = ("asr", "aligner"), endpoint: str = "") -> dict:
    """下载指定官方权重并校验字节数/SHA256；网络不可达时给出明确 NOT_READY。"""
    try:
        from huggingface_hub import snapshot_download  # noqa: PLC0415
    except ImportError as exc:
        raise NotReadyError("缺少 huggingface_hub，无法下载权重", ["运行 `pip install -r requirements.txt`"]) from exc

    catalog = _catalog()
    keys = list(targets) or ["asr", "aligner"]
    if "all" in keys:
        keys = list(catalog.models)
    for key in keys:
        if key not in catalog.models:
            raise ValueError(f"未知模型 {key}；可选：{', '.join(catalog.models)}")
    results = []
    for key in keys:
        rec = catalog.models[key]
        local = Path(catalog.local_path(key))
        kwargs: dict[str, Any] = {"repo_id": rec.repo_id, "local_dir": str(local)}
        if endpoint:
            kwargs["endpoint"] = endpoint
        try:
            snapshot_download(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 网络错误映射为 NOT_READY
            raise NotReadyError(
                f"下载 {rec.name} 失败：{type(exc).__name__}: {exc}",
                ["设置 HF_ENDPOINT=https://hf-mirror.com 后重试", "或手动下载后放到 " + str(local)],
            ) from exc
        weight = local / rec.weight_file
        ok = weight.is_file() and weight.stat().st_size == rec.weight_bytes and (
            _sha256(weight) == rec.weight_sha256.lower()
        )
        results.append({"key": key, "path": str(weight), "verified": bool(ok)})
        if not ok:
            raise RuntimeError(f"{rec.name} 校验失败（字节数或 SHA256 不符）")
    return {"downloaded": results, "models_dir": str(models_root())}


_SENSITIVE = ("token", "key", "secret", "password", "authorization", "credential")


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if any(word in str(k).lower() for word in _SENSITIVE):
                out[k] = "***REDACTED***"
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def config_show() -> dict:
    path = ROOT / "config" / "models.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    return redact({"path": str(path), "config": cfg})


def system_status() -> dict:
    catalog = _catalog()
    gpu = False
    gpu_name = ""
    try:
        import torch  # noqa: PLC0415

        gpu = bool(torch.cuda.is_available())
        if gpu:
            gpu_name = torch.cuda.get_device_name(0)
    except Exception:  # noqa: BLE001 - 无 torch 时如实报告 False
        pass
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "gpu_available": gpu,
        "gpu_name": gpu_name,
        "ffmpeg": find_ffmpeg() or "",
        "ffmpeg_available": bool(find_ffmpeg()),
        "engine_ready": catalog.ready(),
        "missing_weights": catalog.missing_model_names(),
        "models_dir": str(models_root()),
        "data_dir": str(data_dir()),
    }


def serve(host: str = "127.0.0.1", port: int = 8765) -> dict:
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("serve 只接受本机回环地址，禁止对网络开放")
    os.environ.setdefault("SUBTITLE_FLASH_MODELS_DIR", str(models_root()))
    os.environ.setdefault("SUBTITLE_FLASH_DATA_DIR", str(data_dir()))
    import uvicorn  # noqa: PLC0415

    from subtitle_flash.server import app  # noqa: PLC0415

    uvicorn.run(app, host=host, port=port, log_level="info")
    return {"host": host, "port": port}


def run_download_script(models_dir: str = "") -> dict:
    """备用路径：调用仓库自带的下载脚本（与 GUI 行为一致）。"""
    script = ROOT / "scripts" / "download_models.py"
    cmd = [sys.executable, str(script)]
    if models_dir:
        cmd += ["--models-dir", models_dir]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return {"exit_code": proc.returncode, "stdout": proc.stdout[-4000:], "stderr": proc.stderr[-2000:]}


__all__ = [
    "ENGINES",
    "NotReadyError",
    "batch",
    "config_show",
    "data_dir",
    "download",
    "engines",
    "export",
    "jobs_cancel",
    "jobs_list",
    "jobs_show",
    "model_info",
    "models_list",
    "models_show",
    "redact",
    "segments_edit",
    "serve",
    "system_status",
    "transcribe",
]
