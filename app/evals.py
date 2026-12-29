"""Offline replay. Only reviewed prompt snapshots may consume recorded deltas."""

import asyncio
import json
from pathlib import Path

import httpx

from app import prompts, provider
from app.catalog import load_catalog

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
            events = [
                json.dumps({"choices": [{"delta": {"content": part}}]})
                for part in row["chunks"]
            ]
            events.extend(
                [json.dumps({"choices": [], "usage": row["usage"]}), "[DONE]"]
            )
            response = httpx.Response(
                200, text="".join(f"data: {e}\n\n" for e in events)
            )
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


if __name__ == "__main__":
    print("Replay passed, simulated nanodollars", asyncio.run(replay()))
