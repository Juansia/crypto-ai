"""Deterministic technical indicators and volatility-aware trade levels.

Every function takes candles oldest-first. `analyze` expects a DataFrame with
float columns: open, high, low, close, volume. No network, no LLM.
"""
import pandas as pd

RSI_PERIOD = 14
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
ATR_PERIOD = 14
SR_LOOKBACK = 30  # candles used for support / resistance

# Long-setup trade levels, as multiples of ATR away from the last close.
# These are design choices, not market facts: change them here.
STOP_ATR = 2.0
TARGET_ATR = 3.0


def _wilder(values: pd.Series, period: int) -> pd.Series:
    """Wilder's smoothing: SMA of the first `period` values, then prev + (x - prev) / period."""
    out = pd.Series(float("nan"), index=values.index)
    v = values.dropna()
    if len(v) < period:
        return out
    prev = v.iloc[:period].mean()
    out[v.index[period - 1]] = prev
    for i in range(period, len(v)):
        prev += (v.iloc[i] - prev) / period
        out[v.index[i]] = prev
    return out


def rsi(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0), period)
    loss = _wilder(-delta.clip(upper=0), period)
    # loss == 0 gives rs = inf and RSI = 100, which is the correct limit.
    return 100 - 100 / (1 + gain / loss)


def macd(close: pd.Series) -> pd.DataFrame:
    fast = close.ewm(span=MACD_FAST, adjust=False).mean()
    slow = close.ewm(span=MACD_SLOW, adjust=False).mean()
    line = fast - slow
    signal = line.ewm(span=MACD_SIGNAL, adjust=False).mean()
    return pd.DataFrame({"macd": line, "signal": signal, "hist": line - signal})


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = ATR_PERIOD) -> pd.Series:
    prev_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    return _wilder(true_range, period)


def _last(series: pd.Series):
    """Last value as a float, or None when there is not enough history."""
    value = series.iloc[-1]
    return None if pd.isna(value) else float(value)


def analyze(candles: pd.DataFrame) -> dict:
    """Indicator snapshot for the latest candle. Values are None when history is too short."""
    close = candles["close"]
    price = float(close.iloc[-1])
    m = macd(close).iloc[-1]
    atr_now = _last(atr(candles["high"], candles["low"], close))
    rsi_now = _last(rsi(close))
    sma = {n: _last(close.rolling(n).mean()) for n in (20, 50, 200)}

    trend = None
    if sma[50] is not None and sma[200] is not None:
        if price > sma[50] > sma[200]:
            trend = "up"
        elif price < sma[50] < sma[200]:
            trend = "down"
        else:
            trend = "mixed"

    rsi_state = None
    if rsi_now is not None:
        rsi_state = "overbought" if rsi_now > 70 else "oversold" if rsi_now < 30 else "neutral"

    return {
        "close": price,
        "sma_20": sma[20],
        "sma_50": sma[50],
        "sma_200": sma[200],
        "rsi_14": rsi_now,
        "macd": float(m["macd"]),
        "macd_signal": float(m["signal"]),
        "macd_hist": float(m["hist"]),
        "atr_14": atr_now,
        "atr_pct": None if atr_now is None else atr_now / price * 100,
        "support": float(candles["low"].tail(SR_LOOKBACK).min()),
        "resistance": float(candles["high"].tail(SR_LOOKBACK).max()),
        "entry": price,
        "stop_loss": None if atr_now is None else price - STOP_ATR * atr_now,
        "take_profit": None if atr_now is None else price + TARGET_ATR * atr_now,
        "trend": trend,
        "rsi_state": rsi_state,
        "macd_state": "bullish" if m["hist"] > 0 else "bearish",
    }
