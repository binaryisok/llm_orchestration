import asyncio

import psycopg
import pytest

from app.retention import purge, retention_days


def test_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RETENTION_DAYS", raising=False)
    assert retention_days() == 90
    monkeypatch.setenv("RETENTION_DAYS", "7")
    assert retention_days() == 7
    monkeypatch.setenv("RETENTION_DAYS", "0")
    with pytest.raises(ValueError):
        retention_days()


def test_retention(postgres: str) -> None:
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(postgres) as db:
            await db.execute("""INSERT INTO turns VALUES (gen_random_uuid(),'c','m','digest',true);
            INSERT INTO events(owner_id, conversation,message,frame,created_at)
            SELECT owner_id,conversation,message,jsonb_build_object('type',kind,'data','private'),now()-age*interval '24 hours'
            FROM turns CROSS JOIN unnest(ARRAY['transcript','audio','delta']) kind
            CROSS JOIN generate_series(89,91) age;
            INSERT INTO grading(id,owner_id,idem,script,created)
            SELECT gen_random_uuid(),gen_random_uuid(),'i','private',now()-age*interval '24 hours'
            FROM generate_series(89,91) age;
            INSERT INTO grading_pages(job_id,image,ocr_text,created_at)
            SELECT id,'private','private',created FROM grading""")
            await purge(db, 90, scheduled=True)
            await purge(db, 90, scheduled=True)
            audit = "SELECT transcripts,tts_audio,grading_scripts,page_images,ocr_text,failures FROM retention_audit"
            assert await (await db.execute(audit)).fetchall() == [(1, 1, 1, 1, 1, 0)]
            assert await (
                await db.execute(
                    """SELECT frame->>'type',count(*) FROM events GROUP BY 1 ORDER BY 1"""
                )
            ).fetchall() == [("audio", 2), ("delta", 3), ("transcript", 2)]
            assert await (
                await db.execute(
                    """SELECT count(*) FROM grading_pages p JOIN grading g ON g.id=p.job_id WHERE p.created_at>=now()-interval '90 days'"""
                )
            ).fetchone() == (2,)
            await purge(db, 90)
            assert (0, 0, 0, 0, 0, 0) in await (await db.execute(audit)).fetchall()
            await db.rollback()

    asyncio.run(run())


def test_page_failure(postgres: str) -> None:
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(postgres) as db:
            await db.execute("""INSERT INTO grading_pages(ocr_text,created_at)
            VALUES ('first',now()-interval '8 days'),('second',now()-interval '8 days');
            CREATE FUNCTION fail_first() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF OLD.ocr_text='first' THEN RAISE EXCEPTION 'unavailable'; END IF; RETURN OLD; END $$;
            CREATE TRIGGER unavailable BEFORE DELETE ON grading_pages FOR EACH ROW EXECUTE FUNCTION fail_first()""")
            await purge(db, 7, scheduled=True)
            assert await (
                await db.execute("SELECT ocr_text FROM grading_pages")
            ).fetchall() == [("first",)]
            await db.execute("DROP TRIGGER unavailable ON grading_pages")
            await purge(db, 7, scheduled=True)
            assert await (
                await db.execute("SELECT count(*) FROM grading_pages")
            ).fetchone() == (0,)
            assert await (
                await db.execute(
                    "SELECT ocr_text, failures FROM retention_audit ORDER BY failures"
                )
            ).fetchall() == [(1, 0), (1, 1)]
            await db.rollback()

    asyncio.run(run())
