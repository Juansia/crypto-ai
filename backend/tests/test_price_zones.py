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


def risk_inputs():
    from app import stage_c_evidence as evidence
    zones_input = sample([95, 95, 103, 104], 104)
    zones_input["bars"][-1]["low"] = 100
    inputs = dict(entry=100, sma_20=90, atr_14=5, stances=dict.fromkeys(market_grade.ROLES, "bullish"), zones=zones_input)
    market = dict(trade_decision="approve", levels=dict(reference_entry=100, stop_loss=90, take_profit=115),
                  market_grade={"inputs": inputs})
    cases, wallets = [], []
    for i in range(5):
        case = dict(case_id=str(i), account=str(i), tx_hash=str(i), event_time="2026-01-01", network="ethereum",
                    protocol="aave-v3", asset_contract="reserve", pre_state_exact=True, review_final=True,
                    review_codebook_version=evidence.BOOK, review_label="REFINANCING")
        trace = dict(tx_index=i, block_id="block", before=dict(collateral_usd=100, debt_usd=50, health_factor=1.6),
                     after=dict(collateral_usd=100, debt_usd=40, health_factor=1.8))
        case["provenance"] = evidence.provenance(case, trace)
        cases.append(case)
        wallets.append(dict(case_id=str(i), account=str(i), usable=True, level="low", health_factor=1.5))
    return market, cases, wallets


def test_variable_threshold_and_direction():
    market, cases, wallets = risk_inputs()
    def run():
        return entry.decision(market, cases, wallets, "risk_v4")
    result = run()
    assert (result["market_points"], result["wallet_points"], result["coverage_points"]) == (50, 15, 15)
    assert result["score"] == 80 and result["decision"] == "ENTER"
    trace = cases[0]["provenance"]["trace"]
    trace["before"], trace["after"] = trace["after"], trace["before"]
    assert run()["score"] == 79.6 and run()["decision"] == "WAIT"
    wallets[0].update(health_factor=1.61)
    assert run()["wallet_points"] == 15.7 and run()["decision"] == "ENTER"
    wallets[0].update(level="elevated")
    assert run()["wallet_points"] == 15


@pytest.mark.parametrize("risk", ["high", "liquidation", "UNRESOLVED_RISK", "INSUFFICIENT", "DISTRESS_LIQUIDATION", "boundary"])
def test_risk_blocks_override_high_total(risk):
    market, cases, wallets = risk_inputs()
    for wallet in wallets:
        wallet.update(level="none", debt_free=True, health_factor=None)
    trace = cases[0]["provenance"]["trace"]
    if risk == "high":
        wallets[0].update(level="high", debt_free=False, health_factor=1.05)
    elif risk == "liquidation":
        trace["liquidations"] = [0]
    elif risk == "boundary":
        trace["after"]["health_factor"] = 1
    else:
        cases[0]["review_label"] = risk
    result = entry.decision(market, cases, wallets, "risk_v4")
    assert result["score"] >= 80 and result["decision"] == "WAIT" and result["blocking_reasons"]


def test_manual_or_unmatched_evidence_withholds_total():
    market, cases, wallets = risk_inputs()
    audit = cases[0]["provenance"]
    for field, value in [("state_status", "inexact"), ("account", "other"), ("post_tx_receipt_delta_match", False)]:
        original = audit[field]
        audit[field] = value
        result = entry.decision(market, cases, wallets, "risk_v4")
        assert result["score"] is None and result["reviewed_cases"] == 4 and result["decision"] == "WAIT"
        audit[field] = original
    wallets[0]["health_factor"] = float("nan")
    assert entry.decision(market, cases, wallets, "risk_v4")["score"] is None


def test_risk_review_minimum_and_cohort():
    from experiments.stage_c_policy_replay import sensitivity
    from app import risk_grade
    market, cases, wallets = risk_inputs()
    cases[-1]["review_final"] = False
    assert entry.decision(market, cases, wallets, "risk_v4")["coverage_points"] is None
    packet = dict(market=market, cases=cases, wallets=wallets, policy_version="risk_v4", snapshot_time="t")
    variants = sensitivity(packet)["variants"]
    assert variants[0]["score"] == 77 and variants[0]["decision"] == "ENTER"
    assert variants[-1]["score"] is None
    cases[-1]["review_final"] = True
    wallets[-1]["case_id"] = "outside"
    assert entry.decision(market, cases, wallets, "risk_v4")["wallet_points"] is None
    assert risk_grade.wallet({"health_factor": 2})["points"] is None
    with pytest.raises(ValueError):
        risk_grade.decision(market, [], [], True, 0, 80)


def test_one_point_manager_sensitivity(monkeypatch):
    data = risk_inputs()
    assert entry.decision(*data, "risk_v4")["decision"] == "ENTER"
    monkeypatch.setitem(market_grade.MANAGER, "approve", 19)
    result = entry.decision(*data, "risk_v4")
    assert (result["score"], result["decision"]) == (79, "WAIT")
