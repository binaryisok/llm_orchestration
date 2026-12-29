from fastapi.testclient import TestClient

from app.main import app


def test_probe() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert client.post("/health").status_code == 405


def test_probe_contract() -> None:
    spec = app.openapi()
    success = spec["paths"]["/health"]["get"]["responses"]["200"]
    schema = success["content"]["application/json"]["schema"]
    assert schema["$ref"] == "#/components/schemas/Health"
    health = spec["components"]["schemas"]["Health"]
    assert health["required"] == ["status"]
    assert health["properties"]["status"]["const"] == "ok"
