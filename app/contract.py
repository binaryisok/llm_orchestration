"""Publish only owned operations with the backend's shared responses."""

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from app.transport import ERROR_CODES

SPEC = json.loads(
    Path(__file__).with_name("contracts").joinpath("openapi.json").read_text()
)


class ContractApp(FastAPI):
    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is not None:
            return self.openapi_schema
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
                for method, operation in methods.items():
                    operation["security"] = [
                        {
                            "X-User-ID": [],
                            "X-Signature": [],
                            "X-Timestamp": [],
                            "X-Nonce": [],
                        }
                    ]
                    responses = operation["responses"]
                    if path.startswith("/internal/v1/grading") or path in (
                        "/internal/v1/chat",
                        "/internal/v1/voice",
                    ):
                        for status_code, response in responses.items():
                            if status_code.startswith("2"):
                                response.setdefault("headers", {})[
                                    "X-Prompt-Version"
                                ] = {"schema": {"type": "string"}, "required": True}
                    schema = components["schemas"]["ApiError"]
                    # Nonce verification can fail with 503 on any private route.
                    codes = {503: ERROR_CODES[503]}
                    if path in ("/internal/v1/chat", "/internal/v1/voice"):
                        codes.update({429: "rate_limited", **ERROR_CODES})
                    if method == "post":
                        operation.setdefault("parameters", []).append(
                            {
                                "in": "header",
                                "name": "X-Model-Tier",
                                "required": False,
                                "schema": {
                                    "type": "string",
                                    "pattern": "^[a-z][a-z0-9_-]{0,63}$",
                                },
                                "description": "Account tier covered by the versioned tier signature",
                            }
                        )
                        codes[403] = "no_allowed_model"
                    for status, code in codes.items():
                        body = {
                            **schema,
                            "properties": {
                                **schema["properties"],
                                "code": {"const": code},
                            },
                        }
                        responses[str(status)] = {
                            "description": code.replace("_", " ").capitalize(),
                            "content": {"application/json": {"schema": body}},
                        }
                    if 429 in codes:
                        responses["429"]["headers"] = {
                            "Retry-After": {"schema": {"type": "integer", "minimum": 1}}
                        }
                    responses.pop("422", None)
                    for key in ("4XX", "5XX"):
                        responses[key] = health["responses"][key]
        return spec
