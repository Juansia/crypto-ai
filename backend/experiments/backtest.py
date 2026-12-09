"""Experiment 3: 30-day paper-trading backtest against buy-and-hold.

Run from the backend folder:  python -m experiments.backtest
Uses live Hyperliquid daily candles. No database and no model requests.
"""
import asyncio
import json
from pathlib import Path

import httpx
import pandas as pd

from app import sources
from app.engines import paper

SYMBOLS = ("ETH", "SOL", "HYPE")
DAYS = 30
RESULTS = Path(__file__).parent / "results"


def run(candles: pd.DataFrame) -> dict:
    """Strategy (20% position cap) and buy-and-hold (fully invested) over the same window."""
    strategy = paper.simulate(candles, DAYS)
    hold = paper.simulate(candles, DAYS, entry=paper.hold_entry, max_position=1.0)
    return {
        "window": [strategy["equity"].index[0], strategy["equity"].index[-1]],
        "strategy": paper.metrics(strategy["equity"], hold["equity"]),
        "buy_and_hold": paper.metrics(hold["equity"], hold["equity"]),
        "trades": strategy["trades"],
        "equity": {"strategy": strategy["equity"].to_dict(), "buy_and_hold": hold["equity"].to_dict()},
    }


async def main():
    results = {}
    async with httpx.AsyncClient(timeout=30) as http:
        for symbol in SYMBOLS:
            candles = pd.DataFrame(await sources.candles(http, symbol, "1d", 400)).iloc[:-1]  # drop the forming candle
            candles.index = pd.to_datetime(candles["t"], unit="ms").dt.strftime("%Y-%m-%d")
            results[symbol] = run(candles)

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "backtest.json").write_text(json.dumps(results, indent=1))
    table = pd.DataFrame({(symbol, name): result[name] for symbol, result in results.items()
                          for name in ("strategy", "buy_and_hold")}).T
    table["trades"] = [len(results[symbol]["trades"]) if name == "strategy" else 1 for symbol, name in table.index]
    window = results[SYMBOLS[0]]["window"]
    print(f"{DAYS}-day backtest, {window[0]} to {window[1]}, start {paper.START_CASH:,.0f} USD\n")
    print(table.to_string(float_format=lambda value: f"{value:.2f}", na_rep="n/a"))
    print(f"\nSaved to {RESULTS / 'backtest.json'}")


if __name__ == "__main__":
    asyncio.run(main())
