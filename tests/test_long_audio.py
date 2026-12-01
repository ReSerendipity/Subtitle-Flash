"""长音频（>30 s）契约：分块、进度中间态、取消与有界重试时间偏移。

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

    def __init__(
        self,
        delay: float = 0.0,
        fail_on_call: int | None = None,
        fail_on_calls: set[int] | None = None,
    ):
        super().__init__(mode="ok")
        self.delay = delay
        self.fail_on_call = fail_on_call
        self.fail_on_calls = fail_on_calls
        self.chunk_seconds: list[float] = []
        self.languages: list[str | None] = []
        self.align_calls = 0

    def transcribe_chunk(self, samples, language):
        self.chunk_seconds.append(round(len(samples) / 16000.0, 3))
        self.languages.append(language)
        n = len(self.chunk_seconds)
        if self.fail_on_call is not None and n == self.fail_on_call:
            raise RuntimeError(f"boom at chunk {self.fail_on_call}")
        if self.fail_on_calls and n in self.fail_on_calls:
            raise RuntimeError(f"persistent boom at call {n}")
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
    assert "已取消" in job.error and "当前推理完成后生效" in job.error
    assert 1 <= len(engine.chunk_seconds) <= 2, engine.chunk_seconds
    assert job.words == [] and job.segments == [], "取消后不得提交部分结果"
    assert job.progress < 1.0


def test_retry_variant_returns_explicit_time_offset():
    samples = np.zeros(5 * 16000, dtype=np.float32)
    original, offset = JobRunner._chunk_variant(samples, 0)
    trimmed, retry_offset = JobRunner._chunk_variant(samples, 1)
    first_half, second_offset = JobRunner._chunk_variant(samples, 2)
    assert len(original) == 5 * 16000 and offset == 0.0
    assert len(trimmed) == 4 * 16000 and retry_offset == 0.5
    assert len(first_half) == 2.5 * 16000 and second_offset == 0.0


def test_retry_success_keeps_absolute_word_timestamps(long_wav):
    engine = RecordingFake(fail_on_call=1)
    runner = JobRunner(engine)
    job = runner.create(long_wav, language="zh", timestamps=True)
    _wait(job)
    assert job.status == STATUS_DONE, job.error
    assert engine.chunk_seconds == [30.0, 29.0, 30.0, 30.0, 5.0]
    assert job.retries == 1
    assert job.words[0].start == 0.5, "裁掉首 0.5 秒后必须补回偏移，不能提前 0.5 秒"
    assert job.words[0].end > 0.5


@pytest.mark.parametrize("fail_on_call", [1, 2, 4])
def test_long_job_transient_failure_is_retried_bounded(long_wav, fail_on_call):
    """S4：瞬时分块失败有界重试后成功，重试次数与日志可验证。"""
    engine = RecordingFake(fail_on_call=fail_on_call)
    runner = JobRunner(engine)
    job = runner.create(long_wav, language="zh", timestamps=True)
    _wait(job)

    assert job.status == STATUS_DONE, job.error
    assert len(engine.chunk_seconds) == 5, "4 个分块 + 1 次重试"
    assert job.retries == 1
    assert any(f"分块 {((fail_on_call - 1) % 4) + 1} 第 1 次失败" in line for line in job.retry_log)
    assert job.segments and job.progress == 1.0


def test_long_job_failure_at_last_chunk_is_retried(long_wav):
    engine = RecordingFake(fail_on_call=4)
    runner = JobRunner(engine)
    job = runner.create(long_wav, language="zh", timestamps=False)
    _wait(job)
    assert job.status == STATUS_DONE, job.error
    assert len(engine.chunk_seconds) == 5
    assert job.progress == 1.0


def test_persistent_failure_stops_after_bounded_retries(long_wav):
    """连续失败必须封顶，保留既有'不无限重试'的安全边界。"""
    engine = RecordingFake(fail_on_calls={1, 2, 3, 4, 5, 6})
    runner = JobRunner(engine, max_retries=2)
    job = runner.create(long_wav, language="zh", timestamps=False)
    _wait(job)
    assert job.status == STATUS_ERROR
    assert len(engine.chunk_seconds) == 3, "1 次初始 + 2 次重试"
    assert job.retries == 3
    assert job.words == [] and job.segments == []
    assert job.progress < 1.0


def test_retry_can_be_disabled(long_wav):
    """显式 max_retries=0 保留旧契约，便于契约回归与根因实验。"""
    engine = RecordingFake(fail_on_call=1)
    runner = JobRunner(engine, max_retries=0)
    job = runner.create(long_wav, language="zh", timestamps=False)
    _wait(job)
    assert job.status == STATUS_ERROR
    assert len(engine.chunk_seconds) == 1
    assert job.retries == 1


@pytest.mark.parametrize("language, expected", [("zh", "Chinese"), ("en", "English"), ("auto", None)])
def test_language_option_is_mapped_for_engine(language, expected):
    engine = RecordingFake()
    runner = JobRunner(engine)
    job = runner.create(ZH_WAV, language=language, timestamps=False)
    _wait(job)
    assert job.status == STATUS_DONE
    assert engine.languages == [expected]
