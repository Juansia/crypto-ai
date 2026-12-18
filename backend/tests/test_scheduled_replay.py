"""Full synthetic study loop. No provider, database service or live observations."""
import csv
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import entry, main, observation_cutoff as timing
from app.stage_c_evidence import digest
from app.stage_a_artifacts import write
from app.stage_a_roles import active_role
from app.stage_a_snapshot import freeze
from experiments import annotation, analyst_replay, debate_risk_eval as debate
from experiments import empirical_readiness, stage_c_policy_replay as replay, stage_c_replay
from test_evidence_removal import packet
from test_observation_cutoff import DEADLINE, EARLY, LATE, window
from test_risk_review import response, snapshot


async def fixture_chat(system, user, required):
    _, record, _ = active_role.get()
    stage = record["stage"]
    note = response(stage)
    if stage == "panel":
        for role in ("technical", "macro", "sentiment", "onchain"):
            note[role]["stance"] = "bullish"
    if stage == "risk_manager":
        note["trade_decision"] = "approve"
        if "disagreement" not in required:
            del note["disagreement"], note["reconsider_if"]
    view = json.JSONDecoder().raw_decode(user.split("FACTS:\n", 1)[1])[0]
    if "lending" in view and (stage.startswith("review_") or stage == "risk_manager"):
        n = view["lending"]["usable_wallets"]
        note["claims"].append(dict(claim_text=f"Usable wallets: {n}.", snapshot_field_paths=["lending.usable_wallets"],
                                   cited_values=[str(n)], unit_or_window="count"))
    return note


def receipt(reference, completed):
    trace = dict(reference, observed_at=EARLY, saved_at_utc=completed, completed_at_utc=completed)
    return dict(trace, receipt_hash=digest(trace))


def interactive_replay(tmp_path, monkeypatch, market, reviewed, cohort, wallets):
    """Use the actual HTTP stream with the same clock, evidence and synthetic model."""
    state = SimpleNamespace(http=None, redis=None, db=AsyncMock(), chat=fixture_chat, compressor=None)
    monkeypatch.setattr(main.app, "state", state)
    monkeypatch.setattr(main, "datetime", SimpleNamespace(now=lambda tz: entry.timestamp(DEADLINE)))
    monkeypatch.setattr(main.facts, "build", AsyncMock(return_value=dict(market, market={"price": 100})))
    monkeypatch.setattr(main.eth_prediction, "fetch", AsyncMock(return_value={"status": "unavailable"}))
    monkeypatch.setattr(entry, "get_cases", AsyncMock(return_value={"cases": reviewed, "cohort": cohort}))
    monkeypatch.setattr(entry, "wallet_reads", AsyncMock(return_value=wallets))
    response = TestClient(main.app).get("/api/entry/ETH", params={
        "profile": "trading_agents", "policy_version": "risk_v4", "cohort": cohort})
    assert response.status_code == 200
    events = {s.splitlines()[0][7:]: json.loads(s.splitlines()[1][6:]) for s in response.text.strip().split("\n\n")}
    assert "error" not in events["market"], events["market"].get("error")
    download = dict(origin="interactive", schema_version="interactive_entry_v1",
                    market=events["market"], result=events["result"], wallets=events["lending"]["wallets"],
                    cohort=cohort, reserve=reviewed[0]["asset_contract"])
    path, converted = tmp_path/"web.json", tmp_path/"converted.json"
    write(path, download)
    replay.export_site(path, converted)
    return replay.evidence_removal(replay.load(converted))["baseline"]


