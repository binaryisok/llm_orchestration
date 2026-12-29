from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Barrier

import pytest

from app.ledger import BudgetExceeded, DuplicateRequest, Entry, Ledger


def test_holds_and_usage_survive_restart(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    ledger = Ledger(path, 100)
    ledger.reserve("u", "first", "route", 80)
    restored = Ledger(path, 100)
    assert restored.spent("u") == 80
    with pytest.raises(BudgetExceeded):
        restored.reserve("u", "second", "route", 21)
    with pytest.raises(KeyError):
        restored.entry("second")
    restored.settle("first", 3, 5, 23)
    ledger.reserve("u", "second", "route", 77)
    assert Ledger(path, 100).spent("u") == 100
    ledger.reserve("other", "third", "route", 100)
    assert restored.spent("other") == 100


def test_midnight_preserves_admission_day(tmp_path: Path) -> None:
    today = date(2026, 1, 31)
    ledger = Ledger(tmp_path / "ledger.db", 10, today=lambda: today)
    ledger.reserve("u", "first", "route", 10)
    today = date(2026, 2, 1)
    assert ledger.spent("u") == 0
    ledger.reserve("u", "next", "route", 10)
    ledger.settle("first", 3, 1, 6)
    assert ledger.spent("u") == 10
    assert ledger.entry("first") == Entry(
        "first", "u", "route", "2026-01-31", 10, 3, 1, 6
    )
    assert ledger.entry("next").amount is None


def test_replay_and_conflicting_settlement(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.db", 50)
    with pytest.raises(KeyError):
        ledger.settle("missing", 0, 0, 0)
    ledger.reserve("u", "id", "route", 10)
    with pytest.raises(DuplicateRequest):
        ledger.reserve("u", "id", "route", 10)
    ledger.settle("id", 0, 0, 0)
    ledger.settle("id", 0, 0, 0)
    with pytest.raises(ValueError, match="conflicting"):
        ledger.settle("id", 1, 0, 1)
    with pytest.raises(DuplicateRequest):
        ledger.reserve("other", "id", "route", 20)
    assert ledger.spent("u") == 0


def test_concurrent_admission(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    gate = Barrier(8)

    def admit(index: int) -> bool:
        ledger = Ledger(path, 100)
        gate.wait(timeout=10)
        try:
            ledger.reserve("u", str(index), "route", 30)
        except BudgetExceeded:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(admit, range(8))) == 3
    assert Ledger(path, 100).spent("u") == 90


@pytest.mark.parametrize("value", [-1, True, 2**63])
def test_invalid_values_leave_reservation_intact(tmp_path: Path, value: int) -> None:
    path = tmp_path / "ledger.db"
    with pytest.raises(ValueError):
        Ledger(path, value)
    ledger = Ledger(path, 10)
    with pytest.raises(ValueError):
        ledger.reserve("u", "id", "route", value)
    ledger.reserve("u", "id", "route", 10)
    with pytest.raises(ValueError):
        ledger.settle("id", value, 0, 0)
    with pytest.raises(ValueError):
        ledger.settle("id", 0, 0, value)
    assert ledger.spent("u") == 10


def test_overrun_blocks_further_spend(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.db", 10)
    ledger.reserve("u", "id", "route", 10)
    ledger.settle("id", 10, 1, 12)
    assert ledger.spent("u") == 12
    with pytest.raises(BudgetExceeded):
        ledger.reserve("u", "next", "route", 1)


def test_no_ephemeral_or_unattributed_reservations(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Ledger(":memory:", 10)
    ledger = Ledger(tmp_path / "ledger.db", 10)
    with pytest.raises(ValueError):
        ledger.reserve(" ", "id", "route", 10)
    with pytest.raises(ValueError):
        ledger.reserve("u", "id", "route", 0)


def test_minute_limits(tmp_path: Path) -> None:
    now = 118.9

    def replica() -> Ledger:
        return Ledger(
            tmp_path / "ledger",
            100,
            requests_per_minute=2,
            tokens_per_minute=10,
            clock=lambda: now,
        )

    first = replica()
    first.reserve("a", "1", "text", 10, 10)
    second = replica()
    with pytest.raises(BudgetExceeded) as error:
        second.reserve("a", "2", "text", 10, 1)
    assert (error.value.metric, error.value.retry_after) == ("tokens_per_minute", 2)
    first.settle("1", 2, 1, 3)
    second.reserve("a", "2", "text", 10, 7)
    with pytest.raises(BudgetExceeded, match="requests_per_minute"):
        first.reserve("a", "3", "audio", 10)
    first.reserve("b", "4", "text", 10, 10)
    now = 120
    first.reserve("a", "3", "text", 10, 10)
    assert second.spent("a") == 23
