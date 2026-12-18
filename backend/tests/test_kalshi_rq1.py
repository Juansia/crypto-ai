import asyncio
import json

import pytest
import fakeredis
import httpx

from app import config, facts, kalshi, pipeline
from app.engines.verify import check, fact_values
from experiments import kalshi_rq1 as rq
from helpers import fake_api


requires_pilot = pytest.mark.skipif(
    not (rq.PILOT / "observations/ETH/snapshot.json").is_file(), reason="Requires the private five-coin pilot"
)


@pytest.fixture
def export():
    return kalshi.read_export(rq.FIXTURE, synthetic=True)


@pytest.mark.parametrize("symbol,ticker", list(zip(rq.COINS, (
    "KXETHPERP", "KXSOLPERP", "KXHYPEPERP", "KXAAVEPERP", "KXUNIPERP"))))
def test_as_of(export, symbol, ticker):
    evidence = kalshi.block(export, symbol, "2026-11-25T09:43:01Z")
    assert evidence["ticker"] == ticker
    assert all(row["status"] == "available" and row["ticker"] == ticker for row in evidence["fields"].values())
    for time, expected in [("09:40", "missing"), ("09:42", "missing"), ("09:48", "stale")]:
        row = kalshi.block(export, symbol, f"2026-11-25T{time}:00Z")["fields"]["bid_ask_spread"]
        assert row["status"] == expected and row["value"] is None


def test_alignment_and_unsettled(export):
    def block():
        return kalshi.block(export, "ETH", "2026-11-25T09:43:01Z")
    assert block()["funding_comparison"]["status"] == "aligned"
    export["hyperliquid_rows"][0]["window_start"] = "2026-11-25T07:00:00Z"
    assert block()["funding_comparison"]["status"] == "unavailable"
    next(r for r in export["rows"] if r["field"] == "settled_funding_rate")["settled"] = False
    assert block()["fields"]["settled_funding_rate"]["value"] is None


def test_cutoff_replay(export, monkeypatch):
    cutoff = "2026-11-25T09:44:00Z"
    for key in ("rows", "hyperliquid_rows"):
        export[key].append(dict(export[key][0], available_at=cutoff))
        export[key].append(dict(export[key][0], available_at="2026-11-25T09:45:00Z"))
    evidence, audit = rq.audited_block(export, "ETH", cutoff)
    assert evidence["funding_comparison"]["status"] == "aligned"
    assert audit["excluded_rows"] == {"rows": 2, "hyperliquid_rows": 2}
    assert audit["full_block_sha256"] == audit["truncated_block_sha256"] == rq.digest(evidence)

    original = kalshi.block
    def leaking_block(data, symbol, as_of):
        result = original(data, symbol, as_of)
        result["future_row_visible"] = any(row["available_at"] == cutoff for row in data["rows"])
        return result

    monkeypatch.setattr(kalshi, "block", leaking_block)
    with pytest.raises(rq.CutoffMismatch, match="ETH"):
        rq.audited_block(export, "ETH", cutoff)


def test_source_permissions(tmp_path):
    with pytest.raises(ValueError):
        kalshi.read_export(rq.FIXTURE)
    p = tmp_path / "export.json"
    p.write_text(json.dumps(dict(kind="approved_research", permission=dict(reference="grant", storage=True))))
    with pytest.raises(ValueError):
        kalshi.read_export(p)


@requires_pilot
def test_conflicting_supplement_preserves_control_runs(tmp_path):
    fixture = rq.load(rq.FIXTURE)
    fixture["rows"].append(dict(fixture["rows"][0], value=42))
    path = tmp_path / "conflict.json"
    rq.save(path, fixture)
    pairs = asyncio.run(rq.benchmark(tmp_path / "runs", rq.PILOT, path, smoke=True, seed=7))
    for profile in ("combined", "economy"):
        pair = pairs["ETH/" + profile]
        assert pair["base"]["status"] == "ok"
        assert pair["plus"]["status"] == "failed"
        assert pair["verdict_changed"] is None


@requires_pilot
def test_funding_comparison_claim_provenance(export):
    from app.stage_a_snapshot import freeze
    from experiments.stage_a_claims import packet
    snap = rq.load(rq.PILOT / "observations/ETH/snapshot.json")["data"]
    snap["kalshi"] = kalshi.block(export, "ETH", snap["as_of"])
    path = "kalshi.funding_comparison.hyperliquid.value"
    row = snap["kalshi"]["funding_comparison"]["hyperliquid"]
    note = {"claims":[{"claim_text":"Funding was positive.", "snapshot_field_paths":[path],
                       "unit_or_window":"settled window"}]}
    review = packet(note, snap, "id", freeze(snap)["field_manifest"], snap["as_of"])
    field, = review["claims"][0]["evidence_fields"]
    assert field == {"path":path, "value":row["value"], "instrument":row["ticker"],
                     "source":row["source"], "unit":row["unit"], "source_timestamp":row["observed_at"],
                     "observation_interval":row["window_start"] + "/" + row["window_end"]}


