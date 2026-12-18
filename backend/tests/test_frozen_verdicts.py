"""End-to-end synthetic checks of final narratives, matched outcomes and replay integrity."""
import json

import pytest

from app.stage_a_artifacts import digest, write
from app.stage_a_roles import active_role
from app.stage_a_snapshot import freeze
from experiments import claim_comparison, debate_risk_eval as study
from test_risk_review import snapshot
from test_scheduled_replay import fixture_chat


async def run_fixture(tmp_path, *, invalid=False, chat=fixture_chat):
    root, run = tmp_path / "round", tmp_path / "run"
    data = snapshot()
    if invalid:
        data["technical"]["1d"]["stop_loss"] = 120
    data["lending"] = {"linked_cases": 5, "high_risk_wallets": 0, "usable_wallets": 5}
    data["stage_a"] = {**freeze(data), "lending_sources": {"counts": data["lending"], "sources": []}}
    study.prepare(root, [data])
    await study.predict(root, run, chat=chat)
    return root, run, study.load(run / "run.json"), digest(data)


@pytest.mark.anyio
async def test_final_explanations_follow_overridden_verdict_and_are_blinded(tmp_path):
    root, run, manifest, cid = await run_fixture(tmp_path, invalid=True)
    assert set(manifest["method_order"][cid]) == set(study.ARMS)
    assert study.report(root, run)["completed"] == dict.fromkeys(study.ARMS, 1)
    order = study.load(run / "claim-order.json")
    seen, aliases = set(), set()
    full = study.load(root / "review.json")["cases"][0]["facts"]
    for arm in study.ARMS[1:]:
        pred = study.verified_prediction(run, manifest, cid, arm, require_frozen=True)
        assert pred["verdict"] == "reject"
        manager = study.load(run / cid / arm / "risk_manager.json")
        assert manager["checked_note"]["trade_decision"] == "approve"
        final = study.load(run / cid / arm / "synthesis.json")
        key = pred["claim_review_id"]
        seen.add(key)
        packet = study.load(run / "claim-review" / (key + ".json"))
        form = study.load(run / "claim-forms" / (key + ".json"))
        aliases.add(packet["snapshot_id"])
        assert full == packet["evidence"]
        assert final["answer"] in packet["note"] and final["risk_notes"] in packet["note"]
        assert "Evidence is mixed." not in packet["note"]
        assert all(c["text"] != "Daily reference entry is $100." for c in packet["claims"])
        if "risk_review" in final:
            assert final["risk_review"]["disagreement"] in packet["note"]
            assert final["risk_review"]["reconsider_if"] in packet["note"]
        text = json.dumps([packet, form])
        for hidden in (cid, "utc_timestamp", manager["ended"], "disagreement", "reconsider_if",
                       "method_order", "review_salt", *study.ARMS[1:]):
            assert hidden not in text
        assert digest(packet) == form["packet_hash"]
        assert all(c["snapshot_id"] == packet["snapshot_id"] for c in packet["claims"])
        form["labels"] = {k: "supported" for k in form["labels"]}
        write(run / "claim-labels" / (key + ".json"), form)
    assert len(aliases) == len(order) == 3 and set(order) == seen
    support = study.report(root, run)["factual_support"]
    assert support["paired_differences"]["debate_market"]["scored_pairs"] == 1


@pytest.mark.anyio
async def test_failed_predictions_distinguish_local_blocks_from_actual_requests(tmp_path):
    async def fake_limit(system, user, required):
        _, record, _ = active_role.get()
        if record["stage"] == "panel":
            record["blocked_by_limit"] = "request_limit"
            if '"lending":' in user:
                record["attempts"].extend([{"http_status": 200}, {"http_status": 429}])
        raise RuntimeError("synthetic failure")

    root, run, _, _ = await run_fixture(tmp_path, chat=fake_limit)
    result = study.report(root, run)
    assert result["failed"] == dict(rules=0, single_fused=1, debate_market=1, debate_fused=1)
    d = result["failure_diagnostics"]
    assert d["single_fused"]["without_recorded_attempts"] == 1
    assert d["single_fused"]["blocked_by_limit"] == 0
    assert d["debate_market"]["blocked_without_attempts"] == 1
    assert d["debate_market"]["with_http_429"] == 0
    assert d["debate_fused"]["blocked_by_limit"] == d["debate_fused"]["with_http_429"] == 1
    assert d["debate_fused"]["with_recorded_attempts"] == 1
    assert d["debate_fused"]["blocked_without_attempts"] == 0
    assert d["debate_fused"]["recorded_http_attempts"] == 2


