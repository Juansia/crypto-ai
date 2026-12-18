"""Grounding, held-out reviewer labels and matched experimental inputs."""
import json

import pytest

from app import entry
from app.engines.verify import check
from app.stage_a_roles import active_role
from app.stage_a_snapshot import freeze
from experiments import annotation, debate_risk_eval as study
from test_risk_review import response, snapshot


def test_wallet_binding_and_missing_coverage():
    case = dict(case_id="case", account="owner", event_time="2026-01-01", tx_hash="tx", review_label="SECRET",
                provenance={"state_status": "exact", "pre_tx_debt": 2, "pre_tx_health_or_ltv": 0.9})
    wrong = dict(case_id="case", account="other", level="high", usable=True, recent_leverage=True)
    chain = entry.debate_inputs([case], [wrong])
    assert chain["counts"]["leverage_flags"] is None
    assert chain["counts"]["distress_cases"] == 1
    assert "SECRET" not in json.dumps(chain)
    chain = entry.debate_inputs([case], [{**wrong, "account": "owner"}])
    facts = {"lending": chain["counts"]}
    for text, paths in [("High-risk wallets: 2", ["lending.high_risk_wallets"]),
                        ("1 high-risk wallet", ["lending.usable_wallets"]),
                        ("high-risk wallets: 1%", ["lending.high_risk_wallets"])]:
        assert check(text, [1, 2], evidence=facts, cited_paths=paths)[1]
    assert not check("High-risk wallets: 1", [1], evidence=facts, cited_paths=["lending.high_risk_wallets"])[1]


@pytest.mark.anyio
async def test_blinded_round_and_four_arms(tmp_path):
    snap = snapshot()
    snap["lending"] = {"linked_cases": 1, "high_risk_wallets": 1, "usable_wallets": 1}
    snap["stage_a"] = {**freeze(snap), "lending_sources": {"counts": snap["lending"], "sources": []}}
    root, run = tmp_path / "round", tmp_path / "run"
    study.prepare(root, [snap])
    async def chat(system, user, required):
        _, record, _ = active_role.get()
        stage = record["stage"]
        note = response(stage)
        if "disagreement" not in required and stage == "risk_manager":
            note.pop("disagreement")
            note.pop("reconsider_if")
        facts = json.JSONDecoder().raw_decode(user.split("FACTS:\n", 1)[1])[0]
        if "lending" in facts and (stage.startswith("review_") or stage == "risk_manager"):
            note["claims"].append({"claim_text": "High-risk wallets: 1.", "snapshot_field_paths": ["lending.high_risk_wallets"],
                                   "cited_values": ["1"], "unit_or_window": "count"})
        assert "lending_sources" not in user
        return note
    await study.predict(root, run, chat=chat)
    result = study.report(root, run)
    assert result["accuracy"] == result["macro_f1"] == result["paired_differences"] == {}
    assert result["paired"] == 0 and result["completed"] == dict.fromkeys(study.ARMS, 1)
    db = root / "round.sqlite3"
    inputs = annotation.frozen_inputs(db)
    cid = inputs[0][0]["id"]
    for role in annotation.REVIEWERS:
        annotation.import_submission(role, role, {cid: {"label": "reduce", "evidence": "fixture"}}, *inputs, path=db)
    result = study.report(root, run)
    assert result["paired"] == 1 and result["accuracy"] == {
        "rules": 0, "single_fused": 1, "debate_market": 1, "debate_fused": 1}
    assert study.load(run / cid / "debate_fused/risk_manager.json")["checked_note"]["claims"][-1]["claim_text"] == "High-risk wallets: 1."
    market, fused = [run / cid / name for name in ("debate_market", "debate_fused")]
    roles = [p.name for p in market.glob("*.json") if p.name not in ("synthesis.json", "prediction.json")]
    assert len(roles) == 10
    for filename in roles:
        left, right = study.load(market / filename), study.load(fused / filename)
        assert (left["system"], left["temperature"]) == (right["system"], right["temperature"])
        assert '"lending":' not in left["user"]
        assert '"lending":' in right["user"]


def test_paired_scores_separate_reversals_from_one_step_errors():
    rows = [{"reference": label, "predictions": {**dict.fromkeys(study.ARMS, label), "rules": prediction}}
            for label, prediction in [("approve", "reject"), ("reduce", "reject"), ("reject", "approve")]]
    result = study.paired_scores(rows)
    assert result["severe_errors"]["rules"] == 2
    assert result["macro_f1"]["rules"] == 0
    assert result["paired_differences"]["rules"]["accuracy"]["interval_95"] == [1, 1]
    assert study.paired_scores(rows[:1])["paired_differences"]["rules"]["accuracy"]["interval_95"] is None
