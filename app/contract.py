"""Publish only owned operations with the backend's shared responses."""

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI

SPEC = json.loads(
    Path(__file__).with_name("contracts").joinpath("openapi.json").read_text()
)


class ContractApp(FastAPI):
    def openapi(self) -> dict[str, Any]:
        spec = super().openapi()
        components = spec["components"]
        components["schemas"]["ApiError"] = SPEC["components"]["schemas"]["ApiError"]
        components["securitySchemes"] = {
            **{
                name: {"type": "apiKey", "in": "header", "name": name}
                for name in ("X-Signature", "X-Timestamp", "X-Nonce", "X-User-ID")
            },
        }
        health = SPEC["paths"]["/v1/health"]["get"]
        spec["paths"]["/v1/health"]["get"] = health
        for path, methods in spec["paths"].items():
            if path.startswith("/internal/"):
                for operation in methods.values():
                    operation["security"] = [
                        {
                            "X-User-ID": [],
                            "X-Signature": [],
                            "X-Timestamp": [],
                            "X-Nonce": [],
                        }
                    ]
                    responses = operation["responses"]
                    if path == "/internal/v1/chat":
                        schema = components["schemas"]["ApiError"]
                        responses["429"] = {
                            "description": "Account limit reached",
                            "headers": {
                                "Retry-After": {
                                    "schema": {"type": "integer", "minimum": 1}
                                }
                            },
                            "content": {
                                "application/json": {
                                    "schema": {
                                        **schema,
                                        "properties": {
                                            **schema["properties"],
                                            "code": {"const": "rate_limited"},
                                        },
                                    }
                                }
                            },
                        }
                    responses.pop("422", None)
                    for key in ("4XX", "5XX"):
                        responses[key] = health["responses"][key]
        return spec
