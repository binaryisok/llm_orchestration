"""Offline tutor evaluation through the production adapter and a fake provider.

Each fixed case renders the reviewed tutor prompt, resolves the tier's first
tutor candidate from models.yaml and calls provider.stream over an in-process
fake provider. No request leaves the process and no real credential is sent.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any
from unittest import mock

import httpx

from app import prompts, provider
from app.catalog import Model, load_config

CASES = Path("evals/tutor_cases.json")
REPORT = Path("eval-report.json")
# Placeholder injected for the duration of the run so real keys never travel.
OFFLINE_KEY = "offline-eval"


def fake_provider(model: Model, cases: list[dict[str, Any]]) -> httpx.MockTransport:
    by_prompt = {prompts.tutor(case["input"]): case for case in cases}

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if (
            str(request.url) != model.endpoint
            or request.headers.get("authorization") != f"Bearer {OFFLINE_KEY}"
            or body.get("model") != model.name
            or body.get("stream") is not True
        ):
            return httpx.Response(400)
        case = by_prompt.get(body["messages"][0]["content"])
        if case is None:
            return httpx.Response(400)
        events = [
            json.dumps({"choices": [{"delta": {"content": part}}]})
            for part in case["chunks"]
        ]
        events += [json.dumps({"choices": [], "usage": case["usage"]}), "[DONE]"]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(f"data: {event}\n\n" for event in events),
        )

    return httpx.MockTransport(handle)


def score(
    rubric: dict[str, Any], answer: str, usage: provider.Usage | None
) -> dict[str, bool]:
    text = answer.casefold()
    return {
        "answered": bool(answer.strip()),
        "includes_required": all(
            term.casefold() in text for term in rubric["must_include"]
        ),
        "excludes_forbidden": not any(
            term.casefold() in text for term in rubric["must_not_include"]
        ),
        "within_token_limit": usage is not None
        and usage.output_tokens <= rubric["max_output_tokens"],
    }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


async def run_case(
    client: httpx.AsyncClient, model: Model, case: dict[str, Any]
) -> dict[str, Any]:
    answer = ""
    usage = None
    error = None
    first = None
    start = perf_counter()
    try:
        async for event in provider.stream(client, model, prompts.tutor(case["input"])):
            if isinstance(event, str):
                if first is None:
                    first = perf_counter()
                answer += event
            else:
                usage = event
    except (provider.ProviderError, ValueError) as exc:
        error = str(exc)
    end = perf_counter()
    checks = score(case["rubric"], answer, usage)
    return {
        "id": case["id"],
        "question": case["input"],
        "answer": answer,
        "error": error,
        "latency_ms": round((end - start) * 1000, 3),
        "first_token_ms": None if first is None else round((first - start) * 1000, 3),
        "input_tokens": usage.input_tokens if usage else 0,
        "output_tokens": usage.output_tokens if usage else 0,
        "checks": checks,
        "passed": error is None and all(checks.values()),
    }


async def evaluate(
    report: Path = REPORT,
    tier: str | None = None,
    path: Path = CASES,
    catalog: Path = Path("models.yaml"),
) -> bool:
    """Write the JSON report and return True only if every case passes."""
    models, routing = load_config(catalog)
    tier = routing.default if tier is None else tier
    candidates = routing.tiers.get(tier, {}).get("tutor")
    if not candidates:
        raise ValueError(f"no tutor route for tier {tier!r}")
    # Offline, every candidate counts as available, so the first one is used.
    model = models[candidates[0]]
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data["cases"]
    if not cases:
        raise ValueError("empty tutor case set")
    version_ok = data["prompt_version"] == prompts.TUTOR.version
    results = []
    with mock.patch.dict(os.environ, {model.api_key_env: OFFLINE_KEY}):
        async with httpx.AsyncClient(transport=fake_provider(model, cases)) as client:
            for case in cases:
                results.append(await run_case(client, model, case))
    latencies = [row["latency_ms"] for row in results]
    first = [row["first_token_ms"] for row in results if row["first_token_ms"]]
    input_tokens = sum(row["input_tokens"] for row in results)
    output_tokens = sum(row["output_tokens"] for row in results)
    passed_count = sum(row["passed"] for row in results)
    passed = version_ok and passed_count == len(results)
    summary = {
        "cases": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "latency_ms": {
            "p50": round(median(latencies), 3),
            "p95": _percentile(latencies, 0.95),
            "max": max(latencies),
        },
        "first_token_ms_p50": round(median(first), 3) if first else None,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "simulated_nanodollars": input_tokens * model.input_nanos
        + output_tokens * model.output_nanos,
    }
    report.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "provider": "fake",
                "tier": tier,
                "model_key": candidates[0],
                "model": model.name,
                "prompt_version": prompts.TUTOR.version,
                "cases_prompt_version": data["prompt_version"],
                "passed": passed,
                "summary": summary,
                "cases": results,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return passed
