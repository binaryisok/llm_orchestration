"""One private registry per process. Labels never include caller-provided IDs."""

from fastapi import APIRouter, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

registry = CollectorRegistry()
requests = Counter(
    "llm_requests",
    "Completed HTTP requests and socket sessions",
    ["protocol", "outcome"],
    registry=registry,
)
latency = Histogram(
    "llm_request_duration_seconds",
    "HTTP request or socket session lifetime",
    ["protocol"],
    buckets=(0.005, 0.025, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 180, 600),
    registry=registry,
)
streams = Gauge(
    "llm_active_streams",
    "In-flight provider streams including connection and retries",
    registry=registry,
)
provider_errors = Counter(
    "llm_provider_errors", "Terminal provider failures", ["code"], registry=registry
)
rejections = Counter(
    "llm_budget_rejections", "Rejected ledger admissions", ["metric"], registry=registry
)

router = APIRouter()


@router.get("/metrics", include_in_schema=False)
def scrape() -> Response:
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
