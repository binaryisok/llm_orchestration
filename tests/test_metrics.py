import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from app.main import create_app
from tests.helpers import OWNER, WS, auth


def sample(client: TestClient, name: str, **labels: str) -> float:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert str(OWNER) not in response.text
    for family in text_string_to_metric_families(response.text):
        for item in family.samples:
            if item.name == "llm_" + name and item.labels == labels:
                return float(item.value)
    return 0


@pytest.mark.parametrize("client", [{"DAILY_LIMIT_NANOS": "20000000"}], indirect=True)
def test_exposition(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(create_app()) as scrape:

        def upstream(request: httpx.Request) -> httpx.Response:
            assert sample(scrape, "active_streams") == 1
            return httpx.Response(400)

        gateway = client.app.state.gateway  # type: ignore[attr-defined]
        monkeypatch.setattr(
            gateway._client, "_transport", httpx.MockTransport(upstream)
        )
        counts = [
            ("requests_total", {"protocol": "http", "outcome": "502"}),
            ("requests_total", {"protocol": "http", "outcome": "429"}),
            ("requests_total", {"protocol": "websocket", "outcome": "accepted"}),
            ("provider_errors_total", {"code": "upstream_unavailable"}),
            ("budget_rejections_total", {"metric": "daily_nanos"}),
            ("request_duration_seconds_bucket", {"protocol": "http", "le": "+Inf"}),
        ]
        before = [sample(scrape, name, **labels) for name, labels in counts]
        for status in (502, 429):
            assert (
                client.post("/internal/v1/chat", json={"text": "help"}).status_code
                == status
            )
        with client.websocket_connect(WS) as ws:
            ws.send_json(auth())
            assert ws.receive_json()["type"] == "ready"
        after = [sample(scrape, name, **labels) for name, labels in counts]
        assert [a - b for a, b in zip(after, before, strict=True)] == [1, 1, 1, 1, 1, 2]
        assert sample(scrape, "active_streams") == 0
        assert sample(scrape, "request_duration_seconds_sum", protocol="http") > 0
