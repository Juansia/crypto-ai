import pytest
from app import entry, market_grade
from app.engines import zones

H = zones.HOUR
BAND = dict(low=99, high=101, known=0)


def sample(closes, price, side="support"):
    bars = [dict(t=(i+1)*H, open=x, low=x, high=x, close=x) for i,x in enumerate(closes)]
    return {"price":price, "near":2, "bars":bars, "support":[], "resistance":[], side:[dict(BAND)]}


@pytest.mark.parametrize("prices,quote,side,state", [
    ([95]*4, 98, "resistance", "Testing resistance"),
    ([95]*4, 102, "resistance", "Above resistance, awaiting close"),
    ([105]*4, 102, "support", "Testing support"),
    ([105]*4, 98, "support", "Below support, awaiting close"),
    ([105,105,105,97], 97, "resistance", "Breakdown"),
    ([95,95,95,103], 103, "support", "Breakout"),
])
def test_position(prices, quote, side, state):
    assert zones.classify(sample(prices,quote,side)) == state


def test_confirmation_and_ceiling_priority():
    z = sample([95,95,103,104],104)
    z["bars"][-1].update(low=100,open=102)
    assert zones.classify(z) == "Breakout retest held"
    z["bars"][1]["close"] = 104
    z["bars"][0]["close"] = 104
    assert zones.classify(z) == "Support bounce"
    z["support"][0]["known"] = 4*H
    assert zones.classify(z) == "No nearby test"
    z["support"][0]["known"] = 0
    z["resistance"] = [dict(low=105,high=106,known=0)]
    assert zones.classify(z) == "Testing resistance"
    z["resistance"][0].update(low=115,high=116)
    z["price"] = 109
    assert zones.classify(z) == "Between zones"


def test_open_wick_does_not_change_swings_and_missing_hour_withholds():
    bars = [dict(t=i*H,open=100,low=99,high=101,close=100) for i in range(121)]
    bars[100]["high"] = 104
    bars[110]["high"] = 104.1
    bars[120].update(high=200,close=105)
    result = zones.build(bars, bars[:5], bars[:4], 2, 120*H+100)
    assert result["state"] == "Above resistance, awaiting close"
    assert result["resistance"][0]["high"] < 105
    assert result["bars"][-1]["t"] == 119*H
    assert "error" in zones.build(bars, bars[:5], bars[:4], 2, 123*H)


def test_former_support_becomes_resistance():
    bars = [dict(t=i*H,open=100,low=99,high=101,close=100) for i in range(121)]
    bars[95]["low"] = bars[103]["low"] = 96
    for bar in bars[114:]:
        bar.update(open=94,low=93,high=95,close=94)
    result = zones.build(bars, bars[:5], bars[:4], 2, 120*H+100)
    assert result["resistance"][0]["former"] is True


def test_grade_replays_without_trusting_display_points():
    z = sample([95,95,103,104],104)
    z["bars"][-1]["low"] = 100
    z["points"] = 0
    inputs = dict(entry=100,sma_20=90,atr_14=5,stances=dict.fromkeys(market_grade.ROLES,"bullish"),zones=z)
    market = dict(trade_decision="approve",levels=dict(reference_entry=100,stop_loss=90,take_profit=115),
                  market_grade={"inputs":inputs})
    r = entry.decision(market,[],[],"zones_v3")
    assert r["market_points"] == 50 and r["market_grade"]["components"]["zones"] == 8
    assert r["score"] is None
    inputs["zones"] = {"error":"unavailable"}
    assert entry.decision(market,[],[],"zones_v3")["market_points"] is None
    assert entry.decision(market,[],[],"graded_v2")["market_points"] == 50


def test_minimum_and_rejection():
    data = dict(entry=100,sma_20=110,atr_14=5,stances=dict.fromkeys(market_grade.ROLES,"bearish"),
                zones=sample([105,105,105,97],97,"resistance"))
    assert market_grade.grade("reject",data,"zones_v3")["points"] == 1
    r = entry.decision(dict(trade_decision="reject",market_grade={"inputs":data}),[],[],"zones_v3")
    assert r["blocking_reasons"] and r["decision"] == "WAIT"