@pytest.mark.anyio
async def test_report_rejects_missing_material_and_empty_arm_list(tmp_path):
    root, run, manifest, cid = await run_fixture(tmp_path)
    paths = [run / "claim-order.json", root / "snapshots" / (cid + ".json"),
             root / "review.json", run / "run.json"]
    for path in paths:
        data = study.load(path)
        path.unlink()
        with pytest.raises(ValueError):
            study.report(root, run)
        if path.name == "run.json":
            with pytest.raises(ValueError):
                study.verified_prediction(run, manifest, cid, "debate_fused", require_frozen=True)
        write(path, data)
    write(run / "run.json", {**manifest, "arms": []})
    with pytest.raises(ValueError):
        study.report(root, run)


@pytest.mark.anyio
async def test_changed_reference_packet_blocks_inference_before_any_requests(tmp_path):
    root, _, _, _ = await run_fixture(tmp_path)
    review = study.load(root / "review.json")
    review["cases"][0]["facts"]["lending"]["usable_wallets"] = 0
    write(root / "review.json", review)
    with pytest.raises(ValueError, match="review packet"):
        await study.predict(root, tmp_path / "rerun", chat=fixture_chat)
    assert not (tmp_path / "rerun").exists()


@pytest.mark.anyio
@pytest.mark.parametrize("filename", ["prediction", "synthesis", "risk_manager", "panel", "claim", "run", "frozen"])
async def test_changed_or_missing_frozen_outputs_rejected_by_report_and_replay(tmp_path, filename):
    root, run, manifest, cid = await run_fixture(tmp_path)
    arm = "debate_fused"
    path = run / cid / arm / (filename + ".json")
    if filename == "claim":
        key = study.load(path.with_name("prediction.json"))["claim_review_id"]
        path = run / "claim-review" / (key + ".json")
    elif filename in ("run", "frozen"):
        path = run / (filename + ".json")
    data = study.load(path)
    if filename == "prediction":
        data["stances"]["macro"] = "bearish"
    elif filename == "panel":
        data["checked_note"]["technical"]["stance"] = "neutral"
    elif filename == "synthesis":
        data["trade_decision"] = "reject"
    else:
        data["changed"] = True
    if filename == "frozen":
        data["run_hash"] = "wrong"
    write(path, data)

    def check():
        with pytest.raises(ValueError):
            study.report(root, run)
        with pytest.raises(ValueError):
            study.verified_prediction(run, study.load(run / "run.json"), cid, arm, require_frozen=True)

    check()
    if filename != "run":
        path.unlink()
        check()


def test_joint_support_and_accuracy_share_the_same_pairs():
    observations, verdicts = [], []
    for i, (baseline, focal, rate) in enumerate((
            ("reject", "approve", 0.8), ("approve", "reduce", 0.1),
            ("reject", "approve", None), ("approve", "reject", 0.7))):
        row = {"case": str(i), "date": f"2026-12-0{i+1}"}
        observations.append({**row, "explanations": {"debate_market": {"support_rate": 0.4},
                                                       "debate_fused": {"support_rate": rate}}})
        verdicts.append({**row, "predictions": {"debate_market": baseline, "debate_fused": focal},
                         "reference": "approve" if i < 3 else None})
    metrics = study.debate_contrast(verdicts)
    assert (metrics["scored_pairs"], metrics["errors_corrected"], metrics["errors_introduced"]) == (3, 2, 1)
    result = claim_comparison._contrast(observations, "debate_market", {r["case"]: r for r in verdicts})
    joint = result["joint"]
    assert result["scored_pairs"] == 3 and joint["case_ids"] == ["0", "1"]
    assert joint["errors_corrected"] == joint["errors_introduced"] == 1
    assert joint["accuracy"]["difference"] == 0 and joint["accuracy"]["interval_95"] == [-1, 1]
    assert joint["support"]["difference"] == pytest.approx(0.05)
