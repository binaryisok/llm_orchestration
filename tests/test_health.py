from fastapi.testclient import TestClient

from app.main import app


def test_probe() -> None:
    with TestClient(app) as client:
        response = client.get("/v1/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert client.post("/v1/health").status_code == 405


def test_probe_contract() -> None:
    spec = app.openapi()
    success = spec["paths"]["/v1/health"]["get"]["responses"]["200"]
    schema = success["content"]["application/json"]["schema"]
    assert schema["required"] == ["status"]
    assert schema["properties"]["status"]["enum"] == ["ok"]
