"""Offline replay. Only reviewed prompt snapshots may consume recorded deltas."""

import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter
from typing import Any

import httpx

from app import prompts, provider
from app.catalog import load_catalog, load_config

GOLDEN = Path("evals/golden.json")
LIMIT = 2_000_000


async def replay(path: Path = GOLDEN, limit: int = LIMIT) -> int:
    models = load_catalog()
    cases = json.loads(path.read_text())
    if set(cases) != {"tutor", *prompts.PHASES}:
        raise ValueError("missing prompt")
    total = 0
    for name, rows in cases.items():
        if not rows:
            raise ValueError("empty golden set")
        model = models["tutor" if name == "tutor" else "grading"]
        for row in rows:
            prompt = (
                prompts.tutor(row["input"])
                if name == "tutor"
                else prompts.examiner(name, row["input"], row["prior"])
            )
            provider.validate_prompt(model, prompt)
            if prompt != row["prompt"]:
                raise ValueError(f"{name} prompt drift")
            response = fake_response(row)
            output = ""
            async for event in provider.decode(response, model):
                if isinstance(event, str):
                    output += event
                else:
                    total += (
                        event.input_tokens * model.input_nanos
                        + event.output_tokens * model.output_nanos
                    )
                    if total > limit:
                        raise ValueError("run exceeds cost ceiling")
            if not output or output != row["expected"]:
                raise ValueError(f"{name} output mismatch")
    return total


def fake_response(row: dict[str, Any]) -> httpx.Response:
    events = [
        json.dumps({"choices": [{"delta": {"content": part}}]})
        for part in row["chunks"]
    ]
    events.extend([json.dumps({"choices": [], "usage": row["usage"]}), "[DONE]"])
    return httpx.Response(200, text="".join(f"data: {e}\n\n" for e in events))


async def evaluate(report: Path, tier: str | None = None, path: Path = GOLDEN) -> bool:
    models, routing = load_config()
    tier = routing.default if tier is None else tier
    candidates = routing.tiers.get(tier, {}).get("tutor")
    if not candidates:
        raise ValueError("no tutor for tier")
    # Every candidate is available offline, independent of local credentials.
    model = models[candidates[0]]
    rows = json.loads(path.read_text())["tutor"]
    if not rows:
        raise ValueError("empty tutor set")
    results = []
    passed = True
    for row in rows:
        start = perf_counter()
        prompt = prompts.tutor(row["input"])
        provider.validate_prompt(model, prompt)
        output = ""
        usage = None
        async for event in provider.decode(fake_response(row), model):
            if isinstance(event, str):
                output += event
            else:
                usage = event
        elapsed = (perf_counter() - start) * 1000
        assert usage is not None
        checks = {
            "prompt_matches": prompt == row["prompt"],
            "shows_expression": output.partition("=")[0].strip() == row["input"],
            "correct_result": output.partition("=")[2].strip()
            == row["expected"].partition("=")[2].strip()
            != "",
        }
        ok = all(checks.values())
        passed &= ok
        results.append(
            {
                "question": row["input"],
                "answer": output,
                "latency_ms": elapsed,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "checks": checks,
                "passed": ok,
            }
        )
    report.write_text(
        json.dumps(
            {
                "provider": "fake",
                "tier": tier,
                "model": model.name,
                "prompt_version": prompts.TUTOR.version,
                "passed": passed,
                "cases": results,
            },
            indent=2,
        )
        + "\n"
    )
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier")
    parser.add_argument("--report", type=Path, default=Path("eval-report.json"))
    args = parser.parse_args()
    if not asyncio.run(evaluate(args.report, args.tier)):
        raise SystemExit(f"Tutor rubric failed. See {args.report}")
    print("Replay passed, simulated nanodollars", asyncio.run(replay()))
