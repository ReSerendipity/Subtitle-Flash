"""配置与权重路径回归测试：确保 ROOT 指向项目根，而不是 src/。"""
import hashlib
import os
from pathlib import Path

import pytest

from subtitle_flash import engine, server


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_engine_root_is_project_root():
    assert engine.ROOT == _project_root(), (
        f"engine.ROOT={engine.ROOT} 应等于项目根 {_project_root()}"
    )
    assert not str(engine.ROOT).endswith("src")


def test_default_config_points_into_project_root_and_exists():
    assert Path(engine.DEFAULT_CONFIG) == _project_root() / "config" / "models.json"
    assert Path(engine.DEFAULT_CONFIG).is_file()


def test_config_json_contents_are_loaded_from_correct_location():
    catalog = engine.ModelCatalog()
    assert set(catalog.models) == {"asr", "aligner"}
    assert catalog.models["asr"].repo_id == "Qwen/Qwen3-ASR-0.6B"
    assert catalog.models["aligner"].repo_id == "Qwen/Qwen3-ForcedAligner-0.6B"
    assert len(catalog.models["asr"].weight_sha256) == 64


def test_catalog_local_paths_resolve_under_project_root():
    catalog = engine.ModelCatalog()
    for key in ("asr", "aligner"):
        local = Path(catalog.local_path(key))
        assert local == _project_root() / "models" / catalog.models[key].name
        assert str(local).startswith(str(_project_root()))


def test_server_static_and_upload_dirs_under_project_root():
    root = _project_root()
    assert Path(server.STATIC_DIR) == root / "static"
    assert Path(server.UPLOAD_DIR) == root / "data" / "uploads"
    assert Path(server.STATIC_DIR, "index.html").is_file()


def test_models_root_env_override(monkeypatch, tmp_path):
    """安装态：桌面壳用 SUBTITLE_FLASH_MODELS_DIR 把权重指到 %LOCALAPPDATA%。"""
    monkeypatch.setenv("SUBTITLE_FLASH_MODELS_DIR", str(tmp_path))
    assert Path(engine.models_root()) == tmp_path
    catalog = engine.ModelCatalog()
    assert Path(catalog.local_path("asr")) == tmp_path / "Qwen3-ASR-0.6B"
    assert Path(catalog.local_path("aligner")) == tmp_path / "Qwen3-ForcedAligner-0.6B"
    assert catalog.weight_present("asr") is False


def test_data_root_env_override(monkeypatch, tmp_path):
    """安装态：上传/输出数据必须落 %LOCALAPPDATA%，不得写安装目录。"""
    monkeypatch.setenv("SUBTITLE_FLASH_DATA_DIR", str(tmp_path))
    assert Path(server.data_root()) == tmp_path


def test_config_exposes_install_dirs_and_missing_weights():
    from fastapi.testclient import TestClient

    data = TestClient(server.app).get("/api/config").json()
    for key in ("ready", "missing_weights", "models_dir", "data_dir", "ffmpeg_available"):
        assert key in data, key
    assert Path(data["models_dir"]) == Path(engine.models_root())
    assert isinstance(data["missing_weights"], list)


def test_weight_present_checks_sha256_and_invalidates_cache_on_mtime(monkeypatch, tmp_path):
    catalog = engine.ModelCatalog()
    rec = catalog.models["asr"]
    rec.local_dir = str(tmp_path)
    rec.weight_file = "model.safetensors"
    rec.weight_bytes = 4
    rec.weight_sha256 = hashlib.sha256(b"good").hexdigest()
    weight = tmp_path / rec.weight_file
    weight.write_bytes(b"bad!")
    os.utime(weight, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    assert catalog.weight_present("asr") is False, "同尺寸错误哈希必须不可用"

    calls = []
    original = engine._sha256_file

    def counted(source):
        calls.append(source)
        return original(source)

    monkeypatch.setattr(engine, "_sha256_file", counted)
    weight.write_bytes(b"good")
    os.utime(weight, ns=(1_700_000_001_000_000_000, 1_700_000_001_000_000_000))
    assert catalog.weight_present("asr") is True
    assert catalog.weight_present("asr") is True
    assert len(calls) == 1, "相同文件身份不得重复读取权重"

    assert catalog.weight_present("asr", use_cache=False) is True
    assert len(calls) == 2, "use_cache=False 必须重新哈希"
    assert catalog.weight_present("asr") is True
    assert len(calls) == 2, "禁用缓存不应绕过后续正常正缓存"

    os.utime(weight, ns=(1_700_000_002_000_000_000, 1_700_000_002_000_000_000))
    assert catalog.weight_present("asr") is True
    assert len(calls) == 3, "文件身份变化后缓存必须失效"


def test_weight_present_rejects_same_size_replacement_with_preserved_mtime(monkeypatch, tmp_path):
    catalog = engine.ModelCatalog()
    rec = catalog.models["asr"]
    rec.local_dir = str(tmp_path)
    rec.weight_file = "model.safetensors"
    rec.weight_bytes = 4
    rec.weight_sha256 = hashlib.sha256(b"good").hexdigest()
    weight = tmp_path / rec.weight_file
    weight.write_bytes(b"good")
    timestamp = 1_700_000_003_000_000_000
    os.utime(weight, ns=(timestamp, timestamp))

    calls = []
    original = engine._sha256_file

    def counted(source):
        calls.append(source)
        return original(source)

    monkeypatch.setattr(engine, "_sha256_file", counted)
    assert catalog.weight_present("asr") is True
    assert len(calls) == 1

    replacement = tmp_path / "replacement.safetensors"
    replacement.write_bytes(b"bad!")
    os.utime(replacement, ns=(timestamp, timestamp))
    os.replace(replacement, weight)
    assert weight.stat().st_size == rec.weight_bytes
    assert weight.stat().st_mtime_ns == timestamp

    assert catalog.weight_present("asr") is False, "同尺寸同 mtime 替换不得命中旧正缓存"
    assert len(calls) == 2, "替换后的文件身份必须触发重新哈希"


def test_qwen_loaders_hard_stop_on_same_size_bad_hash(tmp_path):
    catalog = engine.ModelCatalog()
    for key, rec in catalog.models.items():
        rec.local_dir = str(tmp_path / key)
        rec.weight_file = "model.safetensors"
        rec.weight_bytes = 4
        rec.weight_sha256 = hashlib.sha256(b"good").hexdigest()
        directory = tmp_path / key
        directory.mkdir()
        (directory / rec.weight_file).write_bytes(b"bad!")
    transcriber = engine.QwenTranscriber(catalog)
    with pytest.raises(engine.EngineError, match="SHA256"):
        transcriber.ensure_asr()
    with pytest.raises(engine.EngineError, match="SHA256"):
        transcriber._load_aligner()


def test_download_script_root_matches_project_root():
    script = _project_root() / "scripts" / "download_models.py"
    assert script.is_file()
    text = script.read_text(encoding="utf-8")
    assert 'os.path.dirname(os.path.dirname(os.path.abspath(__file__)))' in text


def test_wrong_root_would_break_weight_lookup(monkeypatch):
    """回归保护：ROOT 若退回 src/，权重查找必须失败，而不是误报可用。"""
    catalog = engine.ModelCatalog()
    if not catalog.ready():
        import pytest

        pytest.skip("本机未下载权重，跳过该断言")
    wrong_root = Path(engine.ROOT) / "src"
    monkeypatch.setattr(engine, "ROOT", str(wrong_root))
    assert catalog.weight_present("asr") is False
    assert catalog.weight_present("aligner") is False
