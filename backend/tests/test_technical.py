import pandas as pd
import pytest

from app.engines import technical

# Closing prices from the widely used 14-day RSI worked example.
RSI_CLOSES = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
              45.89, 46.03, 45.61, 46.28, 46.28, 46.00]


def candles(closes, spread=1.0):
    close = pd.Series(closes, dtype=float)
    return pd.DataFrame({"open": close, "high": close + spread, "low": close - spread,
                         "close": close, "volume": 1.0})


def test_rsi_matches_hand_calculation():
    # First value: plain averages of the first 14 gains and losses.
    changes = [b - a for a, b in zip(RSI_CLOSES, RSI_CLOSES[1:])]
    avg_gain = sum(c for c in changes[:14] if c > 0) / 14
    avg_loss = sum(-c for c in changes[:14] if c < 0) / 14
    first = 100 - 100 / (1 + avg_gain / avg_loss)
    # Second value: one Wilder step. The 15th change is -0.28, a loss.
    avg_gain = avg_gain * 13 / 14
    avg_loss = (avg_loss * 13 + 0.28) / 14
    second = 100 - 100 / (1 + avg_gain / avg_loss)

    result = technical.rsi(pd.Series(RSI_CLOSES))
    assert result.iloc[:14].isna().all()
    assert result.iloc[14] == pytest.approx(first)
    assert result.iloc[14] == pytest.approx(70.46, abs=0.01)
    assert result.iloc[15] == pytest.approx(second)


def test_rsi_limits():
    assert technical.rsi(pd.Series(range(1, 40), dtype=float)).iloc[-1] == 100
    assert technical.rsi(pd.Series(range(40, 1, -1), dtype=float)).iloc[-1] == 0


def test_macd_flat_series_is_zero():
    result = technical.macd(pd.Series([100.0] * 60))
    assert (result.abs() < 1e-12).all().all()


def test_macd_matches_hand_ema():
    closes = [float(x) for x in range(100, 160)]

    def ema(values, span):
        k, out = 2 / (span + 1), values[0]
        for v in values[1:]:
            out = v * k + out * (1 - k)
        return out

    expected = ema(closes, 12) - ema(closes, 26)
    assert technical.macd(pd.Series(closes))["macd"].iloc[-1] == pytest.approx(expected)


def test_atr_constant_range():
    # High-low is always 2 and closes never gap, so every true range is 2.
    df = candles([100.0] * 30)
    assert technical.atr(df["high"], df["low"], df["close"]).iloc[-1] == pytest.approx(2.0)


def test_atr_uses_previous_close_on_gap():
    high = pd.Series([11.0, 21.0])
    low = pd.Series([9.0, 19.0])
    close = pd.Series([10.0, 20.0])
    # True ranges: 2 (first candle), then max(2, |21-10|, |19-10|) = 11. Mean = 6.5.
    assert technical.atr(high, low, close, period=2).iloc[-1] == pytest.approx(6.5)


def test_analyze_levels_and_trend():
    result = technical.analyze(candles([float(x) for x in range(1, 251)]))
    assert result["close"] == 250
    assert result["sma_20"] == pytest.approx(240.5)
    assert result["sma_200"] == pytest.approx(150.5)
    assert result["atr_14"] == pytest.approx(2.0)
    assert result["stop_loss"] == pytest.approx(246.0)    # 250 - 2 * 2
    assert result["take_profit"] == pytest.approx(256.0)  # 250 + 3 * 2
    assert result["support"] == pytest.approx(220.0)      # lowest low of last 30: 221 - 1
    assert result["resistance"] == pytest.approx(251.0)
    assert result["trend"] == "up"
    assert result["rsi_state"] == "overbought"


def test_analyze_short_history_returns_none():
    result = technical.analyze(candles([100.0, 101.0, 102.0]))
    assert result["sma_200"] is None
    assert result["rsi_14"] is None
    assert result["stop_loss"] is None
    assert result["trend"] is None
