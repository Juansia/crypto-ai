"""Paired factual-support comparisons from blinded forms, without any model calls."""
import json
import sys

import pytest

from app.stage_a_artifacts import digest, write
from experiments import annotation, claim_comparison, debate_risk_eval as study, stage_a_claims


def round_with_predictions(root, dates):
    rows = [{"id": str(i), "facts": {"as_of": day + "T08:00:00Z"}} for i, day in enumerate(dates)]
    annotation.create_round(rows, tuple(study.BOOK), path=root / "round.sqlite3")
    run = root / "run"
    write(run / "run.json", {"cases": [r["id"] for r in rows], "arms": list(study.ARMS)})
    return run


def prediction(run, cid, arm, labels, *, directory=None, masked=False):
    note = {"answer": " ".join(f"Claim {i}." for i in range(len(labels)))}
    if masked:
        note["answer"] += " [unverified]"
    packet = stage_a_claims.packet(note, {}, cid, {}, "2026-12-01T12:00:00Z")
    key = digest([cid, arm, packet])
    write(run / cid / arm / "prediction.json",
          {"case": cid, "arm": arm, "verdict": "reduce", "status": "ok", "claim_review_id": key})
    write(run / "claim-review" / (key + ".json"), packet)
    form = stage_a_claims.submission_template(packet)
    write(run / "claim-forms" / (key + ".json"), form)
    path = (directory or run / "claim-labels") / (key + ".json")
    form["labels"].update({claim["claim_id"]: value for claim, value in zip(packet["claims"], labels)})
    write(path, form)
    return path


def test_paired_claims_equal_case_weighting_and_independent_of_verdict_and_secondary(tmp_path):
    run = round_with_predictions(tmp_path, ["2026-12-01", "2026-12-01", "2026-12-04"])
    prediction(run, "0", "debate_fused", ["supported", "contradicted", "insufficiently_evidenced",
                                         "nonfactual"], masked=True)
    prediction(run, "0", "debate_market", ["contradicted"])
    prediction(run, "0", "single_fused", ["supported"])
    prediction(run, "1", "debate_fused", ["supported"])
    prediction(run, "1", "debate_market", ["insufficiently_evidenced"])
    write(run / "1/single_fused/prediction.json", {"case": "1", "arm": "single_fused", "status": "failed"})
    prediction(run, "2", "debate_fused", ["contradicted"])
    prediction(run, "2", "debate_market", ["supported"])
    report = study.report(tmp_path, run)
    assert report["references"] == 0 and report["primary_contrast"]["scored_pairs"] == 0
    result = report["factual_support"]
    assert "rules" not in result["by_method"]
    assert result["by_method"]["debate_fused"]["counts"] == {
        "supported": 2, "contradicted": 2, "insufficiently_evidenced": 1, "nonfactual": 1, "masked": 1, "pending": 0}
    assert result["by_method"]["debate_fused"]["mean_support_rate"] == pytest.approx(4 / 9)
    primary = result["paired_differences"]["debate_market"]
    assert primary["scored_pairs"] == 3 and primary["sampling_units"] == 2
    assert primary["difference"] == pytest.approx(1 / 9)
    assert primary["interval_95"] == pytest.approx([-1, 2 / 3])
    secondary = result["paired_differences"]["single_fused"]
    assert secondary["difference"] == pytest.approx(-2 / 3)
    assert secondary["scored_pairs"] == 1 and secondary["interval_95"] is None


def test_cli_missing_partial_and_nonfactual_are_not_zero(tmp_path, monkeypatch, capsys):
    run = round_with_predictions(tmp_path, ["2026-12-01"])
    directory = tmp_path / "returned"
    prediction(run, "0", "debate_fused", ["supported", ""], directory=directory)
    prediction(run, "0", "debate_market", ["nonfactual"], directory=directory)
    prediction(run, "0", "single_fused", ["supported"], directory=tmp_path / "unsubmitted")
    monkeypatch.setattr(sys, "argv", ["debate_risk_eval", "report", str(tmp_path), str(run),
                                     "--claim-labels", str(directory)])
    study.main()
    support = json.loads(capsys.readouterr().out)["factual_support"]
    row = support["rows"][0]["explanations"]
    assert row["debate_fused"]["status"] == row["single_fused"]["status"] == "pending"
    assert row["debate_fused"]["counts"]["pending"] == 1
    assert row["debate_market"]["status"] == "no_factual_claims"
    assert all(x["support_rate"] is None for x in row.values())
    assert all(x["difference"] is None and x["scored_pairs"] == 0 for x in support["paired_differences"].values())
    assert study.report(tmp_path, run)["factual_support"]["by_method"]["debate_fused"]["counts"]["pending"] == 2


@pytest.mark.parametrize("change", ["packet", "hash", "label", "id", "masked", "swap", "extra", "duplicate",
                                    "model", "salt"])
def test_reject_mismatched_or_invalid_reviews(tmp_path, change):
    run = round_with_predictions(tmp_path, ["2026-12-01"])
    path = prediction(run, "0", "debate_fused", ["supported"], masked=True)
    other = prediction(run, "0", "debate_market", ["supported"])
    packet_path = run / "claim-review" / path.name
    form = study.load(path)
    if change == "packet":
        write(packet_path, {**study.load(packet_path), "note": {}})
    elif change == "hash":
        write(path, {**form, "packet_hash": "wrong"})
    elif change == "label":
        write(path, {**form, "labels": dict.fromkeys(form["labels"], "incorrect")})
    elif change == "id":
        write(path, {**form, "labels": {"unknown": ""}})
    elif change == "masked":
        write(path, {**form, "labels": dict.fromkeys(form["labels"], "supported")})
    elif change == "swap":
        pred = run / "0/debate_fused/prediction.json"
        write(pred, {**study.load(pred), "claim_review_id": other.stem})
    elif change == "extra":
        write(path.parent / "unknown.json", form)
    elif change in ("model", "salt"):
        manifest = run / "run.json"
        write(manifest, {**study.load(manifest), **{"model" if change == "model" else "review_salt": "changed"}})
    else:
        path.write_text('{"labels": {}, "labels": {}}')
    with pytest.raises(ValueError):
        study.report(tmp_path, run)


def test_salted_review_binds_method_and_retains_legacy_packet_ids():
    packet = {"snapshot_id": "cid"}
    old = digest(["cid", "single_fused", packet])
    assert claim_comparison.review_id("cid", "single_fused", packet, None) == old
    new = claim_comparison.review_id("cid", "single_fused", packet, "salt")
    assert new != old and new != claim_comparison.review_id("cid", "debate_fused", packet, "salt")
