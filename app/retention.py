import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from app.service import connect

logger = logging.getLogger(__name__)
DB = psycopg.AsyncConnection[tuple[Any, ...]]


def retention_days() -> int:
    days = int(os.getenv("RETENTION_DAYS", "90"))
    if days < 1:
        raise ValueError("RETENTION_DAYS must be positive")
    return days


async def purge(db: DB, days: int, *, scheduled: bool = False) -> None:
    async with db.transaction():
        await db.execute("SELECT pg_advisory_xact_lock(711247)")
        if (
            scheduled
            and await (
                await db.execute(
                    "SELECT 1 FROM retention_audit WHERE ran_at >= now() - interval '24 hours' AND failures=0 LIMIT 1"
                )
            ).fetchone()
        ):
            return
        row = await (
            await db.execute("SELECT now() - %s * interval '24 hours'", (days,))
        ).fetchone()
        assert row
        cutoff = row[0]
        counts = await (
            await db.execute(
                """
            WITH removed AS (
              DELETE FROM events WHERE created_at < %s
              AND frame->>'type' IN ('transcript','audio')
              RETURNING frame->>'type' AS kind
            )
            SELECT count(*) FILTER (WHERE kind='transcript'),
                   count(*) FILTER (WHERE kind='audio') FROM removed
        """,
                (cutoff,),
            )
        ).fetchone()
        assert counts
        images = texts = failures = 0
        pages = await (
            await db.execute(
                "SELECT id FROM grading_pages WHERE created_at < %s ORDER BY id",
                (cutoff,),
            )
        ).fetchall()
        for (page,) in pages:
            # A savepoint isolates each object. Failed rows remain eligible.
            try:
                async with db.transaction():
                    deleted = await (
                        await db.execute(
                            """DELETE FROM grading_pages WHERE id=%s AND created_at < %s
                        RETURNING image IS NOT NULL, ocr_text IS NOT NULL""",
                            (page, cutoff),
                        )
                    ).fetchone()
            except psycopg.Error:
                failures += 1
            else:
                if deleted:
                    images += deleted[0]
                    texts += deleted[1]
        scripts = await db.execute("DELETE FROM grading WHERE created < %s", (cutoff,))
        await db.execute(
            """INSERT INTO retention_audit
            (transcripts,tts_audio,grading_scripts,page_images,ocr_text,failures)
            VALUES (%s,%s,%s,%s,%s,%s)""",
            (*counts, scripts.rowcount, images, texts, failures),
        )


async def daily_purge(days: int) -> None:
    # Poll for a due run or failed deletes across replicas and restarts.
    while True:
        try:
            async with await connect() as db:
                await purge(db, days, scheduled=True)
        except psycopg.Error:
            logger.warning("Retention purge failed, retrying in one hour")
        await asyncio.sleep(3600)


def voice_retention(created: datetime) -> dict[str, str]:
    created = created.astimezone(UTC)
    return {
        "created_at": created.isoformat(),
        "expires_at": (created + timedelta(days=retention_days())).isoformat(),
    }
