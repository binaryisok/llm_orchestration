import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from app import prompts
from app.catalog import load_config
from app.evals import replay
from app.tutor_eval import CASES, evaluate


def run(report: Path, tier: str | None = None, path: Path = CASES) -> dict[str, Any]:
    passed = asyncio.run(evaluate(report, tier, path))
    data: dict[str, Any] = json.loads(report.read_text())
    assert data["passed"] is passed
    return data


def mutate(tmp_path: Path, top: dict[str, Any] | None = None, **changes: Any) -> Path:
    data = json.loads(CASES.read_text())
    data.update(top or {})
    for key, value in changes.items():
        data["cases"][0][key] = value
    fixture = tmp_path / "cases.json"
    fixture.write_text(json.dumps(data))
    return fixture


@pytest.mark.parametrize("tier", ["free", "plus", "pro"])
def test_report_uses_configured_tier(tmp_path: Path, tier: str) -> None:
    data = run(tmp_path / "report.json", tier)
    models, routing = load_config()
    key = routing.tiers[tier]["tutor"][0]
    assert (data["tier"], data["model_key"], data["model"]) == (
        tier,
        key,
        models[key].name,
    )
    assert data["provider"] == "fake" and data["passed"]
    assert data["prompt_version"] == prompts.TUTOR.version
    cases = json.loads(CASES.read_text())["cases"]
    summary = data["summary"]
    assert (summary["cases"], summary["passed"], summary["failed"]) == (
        len(cases),
        len(cases),
        0,
    )
    assert summary["input_tokens"] == sum(c["usage"]["prompt_tokens"] for c in cases)
    assert summary["output_tokens"] == sum(
        c["usage"]["completion_tokens"] for c in cases
    )
    assert summary["simulated_nanodollars"] == (
        summary["input_tokens"] * models[key].input_nanos
        + summary["output_tokens"] * models[key].output_nanos
    )
    assert 0 <= summary["latency_ms"]["p50"] <= summary["latency_ms"]["max"]
    first = data["cases"][0]
    assert first["answer"] == "".join(cases[0]["chunks"])
    assert 0 <= first["first_token_ms"] <= first["latency_ms"]
    assert all(first["checks"].values()) and first["error"] is None


def test_default_tier_and_unknown_tier(tmp_path: Path) -> None:
    assert run(tmp_path / "r.json")["tier"] == load_config()[1].default
    with pytest.raises(ValueError, match="no tutor route"):
        asyncio.run(evaluate(tmp_path / "r.json", "missing"))


def test_real_credentials_are_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real-looking")
    assert run(tmp_path / "r.json")["passed"]
    assert os.environ["OPENAI_API_KEY"] == "sk-real-looking"
    monkeypatch.delenv("OPENAI_API_KEY")
    assert run(tmp_path / "r.json")["passed"]
    assert "OPENAI_API_KEY" not in os.environ


@pytest.mark.parametrize(
    ("change", "check"),
    [
        ({"chunks": ["The ball lands after t = 4 s."]}, "includes_required"),
        (
            {"chunks": ["u = 0, s = ut + 1/2 g t^2, t = 2 s, not t = 4 s"]},
            "excludes_forbidden",
        ),
        ({"chunks": [" "]}, "answered"),
        (
            {"usage": {"prompt_tokens": 64, "completion_tokens": 401}},
            "within_token_limit",
        ),
    ],
)
def test_rubric_failures(tmp_path: Path, change: dict[str, Any], check: str) -> None:
    data = run(tmp_path / "r.json", path=mutate(tmp_path, **change))
    assert not data["passed"]
    assert data["summary"]["failed"] == 1
    assert not data["cases"][0]["checks"][check]
    assert all(case["passed"] for case in data["cases"][1:])


def test_provider_error_and_stale_version(tmp_path: Path) -> None:
    oversized = {"usage": {"prompt_tokens": 64, "completion_tokens": 10**6}}
    data = run(tmp_path / "r.json", path=mutate(tmp_path, **oversized))
    assert data["cases"][0]["error"] == "usage outside configured limits"
    assert not data["cases"][0]["passed"]
    data = run(
        tmp_path / "r.json", path=mutate(tmp_path, top={"prompt_version": "tutor-v0"})
    )
    assert data["summary"]["failed"] == 0 and not data["passed"]


def test_replay_within_ceiling() -> None:
    assert 0 < asyncio.run(replay()) <= 2_000_000
