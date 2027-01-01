"""状态回归：无权重时 UI/引擎必须呈 NOT_READY（含 NOT_READY -> LOADING -> ERROR）。"""
import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from subtitle_flash import server
from subtitle_flash.engine import (
    ENGINE_STATE_ERROR,
    ENGINE_STATE_LOADING,
    ENGINE_STATE_NOT_READY,
    EngineError,
    ModelCatalog,
    QwenTranscriber,
)

ROOT = Path(__file__).resolve().parents[1]
REAL_CATALOG = ModelCatalog()


def _missing_catalog(tmp_path: Path) -> ModelCatalog:
    cfg = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))
    empty = tmp_path / "empty_models"
    empty.mkdir()
    for item in cfg["models"].values():
        item["local_dir"] = str(empty / item["name"])
    cfg_path = tmp_path / "models_missing.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return ModelCatalog(str(cfg_path))


def test_engine_reports_not_ready_when_weights_missing(tmp_path):
    catalog = _missing_catalog(tmp_path)
    assert catalog.ready() is False
    engine = QwenTranscriber(catalog)
    assert engine.status()["state"] == ENGINE_STATE_NOT_READY
    with pytest.raises(EngineError) as ei:
        engine.ensure_asr()
    assert "NOT_READY" in str(ei.value)


def test_engine_state_transitions_loading_to_error_on_bad_weights(tmp_path, monkeypatch):
    catalog = _missing_catalog(tmp_path)
    # 伪造“文件存在”让懒加载进入 LOADING，再因目录损坏转为 ERROR
    (tmp_path / "empty_models" / "Qwen3-ASR-0.6B").mkdir()
    fake_file = tmp_path / "empty_models" / "Qwen3-ASR-0.6B" / "model.safetensors"
    fake_file.write_bytes(b"not a model")

    # 伪造“权重文件存在且大小正确”，让懒加载真正进入 LOADING
    monkeypatch.setattr(catalog, "weight_present", lambda key, use_cache=True: True)

    engine = QwenTranscriber(catalog)
    seen = {}

    def spy_dtype():
        # 此函数在 ensure_asr 内部、状态置为 LOADING 之后被调用
        seen["during"] = engine.status()["state"]
        return "float32"

    monkeypatch.setattr(engine, "_torch_dtype", spy_dtype)

    def broken_from_pretrained(*args, **kwargs):
        raise RuntimeError("corrupt weights")

    fake_model = types.SimpleNamespace(from_pretrained=staticmethod(broken_from_pretrained))
    fake_qwen_asr = types.ModuleType("qwen_asr")
    fake_qwen_asr.Qwen3ASRModel = fake_model
    monkeypatch.setitem(sys.modules, "qwen_asr", fake_qwen_asr)

    with pytest.raises(EngineError):
        engine.transcribe_chunk(np.zeros(16, dtype=np.float32), None)
    assert seen.get("during") == ENGINE_STATE_LOADING
    assert engine.status()["state"] == ENGINE_STATE_ERROR
    assert engine.status()["error"]


def test_config_endpoint_reflects_not_ready(tmp_path):
    original_catalog = server.catalog
    original_engine = server.engine
    missing = _missing_catalog(tmp_path)
    server.catalog = missing
    server.engine = QwenTranscriber(missing)
    try:
        client = TestClient(server.app)
        resp = client.get("/api/config")
        assert resp.status_code == 200
        data = resp.json()
        assert data["engine_state"] == ENGINE_STATE_NOT_READY
        assert all(m["present"] is False for m in data["models"])
    finally:
        server.catalog = original_catalog
        server.engine = original_engine


@pytest.mark.skipif(not REAL_CATALOG.ready(), reason="本机未下载权重")
def test_config_endpoint_reflects_ready_with_weights():
    assert REAL_CATALOG.ready()
    client = TestClient(server.app)
    data = client.get("/api/config").json()
    assert data["engine_state"] == "READY"
    assert all(m["present"] for m in data["models"])
