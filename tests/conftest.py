from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from testcontainers.community.postgres import PostgresContainer


@pytest.fixture(scope="module")
def postgres() -> Iterator[str]:
    with PostgresContainer(
        "postgres:17-alpine", password=uuid4().hex, driver=None
    ) as pg:
        dsn = pg.get_connection_url()
        with psycopg.connect(dsn) as db:
            db.execute(Path("app/schema.sql").read_text())
        yield dsn
