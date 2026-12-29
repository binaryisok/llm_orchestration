import sys
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.tracing import handler


def test_request_log_and_errors(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handler, "stream", sys.stdout)
    app = create_app(enabled=True)

    @app.get("/failure/{item}")
    def failure() -> None:
        raise RuntimeError

    client = TestClient(app, raise_server_exceptions=False)
    for path, route, status in [
        ("/v1/health", "/v1/health", 200),
        ("/internal/v1/chat", "unmatched", 401),
        ("/missing", "unmatched", 404),
        ("/failure/private-value", "/failure/{item}", 500),
    ]:
        rid = str(uuid4())
        response = client.get(path + "?private-value", headers={"x-request-id": rid})
        assert response.status_code == status
        assert response.headers["x-request-id"] == rid
        if status >= 400:
            assert response.json()["request_id"] == rid
        output = capsys.readouterr().out
        assert (
            output.count(
                f"INFO request_id={rid} method=GET route={route} outcome={status}"
            )
            == 1
        )
        assert "private-value" not in output
