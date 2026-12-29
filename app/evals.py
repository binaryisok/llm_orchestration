"""Offline checks: tutor evaluation report, then replay of reviewed prompt snapshots."""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from app import prompts, provider
from app.catalog import load_catalog
from app.tutor_eval import CASES, REPORT, evaluate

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--tier", help="routing tier in models.yaml, default tier if omitted"
    )
    parser.add_argument("--report", type=Path, default=REPORT)
    parser.add_argument("--cases", type=Path, default=CASES)
    args = parser.parse_args()
    if not asyncio.run(evaluate(args.report, args.tier, args.cases)):
        raise SystemExit(f"Tutor rubric failed. See {args.report}")
    print("Tutor evaluation passed, report written to", args.report)
    print("Replay passed, simulated nanodollars", asyncio.run(replay()))