@pytest.mark.anyio
@pytest.mark.parametrize("stale", [False, True])
async def test_scheduled_study_to_policy_and_blind_replay(tmp_path, monkeypatch, stale):
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"history")
    pilot, root, run = tmp_path/"capture", tmp_path/"round", tmp_path/"run"
    folder = window(pilot)
    fixture = packet()
    inputs = fixture["market"]["market_grade"]["inputs"]
    market = dict(snapshot(), as_of=EARLY, zones=inputs["zones"])
    for side in ("support", "resistance"):
        for band in market["zones"][side]:
            band["former"] = False
    market["technical"]["1d"].update(sma_20=inputs["sma_20"], atr_14=inputs["atr_14"])
    market["stage_a"] = freeze(market)
    reviewed = [dict(r, event_time=EARLY, review_final=False, review_label=None) for r in fixture["cases"]]
    cases = [{k: v for k, v in c.items() if k != "provenance"} for c in reviewed]
    wallets = [dict(w, chain_time="2026-12-15T07:00:00Z" if stale else EARLY) for w in fixture["wallets"]]
    for name, data in (("snapshot", market), ("wallets", wallets), ("lending", {"cases": cases})):
        write(folder/(name+".json"), dict(data=data, status="ok", started=EARLY, ended=DEADLINE))
    debate.prepare(root, list(debate.pilot_snapshots(pilot)), scheduled=True)
    case, = replay.load(root/"review.json")["cases"]
    assert case["facts"]["lending"]["usable_wallets"] == (0 if stale else 5)
    cid = case["id"]
    await debate.predict(root, run, chat=fixture_chat)
    assert debate.report(root, run)["completed"] == dict.fromkeys(debate.ARMS, 1)
    # Synthetic labels only, isolated in this test's temporary SQLite database.
    cohort = entry.freeze("ETH", reviewed)
    state = entry.saved_inputs("ETH", cohort)
    for reviewer in annotation.REVIEWERS:
        answers = {c["case_id"]: dict(label="REFINANCING", evidence="fixture") for c in reviewed}
        annotation.import_submission(reviewer, reviewer, answers, *state, path=entry.round_path("ETH", cohort))
    trace = pilot/"replays/ETH/replay.json"
    reference = dict(asset="ETH", source_cohort=entry.cohort_id("ETH", cases), trace_cohort=cohort)
    write(trace, receipt(reference, DEADLINE))
    frozen, saved = tmp_path/"packet.json", tmp_path/"replay.json"
    replay.main(["from-study", str(root), str(run), str(pilot), "ETH", str(frozen)])
    replay.main(["run", str(frozen), str(saved)])
    removal = replay.evidence_removal(replay.load(frozen))
    assert interactive_replay(tmp_path, monkeypatch, market, reviewed, cohort, wallets) == removal["baseline"]
    if stale:
        assert {r["cutoff_status"] for r in replay.load(frozen)["wallets"]} == {"expired"}
        assert removal["baseline"]["usable_wallets"] == 0
        assert removal["baseline"]["decision"] == "WAIT" and removal["baseline"]["score"] is None
        return
    assert removal["baseline"]["decision"] == "ENTER" and removal["baseline"]["score"] == 80
    adjusted = replay.load(frozen)
    adjusted["wallets"][0]["chain_time"] = "2026-12-15T07:00:00Z"
    with pytest.raises(ValueError, match="changed frozen replay"):
        replay.sensitivity(adjusted)
    assert len(removal["variants"]) == 17 and all(x["decision"] == "WAIT" for x in removal["variants"])
    kit = tmp_path/"kit"
    analyst_replay.make_kit(kit, [frozen], [saved])
    with (kit/"analyst/responses.csv").open() as handle:
        case = next(csv.DictReader(handle))["case_id"]
    submission = tmp_path/"response.csv"
    submission.write_text(f"case_id,analyst_id,decision,score,reasons\n{case},fixture,ENTER,80,\n")
    assert empirical_readiness.score_analyst(kit, submission)["numeric_accuracy"] == 1
    # A later reconstruction stays visible in the audit but earns no history points.
    write(trace, receipt(reference, LATE))
    late = tmp_path/"late.json"
    replay.export_study(root, run, pilot, "ETH", late)
    assert replay.load(late)["replay_status"] == "late"
    assert replay.evidence_removal(replay.load(late))["baseline"]["score"] is None
    write(trace, dict(receipt(reference, LATE), saved_at_utc=EARLY, completed_at_utc=EARLY))
    with pytest.raises(ValueError, match="receipt"):
        replay.export_study(root, run, pilot, "ETH", tmp_path/"backdated.json")
    write(trace, dict(reference, saved_at_utc=EARLY))
    legacy = tmp_path/"legacy.json"
    replay.export_study(root, run, pilot, "ETH", legacy)
    assert replay.load(legacy)["replay_status"] == "unverified"
    assert replay.evidence_removal(replay.load(legacy))["baseline"]["score"] is None
    prediction = run/cid/"debate_fused/prediction.json"
    original = replay.load(prediction)
    for edit in (dict(verdict="reject"), dict(stances={})):
        write(prediction, dict(original, **edit))
        with pytest.raises(ValueError, match="changed prediction"):
            replay.export_study(root, run, pilot, "ETH", tmp_path/"altered.json")
    write(prediction, original)
    # Same counts, different health factor. Never silently change the wallet evidence.
    record = replay.load(folder/"wallets.json")
    record["data"][0]["health_factor"] = 1.9
    write(folder/"wallets.json", record)
    with pytest.raises(ValueError, match="differ"):
        replay.export_study(root, run, pilot, "ETH", tmp_path/"changed.json")


@pytest.mark.anyio
async def test_reconstruction_receipt_uses_completion_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"history")
    cases = packet()["cases"]
    cohort = entry.freeze("ETH", cases)
    observed = "2000-01-01T00:00:00Z"

    async def fake_reconstruction(symbol, source, url):
        return source, [{"status": "replayed"} for _ in source], "fixture"

    monkeypatch.setattr(stage_c_replay, "reconstruct_cases", fake_reconstruction)
    path = tmp_path/"trace.json"
    await stage_c_replay.replay(cohort, None, path, observed_at=observed)
    trace = replay.load(path)
    assert trace["observed_at"] == observed
    assert timing.replay_completion(trace) > entry.timestamp(observed)
