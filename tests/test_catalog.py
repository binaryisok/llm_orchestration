from pathlib import Path

import pytest
import yaml

from app.catalog import load_catalog


def test_only_configured_routes() -> None:
    routes = load_catalog()
    assert routes["tutor"].input_nanos > 0
    with pytest.raises(KeyError):
        routes["missing"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("endpoint", "http://example.org"),
        ("endpoint", "https://example.org/?query"),
        ("endpoint", "https://name@example.org/"),
        ("input_nanos", 0),
        ("output_nanos", -1),
        ("max_input_tokens", True),
        ("extra", 1),
    ],
)
def test_invalid_catalog(tmp_path: Path, field: str, value: object) -> None:
    route = load_catalog()["tutor"].model_dump()
    route[field] = value
    path = tmp_path / "models.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "tutor": route,
                "routing": {"default": "free", "tiers": {"free": {"tutor": ["tutor"]}}},
            }
        )
    )
    with pytest.raises(ValueError):
        load_catalog(path)
