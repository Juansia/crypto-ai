from copy import deepcopy
import json
from pathlib import Path

import pytest

from app.engines.paper import debate_plan
from experiments import debate_outcomes as outcomes


def archive():
    daily = {"entry": 100, "stop_loss": 90, "take_profit": 115}
    record = {"id": 1, "mode": "debate", "model": "model", "snapshot": "2026-01-01T23:55:00Z",
              "created_at": "2026-01-02T00:02:00Z", "daily": daily, "decision": "reduce", "paper_plan": None}
    first = outcomes.millis("2026-01-03T00:00:00Z")
    candles = [{"t": first + i * outcomes.DAY, "s": "ETH", "i": "1d", "o": 100, "l": 96, "h": 109, "c": 106}
               for i in range(-1, 7)]
    return {"schema": 1, "symbol": "ETH", "collected_at": "2026-01-10T00:00:00Z",
            "candle_source": "fixture", "candles": candles, "records": [record]}


def test_trading_begins_after_completion_and_expires_at_seventh_close():
    data = archive()
    data["candles"][0].update(o=120, h=200)  # snapshot day + 1, before the first eligible open
    row = outcomes.evaluate(data, fee_bps=0)["records"][0]
    actual = row["decision_result"]
    assert row["entry_date_utc"] == "2026-01-03"
    assert actual["exit_day"] == 7 and actual["exit"] == "horizon"
    assert actual["return_pct"] == pytest.approx(0.3)
    assert row["always_approve"]["return_pct"] == pytest.approx(0.6)


def test_gap_at_entry_ambiguity_and_exit_gap():
    data = archive()
    bar = data["candles"][1]
    bar.update(o=89, l=80, h=120)
    replay = outcomes.evaluate(data)
    assert replay["records"][0]["decision_result"]["exit"] == "gap_no_entry"
    group = replay["groups"][0]
    assert group["accepted_plans"] == group["gap_no_entry"] == 1
    assert group["cash_plans"] == group["filled_entries"] == 0
    bar.update(o=100)
    assert outcomes.evaluate(data)["records"][0]["decision_result"]["exit_price"] == 90
    bar.update(h=111, l=91)
    data["candles"][2].update(o=80, l=75, h=120)
    assert outcomes.evaluate(data)["records"][0]["decision_result"]["exit_price"] == 80


def test_partial_or_missing_windows_are_excluded_and_candles_must_match_asset():
    data = archive()
    data["collected_at"] = "2026-01-09T23:59:00Z"
    replay = outcomes.evaluate(data)
    assert replay["included"] == 0
    assert replay["excluded_by_reason"] == {"missing or unfinished seven-day candle window":1}
    data["collected_at"] = "2026-01-15T00:00:00Z"
    data["candles"].pop(4)
    assert outcomes.evaluate(data)["included"] == 0
    data["candles"][0]["s"] = "SOL"
    with pytest.raises(ValueError, match="symbol"):
        outcomes.evaluate(data)


def test_equal_dates_and_common_snapshots_and_stored_plan():
    data = archive()
    record = data["records"][0]
    record["mode"] = "paper"
    record["decision"] = "reject"
    record["paper_plan"] = debate_plan(record["daily"], "reject")
    clone = deepcopy(record)
    clone["id"] = 2
    data["records"].append(clone)
    result = outcomes.evaluate(data, fee_bps=5)
    assert result["groups"][0]["entry_dates"] == result["groups"][0]["fact_timestamps"] == 1
    assert result["candidates"] == result["included"] == result["groups"][0]["cash_plans"] == 2
    assert result["groups"][0]["accepted_fraction"] == result["groups"][0]["filled_entries"] == 0
    assert result["groups"][0]["cash_return_pct_equal_entry_dates"] == 0
    assert result["groups"][0]["mean_delta_vs_cash_pp_equal_entry_dates"] == 0
    row = result["records"][0]
    assert row["plan_source"] == "stored paper plan"
    assert row["decision_result"]["return_pct"] == 0
    assert row["delta_pp"] == pytest.approx(-10 * (106 * .9995 / (100 * 1.0005) - 1))


def test_legacy_trial_lacks_decision_times_and_levels_for_replay():
    trial = Path(outcomes.__file__).parent / "results" / "debate_trial.json"
    if not trial.is_file():
        pytest.skip("Requires the private legacy debate trial")
    with pytest.raises(ValueError, match="decision times and levels"):
        outcomes.evaluate(json.loads(trial.read_text(encoding="utf-8")))


def test_profiles_and_context_formats_are_separate_for_outcome_comparisons():
    data = archive()
    legacy = data["records"][0]
    data["records"].extend([
        {**legacy, "id": 2, "debate_profile": "baseline", "context_format": "original"},
        {**legacy, "id": 3, "debate_profile": "combined", "context_format": "compact"},
        {**legacy, "id": 4, "debate_profile": "combined", "context_format": "llmlingua2"},
        {**legacy, "id": 5, "debate_profile": "compact", "context_format": "compact"},
    ])
    groups = outcomes.evaluate(data)["groups"]
    assert {(g["debate_profile"], g["context_format"]): g["notes"] for g in groups} == {
        ("baseline", "original"): 2, ("combined", "compact"): 1, ("combined", "llmlingua2"): 1,
        ("compact", "compact"): 1}
