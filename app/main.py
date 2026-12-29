from fastapi import FastAPI

from app.health import router

app = FastAPI(title="JEE model orchestration")
app.include_router(router)
