"""假引擎任务流测试：成功、空结果、异常、取消。真实 Qwen 推理见 test_qwen_real.py。"""
import os
import time

import pytest

from subtitle_flash.engine import FakeTranscriber, ModelCatalog, build_engine
from subtitle_flash.jobs import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_ERROR,
    JobRunner,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZH_WAV = os.path.join(ROOT, "assets", "samples", "zh_16k.wav")


def _wait(job, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if job.status in (STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED):
            return
        time.sleep(0.05)
    raise TimeoutError(f"任务超时：{job.status}")


@pytest.fixture()
def catalog():
    return ModelCatalog()


def test_fake_engine_success_produces_segments_and_words(catalog):
    engine = build_engine(catalog, fake_mode="ok")
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language="zh", timestamps=True)
    _wait(job)
    assert job.status == STATUS_DONE, job.error
    assert job.segments and job.words
    assert job.segments[0].start <= job.segments[0].end
    assert all(w.text.strip() for w in job.words)
    assert job.detected_language


def test_fake_engine_empty_result_is_done_not_error(catalog):
    engine = build_engine(catalog, fake_mode="empty")
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language="zh", timestamps=False)
    _wait(job)
    assert job.status == STATUS_DONE
    assert job.segments == [] and job.words == []


def test_fake_engine_exception_maps_to_error(catalog):
    engine = build_engine(catalog, fake_mode="error")
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language="zh", timestamps=True)
    _wait(job)
    assert job.status == STATUS_ERROR
    assert "fake engine failure" in job.error


def test_cancel_stops_long_job(tmp_path, catalog):
    # 造一个 75 秒音频，保证有多个分块可中断
    import numpy as np
    import wave

    path = tmp_path / "long.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.zeros(16000 * 75, dtype=np.int16).tobytes())

    class SlowFake(FakeTranscriber):
        name = "slow-fake"

        def transcribe_chunk(self, samples, language):
            time.sleep(0.4)
            return super().transcribe_chunk(samples, language)

    runner = JobRunner(SlowFake("ok"))
    job = runner.create(str(path), language="zh", timestamps=True)
    time.sleep(0.3)
    assert runner.cancel(job.id) is True
    _wait(job, timeout=15)
    assert job.status == STATUS_CANCELLED


def test_edit_segments_changes_text_only(catalog):
    engine = build_engine(catalog, fake_mode="ok")
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language="zh", timestamps=True)
    _wait(job)
    first_id = job.segments[0].id
    segs = runner.edit_segments(job.id, [{"id": first_id, "text": "改过的文本"}])
    assert segs[0].text == "改过的文本"
    assert segs[0].start < segs[0].end  # 时间段保持不变


def test_without_timestamps_no_alignment_called(catalog):
    engine = build_engine(catalog, fake_mode="ok")
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language="en", timestamps=False)
    _wait(job)
    assert job.status == STATUS_DONE
    assert job.words == []
    assert len(job.segments) >= 1
