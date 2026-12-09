"""Paper trading: a long-only simulator on daily candles. Nothing here places a real order.

One position at a time, sized at entry. No fees, no slippage, no short selling.
"""
import math

import pandas as pd

from . import technical

START_CASH = 10_000.0
MAX_POSITION = 0.20  # risk rule: the share of equity one position may take at entry
YEAR = 365           # crypto trades every day
STOP_RISK_BUDGET = 0.01  # fraction of hypothetical equity at the reference entry and stop
PLAN_DAYS = 7


def debate_plan(daily: dict, decision: str) -> dict:
    """Translate a gated debate decision into a reproducible, unlevered paper allocation."""
    entry, stop, target = (daily.get(k) for k in ("entry", "stop_loss", "take_profit"))
    plan = dict(version=1, timeframe="1d", horizon_days=PLAN_DAYS, allocation_pct=0.0,
                stop_risk_pct=0.0, reference_entry=None, stop_loss=None, take_profit=None)
    if not all(type(v) in (int, float) and math.isfinite(v) for v in (entry, stop, target)) or not 0 < stop < entry < target:
        return dict(plan, status="unavailable", reason="A valid daily long entry, stop and target are required.")
    plan.update(reference_entry=entry, stop_loss=stop, take_profit=target)
    if decision not in ("approve", "reduce"):
        return dict(plan, status="cash", reason="The risk manager did not approve exposure.")
    stop_distance = (entry - stop) / entry
    allocation = min(MAX_POSITION, STOP_RISK_BUDGET / stop_distance)
    if decision == "reduce":
        allocation *= 0.5
    return dict(plan, status="active", allocation_pct=100 * allocation, stop_risk_pct=100 * allocation * stop_distance,
                reason="Half of the approved size." if decision == "reduce" else "Full risk-budgeted size.")

# Entry rules take the candles up to today's close and return (stop, target) to buy, or None.


def entry_levels(snapshot: dict):
    """The terminal's long setup on a technical snapshot: MACD bullish and RSI not overbought."""
    if snapshot["macd_state"] == "bullish" and snapshot["rsi_state"] in ("neutral", "oversold"):
        return snapshot["stop_loss"], snapshot["take_profit"]
    return None


def engine_entry(history: pd.DataFrame):
    """The terminal's long setup, with the engine's ATR levels."""
    return entry_levels(technical.analyze(history))


def hold_entry(history: pd.DataFrame):
    """Buy on the first day and never sell: the buy-and-hold benchmark."""
    return -math.inf, math.inf


def simulate(candles: pd.DataFrame, days: int, entry=engine_entry, max_position: float = MAX_POSITION,
             cash: float = START_CASH) -> dict:
    """Trade the last `days` daily moves. Returns {"equity": Series of days + 1 values, "trades": list}.

    Each day an open position is closed if the candle touched its stop or target
    (the stop wins when both were touched). Then, if flat, `entry` sees the candles
    up to that day's close and may buy at that close.
    """
    first = len(candles) - days - 1
    units, stop, target, trades, equity = 0.0, None, None, [], []
    for i in range(first, len(candles)):
        day = candles.iloc[i]
        if units:
            fill = None
            if day["low"] <= stop:
                fill = min(day["open"], stop)      # a gap through the level fills at the open
            elif day["high"] >= target:
                fill = max(day["open"], target)
            if fill is not None:
                cash += units * fill
                trades[-1] |= {"exit_day": candles.index[i], "exit": float(fill)}
                units = 0.0
        if not units:
            levels = entry(candles.iloc[:i + 1])
            if levels:
                stop, target = levels
                stake = max_position * cash        # flat, so cash is the whole equity
                units = stake / day["close"]
                cash -= stake
                trades.append({"entry_day": candles.index[i], "entry": float(day["close"]),
                               "stop": stop, "target": target})
        equity.append(cash + units * day["close"])
    return {"equity": pd.Series(equity, index=candles.index[first:]), "trades": trades}


def metrics(equity: pd.Series, benchmark: pd.Series) -> dict:
    """Return and risk of an equity curve. Sharpe uses a zero risk-free rate; beta is against `benchmark`."""
    returns, market = equity.pct_change().dropna(), benchmark.pct_change().dropna()
    spread = returns.std()
    return {
        "return_pct": float(equity.iloc[-1] / equity.iloc[0] - 1) * 100,
        "volatility_pct": float(spread) * math.sqrt(YEAR) * 100,
        "sharpe": float(returns.mean() / spread) * math.sqrt(YEAR) if spread > 0 else None,  # None: never traded
        "beta": float(returns.cov(market) / market.var()),
        "max_drawdown_pct": float((equity / equity.cummax() - 1).min()) * 100,
    }
