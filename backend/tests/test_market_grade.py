from itertools import product

import pytest

from app import entry, market_grade as g


def inputs(stances=("bullish", "neutral", "bullish", "neutral"), sma=100):
    return dict(stances=dict(zip(g.ROLES, stances)), entry=100, sma_20=sma, atr_14=5)


def test_every_integer_is_reachable_and_trend_is_monotone():
    seen = set()
    for verdict in g.MANAGER:
        for views in product(g.STANCE, repeat=4):
            grades = [g.grade(verdict, inputs(views, sma)) for sma in range(115, 84, -1)]
            scores = [item["points"] for item in grades]
            assert scores == sorted(scores)
            assert all(sum(item["components"].values()) == item["points"] for item in grades)
            seen.update(scores)
    assert seen == set(range(1, 51))


def decide(verdict, data, reviews=5):
    cases = [dict(case_id=i, account=str(i), pre_state_exact=True, review_final=i < reviews) for i in range(5)]
    risks = [dict(case_id=i, account=str(i), usable=True, level="low") for i in range(5)]
    market = dict(trade_decision=verdict, levels=dict(reference_entry=100, stop_loss=90, take_profit=115),
                  market_grade=dict(inputs=data, points=999))
    return entry.decision(market, cases, risks, g.VERSION)


def test_recompute_and_threshold():
    r = decide("approve", inputs(), 3)
    assert (r["market_points"], r["score"], r["decision"]) == (40, 82, "ENTER")
    assert decide("approve", inputs(sma=103), 3)["score"] == 80
    assert decide("approve", inputs(sma=103), 3)["decision"] == "ENTER"
    assert decide("approve", inputs(sma=105), 3)["decision"] == "WAIT"
    incomplete = decide("approve", inputs(), 0)
    assert incomplete["market_points"] == 40 and incomplete["score"] is None


def test_rejection_is_binding_even_at_threshold():
    r = decide("reject", inputs(("bullish",)*4, 90))
    assert r["score"] == 80 and r["decision"] == "WAIT" and r["blocking_reasons"]


@pytest.mark.parametrize("bad", [dict(atr_14=0), dict(sma_20=float("nan")), dict(entry=None), dict(stances={})])
def test_missing_is_withheld(bad):
    r = decide("approve", {**inputs(), **bad})
    assert r["market_points"] is None and r["score"] is None and r["decision"] == "WAIT"
