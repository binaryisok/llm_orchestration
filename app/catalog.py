import os
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter, field_validator

Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]
Limit = Annotated[int, Field(gt=0, le=10**9)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str = Field(pattern=r"^\S+$")
    endpoint: str
    api_key_env: str = Field(pattern=r"^[A-Z_][A-Z0-9_]*$")
    max_input_tokens: Limit
    max_output_tokens: Limit
    input_nanos: Limit
    output_nanos: int = Field(ge=0, le=10**9)
    voice: str | None = None

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        url = HttpUrl(value)
        if url.scheme != "https" or any(
            part is not None
            for part in (url.username, url.password, url.query, url.fragment)
        ):
            raise ValueError(
                "expected an HTTPS endpoint without credentials or parameters"
            )
        return str(url)


class NoAllowedModel(Exception):
    """The authenticated tier has no usable candidate for this operation."""


class Routing(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    default: Identifier
    tiers: dict[Identifier, dict[Identifier, list[Identifier]]]

    def select(self, models: dict[str, Model], tier: str | None, route: str) -> Model:
        policy = self.tiers.get(self.default if tier is None else tier, {})
        for key in policy.get(route, []):
            model = models[key]
            if os.getenv(model.api_key_env, "").strip():
                return model
        raise NoAllowedModel


def load_config(path: Path = Path("models.yaml")) -> tuple[dict[str, Model], Routing]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError("invalid catalog")
    routing = Routing.model_validate(raw.pop("routing", None))
    models = TypeAdapter(dict[Identifier, Model]).validate_python(raw)
    if not models or routing.default not in routing.tiers:
        raise ValueError("missing models or default tier")
    for policy in routing.tiers.values():
        for route, keys in policy.items():
            if route not in ("tutor", "grading", "speak", "transcribe") or any(
                key not in models for key in keys
            ):
                raise ValueError("invalid route or model reference")
    return models, routing


def load_catalog(path: Path = Path("models.yaml")) -> dict[str, Model]:
    return load_config(path)[0]
