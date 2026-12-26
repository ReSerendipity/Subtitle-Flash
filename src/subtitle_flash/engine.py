"""Model adapter layer.

- Weights are never bundled; when absent the engine reports NOT_READY and the UI shows it.
- Qwen3-ASR-0.6B is loaded lazily; Qwen3-ForcedAligner-0.6B is loaded only for timestamp
  jobs and released (VRAM freed) right after inference.
"""
from __future__ import annotations

import gc
import hashlib
import json
import os
import stat as stat_module
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Protocol

import numpy as np

from .formats import Word

# src/subtitle_flash/engine.py -> src/subtitle_flash -> src -> 项目根
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = os.environ.get("SUBTITLE_FLASH_CONFIG", str(ROOT / "config" / "models.json"))


def models_root() -> Path:
    """权重根目录：开发态 `<仓库>/models`，安装态由桌面壳注入
    `SUBTITLE_FLASH_MODELS_DIR=%LOCALAPPDATA%\\Subtitle-Flash\\models`。"""
    override = os.environ.get("SUBTITLE_FLASH_MODELS_DIR")
    if override:
        return Path(override)
    return Path(ROOT) / "models"

LANGUAGE_NAMES = {
    "auto": None,
    "zh": "Chinese",
    "en": "English",
}

ENGINE_STATE_NOT_READY = "NOT_READY"
ENGINE_STATE_READY = "READY"
ENGINE_STATE_LOADING = "LOADING"
ENGINE_STATE_ERROR = "ERROR"


class EngineError(Exception):
    pass


class EngineCancelled(EngineError):
    """协作取消：native 调用返回后丢弃结果，由 JobRunner 映射为 CANCELLED。"""


CANCELLATION_MESSAGE = "取消已请求，当前推理完成后生效"


def _sha256_file(source) -> str:
    """哈希路径或已打开文件；传入文件句柄时不会重新打开路径。"""
    if isinstance(source, (str, bytes, os.PathLike)):
        with open(source, "rb") as handle:
            return _sha256_file(handle)
    digest = hashlib.sha256()
    for block in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


@dataclass
class ModelRecord:
    key: str
    name: str
    repo_id: str
    url: str
    code_url: str
    code_license: str
    weights_license: str
    weight_file: str
    weight_bytes: int
    weight_sha256: str
    local_dir: str
    role: str


def _weight_stat_signature(metadata) -> tuple:
    """文件状态签名；旧 Windows 缺少纳秒/设备字段时使用兼容回退值。"""
    return (
        metadata.st_size,
        getattr(metadata, "st_mtime_ns", int(getattr(metadata, "st_mtime", 0.0) * 1_000_000_000)),
        getattr(metadata, "st_dev", None),
        getattr(metadata, "st_ino", None),
        getattr(metadata, "st_ctime_ns", int(getattr(metadata, "st_ctime", 0.0) * 1_000_000_000)),
    )


def _same_weight_file_identity(left, right) -> bool:
    """比较可用的设备/Inode；Windows 的 path stat 与 fstat 的 ctime 语义可能不同。"""
    for field in ("st_dev", "st_ino"):
        left_value = getattr(left, field, None)
        right_value = getattr(right, field, None)
        if left_value is not None and right_value is not None and left_value != right_value:
            return False
    return True


