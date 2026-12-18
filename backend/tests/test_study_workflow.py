"""Integration checks for evidence refresh, adjudication and exact-state evaluation."""
import json

from experiments import annotation
from experiments import intent_study as study
from test_intent_study import observation
from app.main import intent_study_results


def setup_study(tmp_path, monkeypatch):
    monkeypatch.setattr(study, "OBSERVATIONS", tmp_path / "observations.json")
    monkeypatch.setattr(study, "RESULTS", tmp_path)
    monkeypatch.setattr(annotation, "DB_PATH", tmp_path / "rounds.sqlite3")
    monkeypatch.setattr(study, "RESAMPLES", 20)
    observations = []
    for key, month, account in [("train", 3, "0xA"), ("validation", 9, "0xB"),
                                ("seen", 11, "0xa"), ("unseen", 12, "0xC"), ("legacy", 12, "0xD")]:
        stamp = int(study.datetime(2024, month, 10, tzinfo=study.timezone.utc).timestamp())
        case = observation("borrow", stamp, account=account, key=key)
        case["pre_state_status"] = "exact"
        if key == "legacy":
            case.pop("pre_state_status")
        observations.append(case)
    stored = {"tokens": {}, "observations": observations}
    study.OBSERVATIONS.write_text(json.dumps(stored))
    return stored


def test_dashboard_joins_by_target_contract_and_preserves_account(tmp_path, monkeypatch):
    stored = setup_study(tmp_path, monkeypatch)
    event = stored["observations"][0]["target"][0]
    event["token"] = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
    stored["tokens"][event["token"]] = {"symbol": "WETH", "decimals": 18}
    study.OBSERVATIONS.write_text(json.dumps(stored))
    cases = {case["id"]: case for case in intent_study_results()["cases"]}
    assert cases["train"]["markets"] == ["ETH"]
    assert cases["train"]["account"] == "0xA"
    assert cases["unseen"]["markets"] == []


def test_evaluation_uses_adjudication_and_excludes_legacy_state(tmp_path, monkeypatch, capsys):
    setup_study(tmp_path, monkeypatch)
    inputs = study.annotation_inputs()
    round_id = annotation.create_round(*inputs)["round_id"]
    for reviewer in ("A", "B"):
        for case in inputs[0]:
            label = "DELEVERAGING" if reviewer == "A" else "REFINANCING"
            annotation.save_label(reviewer, round_id, case["id"], label, "Evidence recorded", *inputs)
        annotation.submit(reviewer, round_id, *inputs, identity=reviewer)

    study.evaluate()
    report = json.loads((tmp_path / "intent_study.json").read_text())
    assert report["status"] == "BLOCKED"
    assert report["annotation"]["status"] == "ADJUDICATION"
    assert report["labelled_by_both"] == len(inputs[0])

    for case in inputs[0]:
        annotation.adjudicate(round_id, case["id"], "REFINANCING", "Review of the funding events",
                              "Reviewer C", *inputs)
    study.evaluate()
    report = json.loads((tmp_path / "intent_study.json").read_text())
    assert report["status"] == "EVALUATED"
    assert report["agreement"]["raw"] == 0
    assert report["eligible_exact_state"] == 4
    assert report["excluded_state"] == [{"id": "legacy", "state_status": "legacy"}]
    assert report["test"] == 2
    assert report["unseen_accounts"]["test"] == 1
    assert report["split_manifest"]["unseen_accounts"][0]["id"] == "unseen"
    assert all(p["reference"] == "REFINANCING" for p in report["predictions"].values())


def test_refresh_invalidates_a_round_even_if_rounded_packet_looks_the_same(tmp_path, monkeypatch):
    stored = setup_study(tmp_path, monkeypatch)
    inputs = study.annotation_inputs()
    annotation.create_round(*inputs)
    stored["observations"][0]["pre_state"]["collateral_usd"] += 0.01
    study.OBSERVATIONS.write_text(json.dumps(stored))
    changed = study.annotation_inputs()
    assert changed[0] == inputs[0]
    assert annotation.evaluation(*changed)["status"] == "STALE"


def test_packets_and_csv_support_unavailable_and_legacy_state(tmp_path, monkeypatch):
    stored = setup_study(tmp_path, monkeypatch)
    missing = stored["observations"][0]
    missing.update(pre_state=None, pre_state_status="unavailable")
    study.OBSERVATIONS.write_text(json.dumps(stored))
    packets, _, _ = study.annotation_inputs()
    assert next(p for p in packets if p["id"] == "train")["state_status"] == "unavailable"
    assert "Legacy previous-block" in next(p for p in packets if p["id"] == "legacy")["state_before"]
    study.sheet()
    assert "Pre-transaction position unavailable" in (tmp_path / "intent_labels_A.csv").read_text()


def test_archived_label_sources_keep_their_evidence_after_exact_refresh(tmp_path, monkeypatch):
    stored = setup_study(tmp_path, monkeypatch)
    case = stored["observations"][0]
    case["legacy_pre_state"] = {**case["pre_state"], "debt_usd": 30}
    case["legacy_state_is_stale"] = True
    study.OBSERVATIONS.write_text(json.dumps(stored))
    study.sheet()
    legacy = next(row for row in study.label_cases("A") if row["id"] == case["id"])
    new = next(row for row in study.annotation_inputs()[0] if row["id"] == case["id"])
    assert "debt $30," in legacy["state_before"] and legacy["state_is_stale"] == "yes"
    assert "debt $400," in new["state_before"] and new["state_is_stale"] == "no"
