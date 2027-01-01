"""HTTP API 回归：编辑后重新导出闭环、上传文件安全路由、错误分支。

使用假引擎注入，保证测试快速且不依赖 GPU；真实模型推理见 test_qwen_real.py。
"""
import os
import re
import time

import pytest
from fastapi.testclient import TestClient

from subtitle_flash import server
from subtitle_flash.engine import FakeTranscriber
from subtitle_flash.formats import Segment
from subtitle_flash.jobs import Job, JobRunner
from subtitle_flash.server import export_filename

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
    assert 'data-export="ass"' in resp.text and "导出 ASS" in resp.text


def test_export_snapshot_is_deep_copy():
    runner = JobRunner(FakeTranscriber("ok"))
    job = Job(
        id="snapshot",
        source="a.wav",
        language="zh",
        timestamps=True,
        segments=[Segment(id=1, start=0.0, end=1.0, text="原文")],
    )
    runner.jobs["snapshot"] = job
    snapshot = runner.snapshot_segments("snapshot")
    snapshot[0].text = "导出后被改"
    assert runner.jobs["snapshot"].segments[0].text == "原文"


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
    assert "segments" not in job, "任务详情只返回元数据（SUB-03）"
    assert job["segment_count"] > 0
    seg_page = client.get(f"/api/jobs/{job_id}/segments?offset=0&limit=50").json()
    assert seg_page["segments"], "假引擎应产生时间段"
    assert seg_page["total"] == job["segment_count"]

    edited_text = "编辑后的字幕文本"
    put = client.put(
        f"/api/jobs/{job_id}/segments",
        json=[{"id": seg_page["segments"][0]["id"], "text": edited_text}],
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
        "/api/jobs",
        json={"path": "missing-inside-uploads.wav", "language": "zh", "timestamps": True},
    )
    assert missing.status_code == 404
    assert client.get("/api/jobs/deadbeef").status_code == 404


def test_uploaded_media_supports_etag_and_range():
    with open(ZH_WAV, "rb") as f:
        payload = f.read()
    up = client.post("/api/upload", files={"file": ("range_16k.wav", payload, "audio/wav")})
    assert up.status_code == 200, up.text
    url = f"/api/uploads/{os.path.basename(up.json()['path'])}"
    full = client.get(url)
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    etag = full.headers["etag"]
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304
    partial = client.get(url, headers={"Range": "bytes=0-3"})
    assert partial.status_code == 206
    assert len(partial.content) == 4


def _upload_and_transcribe(filename: str) -> str:
    with open(ZH_WAV, "rb") as f:
        payload = f.read()
    up = client.post("/api/upload", files={"file": (filename, payload, "audio/wav")})
    assert up.status_code == 200, up.text
    created = client.post(
        "/api/jobs", json={"path": up.json()["path"], "language": "zh", "timestamps": False}
    )
    assert created.status_code == 200, created.text
    job = _wait_done(created.json()["job_id"])
    assert job["status"] == "DONE", job["error"]
    return created.json()["job_id"]


@pytest.mark.parametrize(
    "fmt, media_prefix, body_check",
    [
        ("srt", "application/x-subrip", lambda body: " --> " in body),
        ("vtt", "text/vtt", lambda body: body.startswith("WEBVTT")),
        ("ass", "text/x-ssa", lambda body: body.startswith("[Script Info]") and "Dialogue:" in body),
        ("txt", "text/plain", lambda body: "WEBVTT" not in body and "-->" not in body),
        ("json", "application/json", lambda body: '"segments"' in body),
    ],
)
def test_export_sends_attachment_filename_for_each_format(fmt, media_prefix, body_check):
    job_id = _upload_and_transcribe("zh_16k.wav")
    resp = client.get(f"/api/jobs/{job_id}/export?fmt={fmt}")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith(media_prefix)
    assert resp.headers["x-content-type-options"] == "nosniff"

    disposition = resp.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert f'filename="zh_16k.{fmt}"' in disposition
    assert f"filename*=UTF-8''zh_16k.{fmt}" in disposition
    assert body_check(resp.text)


def test_export_preserves_chinese_filename_with_ascii_fallback():
    from urllib.parse import unquote

    job_id = _upload_and_transcribe("中文 样本.wav")
    resp = client.get(f"/api/jobs/{job_id}/export?fmt=srt")
    disposition = resp.headers["content-disposition"]
    assert 'filename="subtitle.srt"' in disposition  # 纯 ASCII 回退，兼容旧客户端
    encoded = disposition.split("filename*=UTF-8''", 1)[1]
    assert unquote(encoded) == "中文 样本.srt"
    assert "中文" not in disposition.split("filename*=")[0]  # ASCII 段不得混入非 ASCII


def test_export_filename_sanitizes_and_keeps_suffix():
    assert export_filename("C:\\tmp\\clip.mp4", "srt") == "clip.srt"
    assert export_filename("../../evil.wav", "vtt") == "evil.vtt"
    assert export_filename("", "json") == "subtitle.json"
    assert export_filename("CON.wav", "srt") == "subtitle-CON.srt"
    for bad in ("a<b>:c?.wav", "line\nbreak.wav", "dir/name.wav", " trailing. .wav"):
        name = export_filename(bad, "txt")
        assert name.endswith(".txt")
        assert not re.search(r'[<>:"/\\|?*\x00-\x1f]', name), name
        assert name.strip() == name and not name.startswith(".")


@pytest.mark.parametrize("fmt", ("srt", "vtt", "ass"))
def test_export_rejects_internal_blank_lines(fmt):
    job = Job(
        id=f"blank-line-{fmt}",
        source="clip.wav",
        language="zh",
        timestamps=False,
        status="DONE",
        segments=[Segment(id=1, start=0.0, end=1.0, text="a\n\nb")],
    )
    server.runner.jobs[job.id] = job

    resp = client.get(f"/api/jobs/{job.id}/export?fmt={fmt}")

    assert resp.status_code == 422, resp.text
    assert "内部空行" in resp.json()["detail"]
    assert "content-disposition" not in resp.headers
    assert "-->" not in resp.text and "Dialogue:" not in resp.text


def test_export_rejects_unknown_format():
    job_id = _upload_and_transcribe("zh_16k.wav")
    assert client.get(f"/api/jobs/{job_id}/export?fmt=vtt2").status_code == 400
