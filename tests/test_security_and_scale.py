"""SUB-01/02/03 回归：路径白名单、请求内零哈希、任务与分段分离。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from fastapi.testclient import TestClient

from subtitle_flash import engine, server
from subtitle_flash.formats import Segment
from subtitle_flash.jobs import STATUS_DONE, Job

ROOT = Path(__file__).resolve().parents[1]
client = TestClient(server.app)


def test_job_path_must_stay_inside_uploads():
    traversal = client.post(
        "/api/jobs", json={"path": "..\\..\\config\\models.json", "language": "zh", "timestamps": True}
    )
    assert traversal.status_code == 400, traversal.text

    absolute_outside = client.post(
        "/api/jobs", json={"path": str(ROOT / "config" / "models.json"), "language": "zh", "timestamps": True}
    )
    assert absolute_outside.status_code == 403, absolute_outside.text

    missing_outside = client.post(
        "/api/jobs", json={"path": str(ROOT / "nope.wav"), "language": "zh", "timestamps": True}
    )
    assert missing_outside.status_code == 404, missing_outside.text


def test_upload_oversize_is_rejected_and_partial_removed(monkeypatch):
    monkeypatch.setattr(server, "MAX_UPLOAD_BYTES", 16)
    resp = client.post(
        "/api/upload",
        files={"file": ("big.wav", b"x" * 1024, "audio/wav")},
    )
    assert resp.status_code == 413, resp.text
    leftover = list(Path(server.UPLOAD_DIR).glob("big.wav.part"))
    assert leftover == []


def test_config_never_hashes_weights(monkeypatch):
    def boom(_source):
        raise AssertionError("/api/config 不得读取权重做 SHA256")

    monkeypatch.setattr(engine, "_sha256_file", boom)
    resp = client.get("/api/config")
    assert resp.status_code == 200
    body = resp.json()
    assert "weights_verification" in body
    for model in body["models"]:
        assert model["weight_state"] in ("missing", "unverified", "verified")


def test_manifest_marks_verified_without_rehash(monkeypatch, tmp_path):
    monkeypatch.setenv("SUBTITLE_FLASH_MODELS_DIR", str(tmp_path))
    catalog = engine.ModelCatalog()
    rec = catalog.models["asr"]
    rec.local_dir = str(tmp_path)
    rec.weight_file = "model.safetensors"
    rec.weight_bytes = 4
    rec.weight_sha256 = hashlib.sha256(b"good").hexdigest()
    weight = tmp_path / rec.weight_file
    weight.write_bytes(b"good")

    assert catalog.weight_state("asr") == "unverified"
    assert catalog.verify_weight("asr") is True
    assert catalog.weight_state("asr") == "verified"

    monkeypatch.setattr(engine, "_sha256_file", lambda _s: (_ for _ in ()).throw(AssertionError("不应再哈希")))
    assert catalog.weight_verified("asr") is True

    weight.write_bytes(b"badd")  # 同尺寸替换
    mtime_ns = weight.stat().st_mtime_ns
    os.utime(weight, ns=(mtime_ns + 1_000_000_000, mtime_ns + 1_000_000_000))
    assert catalog.weight_state("asr") == "unverified", "同尺寸替换必须让清单失效"


def test_job_detail_is_metadata_only_and_segments_are_paged():
    original = server.runner
    runner = type(original)(original.engine)
    job = Job(
        id="paged01",
        source=str(ROOT / "assets" / "samples" / "zh_16k.wav"),
        language="zh",
        timestamps=True,
        status=STATUS_DONE,
        segments=[Segment(id=i, start=float(i), end=float(i + 1), text=f"s{i}") for i in range(1, 31)],
    )
    runner.jobs[job.id] = job
    server.runner = runner
    try:
        detail = client.get("/api/jobs/paged01").json()
        assert detail["segment_count"] == 30
        assert "segments" not in detail

        first = client.get("/api/jobs/paged01/segments", params={"offset": 0, "limit": 25}).json()
        assert first["total"] == 30 and len(first["segments"]) == 25
        assert first["segments"][0]["id"] == 1
        assert "words" not in first["segments"][0]

        second = client.get("/api/jobs/paged01/segments", params={"offset": 25, "limit": 25}).json()
        assert [s["id"] for s in second["segments"]] == [26, 27, 28, 29, 30]

        capped = client.get("/api/jobs/paged01/segments", params={"offset": 0, "limit": 9999}).json()
        assert capped["limit"] == 500

        bad = client.get("/api/jobs/paged01/segments", params={"offset": -1})
        assert bad.status_code == 400
    finally:
        server.runner = original
