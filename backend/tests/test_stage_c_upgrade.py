"""Risk-policy, immutable export, independent labeling and kappa diagnostics."""
import json
from pathlib import Path

import pytest
from app import entry, onchain
from app.stage_c_evidence import BOOK, immutable, provenance
from experiments import annotation, stage_c_review as review
from experiments.stage_c_policy_replay import sensitivity
from experiments.stage_c_report import agreement, summary

STAMP = "2026-01-01T00:00:00+00:00"


def sample(verdict="approve", safe=5, exact=5):
    cases, wallets = [], []
    for i in range(5):
        c = {"case_id": str(i), "account": str(i), "tx_hash": str(i), "network": "ethereum",
             "protocol": "aave-v3", "asset_contract": entry.ROUTES["ETH"][2], "event_time": STAMP,
             "pre_state_exact": i < exact, "review_final": True, "review_label": "SAVINGS",
             "review_codebook_version": BOOK}
        c["provenance"] = {**provenance(c), "state_status": "exact" if i < exact else "missing"}
        cases.append(c)
        wallets.append({"case_id": str(i), "account": str(i), "usable": True, "level": "low" if i<safe else "high"})
    return {"trade_decision": verdict, "levels": {"stop_loss": 1, "reference_entry": 2, "take_profit": 3}}, cases, wallets


@pytest.mark.parametrize("safe,exact,total,decision", [(3,3,80,"ENTER"), (4,1,78,"WAIT")])
def test_pilot_boundary(safe, exact, total, decision):
    out = entry.decision(*sample(safe=safe, exact=exact))
    assert (out["policy_version"], out["score"], out["decision"]) == ("pilot_v1", total, decision)


def test_reduce_and_adverse_gate():
    market, cases, wallets = sample("reduce")
    assert entry.decision(market,cases,wallets)["score"] == 85
    assert entry.decision(market,cases,wallets,"proposed_v1")["decision"] == "WAIT"
    market["trade_decision"] = "approve"
    assert entry.decision(market,cases,wallets,"proposed_v1")["decision"] == "ENTER"
    for label in ("DISTRESS_LIQUIDATION", "UNRESOLVED_RISK"):
        cases[-1]["review_label"] = label
        assert entry.decision(market,cases,wallets)["coverage_points"] == 20
        out = entry.decision(market,cases,wallets,"proposed_v1")
        assert out["review_coverage"] == 100 and out["coverage_points"] == 0
        assert out["decision"] == "WAIT" and label in str(out["blocking_reasons"])


def test_missing_boundary_withholds():
    data = sample(exact=0)
    assert entry.decision(*data)["score"] is None
    assert entry.decision(*data, "proposed_v1")["missing_requirements"]
    market, cases, wallets = sample(exact=4)
    out = entry.decision(market,cases,wallets,"proposed_v1")
    assert out["decision"] == "WAIT" and out["review_coverage"] == 80
    assert len(sensitivity({"market": market,"cases": cases,"wallets":wallets,
                            "snapshot_time": STAMP,"policy_version":"pilot_v1"})["pilot_variants"]) == 9


def test_kappa():
    assert agreement([])["cohens_kappa"] == "undefined"
    assert agreement([("SAVINGS","SAVINGS")])["undefined_reason"] == "Expected agreement is 1"
    r = agreement([("SAVINGS","SAVINGS"),("REFINANCING","SAVINGS"),("REFINANCING","REFINANCING")])
    assert r["cohens_kappa"] == pytest.approx(.4)
    assert r["confusion_matrix"]["REFINANCING"]["SAVINGS"] == 1
    assert r["krippendorff_alpha_nominal"] == pytest.approx(4/9)
    assert agreement([])["krippendorff_alpha_nominal"] == "undefined"
    assert agreement([("SAVINGS","SAVINGS")])["krippendorff_alpha_nominal"] == "undefined"


def test_prepare_review_preserves_mixed_cohort_denominator(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path / "rounds")
    pilot = tmp_path / "pilot"
    for symbol, exact in [("ETH", 5), ("AAVE", 4)]:
        _, cases, _ = sample(exact=exact)
        cohort = entry.freeze(symbol, cases)
        review.export(symbol, cohort, pilot / symbol / "review", STAMP)
    out = tmp_path / "prepared"
    totals = review.prepare_review(pilot, out)
    assert totals == {"linked": 10, "exact": 9, "prepared": 5, "deferred": 5}
    assert len(review.load(out / "ETH" / "argilla.json")["records"]) == 5
    assert not (out / "AAVE").exists()
    assert review.prepare_review(pilot, out) == totals


