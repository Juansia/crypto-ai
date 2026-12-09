import math

import pandas as pd
import pytest

from app.engines import paper, technical


def candles(closes, lows=None, highs=None, opens=None):
    close = pd.Series(closes, dtype=float)
    return pd.DataFrame({"open": close if opens is None else opens, "high": close if highs is None else highs,
                         "low": close if lows is None else lows, "close": close, "volume": 1.0})


def once(stop, target):
    """An entry rule that buys on the first day only."""
    return lambda history: (stop, target) if len(history) == 1 else None


def test_debate_plan_limits_reference_risk_and_halves_capped_or_uncapped_size():
    for stop, allocation in [(99, 20), (90, 10)]:
        daily = {"entry": 100, "stop_loss": stop, "take_profit": 120}
        approved = paper.debate_plan(daily, "approve")
        reduced = paper.debate_plan(daily, "reduce")
        assert approved["allocation_pct"] == pytest.approx(allocation)
        assert reduced["allocation_pct"] == pytest.approx(allocation / 2)
        assert approved["stop_risk_pct"] == pytest.approx(allocation * (100 - stop) / 100)
        assert paper.debate_plan(daily, "reject")["allocation_pct"] == 0


@pytest.mark.parametrize("stop", [None, -2, 100, 110, math.nan, math.inf])
def test_debate_plan_requires_a_valid_bracket(stop):
    plan = paper.debate_plan({"entry": 100, "stop_loss": stop, "take_profit": 120}, "approve")
    assert plan["status"] == "unavailable" and plan["allocation_pct"] == 0


def test_buy_and_hold_matches_hand_calculation():
    # 10,000 buys 100 units at 100; they are worth 11,000 at 110 and 12,100 at 121.
    result = paper.simulate(candles([100, 110, 121]), days=2, entry=paper.hold_entry, max_position=1.0)
    assert list(result["equity"]) == pytest.approx([10_000, 11_000, 12_100])
    assert result["trades"] == [{"entry_day": 0, "entry": 100.0, "stop": -math.inf, "target": math.inf}]


def test_position_is_capped_at_20_percent_of_equity():
    # 2,000 buys 20 units; 8,000 stays in cash. 8,000 + 20 x 121 = 10,420.
    result = paper.simulate(candles([100, 110, 121]), days=2, entry=paper.hold_entry)
    assert list(result["equity"]) == pytest.approx([10_000, 10_200, 10_420])


def test_only_the_last_days_are_traded():
    result = paper.simulate(candles([50, 100, 110, 121]), days=2, entry=paper.hold_entry, max_position=1.0)
    assert list(result["equity"]) == pytest.approx([10_000, 11_000, 12_100])
    assert list(result["equity"].index) == [1, 2, 3]


def test_stop_loss_closes_the_position():
    # 20 units bought at 100 are sold at the stop of 95: 8,000 + 1,900. Later prices no longer matter.
    result = paper.simulate(candles([100, 96, 80], lows=[100, 94, 80]), days=2, entry=once(95, 130))
    assert list(result["equity"]) == pytest.approx([10_000, 9_900, 9_900])
    assert result["trades"][0] | {"exit_day": 1, "exit": 95.0} == result["trades"][0]


def test_take_profit_closes_the_position():
    # 20 units sold at the target of 130: 8,000 + 2,600.
    result = paper.simulate(candles([100, 125, 90], highs=[100, 131, 90]), days=2, entry=once(95, 130))
    assert list(result["equity"]) == pytest.approx([10_000, 10_600, 10_600])


def test_stop_wins_when_one_candle_touches_both_levels():
    result = paper.simulate(candles([100, 100], lows=[100, 94], highs=[100, 131]), days=1, entry=once(95, 130))
    assert result["trades"][0]["exit"] == 95.0


def test_gap_below_the_stop_fills_at_the_open():
    result = paper.simulate(candles([100, 90], lows=[100, 88], opens=[100, 91]), days=1, entry=once(95, 130))
    assert result["trades"][0]["exit"] == 91.0


def test_engine_entry_follows_the_technical_snapshot():
    history = candles([100 + 0.05 * i + 4 * math.sin(i / 4) for i in range(52)])
    snapshot = technical.analyze(history)
    assert (snapshot["macd_state"], snapshot["rsi_state"]) == ("bullish", "neutral")
    assert paper.engine_entry(history) == (snapshot["stop_loss"], snapshot["take_profit"])
    assert paper.engine_entry(history.iloc[:50]) is None                                    # MACD still bearish
    assert paper.engine_entry(candles([100.0 + i for i in range(60)])) is None              # RSI overbought


def test_metrics_match_hand_calculation():
    equity = pd.Series([100, 110, 99, 108.9])            # daily returns +10%, -10%, +10%
    mean, spread = 0.1 / 3, math.sqrt(0.04 / 3)          # sample deviation: sqrt(sum((r - mean)^2) / 2)
    result = paper.metrics(equity, equity)
    assert result["return_pct"] == pytest.approx(8.9)
    assert result["volatility_pct"] == pytest.approx(spread * math.sqrt(365) * 100)
    assert result["sharpe"] == pytest.approx(mean / spread * math.sqrt(365))
    assert result["sharpe"] == pytest.approx(5.515, abs=0.001)
    assert result["beta"] == pytest.approx(1.0)          # against itself
    assert result["max_drawdown_pct"] == pytest.approx(-10.0)   # 110 down to 99


def test_metrics_beta_scales_with_exposure():
    market = pd.Series([100, 110, 99, 108.9])
    # A 20% position that is never rebalanced: 80 cash + 0.2 units.
    result = paper.metrics(80 + 0.2 * market, market)
    assert 0.19 < result["beta"] < 0.21


def test_metrics_without_trades_have_no_sharpe():
    result = paper.metrics(pd.Series([100.0, 100.0, 100.0]), pd.Series([100, 110, 99]))
    assert result["sharpe"] is None
    assert result["return_pct"] == 0
