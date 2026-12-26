"""SUB-08：术语表翻译与批量替换。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from subtitle_flash import server
from subtitle_flash.engine import FakeTranscriber
from subtitle_flash.formats import Segment
from subtitle_flash.jobs import Job, JobRunner
from subtitle_flash.translation import Glossary, GlossaryBackend, translate_segments


def _segments() -> list[Segment]:
    return [
        Segment(id=1, start=0.0, end=1.0, text="人工智能与机器学习"),
        Segment(id=2, start=1.0, end=2.0, text="AI 是 Artificial Intelligence"),
    ]


def test_glossary_backend_prefers_longest_term_and_batch_replace():
    glossary = Glossary.from_pairs(
        [
            {"source": "人工", "target": "manual"},
            {"source": "人工智能", "target": "AI"},
            {"source": "机器学习", "target": "ML"},
        ]
    )
    translated = translate_segments(
        _segments(),
        backend=GlossaryBackend(glossary),
        target="en",
        glossary=glossary,
        replacements=[{"source": "Artificial Intelligence", "target": "AI"}],
    )
    assert translated[0].text == "AI与ML"
    assert translated[1].text == "AI 是 AI"
    assert translated[0].start == 0.0 and translated[0].end == 1.0


def test_translate_endpoint_returns_copy_without_mutating_job(monkeypatch):
    runner = JobRunner(FakeTranscriber("ok"))
    job = Job(id="translate01", source="sample.wav", language="zh", timestamps=True)
    job.segments = _segments()
    runner.jobs[job.id] = job
    monkeypatch.setattr(server, "runner", runner)
    client = TestClient(server.app)
    response = client.post(
        "/api/jobs/translate01/translate",
        json={
            "target": "en",
            "backend": "glossary",
            "glossary": [{"source": "人工智能", "target": "AI"}],
            "replacements": [{"source": "机器学习", "target": "ML"}],
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["segments"][0]["text"] == "AI与ML"
    assert job.segments[0].text == "人工智能与机器学习"
