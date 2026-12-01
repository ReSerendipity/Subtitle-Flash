"""假引擎任务流测试：成功、空结果、异常、取消。真实 Qwen 推理见 test_qwen_real.py。"""
import os
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from subtitle_flash.engine import (
    CANCELLATION_MESSAGE,
    EngineCancelled,
    FakeTranscriber,
    ModelCatalog,
    QwenTranscriber,
    build_engine,
)
from subtitle_flash.jobs import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_ERROR,
    Job,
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


def test_cancel_during_blocking_fake_call_discards_returned_results(catalog):
    started = threading.Event()
    release = threading.Event()

    class BlockingFake(FakeTranscriber):
        name = "blocking-fake"
        cancel_event = None

        def transcribe_chunk(self, samples, language):
            started.set()
            assert release.wait(5.0), "测试未释放阻塞 Fake"
            return super().transcribe_chunk(samples, language)

    engine = BlockingFake("ok")
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language="zh", timestamps=True)
    assert started.wait(5.0), "Fake 未进入转写调用"
    assert runner.cancel(job.id) is True
    assert "当前推理完成后生效" in job.stage
    assert "当前推理完成后生效" in job.error
    release.set()
    _wait(job)
    assert job.status == STATUS_CANCELLED
    assert "当前推理完成后生效" in job.error
    assert job.words == [] and job.segments == []


def test_finish_cancel_event_wins_before_done_commit():
    runner = JobRunner(FakeTranscriber("ok"))
    job = Job(id="done-race", source=ZH_WAV, language="zh", timestamps=False)
    job.cancel_event.set()

    runner._finish(job, STATUS_DONE, "", "done")

    assert job.status == STATUS_CANCELLED
    assert job.stage == CANCELLATION_MESSAGE
    assert job.error == f"已取消：{CANCELLATION_MESSAGE}"


def test_cancel_event_set_before_done_finish_discards_results(monkeypatch, catalog):
    runner = JobRunner(build_engine(catalog, fake_mode="ok"))
    original_finish = runner._finish

    def finish_with_cancel_before_done(job, status, error, stage):
        if status == STATUS_DONE:
            job.cancel_event.set()
        original_finish(job, status, error, stage)

    monkeypatch.setattr(runner, "_finish", finish_with_cancel_before_done)
    job = runner.create(ZH_WAV, language="zh", timestamps=True)
    _wait(job)

    assert job.status == STATUS_CANCELLED
    assert job.words == [] and job.segments == []
    assert job.progress < 1.0


def test_cancel_after_done_returns_false_and_preserves_fields():
    runner = JobRunner(FakeTranscriber("ok"))
    job = Job(id="already-done", source=ZH_WAV, language="zh", timestamps=False)
    runner.jobs[job.id] = job
    runner._finish(job, STATUS_DONE, "", "done")
    job.progress = 1.0
    before = job.to_dict()

    assert runner.cancel(job.id) is False

    assert job.to_dict() == before
    assert not job.cancel_event.is_set()


def test_engine_cancelled_maps_to_cancelled_job(catalog):
    class CancelledFake(FakeTranscriber):
        def transcribe_chunk(self, samples, language):
            raise EngineCancelled("取消已请求，当前推理完成后生效")

    runner = JobRunner(CancelledFake("ok"))
    job = runner.create(ZH_WAV, language="zh", timestamps=True)
    _wait(job)
    assert job.status == STATUS_CANCELLED
    assert job.words == [] and job.segments == []


def test_qwen_transcribe_discards_result_when_cancelled_during_native_call():
    transcriber = object.__new__(QwenTranscriber)
    transcriber.cancel_event = threading.Event()

    class NativeModel:
        def transcribe(self, audio, language):
            transcriber.cancel_event.set()
            return [SimpleNamespace(text="应丢弃", language="Chinese")]

    transcriber._asr = NativeModel()
    with pytest.raises(EngineCancelled, match="当前推理完成后生效"):
        transcriber.transcribe_chunk(np.zeros(16000, dtype=np.float32), "Chinese")


def test_qwen_align_discards_result_when_cancelled_during_native_call(monkeypatch):
    transcriber = object.__new__(QwenTranscriber)
    transcriber.cancel_event = threading.Event()

    class NativeAligner:
        def align(self, audio, text, language):
            transcriber.cancel_event.set()
            return [SimpleNamespace(items=[])]

    transcriber._load_aligner = lambda: NativeAligner()
    monkeypatch.setattr(transcriber, "_free_vram", lambda: None)
    with pytest.raises(EngineCancelled, match="当前推理完成后生效"):
        transcriber.align(np.zeros(16000, dtype=np.float32), "文本", "Chinese")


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