class ModelCatalog:
    def __init__(self, path: str = DEFAULT_CONFIG):
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self.engine = raw["engine"]
        self.inference = raw.get("inference", {})
        self.models: Dict[str, ModelRecord] = {}
        self._weight_cache: Dict[tuple[object, ...], bool] = {}
        self._weight_cache_lock = threading.Lock()
        for key, item in raw["models"].items():
            self.models[key] = ModelRecord(key=key, **item)

    def local_path(self, key: str) -> str:
        rec = self.models[key]
        configured = Path(rec.local_dir)
        if configured.is_absolute():
            return os.path.normpath(str(configured))
        # 相对布局统一解析到 models_root 下：models/Qwen3-ASR-0.6B -> <models_root>/Qwen3-ASR-0.6B
        return os.path.normpath(str(models_root() / configured.name))

    def weight_present(self, key: str, use_cache: bool = True) -> bool:
        """大小 + SHA256 校验；正结果按模型、期望哈希和文件身份缓存。"""
        rec = self.models[key]
        path = os.path.abspath(os.path.join(self.local_path(key), rec.weight_file))
        expected_sha256 = rec.weight_sha256.lower()
        try:
            metadata = os.stat(path)
        except OSError:
            return False
        if not stat_module.S_ISREG(metadata.st_mode) or metadata.st_size != rec.weight_bytes:
            return False
        signature = _weight_stat_signature(metadata)
        cache_key = (key, expected_sha256, path, *signature)
        if use_cache:
            with self._weight_cache_lock:
                if self._weight_cache.get(cache_key) is True:
                    return True
        try:
            # 路径 stat 与哈希必须绑定同一个已打开文件，避免校验 A、加载 B。
            with open(path, "rb") as handle:
                opened = os.fstat(handle.fileno())
                opened_signature = _weight_stat_signature(opened)
                if (
                    not stat_module.S_ISREG(opened.st_mode)
                    or opened.st_size != rec.weight_bytes
                    or opened_signature[:2] != signature[:2]
                    or not _same_weight_file_identity(opened, metadata)
                ):
                    return False
                valid = _sha256_file(handle).lower() == expected_sha256
                after_hash = os.fstat(handle.fileno())
                after_path = os.stat(path)
                if (
                    _weight_stat_signature(after_hash) != opened_signature
                    or _weight_stat_signature(after_path) != signature
                ):
                    # 哈希期间发生替换或写入时不缓存正结果，也不放行本次加载。
                    return False
        except OSError:
            return False
        if valid and use_cache:
            with self._weight_cache_lock:
                self._weight_cache[cache_key] = True
        return valid

    def ready(self) -> bool:
        return all(self.weight_present(k) for k in self.models)

    def missing_model_names(self) -> List[str]:
        """缺失权重的模型名（供 /api/config 与桌面壳提示）。"""
        return [self.models[k].name for k in self.models if not self.weight_present(k)]

    # ------------------------------------------------------------------
    # SUB-02：请求路径不做全量哈希。
    #
    # 3.7 GB 权重在 /api/config 里逐次 SHA256 会把首屏拖到几十秒。这里引入
    # “校验清单”（path/size/mtime_ns/期望哈希），只有清单命中才直接判定可用；
    # 全量哈希由后台校验线程完成并写回清单。`weight_present()` 仍是权威判定，
    # 引擎加载权重前依旧会完整校验，快速路径只用于状态展示。
    # ------------------------------------------------------------------
    def manifest_path(self) -> Path:
        return models_root() / ".weights-manifest.json"

    def _read_manifest(self) -> dict:
        try:
            with open(self.manifest_path(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_manifest_entry(self, key: str, rec: "ModelRecord", path: str, metadata) -> None:
        with self._weight_cache_lock:
            manifest = self._read_manifest()
            manifest[key] = {
                "path": path,
                "size": metadata.st_size,
                "mtime_ns": _weight_stat_signature(metadata)[1],
                "sha256": rec.weight_sha256.lower(),
            }
            try:
                tmp = self.manifest_path().with_suffix(".tmp")
                tmp.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp, "w", encoding="utf-8") as handle:
                    json.dump(manifest, handle, ensure_ascii=False, indent=2)
                os.replace(tmp, self.manifest_path())
            except OSError:
                # 清单写失败只影响下次快速判定，不影响正确性
                pass

    def weight_state(self, key: str) -> str:
        """快速状态：missing / unverified / verified（不读文件内容）。"""
        rec = self.models[key]
        path = os.path.abspath(os.path.join(self.local_path(key), rec.weight_file))
        try:
            metadata = os.stat(path)
        except OSError:
            return "missing"
        if not stat_module.S_ISREG(metadata.st_mode) or metadata.st_size != rec.weight_bytes:
            return "missing"
        entry = self._read_manifest().get(key)
        if not isinstance(entry, dict):
            return "unverified"
        same_file = (
            entry.get("path") == path
            and entry.get("size") == metadata.st_size
            and entry.get("mtime_ns") == _weight_stat_signature(metadata)[1]
            and str(entry.get("sha256", "")).lower() == rec.weight_sha256.lower()
        )
        return "verified" if same_file else "unverified"

    def weight_verified(self, key: str) -> bool:
        """清单命中的可用性判定；不触发哈希。"""
        return self.weight_state(key) == "verified"

    def verify_weight(self, key: str) -> bool:
        """完整哈希校验并在成功时写入清单（后台校验线程调用）。"""
        rec = self.models[key]
        path = os.path.abspath(os.path.join(self.local_path(key), rec.weight_file))
        try:
            metadata = os.stat(path)
        except OSError:
            return False
        if not self.weight_present(key, use_cache=False):
            return False
        self._write_manifest_entry(key, rec, path, metadata)
        return True

    def ready_fast(self) -> bool:
        """快速可用性：只要求文件存在且大小正确（不读内容）。"""
        return all(self.weight_state(k) != "missing" for k in self.models)

    def missing_model_names_fast(self) -> List[str]:
        return [self.models[k].name for k in self.models if self.weight_state(k) == "missing"]


class Transcriber(Protocol):
    name: str

    def transcribe_chunk(
        self, samples: np.ndarray, language: Optional[str]
    ) -> tuple:  # (text, detected_language)
        ...

    def align(self, samples: np.ndarray, text: str, language: str) -> List[Word]:
        ...


class FakeTranscriber:
    """Deterministic fake engine used by automated tests (never presented as a real model)."""

    name = "fake"

    def __init__(self, mode: str = "ok"):
        self.mode = mode
        self.calls = 0

    def transcribe_chunk(self, samples: np.ndarray, language: Optional[str]) -> tuple:
        self.calls += 1
        if self.mode == "error":
            raise RuntimeError("fake engine failure")
        seconds = len(samples) / 16000.0
        if self.mode == "empty" or seconds <= 0:
            return "", language or "Chinese"
        text = "这是一段测试语音。This is a test clip." if self.calls % 2 == 1 else "第二段测试内容。"
        return text, language or "Chinese"

    def align(self, samples: np.ndarray, text: str, language: str) -> List[Word]:
        chars = [c for c in text if c.strip()]
        total = max(len(chars), 1)
        duration = len(samples) / 16000.0
        step = duration / total
        return [
            Word(text=c, start=round(i * step, 3), end=round((i + 1) * step, 3))
            for i, c in enumerate(chars)
        ]


class QwenTranscriber:
    """Official Qwen3-ASR transformers backend (Windows native path)."""

    name = "Qwen3-ASR-0.6B"

    def __init__(
        self,
        catalog: ModelCatalog,
        device: str = "cuda:0",
        dtype: str = "bfloat16",
        max_new_tokens: int = 512,
        max_inference_batch_size: int = 8,
    ):
        self.catalog = catalog
        self.device = device
        self.dtype_name = dtype
        self.max_new_tokens = max_new_tokens
        self.max_inference_batch_size = max_inference_batch_size
        self._asr = None
        self.state = ENGINE_STATE_NOT_READY if not catalog.ready() else ENGINE_STATE_READY
        self.error: Optional[str] = None
        self._lock = threading.Lock()
        self.cancel_event: Optional[threading.Event] = None

    def _check_cancel(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise EngineCancelled(CANCELLATION_MESSAGE)

    # ---- loading -----------------------------------------------------------
    def _torch_dtype(self):
        import torch

        return {"bfloat16": torch.bfloat16, "float16": torch.float16, "float32": torch.float32}[
            self.dtype_name
        ]

    def ensure_asr(self):
        """Load Qwen3-ASR-0.6B lazily; returns the model wrapper."""
        if self._asr is not None:
            return self._asr
        with self._lock:
            if self._asr is not None:
                return self._asr
            self._check_cancel()
            if not self.catalog.weight_present("asr", use_cache=False):
                self.state = ENGINE_STATE_NOT_READY
                raise EngineError("Qwen3-ASR-0.6B 权重不存在或大小/SHA256 校验失败（NOT_READY）")
            self.state = ENGINE_STATE_LOADING
            # KPI 锚点：CLI 直调与 HTTP 复用对比时统计 "自动加载" 出现次数。
            print("[subtitle-flash] 自动加载 ASR 权重...", flush=True)
            try:
                from qwen_asr import Qwen3ASRModel

                self._asr = Qwen3ASRModel.from_pretrained(
                    self.catalog.local_path("asr"),
                    dtype=self._torch_dtype(),
                    device_map=self.device,
                    max_inference_batch_size=self.max_inference_batch_size,
                    max_new_tokens=self.max_new_tokens,
                )
                self.state = ENGINE_STATE_READY
                self.error = None
            except Exception as exc:  # noqa: BLE001 - surfaced to the UI as ERROR
                self.state = ENGINE_STATE_ERROR
                self.error = f"{type(exc).__name__}: {exc}"
                raise EngineError(self.error) from exc
            return self._asr

    def _load_aligner(self):
        self._check_cancel()
        if not self.catalog.weight_present("aligner", use_cache=False):
            raise EngineError("Qwen3-ForcedAligner-0.6B 权重不存在或大小/SHA256 校验失败")
        from qwen_asr import Qwen3ForcedAligner

        return Qwen3ForcedAligner.from_pretrained(
            self.catalog.local_path("aligner"),
            dtype=self._torch_dtype(),
            device_map=self.device,
        )

    @staticmethod
    def _free_vram() -> None:
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    # ---- inference ---------------------------------------------------------
    def transcribe_chunk(self, samples: np.ndarray, language: Optional[str]) -> tuple:
        self._check_cancel()
        model = self.ensure_asr()
        self._check_cancel()
        result = model.transcribe(audio=(samples, 16000), language=language)[0]
        self._check_cancel()
        return result.text, result.language

    def align(self, samples: np.ndarray, text: str, language: str) -> List[Word]:
        """加载 ForcedAligner、对齐一个分块，然后由调用者侧立即释放（del + gc + empty_cache）。"""
        aligner = None
        try:
            aligner = self._load_aligner()
            self._check_cancel()
            res = aligner.align(audio=(samples, 16000), text=text, language=language)
            self._check_cancel()
            words: List[Word] = []
            for item in res[0].items:
                words.append(Word(text=item.text, start=float(item.start_time), end=float(item.end_time)))
            self._check_cancel()
            return words
        finally:
            # 关键：删除调用者侧最后一个引用，否则 gc 无法回收，显存不会归还。
            del aligner
            self._free_vram()

    def peak_vram_gb(self) -> float:
        try:
            import torch

            return round(torch.cuda.max_memory_allocated() / 1e9, 3)
        except Exception:
            return 0.0

    def status(self) -> dict:
        return {
            "state": self.state,
            "error": self.error,
            "asr_loaded": self._asr is not None,
        }


#: 引擎分派表的单一事实源。CLI / 服务层 / 测试的选择项都从这里取，避免
#: "registry 有、service layer 漏注册" 的静默失败。
ENGINE_REGISTRY = {
    "qwen": ("Qwen3-ASR-0.6B", QwenTranscriber),
    "fake": ("FakeTranscriber（测试用）", FakeTranscriber),
}


def available_engines() -> dict[str, str]:
    return {key: label for key, (label, _) in ENGINE_REGISTRY.items()}


def build_engine(
    catalog: Optional[ModelCatalog] = None,
    fake_mode: Optional[str] = None,
    engine: str = "qwen",
) -> Transcriber:
    if engine not in ENGINE_REGISTRY:
        raise ValueError(f"未知引擎 {engine}；可选：{', '.join(ENGINE_REGISTRY)}")
    catalog = catalog or ModelCatalog()
    if fake_mode is not None:
        return FakeTranscriber(mode=fake_mode)
    return ENGINE_REGISTRY[engine][1](catalog)
