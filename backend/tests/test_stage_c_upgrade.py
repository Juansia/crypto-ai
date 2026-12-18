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


def test_proposed_gate_withholds_credit_for_inconsistent_witness():
    market, cases, wallets = sample()
    cases[-1]["provenance"]["witness_version"] = "missing_ledger"
    verdict = entry.decision(market, cases, wallets, "proposed_v1")
    assert verdict["reviewed_cases"] == 4 and verdict["decision"] == "WAIT"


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
    assert totals == {"linked": 10, "exact": 9, "prepared": 10, "deferred": 0}
    assert len(review.load(out / "ETH" / "argilla.json")["records"]) == 5
    assert len(review.load(out / "AAVE" / "argilla.json")["records"]) == 5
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
            dict(question_name="intent", value="REFINANCING", user_id="bob", status="draft"),
            dict(question_name="reason", value="Verified deposit", user_id="alice", status="submitted"),
            dict(question_name="reason", value="Replacement borrowing", user_id="bob", status="submitted")]
    path = tmp_path/"answers.json"
    path.write_text(json.dumps({"argilla_records": records}))
    review.import_file(tmp_path, "A", path, "alice")
    review.publish_status(tmp_path, tmp_path/"results")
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
    first=[{"case_id": k,"cohort":cohort,"packet_hash":v,"label":"savings","evidence":"Verified deposit"}
           for k,v in manifest["packets"].items()]
    def send(role,identity,rows):
        file=tmp_path/(role+".json")
        file.write_text(json.dumps({"reviewer_id":identity,"cases":rows}))
        review.import_file(folder,role,file)
    with pytest.raises(ValueError):
        send("A","anne",[{**r,"label":"distress_liquidation","evidence_citation":"unexplained repayment"} for r in first])
    send("A","anne",[dict(row, evidence_citation=None) for row in first])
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
        task["annotations"] = [{"completed_by":7,"result":[{"from_name":"intent","value":{"choices":["SAVINGS"]}},
                                                        {"from_name":"reason","value":{"text":["Verified deposit"]}}]}]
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
    if not (root/"staged_research/eth_trace_final.json").is_file():
        pytest.skip("Requires the original private Ethereum trace")
    old=json.loads((root/"staged_research/eth_trace_final.json").read_bytes())
    new=json.loads((root/"stage_c_v1/ETH/replay.json").read_bytes())
    assert [c["case_id"] for c in old["cases"]] == [c["case_id"] for c in new["cases"]]
    for a,b in zip(old["cases"],new["cases"]):
        for field in ("block_id","tx_index","before_output","after_output"):
            assert a[field]==b[field]
        assert onchain.decode_position(a["before_output"])==b["before"]
        witness=b["stage_c_trace"]
        assert int(witness["after_atomic"])-int(witness["before_atomic"])==int(witness["receipt_delta_in_base_units"])


@pytest.mark.parametrize("reason", ["reduce", "high", "liquidation"])
def test_grid_retains_vetoes(reason):
    market, cases, wallets = sample()
    if reason == "reduce":
        market["trade_decision"] = "reduce"
    elif reason == "high":
        wallets[0]["level"] = "high"
    else:
        cases[0]["provenance"]["trace"] = {"liquidations": [0]}
    out = sensitivity(dict(policy_version="pilot_v1", market=market, cases=cases, wallets=wallets, snapshot_time=STAMP))
    assert out["named_policies"]["pilot_v1"]["decision"] == "ENTER"
    assert all(v["decision"] == "WAIT" and v["blocking_reasons"] for v in out["variants"])


def test_exact_pairs_and_windows(tmp_path):
    from experiments.stage_c_report import collect, summary
    path = tmp_path / "observations/ETH/lending.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(started=STAMP, data=dict(cases=[], discovered=7))), encoding="utf-8-sig")
    empty = collect(tmp_path, tmp_path / "empty")
    row = dict(key=("ethereum","account","tx"), symbol="ETH", window=("first","ETH"), discovered=2,
               observed_at=STAMP, event_time=STAMP, usable=True, state_status="missing", failure_reason="rpc",
               final=False, adjudicated=False, pair=("SAVINGS","REFINANCING"))
    other = dict(row, key=("ethereum","account","other"), window=("first","AAVE"), symbol="AAVE")
    assert not summary([row, other])["recurring_accounts"]
    final = dict(row, window=("second","ETH"), state_status="exact", final=True,
                 failure_reason=None, pair=("SAVINGS","SAVINGS"))
    result = summary([row, other, final, *empty])
    assert result["discovered"] == 13 and result["finalized_exact"] == 1
    assert result["disagreements"] == 0 and result["linked"] == 2
    assert len(result["recurring_accounts"]) == 1


