"""Episodic memory: weekly market states in Postgres with pgvector, retrieved without lookahead.

Build or refresh the table from the backend folder (live candles, no model requests):
    python -m app.memory

`retrieve` returns only weeks whose outcome was complete strictly before the moment asked
about, so a note written at time t never sees data from t or later.
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import asyncpg
import httpx
import pandas as pd

from . import config, sources
from .assets import ASSETS
from .engines import analogues

TOP = 3          # analogues given to the model
HISTORY = 3000   # days of daily candles to ask for; the source returns what it has

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS market_weeks (
    symbol TEXT NOT NULL,
    week_end TIMESTAMPTZ NOT NULL,
    outcome_end TIMESTAMPTZ NOT NULL CHECK (outcome_end > week_end),
    state JSONB NOT NULL,
    outcome JSONB NOT NULL,
    embedding vector({len(analogues.SCALES)}) NOT NULL,
    PRIMARY KEY (symbol, week_end)
)"""

# The temporal filter. The table checks outcome_end > week_end, so a row that passes lies
# wholly before $3: its state and its outcome were both known by then. No index is used,
# so the search is exact.
RETRIEVE = """
SELECT week_end, outcome FROM market_weeks
WHERE symbol = $1 AND outcome_end < $3
ORDER BY embedding <-> $2::float8[]::vector, week_end DESC
LIMIT $4"""


def _time(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


async def store(db: asyncpg.Connection, symbol: str, rows: list[dict]):
    """Replace the stored weeks of one asset with `rows` from `analogues.weekly`."""
    async with db.transaction():
        await db.execute("DELETE FROM market_weeks WHERE symbol = $1", symbol)
        await db.executemany(
            "INSERT INTO market_weeks VALUES ($1, $2, $3, $4::jsonb, $5::jsonb, $6::float8[]::vector)",
            [(symbol, _time(row["week_end"]), _time(row["outcome_end"]), json.dumps(row["state"]),
              json.dumps(row["outcome"]), analogues.vector(row["state"])) for row in rows])


async def retrieve(db, symbol: str, snapshot: dict, before: datetime, limit: int = TOP) -> list[dict]:
    """The stored weeks of `symbol` closest to a daily technical `snapshot`, all complete before `before`."""
    features = analogues.state(snapshot)
    if features is None:
        return []
    rows = await db.fetch(RETRIEVE, symbol, analogues.vector(features), before, limit)
    # An ISO week label ("2025-W10") names the week without adding day and month numbers to the gate's facts.
    return [{"week": (row["week_end"] - timedelta(days=1)).strftime("%G-W%V"), **json.loads(row["outcome"])}
            for row in rows]


async def build():
    db = await asyncpg.connect(config.DATABASE_URL)
    await db.execute(SCHEMA)
    async with httpx.AsyncClient(timeout=30) as http:
        for symbol in ASSETS:
            candles = pd.DataFrame(await sources.candles(http, symbol, "1d", HISTORY)).iloc[:-1]  # drop the forming candle
            rows = analogues.weekly(candles)
            await store(db, symbol, rows)
            print(f"{symbol}: {len(rows)} weeks, {_time(rows[0]['week_end']):%Y-%m-%d} to "
                  f"{_time(rows[-1]['week_end']):%Y-%m-%d}")
    await db.close()


if __name__ == "__main__":
    asyncio.run(build())
