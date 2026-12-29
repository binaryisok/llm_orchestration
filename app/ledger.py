"""Single-host usage ledger. All money is in integer nanodollars."""

import fcntl
import hashlib
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from app.metrics import rejections


class BudgetExceeded(Exception):
    """Admission would exceed an account limit."""

    def __init__(self, metric: str = "daily_nanos", retry_after: int | None = None):
        self.metric = metric
        self.retry_after = retry_after or (86400 - int(time.time()) % 86400)
        super().__init__(metric)


class DuplicateRequest(Exception):
    """The request ID is already in use, possibly by an unfinished call."""


@dataclass(frozen=True)
class Entry:
    request_id: str
    user_id: str
    model: str
    day: str
    reserved: int
    input_tokens: int | None
    output_tokens: int | None
    amount: int | None


def _utc_day() -> date:
    return datetime.now(UTC).date()


def _validate(value: int) -> None:
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("expected a nonnegative SQLite integer")


def _spent(db: sqlite3.Connection, user_id: str, day: str) -> int:
    row = db.execute(
        """SELECT COALESCE(SUM(COALESCE(amount, reserved)), 0)
           FROM usage WHERE user_id = ? AND day = ?""",
        (user_id, day),
    ).fetchone()
    return int(row[0])


@dataclass(frozen=True)
class MinuteUsage:
    requests: int
    tokens: int
    request_limit: int
    token_limit: int
    resets_at: int


def _counts(db: sqlite3.Connection, user_id: str, minute: int) -> tuple[int, int]:
    count, tokens = db.execute(
        "SELECT count(*), COALESCE(sum(tokens),0) FROM admissions WHERE minute=? AND user_id=?",
        (minute, user_id),
    ).fetchone()
    return count, tokens


class Ledger:
    def __init__(
        self,
        path: str | Path,
        daily_limit: int,
        *,
        requests_per_minute: int = 60,
        tokens_per_minute: int = 100_000,
        clock: Callable[[], float] = time.time,
        today: Callable[[], date] = _utc_day,
    ) -> None:
        _validate(daily_limit)
        _validate(requests_per_minute)
        _validate(tokens_per_minute)
        self._requests = requests_per_minute
        self._tokens = tokens_per_minute
        self._clock = clock
        if str(path) in ("", ":memory:"):
            raise ValueError("a persistent database path is required")
        self._path = Path(path).absolute()
        self._limit = daily_limit
        self._today = today
        with closing(sqlite3.connect(self._path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS admissions (
                    request_id TEXT PRIMARY KEY NOT NULL,
                    user_id TEXT NOT NULL,
                    minute INTEGER NOT NULL,
                    tokens INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS admissions_window ON admissions(minute,user_id);
                CREATE TABLE IF NOT EXISTS usage (
                    request_id TEXT PRIMARY KEY NOT NULL,
                    user_id TEXT NOT NULL,
                    model TEXT NOT NULL,
                    day TEXT NOT NULL,
                    reserved INTEGER NOT NULL CHECK(reserved > 0),
                    input_tokens INTEGER CHECK(input_tokens >= 0),
                    output_tokens INTEGER CHECK(output_tokens >= 0),
                    amount INTEGER CHECK(amount >= 0)
                );
                CREATE INDEX IF NOT EXISTS usage_user_day ON usage(user_id, day);
            """)

    def usage(self, user_id: str) -> MinuteUsage:
        with closing(sqlite3.connect(self._path)) as db:
            minute = int(self._clock()) // 60
            count, tokens = _counts(db, user_id, minute)
            return MinuteUsage(
                count, tokens, self._requests, self._tokens, (minute + 1) * 60
            )

    def reserve(
        self, user_id: str, request_id: str, model: str, amount: int, tokens: int = 0
    ) -> None:
        """Commit before dispatch. Never release a hold on an ambiguous failure."""
        _validate(amount)
        _validate(tokens)
        if amount == 0 or not all(s.strip() for s in (user_id, request_id, model)):
            raise ValueError("positive amount and nonempty identifiers required")
        with closing(sqlite3.connect(self._path)) as db, db:
            # Serialize admission across threads and processes before reading spend.
            db.execute("BEGIN IMMEDIATE")
            day = self._today().isoformat()
            if db.execute(
                "SELECT 1 FROM usage WHERE request_id = ?", (request_id,)
            ).fetchone():
                raise DuplicateRequest
            if _spent(db, user_id, day) + amount > self._limit:
                rejections.labels("daily_nanos").inc()
                raise BudgetExceeded
            now = int(self._clock())
            minute, elapsed = divmod(now, 60)
            db.execute("DELETE FROM admissions WHERE minute < ?", (minute,))
            count, used = _counts(db, user_id, minute)
            if count >= self._requests:
                rejections.labels("requests_per_minute").inc()
                raise BudgetExceeded("requests_per_minute", 60 - elapsed)
            if used + tokens > self._tokens:
                rejections.labels("tokens_per_minute").inc()
                raise BudgetExceeded("tokens_per_minute", 60 - elapsed)
            db.execute(
                "INSERT INTO admissions VALUES (?,?,?,?)",
                (request_id, user_id, minute, tokens),
            )
            db.execute(
                """INSERT INTO usage (request_id, user_id, model, day, reserved)
                   VALUES (?, ?, ?, ?, ?)""",
                (request_id, user_id, model, day, amount),
            )

    def settle(
        self, request_id: str, input_tokens: int, output_tokens: int, amount: int
    ) -> None:
        """Record observed spend on the reservation day, even for overruns."""
        values = (input_tokens, output_tokens, amount)
        for value in values:
            _validate(value)
        with closing(sqlite3.connect(self._path)) as db, db:
            updated = db.execute(
                """UPDATE usage SET input_tokens = ?, output_tokens = ?, amount = ?
                   WHERE request_id = ? AND amount IS NULL""",
                (*values, request_id),
            )
            if updated.rowcount:
                # Audio is metered in seconds/characters, never text tokens.
                db.execute(
                    "UPDATE admissions SET tokens=? WHERE request_id=? AND tokens>0",
                    (input_tokens + output_tokens, request_id),
                )
            else:
                row = db.execute(
                    """SELECT input_tokens, output_tokens, amount FROM usage
                       WHERE request_id = ?""",
                    (request_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(request_id)
                if row != values:
                    raise ValueError("conflicting settlement")

    def spent(self, user_id: str) -> int:
        """Today's spend including pending reservations."""
        with closing(sqlite3.connect(self._path)) as db:
            return _spent(db, user_id, self._today().isoformat())

    def entry(self, request_id: str) -> Entry:
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute(
                """SELECT request_id, user_id, model, day, reserved,
                          input_tokens, output_tokens, amount
                   FROM usage WHERE request_id = ?""",
                (request_id,),
            ).fetchone()
            if row is None:
                raise KeyError(request_id)
            return Entry(*row)

    @contextmanager
    def slot(self, user: str, limit: int) -> Iterator[None]:
        # Kernel releases locks even on worker death. Never unlink active lock files.
        prefix = self._path.name + "." + hashlib.sha256(user.encode()).hexdigest()
        for i in range(limit):
            with self._path.with_name(f"{prefix}.{i}.lock").open("a") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield
                return
        rejections.labels("concurrency").inc()
        raise Busy


class Busy(BudgetExceeded):
    def __init__(self) -> None:
        super().__init__("concurrency", 1)