@pytest.mark.parametrize("minimum", [True, 1.5, 1.0])
def test_strict_review_count(minimum):
    with pytest.raises(ValueError):
        entry.decision(*sample(), minimum_reviews=minimum)


def test_case_identity_and_stale_labels(monkeypatch, tmp_path):
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"rounds")
    market, cases, wallets = sample()
    cases[0]["account"] = "0xAbC"
    cohort = entry.freeze("ETH", cases)
    saved = entry.saved_inputs("ETH", cohort)[2]
    assert saved["cases"][0]["account"] == "0xabc"
    assert not any(c["review_final"] for c in entry.historical_cases("ETH", dict(saved, cohort=cohort)))
    cases[1]["account"] = "0xabc"
    with pytest.raises(ValueError, match="distinct"):
        entry.freeze("ETH", cases)
    assert any("distinct" in m for m in entry.decision(market, cases, wallets, "proposed_v1")["missing"])


@pytest.mark.parametrize("risk", ["health", "insufficient", "before", "after"])
def test_shared_safety_floor_with_partial_reviews(risk):
    market, cases, wallets = sample(exact=1)
    if risk == "health":
        wallets[0]["details"] = {"health_factor": 1.09}
    elif risk == "insufficient":
        cases[0]["review_label"] = "INSUFFICIENT"
    else:
        cases[0]["provenance"]["trace"] = {risk + "_boundary": "at_threshold"}
    result = sensitivity(dict(policy_version="pilot_v1", cases=cases, wallets=wallets, market=market, snapshot_time=STAMP))
    gate = result["named_policies"]["proposed_v1"]
    assert gate["missing_requirements"] and gate["blocking_reasons"]
    assert all(v["decision"] == "WAIT" and v["blocking_reasons"] for v in result["variants"])
    assert result["variants"][2]["coverage_ceiling"] == 84
    assert not result["variants"][2]["threshold_reachable_by_coverage"]


def test_dashboard_keeps_citation_separate(monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"rounds")
    _, cases, _ = sample()
    cases[0]["provenance"]["trace"] = {"liquidations": [3]}
    cohort = entry.freeze("ETH", cases)
    view = main.intent_label_cases("A", "ETH", cohort)
    body = main.Label(round_id=view["round_id"], label="DISTRESS_LIQUIDATION",
                      evidence="Liquidation in this receipt", evidence_citation="liquidation_log_3")
    main.intent_label_save("A", "0", body, "ETH", cohort)
    saved = main.intent_label_cases("A", "ETH", cohort)["cases"][0]
    assert saved["evidence"] == body.evidence and saved["evidence_citation"] == body.evidence_citation
    body.evidence_citation = "liquidation_log_4"
    with pytest.raises(main.HTTPException) as exc:
        main.intent_label_save("A", "0", body, "ETH", cohort)
    assert exc.value.status_code == 400


@pytest.mark.anyio
async def test_wallet_count_and_solana_errors(monkeypatch):
    from unittest.mock import AsyncMock
    from app import entry_ethereum, entry_sol
    _, cases, _ = sample()
    monkeypatch.setattr(entry_ethereum, "wallet_risks", AsyncMock(return_value=[]))
    with pytest.raises(ValueError, match="snapshot count"):
        await entry.wallet_reads(None, None, "ETH", cases)
    monkeypatch.setattr(entry_sol, "wallet_risk", AsyncMock(side_effect=ValueError()))
    assert (await entry.wallet_reads(None, None, "SOL", cases))[0]["details"] == "ValueError"


