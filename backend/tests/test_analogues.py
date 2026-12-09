"""Weekly states, their outcomes, and retrieval that cannot look ahead.

The retrieval tests use the real Postgres with pgvector and are skipped without it.
"""
import uuid

import asyncpg
import numpy as np
import pandas as pd
import pytest

from app import config, memory
from app.engines import analogues

pytestmark = pytest.mark.anyio

DAY = analogues.DAY
MONDAY = 1_704_067_200_000   # 2024-01-01 00:00 UTC
SNAPSHOT = {"close": 110.0, "sma_20": 100.0, "sma_50": 88.0, "sma_200": 55.0,
            "rsi_14": 60.0, "macd_hist": 1.1, "atr_pct": 4.0}


def candles(count: int = 330) -> pd.DataFrame:
    """A seeded random walk of daily candles starting on a Monday."""
    close = 100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0, 0.03, count)))
    return pd.DataFrame({"t": MONDAY + np.arange(count) * DAY, "open": close, "high": close * 1.02,
                         "low": close * 0.98, "close": close, "volume": 1.0})


def test_state_is_read_off_the_technical_snapshot():
    assert analogues.state(SNAPSHOT) == pytest.approx({
        "rsi_14": 60.0, "macd_hist_pct": 1.0, "atr_pct": 4.0,
        "vs_sma_20_pct": 10.0, "vs_sma_50_pct": 25.0, "vs_sma_200_pct": 100.0})
    assert analogues.vector(analogues.state(SNAPSHOT)) == pytest.approx([4.0, 1.0, 2.0, 1.25, 25 / 12, 4.0])
    assert analogues.state({**SNAPSHOT, "sma_200": None}) is None     # too little history


def test_outcome_reports_the_return_and_what_the_long_signal_hit():
    after = pd.DataFrame({"low": [99.0, 94.0, 90.0], "high": [101.0, 131.0, 140.0], "close": [100.0, 96.0, 105.0]})
    assert analogues.outcome(100.0, None, after) == {
        "next_7d_return_pct": 5.0, "long_signal": False, "signal_result": None}
    assert analogues.outcome(100.0, (95.0, 130.0), after)["signal_result"] == "stop"      # day 2 touched both
    assert analogues.outcome(100.0, (80.0, 130.0), after)["signal_result"] == "target"
    assert analogues.outcome(100.0, (80.0, 150.0), after)["signal_result"] == "neither"


def test_weeks_close_on_sunday_and_have_a_complete_outcome():
    data = candles()
    rows = analogues.weekly(data)
    assert len(rows) == 18                                             # Sundays from day 200 with 7 candles after them
    for row in rows:
        assert pd.Timestamp(row["week_end"], unit="ms").dayofweek == 0     # Monday 00:00 is Sunday's close
        assert row["outcome_end"] == row["week_end"] + analogues.HORIZON * DAY
    assert rows[0]["week_end"] >= MONDAY + 200 * DAY                   # SMA200 needs 200 candles
    assert rows[-1]["outcome_end"] <= data["t"].iloc[-1] + DAY         # nothing uses a candle that does not exist


def test_no_week_depends_on_candles_after_it():
    data = candles()
    rows = analogues.weekly(data)
    cut = rows[8]["week_end"]
    future = data.copy()
    future.loc[future["t"] >= cut, ["open", "high", "low", "close"]] *= 3     # rewrite everything from `cut` on
    again = analogues.weekly(future)

    def known(found, key):
        return [row for row in found if row[key] <= cut]

    assert len(known(rows, "week_end")) == 9
    assert [row["state"] for row in known(rows, "week_end")] == [row["state"] for row in known(again, "week_end")]
    assert known(rows, "outcome_end") == known(again, "outcome_end")   # outcomes that were complete by `cut`
    assert rows[9:] != again[9:]                                       # the rewrite does change later weeks


@pytest.fixture
async def db():
    try:
        connection = await asyncpg.connect(config.DATABASE_URL, timeout=2)
    except (OSError, asyncpg.PostgresError):
        pytest.skip("Postgres is not running")
    try:
        await connection.execute(memory.SCHEMA)
    except asyncpg.UndefinedObjectError:
        await connection.close()
        pytest.skip("pgvector is not installed")
    yield connection
    await connection.execute("DELETE FROM market_weeks WHERE symbol LIKE 'pytest-%'")
    await connection.close()


async def test_retrieval_returns_only_weeks_complete_before_the_moment_asked_about(db):
    symbol = f"pytest-{uuid.uuid4()}"
    same = analogues.state(SNAPSHOT)
    other = {**same, "rsi_14": 30.0}

    def week(n):
        return MONDAY + n * 7 * DAY

    # Six weeks. Weeks 3, 4 and 5 match the snapshot exactly; weeks 0 to 2 are far from it.
    await memory.store(db, symbol, [
        {"week_end": week(n), "outcome_end": week(n + 1), "state": same if n >= 3 else other,
         "outcome": {"next_7d_return_pct": float(n), "long_signal": False, "signal_result": None}}
        for n in range(6)])

    async def asked_at(ms):
        found = await memory.retrieve(db, symbol, SNAPSHOT, memory._time(ms))
        return [row["next_7d_return_pct"] for row in found]

    # At the instant week 4's outcome completes it is not yet history, however well it matches.
    assert await asked_at(week(5)) == [3.0, 2.0, 1.0]
    assert await asked_at(week(5) + 1) == [4.0, 3.0, 2.0]
    assert await asked_at(week(1)) == []                               # week 0's outcome is only just complete
    assert await asked_at(week(9)) == [5.0, 4.0, 3.0]

    found = await memory.retrieve(db, symbol, SNAPSHOT, memory._time(week(5)))
    assert found[0] == {"week": "2024-W03", "next_7d_return_pct": 3.0, "long_signal": False, "signal_result": None}


async def test_a_week_cannot_be_stored_with_an_outcome_that_ends_before_it(db):
    row = {"week_end": MONDAY + 7 * DAY, "outcome_end": MONDAY, "state": analogues.state(SNAPSHOT), "outcome": {}}
    with pytest.raises(asyncpg.CheckViolationError):
        await memory.store(db, f"pytest-{uuid.uuid4()}", [row])
