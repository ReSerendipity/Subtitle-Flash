from __future__ import annotations

from subtitle_flash.family_task_store import SQLiteTaskStore, TaskRecord
from subtitle_flash.jobs import STATUS_DONE, STATUS_RUNNING, Job, JobRunner


class _UnusedEngine:
    name = "test"


def test_runner_mirrors_and_pages_tasks(tmp_path):
    store = SQLiteTaskStore(tmp_path / "tasks.sqlite3")
    runner = JobRunner(_UnusedEngine(), task_store=store)
    job = Job(id="job-1", source="a.wav", language="auto", timestamps=False)
    runner.jobs[job.id] = job
    runner._finish(job, STATUS_RUNNING, "", "转写")
    assert store.get("job-1").status == "running"
    runner._finish(job, STATUS_DONE, "", "done")
    record = store.get("job-1")
    assert record.status == "done"
    assert record.finished_at
    page = runner.list_page(limit=10)
    assert page["total"] == 1
    assert page["items"][0]["task_id"] == "job-1"


def test_restart_marks_running_as_interrupted(tmp_path):
    store = SQLiteTaskStore(tmp_path / "tasks.sqlite3")
    store.upsert(
        TaskRecord(
            task_id="stale",
            kind="subtitle",
            status="running",
            progress=0.4,
            params={"source": "old.wav", "language": "auto", "timestamps": True},
        )
    )
    runner = JobRunner(_UnusedEngine(), task_store=store)
    restored = runner.get("stale")
    assert restored is not None
    assert restored.status == "ERROR"
    assert "中断" in restored.error
    assert store.get("stale").status == "interrupted"
