import os

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException

from app import chat, grading, health, metrics, socket_handler, usage, voice_http
from app.catalog import NoAllowedModel
from app.contract import ContractApp
from app.drain import Admission, Drain
from app.internal import InternalAuth
from app.ledger import BudgetExceeded
from app.service import error, lifespan
from app.tracing import Tracing


def create_app(enabled: bool = False) -> FastAPI:
    app = ContractApp(title="JEE model orchestration", lifespan=lifespan)
    if enabled:
        app.add_middleware(InternalAuth)
    app.state.drain = Drain()
    app.add_middleware(Admission, drain=app.state.drain)
    app.add_middleware(Tracing)
    app.state.enabled = enabled
    for cls in (
        HTTPException,
        RequestValidationError,
        BudgetExceeded,
        NoAllowedModel,
        Exception,
    ):
        app.add_exception_handler(cls, error)
    app.include_router(health.router)
    app.include_router(metrics.router)
    if enabled:
        app.include_router(chat.router)
        app.include_router(voice_http.router)
        app.include_router(usage.router)
        app.include_router(grading.router)
        app.include_router(socket_handler.router)
    return app


app = create_app(os.getenv("ENABLE_PRIVATE_ROUTES") == "1")
