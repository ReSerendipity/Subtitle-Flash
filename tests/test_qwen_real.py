"""真实 Qwen 权重推理测试（单独标记，仅在设置 SUBTITLE_FLASH_REAL=1 且权重已下载时运行）。

这些断言使用真实 GPU 推理结果，绝不使用 mock。
"""
import os

import pytest

from subtitle_flash.engine import ModelCatalog, build_engine
from subtitle_flash.jobs import STATUS_DONE, JobRunner

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZH_WAV = os.path.join(ROOT, "assets", "samples", "zh_16k.wav")
EN_WAV = os.path.join(ROOT, "assets", "samples", "en_16k.wav")

_catalog = ModelCatalog()
_available = _catalog.ready() and os.environ.get("SUBTITLE_FLASH_REAL") == "1"
pytestmark = [
    pytest.mark.real,
    pytest.mark.skipif(
        not _available,
        reason="未设置 SUBTITLE_FLASH_REAL=1 或权重未下载（真实模型测试需显式开启）",
    ),
]


@pytest.fixture(scope="module")
def runner():
    engine = build_engine(_catalog)
    r = JobRunner(engine)
    yield r


def _wait(job, timeout=900):
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        if job.status in ("DONE", "ERROR", "CANCELLED"):
            return
        time.sleep(0.5)
    raise TimeoutError(job.status)


def test_real_zh_transcription_and_timestamps(runner):
    job = runner.create(ZH_WAV, language="zh", timestamps=True)
    _wait(job)
    assert job.status == STATUS_DONE, job.error
    text = "".join(seg.text for seg in job.segments)
    assert "字幕精简版" in text, f"中文关键词缺失：{text}"
    assert job.detected_language.lower().startswith("chinese")
    assert job.words and all(w.start <= w.end for w in job.words)
    assert job.duration > 8.0
    last_end = max(w.end for w in job.words)
    assert last_end <= job.duration + 2.0, f"时间戳超出音频长度：{last_end} > {job.duration}"
    starts = [w.start for w in job.words]
    assert starts == sorted(starts), "时间戳必须单调不减"
    assert job.vram_gb > 0


def test_real_en_transcription_and_timestamps(runner):
    job = runner.create(EN_WAV, language="en", timestamps=True)
    _wait(job)
    assert job.status == STATUS_DONE, job.error
    text = " ".join(seg.text for seg in job.segments).lower()
    assert "subtitle flash" in text or "subtitle" in text, f"英文关键词缺失：{text}"
    assert job.detected_language.lower().startswith("english")
    assert job.words
    last_end = max(w.end for w in job.words)
    assert last_end <= job.duration + 2.0
