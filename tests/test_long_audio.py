"""长音频（>30 s）契约：分块、进度中间态、取消、失败不重试边界。

全部使用 FakeTranscriber 派生引擎；不加载真实 ASR、不跑 GPU、不下载。
"""
import os
import time

import numpy as np
import pytest

from subtitle_flash.audio import chunk_audio, decode_to_mono_16k, probe
from subtitle_flash.engine import FakeTranscriber
from subtitle_flash.jobs import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_ERROR,
    JobRunner,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZH_WAV = os.path.join(ROOT, "assets", "samples", "zh_16k.wav")
TERMINAL = (STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED)


def _wait(job, timeout: float = 30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if job.status in TERMINAL:
            return
        time.sleep(0.02)
    raise TimeoutError(f"任务超时：{job.status}")


class RecordingFake(FakeTranscriber):
    name = "recording-fake"

    def __init__(self, delay: float = 0.0, fail_on_call: int | None = None):
        super().__init__(mode="ok")
        self.delay = delay
        self.fail_on_call = fail_on_call
        self.chunk_seconds: list[float] = []
        self.languages: list[str | None] = []
        self.align_calls = 0

    def transcribe_chunk(self, samples, language):
        self.chunk_seconds.append(round(len(samples) / 16000.0, 3))
        self.languages.append(language)
        if self.fail_on_call is not None and len(self.chunk_seconds) == self.fail_on_call:
            raise RuntimeError(f"boom at chunk {self.fail_on_call}")
        if self.delay:
            time.sleep(self.delay)
        return super().transcribe_chunk(samples, language)

    def align(self, samples, text, language):
        self.align_calls += 1
        if self.delay:
            time.sleep(self.delay)
        return super().align(samples, text, language)


def test_long_fixture_decodes_and_chunks_at_30_seconds(long_wav):
    info = probe(long_wav)
    assert 94.9 <= info.duration <= 95.1

    samples, sr = decode_to_mono_16k(long_wav)
    assert sr == 16000
    assert samples.ndim == 1 and samples.dtype == np.float32
    assert len(samples) == 16000 * 95

    chunks = chunk_audio(samples, sr, chunk_seconds=30.0)
    assert [c.index for c in chunks] == [0, 1, 2, 3]
    assert [c.offset for c in chunks] == [0.0, 30.0, 60.0, 90.0]
    assert [len(c.samples) for c in chunks] == [16000 * 30, 16000 * 30, 16000 * 30, 16000 * 5]
    assert np.concatenate([c.samples for c in chunks]).shape == samples.shape


def test_long_job_stage_progress_and_absolute_timestamps(long_wav):
    engine = RecordingFake(delay=0.12)
    runner = JobRunner(engine)
    job = runner.create(long_wav, language="zh", timestamps=True)

    snapshots = []
    deadline = time.time() + 30
    while time.time() < deadline:
        snapshots.append((job.progress, job.stage, job.status))
        if job.status in TERMINAL:
            break
        time.sleep(0.02)
    assert job.status == STATUS_DONE, job.error

    assert engine.chunk_seconds == [30.0, 30.0, 30.0, 5.0]
    assert engine.languages == ["Chinese"] * 4
    assert engine.align_calls == 4

    progress = [p for p, _, _ in snapshots]
    assert progress[-1] == 1.0
    assert all(b >= a for a, b in zip(progress, progress[1:])), progress
    assert any(0 < p < 0.9 for p in progress), "未观察到进度中间态"
    assert any("转写" in stage and "/4" in stage for _, stage, _ in snapshots)

    assert 94.9 <= job.duration <= 95.1
    assert job.words, "应产生词级时间戳"
    assert min(w.start for w in job.words) >= 0.0
    assert 94.0 <= max(w.end for w in job.words) <= 95.2
    assert any(seg.start >= 90.0 for seg in job.segments), "第 4 分块时间戳未叠加 90 s 偏移"
    assert job.to_dict()["progress"] == 1.0


def test_long_job_cancel_discards_partial_results(long_wav):
    engine = RecordingFake(delay=0.3)
    runner = JobRunner(engine)
    job = runner.create(long_wav, language="zh", timestamps=True)
    time.sleep(0.45)
    assert runner.cancel(job.id) is True
    _wait(job)
    assert job.status == STATUS_CANCELLED
    assert job.error == "已取消"
    assert 1 <= len(engine.chunk_seconds) <= 2, engine.chunk_seconds
    assert job.words == [] and job.segments == [], "取消后不得提交部分结果"
    assert job.progress < 1.0


@pytest.mark.parametrize("fail_on_call", [1, 2, 4])
def test_long_job_failure_aborts_without_retry(long_wav, fail_on_call):
    engine = RecordingFake(fail_on_call=fail_on_call)
    runner = JobRunner(engine)
    job = runner.create(long_wav, language="zh", timestamps=True)
    _wait(job)

    assert job.status == STATUS_ERROR
    assert f"boom at chunk {fail_on_call}" in job.error
    assert len(engine.chunk_seconds) == fail_on_call, "失败分块不得被重试或继续后续分块"
    assert job.words == [] and job.segments == []
    assert job.progress < 1.0


def test_long_job_failure_at_last_chunk_keeps_prior_chunks_uncommitted(long_wav):
    engine = RecordingFake(fail_on_call=4)
    runner = JobRunner(engine)
    job = runner.create(long_wav, language="zh", timestamps=False)
    _wait(job)
    assert job.status == STATUS_ERROR
    assert len(engine.chunk_seconds) == 4
    assert job.words == [] and job.segments == []
    assert job.progress < 0.9


@pytest.mark.parametrize("language, expected", [("zh", "Chinese"), ("en", "English"), ("auto", None)])
def test_language_option_is_mapped_for_engine(language, expected):
    engine = RecordingFake()
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language=language, timestamps=False)
    _wait(job)
    assert job.status == STATUS_DONE
    assert engine.languages == [expected]
