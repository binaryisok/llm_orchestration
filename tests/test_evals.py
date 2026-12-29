import asyncio
import json
from pathlib import Path

from app.catalog import load_config
from app.evals import GOLDEN, evaluate


def test_tutor_report(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    assert asyncio.run(evaluate(report, "plus"))
    data = json.loads(report.read_text())
    models, routing = load_config()
    assert data["model"] == models[routing.tiers["plus"]["tutor"][0]].name
    first = data["cases"][0]
    assert first["latency_ms"] >= 0 and first["passed"]
    assert (first["input_tokens"], first["output_tokens"]) == (100, 15)
    cases = json.loads(GOLDEN.read_text())
    cases["tutor"][0]["chunks"] = ["2+2 = 5"]
    fixture = tmp_path / "cases.json"
    fixture.write_text(json.dumps(cases))
    assert not asyncio.run(evaluate(report, path=fixture))
    data = json.loads(report.read_text())
    assert not data["cases"][0]["checks"]["correct_result"]
    assert data["cases"][1]["passed"]
