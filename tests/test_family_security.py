from fastapi.testclient import TestClient

from subtitle_flash.server import app


def test_local_security_baseline():
    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.get("/api/config")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["service"] == "Subtitle-Flash"
    blocked = client.post("/api/__security_probe", headers={"Origin": "http://evil.example"})
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "CROSS_ORIGIN_BLOCKED"
