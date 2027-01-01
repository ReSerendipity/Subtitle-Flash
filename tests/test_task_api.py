from __future__ import annotations

from fastapi.testclient import TestClient

from subtitle_flash.server import app


def test_tasks_endpoint_contract():
    client = TestClient(app)
    response = client.get("/api/tasks?offset=0&limit=1")
    assert response.status_code == 200
    payload = response.json()
    assert {"items", "total", "offset", "limit"} <= set(payload)
    assert payload["offset"] == 0
    assert payload["limit"] == 1
    for item in payload["items"]:
        assert {"task_id", "status", "stage", "progress", "created_at"} <= set(item)
