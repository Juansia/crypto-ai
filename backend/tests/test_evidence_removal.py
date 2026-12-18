"""Offline RQ3 evidence availability experiments on frozen paper decisions."""
from copy import deepcopy

import pytest

from app import entry
from app.stage_c_evidence import BOOK, SCHEMA, canonical, digest
from experiments import stage_c_policy_replay as replay
from test_price_zones import risk_inputs


def packet(stamp="2026-12-15T08:00:00Z"):
    market, cases, wallets = risk_inputs()
    for case in cases:
        case["asset_contract"] = case["provenance"]["contract_or_mint"] = entry.ROUTES["ETH"][2]
    return dict(symbol="ETH", snapshot_time=stamp, policy_version="risk_v4", schema_version=SCHEMA,
                codebook_version=BOOK, market=market, cases=cases, wallets=wallets)


def test_single_and_group_removals_are_paired_and_independent():
    source = packet()
    before = deepcopy(source)
    report = replay.removal_report([source])
    row, = report["rows"]
    assert row["input_hash"] == digest(before)
    assert (row["baseline"]["decision"], row["baseline"]["score"]) == ("ENTER", 80)
    assert len(row["variants"]) == len({v["masked_hash"] for v in row["variants"]}) == 17
    for v in row["variants"]:
        assert v["decision"] == "WAIT" and v["score"] is None
        assert v["missing_requirements"] and not v["blocking_reasons"]
        targets = v["removed"]
        if v["family"] == "market":
            assert v["market_points"] is None
            assert set(targets) <= {"zones", "atr_14", "sma_20", "entry"}
        else:
            assert v["market_points"] == 50
        assert v["usable_wallets"] == 5 - (len(targets) if v["family"] == "wallet" else 0)
        assert v["reviewed_cases"] == 5 - (len(targets) if v["family"] == "review" else 0)
    for family, count in (("review", 5), ("wallet", 5), ("market", 4)):
        summary = report["summary"][family]
        assert summary["single"]["baseline_scored"] == dict(
            pairs=count, enter_to_wait=count, wait_to_enter=0, newly_withheld=count, newly_scored=0)
        assert summary["all_available"]["baseline_scored"]["pairs"] == 1
    assert source == before
    assert replay.removal_report([source]) == report
    assert len(replay.sensitivity(source)["variants"]) == 9


def test_invalid_or_previously_missing_evidence_never_counts_as_removed():
    source = packet()
    source["wallets"].reverse()  # Identity, never row order, determines linkage.
    source["wallets"][0]["account"] = "other"
    source["wallets"][1]["health_factor"] = None
    source["wallets"].append(deepcopy(source["wallets"][2]))
    for case in source["cases"]:
        case["review_final"] = False
    inputs = source["market"]["market_grade"]["inputs"]
    inputs.update(zones=None, atr_14=-1)
    report = replay.removal_report([source, packet("2026-12-18T08:00:00Z")])
    first = report["rows"][0]
    assert first["unavailable"] == {"wallet": ["2", "3", "4"], "review": list("01234"),
                                    "market": ["atr_14", "zones"]}
    assert report["baseline_withheld"] == 1
    assert not any(v["family"] == "review" for v in first["variants"])
    assert report["summary"]["review"]["all_available"]["baseline_withheld"]["pairs"] == 0
    wallet = report["summary"]["wallet"]["single"]
    assert wallet["baseline_scored"]["pairs"] == 5
    assert wallet["baseline_withheld"] == dict(
        pairs=2, enter_to_wait=0, wait_to_enter=0, newly_withheld=0, newly_scored=0)
    assert all(v["decision"] == "WAIT" and v["score"] is None for v in first["variants"])


def test_adverse_evidence_removable_without_authorizing_entry_or_erasing_other_vetoes():
    source = packet()
    for risk in source["wallets"]:
        risk.update(debt_free=True, level="none", health_factor=None)
    source["wallets"][0].update(level="high", debt_free=False, health_factor=1.01)
    source["cases"][0]["provenance"]["trace"]["liquidations"] = [42]
    source["cases"][1]["review_label"] = "UNRESOLVED_RISK"
    report = replay.removal_report([source])
    row, = report["rows"]
    assert row["baseline"]["score"] >= 80 and row["baseline"]["decision"] == "WAIT"
    assert row["unavailable"] == {"wallet": [], "review": [], "market": []}
    assert all(v["score"] is None and v["decision"] == "WAIT" for v in row["variants"])
    assert all(any("Liquidation" in msg for msg in v["blocking_reasons"]) for v in row["variants"])
    wallet = report["summary"]["wallet"]["single"]["baseline_scored"]
    assert wallet["newly_withheld"] == 5 and wallet["enter_to_wait"] == wallet["wait_to_enter"] == 0


def test_one_case_per_asset_time_and_frozen_identity_checks():
    with pytest.raises(ValueError, match="distinct asset"):
        replay.removal_report([packet(), packet("2026-12-15T16:00:00+08:00")])
    with pytest.raises(ValueError, match="risk_v4"):
        replay.evidence_removal(dict(packet(), policy_version="pilot_v1"))
    with pytest.raises(ValueError, match="frozen asset"):
        replay.evidence_removal(dict(packet(), symbol="SOL"))
    source = packet()
    source["cases"][0]["case_id"] = "1"
    with pytest.raises(ValueError, match="distinct linked"):
        replay.evidence_removal(source)


def test_cli_does_not_overwrite_an_earlier_run(tmp_path):
    inputs = [tmp_path / "first.json", tmp_path / "second.json"]
    output = tmp_path / "summary.json"
    for path, day in zip(inputs, [15, 18]):
        path.write_text(canonical(packet(f"2026-12-{day}T08:00:00Z")), encoding="utf-8")
    command = ["remove-evidence", *map(str, inputs), str(output)]
    replay.main(command)
    replay.main(command)
    original = replay.load(output)
    assert original["observations"] == 2
    inputs[0].write_text(canonical(packet("2026-12-22T08:00:00Z")), encoding="utf-8")
    with pytest.raises(ValueError, match="Different frozen content"):
        replay.main(command)
    assert replay.load(output) == original
