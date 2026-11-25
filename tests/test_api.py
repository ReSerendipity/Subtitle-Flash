"""HTTP API 回归：编辑后重新导出闭环、上传文件安全路由、错误分支。

使用假引擎注入，保证测试快速且不依赖 GPU；真实模型推理见 test_qwen_real.py。
"""
import os
import time

import pytest
from fastapi.testclient import TestClient

from subtitle_flash import server
from subtitle_flash.engine import FakeTranscriber
from subtitle_flash.jobs import JobRunner

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZH_WAV = os.path.join(ROOT, "assets", "samples", "zh_16k.wav")

client = TestClient(server.app)


@pytest.fixture(autouse=True)
def _fake_runner():
    original = server.runner
    server.runner = JobRunner(FakeTranscriber("ok"))
    yield
    server.runner = original


def _wait_done(job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] in ("DONE", "ERROR", "CANCELLED"):
            return data
        time.sleep(0.05)
    raise TimeoutError(job_id)


def test_config_reports_ready_when_weights_present():
    resp = client.get("/api/config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["engine_state"] in ("READY", "NOT_READY")
    assert [m["key"] for m in data["models"]] == ["asr", "aligner"]
    if data["engine_state"] == "READY":
        assert all(m["present"] for m in data["models"])


def test_index_page_served():
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Subtitle-Flash" in resp.text


def test_edit_segments_then_export_reflects_edit():
    with open(ZH_WAV, "rb") as f:
        payload = f.read()
    up = client.post("/api/upload", files={"file": ("zh_16k.wav", payload, "audio/wav")})
    assert up.status_code == 200, up.text
    path = up.json()["path"]

    created = client.post(
        "/api/jobs",
        json={"path": path, "language": "zh", "timestamps": True},
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job_id"]
    job = _wait_done(job_id)
    assert job["status"] == "DONE", job["error"]
    assert job["segments"], "假引擎应产生时间段"

    edited_text = "编辑后的字幕文本"
    put = client.put(
        f"/api/jobs/{job_id}/segments",
        json=[{"id": job["segments"][0]["id"], "text": edited_text}],
    )
    assert put.status_code == 200, put.text
    assert put.json()["segments"][0]["text"] == edited_text

    txt = client.get(f"/api/jobs/{job_id}/export?fmt=txt")
    assert txt.status_code == 200
    assert edited_text in txt.text

    js = client.get(f"/api/jobs/{job_id}/export?fmt=json")
    assert js.status_code == 200
    body = js.json()
    assert body["schema_version"] == 1
    assert body["segments"][0]["text"] == edited_text


def test_upload_route_serves_file_and_blocks_traversal():
    with open(ZH_WAV, "rb") as f:
        payload = f.read()
    up = client.post("/api/upload", files={"file": ("sample.wav", payload, "audio/wav")})
    assert up.status_code == 200
    name = os.path.basename(up.json()["path"])

    ok = client.get(f"/api/uploads/{name}")
    assert ok.status_code == 200
    assert ok.content == payload

    for bad in ("..%2Fconfig%2Fmodels.json", "..%2F..%2FREADME.md", "sub%2Fdir%2Fx.wav"):
        resp = client.get(f"/api/uploads/{bad}")
        assert resp.status_code in (400, 404), f"{bad} 应被拒绝，实际 {resp.status_code}"
        assert "apache" not in resp.text.lower()


def test_unsupported_upload_and_missing_job_errors():
    bad = client.post("/api/upload", files={"file": ("clip.flac", b"x", "audio/flac")})
    assert bad.status_code == 400
    missing = client.post(
        "/api/jobs", json={"path": os.path.join(ROOT, "nope.wav"), "language": "zh", "timestamps": True}
    )
    assert missing.status_code == 404
    assert client.get("/api/jobs/deadbeef").status_code == 404
