import asyncio
import logging
from contextlib import aclosing
from typing import Annotated, Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Header, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.drain import Drain
from app.gateway import Gateway
from app.ledger import Busy
from app.prompts import GRADING, PHASES, examiner
from app.service import connect
from app.tracing import current, tracer

router = APIRouter(prefix="/internal/v1/grading")


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    script: str = Field(pattern=r"\S", max_length=8000)


class Job(BaseModel):
    id: UUID
    kind: Literal["grading"] = "grading"
    status: Literal["queued", "running", "succeeded", "failed"]
    result: str | None = None


@router.post("", status_code=202, response_model_exclude_none=True)
async def submit(
    request: Request,
    body: Submission,
    idempotency_key: Annotated[str, Header(pattern=r"^[A-Za-z0-9._:-]{1,128}$")],
) -> Job:
    owner = request.state.owner
    gateway: Gateway = request.app.state.gateway
    tier = (
        request.state.tier
        if request.state.tier is not None
        else gateway.routing.default
    )
    gateway.for_tier(tier, "grading")
    if len(body.script.encode()) > 8000 or "\x00" in body.script:
        raise HTTPException(400)
    async with await connect() as db:
        row = await (
            await db.execute(
                """INSERT INTO grading(id,owner_id,idem,script,model_tier,prompt_version) VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT(owner_id,idem) DO NOTHING
        RETURNING id,status,outputs->>'verify',prompt_version""",
                (uuid4(), owner, idempotency_key, body.script, tier, GRADING),
            )
        ).fetchone()
        if not row:
            row = await (
                await db.execute(
                    "SELECT id,status,outputs->>'verify',prompt_version FROM grading WHERE owner_id=%s AND idem=%s AND script=%s AND COALESCE(model_tier,%s)=%s",
                    (
                        owner,
                        idempotency_key,
                        body.script,
                        gateway.routing.default,
                        tier,
                    ),
                )
            ).fetchone()
        if not row:
            raise HTTPException(409)
        request.state.prompt_version = row[3]
        return Job(id=row[0], status=row[1], result=row[2])


@router.get("/{id}", response_model_exclude_none=True)
async def status(request: Request, id: UUID) -> Job:
    owner = request.state.owner
    async with await connect() as db:
        row = await (
            await db.execute(
                "SELECT status,outputs->>'verify',prompt_version FROM grading WHERE owner_id=%s AND id=%s",
                (owner, id),
            )
        ).fetchone()
        if not row:
            raise HTTPException(404)
        request.state.prompt_version = row[2]
        return Job(id=id, status=row[0], result=row[1])


async def step(gateway: Gateway) -> bool:
    # One row lock per phase. A lost connection rolls back only this step.
    async with await connect() as db, db.transaction():
        row = await (
            await db.execute("""SELECT id,owner_id,script,outputs,model_tier,prompt_version FROM grading
         WHERE status IN ('queued','running') ORDER BY created FOR UPDATE SKIP LOCKED LIMIT 1""")
        ).fetchone()
        if not row:
            return False
        job, owner, script, outputs, tier, version = row
        phase = next(p for p in PHASES if p not in outputs)
        token = current.set(str(job))
        try:
            prompt = examiner(phase, script, outputs, version)
            with (
                gateway.slot(str(owner)),
                tracer.start_as_current_span(
                    "grading." + phase,
                    attributes={"request_id": str(job)},
                    record_exception=False,
                ),
            ):
                async with (
                    asyncio.timeout(120),
                    aclosing(
                        gateway.for_tier(tier, "grading").admitted_stream(
                            user_id=str(owner),
                            request_id=f"grade:{job}:{phase}",
                            route="grading",
                            prompt=prompt,
                        )
                    ) as stream,
                ):
                    output = "".join([s async for s in stream])
                if (
                    not output.strip()
                    or len(output.encode()) > 6000
                    or "\x00" in output
                ):
                    raise ValueError
        except Busy:
            return False
        except Exception:  # noqa: BLE001 -- isolate failed jobs from the worker
            # Includes ambiguous paid attempts after crash. Never dispatch twice.
            await db.execute("UPDATE grading SET status='failed' WHERE id=%s", (job,))
        else:
            outputs[phase] = output
            await db.execute(
                "UPDATE grading SET outputs=%s,status=%s WHERE id=%s",
                (Jsonb(outputs), "succeeded" if phase == "verify" else "running", job),
            )
        finally:
            current.reset(token)
        return True


async def worker(gateway: Gateway, drain: "Drain") -> None:
    while not drain.stopping:
        try:
            if await step(gateway):
                continue
        except psycopg.Error:
            logging.getLogger(__name__).warning("Grading database unavailable")
        await asyncio.sleep(1)
