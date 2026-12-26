"""S3 前置调研：用 httpx/TestClient 实测 9 个端点的真实契约（不靠假设）。

同时确认无 CSRF 握手：GET 不返回 csrf_token，POST 不带 header 也成功。
FakeTranscriber 替换 server.runner，避免测试期加载真实 ASR 权重。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from subtitle_flash import server
from subtitle_flash.engine import FakeTranscriber
from subtitle_flash.jobs import JobRunner

ROOT = Path(__file__).resolve().parents[1]
WAV = ROOT / "assets" / "samples" / "zh_16k.wav"


@pytest.fixture
def client(tmp_path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("SUBTITLE_FLASH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(server, "UPLOAD_DIR", str(tmp_path / "data" / "uploads"))
    monkeypatch.setattr(server, "runner", JobRunner(FakeTranscriber()))
    with TestClient(server.app) as c:
        yield c


def _record(label: str, resp) -> dict:
    return {
        "endpoint": label,
        "status": resp.status_code,
        "content_type": resp.headers.get("content-type", ""),
        "body_prefix": resp.text[:200].replace("\n", "\\n"),
    }


def test_all_nine_endpoints_real_contract(client: TestClient) -> None:
    records: list[dict] = []

    r = client.get("/")
    records.append(_record("GET /", r))
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]

    r = client.get("/api/config")
    records.append(_record("GET /api/config", r))
    cfg = r.json()
    assert r.status_code == 200 and {"version", "engine_state", "models", "ffmpeg_available"} <= cfg.keys()
    assert "csrf_token" not in r.headers.get("set-cookie", "").lower()
    assert "X-CSRF-Token" not in r.headers

    with WAV.open("rb") as fh:
        r = client.post("/api/upload", files={"file": ("zh_16k.wav", fh, "audio/wav")})
    records.append(_record("POST /api/upload (multipart)", r))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    remote_path = r.json()["path"]

    r = client.post("/api/jobs", json={"path": remote_path, "language": "auto", "timestamps": True})
    records.append(_record("POST /api/jobs (JSON)", r))
    assert r.status_code == 200 and r.json()["status"] in ("PENDING", "RUNNING")
    job_id = r.json()["job_id"]

    deadline = time.time() + 10
    while time.time() < deadline:
        r = client.get(f"/api/jobs/{job_id}")
        if r.json().get("status") == "DONE":
            break
        time.sleep(0.02)
    records.append(_record("GET /api/jobs/{id}", r))
    body = r.json()
    assert r.status_code == 200 and body["status"] == "DONE" and body["segment_count"] > 0
    assert "segments" not in body, "任务详情只返回元数据（SUB-03）"

    r = client.get(f"/api/jobs/{job_id}/segments", params={"offset": 0, "limit": 20})
    assert r.status_code == 200 and isinstance(r.json()["segments"], list)
    assert r.json()["total"] == body["segment_count"]

    r = client.put(f"/api/jobs/{job_id}/segments", json=[{"id": 1, "text": "实测编辑"}])
    records.append(_record("PUT /api/jobs/{id}/segments (JSON 数组)", r))
    assert r.status_code == 200 and r.json()["segments"][0]["text"] == "实测编辑"

    r = client.get(f"/api/jobs/{job_id}/export", params={"fmt": "srt"})
    records.append(_record("GET /api/jobs/{id}/export?fmt=srt", r))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-subrip")
    assert "attachment" in r.headers["content-disposition"] and "-->" in r.text

    r = client.get("/api/uploads/zh_16k.wav")
    records.append(_record("GET /api/uploads/{name}", r))
    assert r.status_code == 200 and "audio" in r.headers["content-type"]

    # 第 9 个：cancel（新任务未结束才可取消）
    with WAV.open("rb") as fh:
        second_upload = client.post("/api/upload", files={"file": ("zh2.wav", fh, "audio/wav")})
    created = client.post(
        "/api/jobs", json={"path": second_upload.json()["path"], "language": "zh", "timestamps": False}
    )
    assert created.status_code == 200, created.text
    r = client.post(f"/api/jobs/{created.json()['job_id']}/cancel")
    records.append(_record("POST /api/jobs/{id}/cancel", r))

    print("\n=== API 契约实测记录（status / content-type / body 前 200 字）===")
    for item in records:
        print(json.dumps(item, ensure_ascii=False))

    assert len(records) == 9


def test_no_csrf_handshake_required(client: TestClient) -> None:
    """POST 不带任何 CSRF 头仍成功：CLI 无需实现 GET cookie → POST header 握手。"""
    with WAV.open("rb") as fh:
        up = client.post("/api/upload", files={"file": ("no_csrf.wav", fh, "audio/wav")})
    assert up.status_code == 200 and not up.headers.get("set-cookie")

    created = client.post("/api/jobs", json={"path": up.json()["path"], "language": "zh", "timestamps": False})
    assert created.status_code == 200
