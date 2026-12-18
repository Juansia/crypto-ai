import json

import pytest

from experiments import debate_risk_eval as debate, empirical_readiness as study
from app.stage_a_artifacts import digest


def test_default_audit_also_codes_analyst_material(tmp_path, monkeypatch):
    from test_evidence_removal import packet
    from app.stage_c_evidence import canonical

    data = packet()
    data["wallets"][0]["account"] = data["cases"][0]["account"] = "private-account"
    data["cases"][0]["provenance"]["account"] = "private-account"
    monkeypatch.setattr(study, "BASE", tmp_path)
    trace = tmp_path/"stage_c_v1/ETH/replay.json"
    trace.parent.mkdir(parents=True)
    trace.write_text("{}")
    monkeypatch.setattr(study.policy, "export", lambda pilot, trace, policy, path: path.write_text(canonical(data)))
    out = tmp_path/"audit"
    study.analyst_kit(out)
    blind, = (out/"analyst").glob("*.json")
    assert blind.name.startswith("case-") and "private-account" not in blind.read_text()
    assert "private-account" in (out/"coordinator/linkage.json").read_text()
    assert "analyst_id" in (out/"analyst/responses.csv").read_text()


def test_primary_contrast_is_paired_by_date():
    row = dict(date="2026-12-14", reference="reject",
               predictions=dict(debate_market="approve", debate_fused="reject"))
    result = debate.debate_contrast([row, row, dict(row, reference=None), dict(row, predictions={})])
    assert (result["complete_pairs"], result["scored_pairs"]) == (3, 2)
    assert result["market_to_fused"]["approve"]["reject"] == 3
    assert result["sampling_units"] == 1
    assert result["paired_differences"]["debate_market"]["accuracy"] == dict(difference=1, interval_95=None)
    assert result["severe_errors"] == {"debate_market": 2, "debate_fused": 0}
    other = dict(row, date="2026-11-25", reference="approve")
    assert debate.debate_contrast([row, row, other])["sampling_units"] == 2
    assert not debate.debate_contrast([dict(row, reference=None)])["accuracy"]


def test_time_audit_retains_zero_and_future():
    snap = {"as_of":"2026-12-14T00:00:00Z", "market":{"price":0},
            "stage_a":{"field_manifest":{"market.price":{"source_timestamp":"2026-12-15T00:00:00Z"}}}}
    values = study.inspect_fields(snap)
    assert values["market.price"]["present"]
    assert values["market.price"]["source_timestamp"] == "future"
    assert not values["technical.1d.entry"]["present"]
    assert values["market.price"]["retrieval_time"] == "unknown"


def test_independent_replay_requires_complete_unchanged_packets(tmp_path):
    packet = {"symbol":"ETH"}
    study.save(tmp_path/"analyst/ETH.json",packet)
    study.save(tmp_path/"coordinator/key.json", {"ETH":dict(packet_hash=digest(packet),
               decision="WAIT", score=None, reasons=["A","C"])})
    source = tmp_path/"form.csv"
    source.write_text("asset,decision,score,reasons\nETH,WAIT,WITHHELD,C A\n")
    result = study.score_analyst(tmp_path,source)
    assert result["numeric_accuracy"] is None
    assert result["matched"] == dict(decision=1, withholding=1, reasons=1)
    source.write_text(source.read_text()+"ETH,WAIT,WITHHELD,C A\n")
    with pytest.raises(ValueError,match="one row"):
        study.score_analyst(tmp_path,source)
    source.write_text("asset,decision,score,reasons\nETH,WAIT,WITHHELD,C A\n")
    (tmp_path/"analyst/ETH.json").write_text("{}")
    with pytest.raises(ValueError,match="changed"):
        study.score_analyst(tmp_path,source)


def test_review_preflight(monkeypatch,tmp_path):
    task = dict(key="abc",kind="verdict",book={"reduce":"half"})
    packet = dict(rows=[task],fingerprint="v1")
    monkeypatch.setattr(study,"form_data",lambda:(packet,{"abc":(study.BASE/"round","id")}))
    obj = dict(answers={"abc":dict(label="reduce",reason="A test reason")},reviewer_id="test",
               final=False,fingerprint="v1")
    path = tmp_path/"input.json"
    out = tmp_path/"out"
    path.write_text(json.dumps(obj))
    with pytest.raises(ValueError):
        study.split_submission(path,out)
    assert not out.exists()
    obj["final"]=True
    path.write_text(json.dumps(obj))
    study.split_submission(path,out)
    assert study.load(out/"round/submission.json")["reviews"]["id"]["label"]=="reduce"
