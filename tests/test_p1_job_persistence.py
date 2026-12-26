"""SUB-04：任务完整结果落盘与重启恢复。"""

from __future__ import annotations

import time
from pathlib import Path

from subtitle_flash.engine import FakeTranscriber
from subtitle_flash.jobs import STATUS_DONE, JobRunner

ROOT = Path(__file__).resolve().parents[1]
ZH_WAV = ROOT / "assets" / "samples" / "zh_16k.wav"


def _wait(job, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if job.status in {"DONE", "ERROR", "CANCELLED"}:
            return
        time.sleep(0.05)
    raise TimeoutError(job.status)


def test_job_result_is_restored_after_restart(tmp_path: Path):
    runner = JobRunner(FakeTranscriber("ok"), state_dir=tmp_path / "records")
    job = runner.create(str(ZH_WAV), language="zh", timestamps=True)
    _wait(job)
    assert job.status == STATUS_DONE
    assert (tmp_path / "records" / f"{job.id}.json").is_file()

    revived = JobRunner(FakeTranscriber("ok"), state_dir=tmp_path / "records")
    restored = revived.get(job.id)
    assert restored is not None
    assert restored.status == STATUS_DONE
    assert [seg.text for seg in restored.segments] == [seg.text for seg in job.segments]
    assert len(restored.words) == len(job.words)
    assert restored.detected_language == job.detected_language