def test_configured_stage_a_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "empty-approved-format.json"
    rq.save(path, dict(kind="approved_research", permission=dict(reference="test only", storage=True,
                 model_inference=True), rows=[]))
    monkeypatch.setattr(config, "KALSHI_RESEARCH_EXPORT", str(path))
    async def build():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_api)) as http:
            return await facts.build(http, fakeredis.FakeAsyncRedis(decode_responses=True), "ETH")
    snap = asyncio.run(build())
    assert snap["kalshi"]["cutoff"] == snap["as_of"]
    assert all(r["status"] == "missing" for r in snap["kalshi"]["fields"].values())


@requires_pilot
def test_empty_export_and_failed_snapshot(tmp_path):
    frozen = tmp_path / "inputs"
    rq.save(frozen / "observations/ETH/snapshot.json", rq.load(rq.PILOT / "observations/ETH/snapshot.json"))
    path = tmp_path / "fixture.json"
    rq.save(path, {"kind": "synthetic", "rows": []})
    root = tmp_path / "offline"
    pairs = asyncio.run(rq.benchmark(root, frozen, path, smoke=True, seed=0))
    assert pairs["SOL/combined"]["base"]["status"] == "failed"
    assert pairs["SOL/combined"]["verdict_changed"] is None
    for path in (root / "runs").glob("*.json"):
        run = rq.load(path)
        if run["symbol"] == "ETH" and run["kalshi"]:
            assert run["raw"]["risk_notes"] == "Spread unavailable."
            assert run["displayed"]["risk_notes"] == run["raw"]["risk_notes"]
            assert run["cited_evidence"] == {}
        if run["symbol"] != "ETH":
            assert run["failure"] and run["usage"]["input_tokens"] is None


@pytest.mark.parametrize("profile", ["economy", "combined"])
@requires_pilot
def test_all_six_prompts(export, profile):
    snap = rq.load(rq.PILOT / "observations/ETH/snapshot.json")["data"]
    block = snap["kalshi"] = kalshi.block(export, "ETH", snap["as_of"])
    calls = []
    async def spy(system, user, required):
        facts = json.JSONDecoder().raw_decode(user.split("FACTS:\n")[1])[0]
        assert facts["kalshi"] == block
        calls.append(required)
        if "trade_decision" in required:
            assert "[kalshi.FIELD@TIMESTAMP]" in system
        return await rq.scripted_chat(system, user, required)
    async def debate():
        return dict([e async for e in pipeline.run_debate(spy, snap, "seven days", profile=profile, paper_mode=True, legacy_replay=True)])
    note = asyncio.run(debate())["synthesis"]
    assert len(calls) == 6 and sum(c == ("argument",) for c in calls) == 4
    assert "[unverified]" not in note["risk_notes"] and kalshi.citations(note["risk_notes"], snap)
    invalid = note["risk_notes"].replace("09:42:00", "09:41:00")
    assert "[unverified]" in check(invalid, fact_values(snap), evidence=snap)[0]


@requires_pilot
def test_smoke_and_annotations(tmp_path):
    root = tmp_path / "smoke"
    pairs = asyncio.run(rq.benchmark(root, rq.PILOT, rq.FIXTURE, smoke=True, seed=10))
    assert len(pairs) == 10
    for symbol in rq.COINS:
        audit = rq.load(root / "cutoff_audits" / (symbol + ".json"))
        assert audit["symbol"] == symbol
        assert audit["full_block_sha256"] == audit["truncated_block_sha256"]
    for pair in pairs.values():
        assert pair["verdict_changed"] is False
        assert pair["plus"]["supported_rate"] is None
        assert pair["delta"]["input_tokens"] is None
    for p in (root / "runs").glob("*.json"):
        run = rq.load(p)
        assert run["status"] == "ok" and bool(run["cited_evidence"]) == run["kalshi"]
        assert (run["base_snapshot_id"] != run["snapshot_id"]) == run["kalshi"]
        review = root / "review" / p.name
        packet = rq.load(review)
        assert not {"model", "profile", "usage", "order"} & packet.keys()
        for unit, label in zip(packet["units"], ["supported", "contradicted", "insufficient", ""]):
            unit["claims"][0]["label"] = label
        rq.save(review, packet)
    result = rq.summarize(root)["ETH/economy"]["base"]
    assert result["coverage"] == 0.75 and result["supported_rate"] == 1 / 3