@pytest.mark.anyio
async def test_freeze_errors_and_expired_wallet(monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app import main
    from experiments import stage_c_replay
    market, cases, wallets = sample()
    redis = SimpleNamespace(get=AsyncMock(return_value="[]"))
    monkeypatch.setattr(main.app, "state", SimpleNamespace(redis=redis, http=None))
    with pytest.raises(main.HTTPException) as exc:
        await main.freeze_entry_cases("ETH", "a"*64)
    assert exc.value.status_code == 400
    monkeypatch.setattr(stage_c_replay, "reconstruct_cases", AsyncMock(side_effect=stage_c_replay.StreamError()))
    with pytest.raises(main.HTTPException) as exc:
        await main.freeze_entry_cases("ETH", "a"*64, reconstruct=True)
    assert exc.value.status_code == 502
    # Exactly at the freshness limit before the debate, then just beyond it.
    now = entry.timestamp(STAMP)
    monkeypatch.setattr(main, "datetime", SimpleNamespace(now=lambda tz: now))
    for wallet in wallets:
        wallet["chain_time"] = STAMP
    wallets[0]["chain_time"] = (now - timedelta(seconds=entry.MAX_CHAIN_AGE)).isoformat()
    monkeypatch.setattr(entry, "get_cases", AsyncMock(return_value={"cases": cases}))
    monkeypatch.setattr(entry, "wallet_reads", AsyncMock(return_value=wallets))
    async def debate(*args, **kwargs):
        nonlocal now
        yield "facts", {"as_of": now.isoformat(), "technical": {"1d": {}}}
        now += timedelta(microseconds=1)
        yield "synthesis", market
    monkeypatch.setattr(main, "_analysis_events", debate)
    response = await main.run_entry("ETH")
    events = {s.splitlines()[0][7:]: json.loads(s.splitlines()[1][6:]) async for s in response.body_iterator}
    assert events["market"]["lending"]["counts"]["usable_wallets"] == 5
    assert events["lending"]["wallets"][0]["cutoff_status"] == "expired"
    assert events["result"]["freshness_warning"] == {"case_ids": ["0"], "debated_usable": 5, "decision_usable": 4}
    assert events["result"]["decision"] == "WAIT"


def test_null_initial_labels_and_profile_fallback(monkeypatch, tmp_path):
    from experiments import stage_c_report, stage_c_policy_replay
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"rounds")
    market, cases, wallets = sample()
    cohort = entry.freeze("ETH", cases)
    review.export("ETH", cohort, tmp_path/"review", STAMP)
    evaluate = annotation.evaluation

    def no_labels(*args, **kwargs):
        return dict(evaluate(*args, **kwargs), initial_labels=None)

    monkeypatch.setattr(annotation, "evaluation", no_labels)
    review.publish_status(tmp_path/"review", tmp_path/"new"/"status")
    assert review.load(tmp_path/"new/status/agreement.json")["paired_label_count"] == 0

    def write(relative, value):
        path = tmp_path/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    trace = write("replays/ETH/replay.json", dict(asset="ETH", trace_cohort=cohort, saved_at_utc=STAMP))
    write("observations/ETH/lending.json", dict(started=STAMP, data=dict(cases=cases, discovered=5)))
    write("observations/ETH/wallets.json", dict(data=wallets))
    stage_c_report.report([(tmp_path, tmp_path/"replays")], tmp_path/"new"/"report")
    assert review.load(tmp_path/"new/report/rq2.json")["results"]["Overall"]["paired_label_count"] == 0
    write("review_materials/replay/ETH.json", dict(cases=cases, wallets=wallets, levels=market["levels"],
                                                 market_verdict="approve", snapshot_time=STAMP))
    incomplete = dict(status="ok", events=[["specialists", {"macro": {"stance": "bearish"}}]])
    write("observations/ETH/economy.json", incomplete)
    write("observations/ETH/trading_agents.json", dict(status="ok", events=[
        ["specialists", {"macro": {"stance": "bullish"}}], ["synthesis", {"trade_decision": "approve"}]]))
    output = tmp_path/"new/policy/packet.json"
    stage_c_policy_replay.export(tmp_path, trace, "risk_v4", output)
    exported = review.load(output)["market"]
    assert exported["profile"] == "trading_agents"
    assert exported["market_grade"]["inputs"]["stances"]["macro"] == "bullish"
    write("observations/ETH/trading_agents.json", incomplete)
    output = tmp_path/"new/policy/missing.json"
    stage_c_policy_replay.export(tmp_path, trace, "risk_v4", output)
    assert review.load(output)["market"]["market_grade"]["inputs"]["stances"]["macro"] is None


def test_adjudication_preflight_rejects_partial_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"rounds")
    _, cases, _ = sample()
    cohort = entry.freeze("ETH", cases)
    review.export("ETH", cohort, tmp_path, STAMP)
    manifest, _, _ = review.inputs(tmp_path)
    rows = [dict(case_id=cid, packet_hash=h, label="UNRESOLVED_RISK",
                 adjudication_reason="Inconsistent position evidence", adjudicator="reviewer")
            for cid, h in manifest["packets"].items()]
    path = tmp_path/"adjudicate.json"
    for field in ("adjudicator", "adjudication_reason"):
        bad = [rows[0], {**rows[1], field: None}]
        path.write_text(json.dumps(dict(cohort=cohort, cases=bad)))
        with pytest.raises(ValueError, match=field):
            review.main(["adjudicate", str(tmp_path), str(path), str(tmp_path/"out")])