def test_argilla_import(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"rounds")
    _, cases, _ = sample()
    cohort = entry.freeze("ETH", cases)
    review.export("ETH", cohort, tmp_path, STAMP)
    records = review.load(tmp_path/"argilla.json")["records"]
    for record in records:
        record["responses"] = [
            dict(question_name="intent", value="SAVINGS", user_id="alice", status="submitted"),
            dict(question_name="intent", value="REFINANCING", user_id="bob", status="draft")]
    path = tmp_path/"answers.json"
    path.write_text(json.dumps({"argilla_records": records}))
    review.import_file(tmp_path, "A", path, "alice")
    with pytest.raises(ValueError, match="different reviewer"):
        review.import_file(tmp_path, "B", path, "alice")
    with pytest.raises(ValueError, match="submitted intent"):
        review.import_file(tmp_path, "B", path, "bob")
    for record in records:
        record["responses"][1]["status"] = "submitted"
    path.write_text(json.dumps({"argilla_records": records}))
    review.import_file(tmp_path, "B", path, "bob")
    review.publish_status(tmp_path, tmp_path/"results")
    report = review.load(tmp_path/"results"/"agreement.json")
    assert report["disagreements"] == 5
    assert report["krippendorff_alpha_nominal"] == pytest.approx(-0.8)
    records[0]["fields"]["evidence"] = "{}"
    with pytest.raises(ValueError, match="Edited Argilla"):
        review.argilla_reviews(records, "alice")


def test_external_review(tmp_path, monkeypatch):
    monkeypatch.setattr(entry,"ROUND_DIR", tmp_path/"rounds")
    _, cases, _ = sample()
    coin="ETH"
    cohort = entry.freeze(coin, cases)
    folder=tmp_path/"review"
    review.export(coin,cohort,folder,STAMP)
    review.export(coin,cohort,folder,STAMP)
    manifest,state,db=review.inputs(folder)
    first=[{"case_id": k,"cohort":cohort,"packet_hash":v,"label":"savings"}
           for k,v in manifest["packets"].items()]
    def send(role,identity,rows):
        file=tmp_path/(role+".json")
        file.write_text(json.dumps({"reviewer_id":identity,"cases":rows}))
        review.import_file(folder,role,file)
    with pytest.raises(ValueError):
        send("A","anne",[{**r,"label":"distress_liquidation","evidence_citation":"unexplained repayment"} for r in first])
    send("A","anne",first)
    assert not annotation.evaluation(*state,path=db)["initial_labels"]
    with pytest.raises(ValueError):
        send("B","anne",first)
    second=[*first[:-1],{**first[-1],"label":"refinancing"}]
    send("B","bob",second)
    ev,queue,final=review.status(folder)
    assert len(queue)==1 and len(final)==4
    annotation.adjudicate(ev["round_id"],queue[0]["case_id"],"REFINANCING","Replacement borrowing","judge",*state,path=db)
    assert len(review.status(folder)[2])==5
    with pytest.raises(ValueError):
        immutable(folder/"tasks.json","different")


def test_deduplicates_across_windows_and_flags_recurring_owner():
    row = {"symbol": "ETH", "event_time": STAMP, "observed_at": STAMP, "window": (STAMP,"one"),
           "discovered": None, "key": ("ethereum","owner","tx"), "usable": True, "state_status": "exact",
           "failure_reason": None, "pair": ("SAVINGS","SAVINGS"), "adjudicated": False, "final": True}
    repeated = {**row, "observed_at": "2026-02-01", "window": ("2026-02-01","two")}
    r = summary([row, repeated, {**repeated,"key": ("ethereum","owner","second")}])
    assert (r["case_denominator"],r["source_rows"],r["paired_label_count"])==(2,3,2)
    assert len(r["duplicate_cases"])==1 and r["recurring_accounts"]==[["ethereum","owner"]]


def test_label_studio_import(tmp_path, monkeypatch):
    monkeypatch.setattr(entry,"ROUND_DIR", tmp_path/"rounds")
    _, cases, _ = sample()
    cohort = entry.freeze("ETH",cases)
    review.export("ETH",cohort,tmp_path,STAMP)
    tasks = review.load(tmp_path/"tasks.json")
    for task in tasks:
        task["annotations"] = [{"completed_by":7,"result":[{"from_name":"intent","value":{"choices":["SAVINGS"]}}]}]
    f = tmp_path/"results.json"
    f.write_text(json.dumps(tasks))
    review.import_file(tmp_path,"A",f)
    review.import_file(tmp_path,"A",f)
    with pytest.raises(ValueError, match="different reviewer"):
        review.import_file(tmp_path,"B",f)
    tasks[0]["data"]["evidence"]="{}"
    f.write_text(json.dumps(tasks))
    with pytest.raises(ValueError, match="Edited Label Studio"):
        review.import_file(tmp_path,"B",f)


def test_eth_archive_reproduces_original():
    root=Path(__file__).resolve().parents[1]/"experiments/results"
    old=json.loads((root/"staged_research/eth_trace_final.json").read_bytes())
    new=json.loads((root/"stage_c_v1/ETH/replay.json").read_bytes())
    assert [c["case_id"] for c in old["cases"]] == [c["case_id"] for c in new["cases"]]
    for a,b in zip(old["cases"],new["cases"]):
        for field in ("block_id","tx_index","before_output","after_output"):
            assert a[field]==b[field]
        assert onchain.decode_position(a["before_output"])==b["before"]
        witness=b["stage_c_trace"]
        assert int(witness["after_atomic"])-int(witness["before_atomic"])==int(witness["receipt_delta_in_base_units"])
