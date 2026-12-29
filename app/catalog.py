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


def load_catalog(path: Path = Path("models.yaml")) -> dict[str, Model]:
    routes = TypeAdapter(dict[Identifier, Model]).validate_python(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    if not routes:
        raise ValueError("empty model catalog")
    return routes
