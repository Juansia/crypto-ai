"""Weekly market states and what followed them, for historical analogue retrieval.

A state is the technical engine's snapshot of the daily chart at a week's close (the Sunday
candle, UTC), computed from the candles up to that close and nothing later. Its outcome is
what the next HORIZON daily candles brought, and how the paper-trading long signal fared.
No network, no LLM.
"""
import pandas as pd

from . import paper, technical

HORIZON = 7        # daily candles after a week's close that make up its outcome
DAY = 86_400_000   # milliseconds

# Each feature is divided by a fixed scale so that none dominates the distance between two
# states. The scales are round design choices, not fitted to the data: a fitted scale would
# carry later data back into the comparison of earlier weeks.
SCALES = {"rsi_14": 15.0, "macd_hist_pct": 1.0, "atr_pct": 2.0,
          "vs_sma_20_pct": 8.0, "vs_sma_50_pct": 12.0, "vs_sma_200_pct": 25.0}


def state(snapshot: dict) -> dict | None:
    """The features of a `technical.analyze` snapshot, or None when history is too short for SMA200."""
    if snapshot["sma_200"] is None:
        return None
    close = snapshot["close"]
    return {
        "rsi_14": snapshot["rsi_14"],
        "macd_hist_pct": snapshot["macd_hist"] / close * 100,
        "atr_pct": snapshot["atr_pct"],
        **{f"vs_sma_{n}_pct": (close / snapshot[f"sma_{n}"] - 1) * 100 for n in (20, 50, 200)},
    }


def vector(features: dict) -> list[float]:
    return [features[name] / scale for name, scale in SCALES.items()]


def outcome(close: float, levels, after: pd.DataFrame) -> dict:
    """What the candles `after` a close brought. `levels` is the long signal's (stop, target), or None."""
    result = None
    if levels:
        stop, target = levels
        result = "neither"
        for low, high in zip(after["low"], after["high"]):
            if low <= stop:          # the stop wins a day that touched both, as in paper.simulate
                result = "stop"
                break
            if high >= target:
                result = "target"
                break
    return {"next_7d_return_pct": round((after["close"].iloc[-1] / close - 1) * 100, 2),
            "long_signal": levels is not None, "signal_result": result}


def weekly(candles: pd.DataFrame) -> list[dict]:
    """One row per week whose outcome is complete. `candles`: finished daily candles, oldest first.

    `week_end` is the close of the week's Sunday candle and `outcome_end` the close of the
    last candle its outcome used, both in milliseconds.
    """
    rows = []
    for i in range(len(candles) - HORIZON):
        opened = int(candles["t"].iloc[i])
        if pd.Timestamp(opened, unit="ms").dayofweek != 6:   # Sunday
            continue
        snapshot = technical.analyze(candles.iloc[:i + 1])   # nothing after this week's close
        features = state(snapshot)
        if features is None:
            continue
        after = candles.iloc[i + 1:i + 1 + HORIZON]
        rows.append({"week_end": opened + DAY, "outcome_end": int(after["t"].iloc[-1]) + DAY, "state": features,
                     "outcome": outcome(snapshot["close"], paper.entry_levels(snapshot), after)})
    return rows
