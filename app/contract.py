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
            **SPEC["components"]["securitySchemes"],
            **{
                name: {"type": "apiKey", "in": "header", "name": name}
                for name in ("X-Signature", "X-Timestamp", "X-Nonce")
            },
        }
        health = SPEC["paths"]["/v1/health"]["get"]
        spec["paths"]["/v1/health"]["get"] = health
        for path, methods in spec["paths"].items():
            if path.startswith("/internal/"):
                for operation in methods.values():
                    operation["security"] = [
                        {
                            "bearerAuth": [],
                            "X-Signature": [],
                            "X-Timestamp": [],
                            "X-Nonce": [],
                        }
                    ]
                    responses = operation["responses"]
                    responses.pop("422", None)
                    for key in ("4XX", "5XX"):
                        responses[key] = health["responses"][key]
        return spec
