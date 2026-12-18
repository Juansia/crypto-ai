"""The paper verdict must never gain information by waiting for late sources."""
import sys
from contextlib import asynccontextmanager

import pytest

from app import entry, main, observation_cutoff as timing
from app.stage_a_artifacts import write
from app.stage_a_snapshot import freeze
from experiments import debate_risk_eval as study, evidence_window
from test_risk_review import snapshot

DEADLINE = "2026-12-15T08:00:00Z"
EARLY = "2026-12-15T07:59:59.999999Z"
LATE = "2026-12-15T08:00:00.000001Z"


def window(root, symbol="ETH", **ends):
    path = root / "protocol.json"
    protocol = study.load(path) if path.exists() else dict(coins=[], cutoff=DEADLINE, scheduled=True)
    protocol["coins"].append(symbol)
    write(path, protocol)
    market = dict(snapshot(), symbol=symbol, as_of=EARLY, market={"price": 100})
    market["stage_a"] = freeze(market, {"market": {"retrieval_time": EARLY}})
    network, protocol, token = entry.ROUTES[symbol]
    case = dict(network=network, protocol=protocol, asset_contract=token, case_id="id",
                account="one", tx_hash="hash", event_time=EARLY)
    wallet = dict(case_id="id", account="one", level="low", usable=True,
                  chain_time=DEADLINE, checked_at=DEADLINE)
    folder = root / "observations" / symbol
    for name, data in (("snapshot", market), ("lending", {"cases": [case]}), ("wallets", [wallet])):
        write(folder / (name + ".json"), dict(status="ok", started=EARLY, ended=ends.get(name, DEADLINE), data=data))
    return folder


@pytest.mark.anyio
async def test_common_inclusive_cutoff_and_surviving_asset(tmp_path, monkeypatch):
    pilot, root = tmp_path/"pilot", tmp_path/"study"
    window(pilot, "ETH", snapshot=EARLY)
    window(pilot, "AAVE", lending=EARLY)
    late = window(pilot, "UNI", wallets=LATE) / "wallets.json"
    raw = late.read_bytes()
    monkeypatch.setattr(sys, "argv", ["study", "prepare", str(root), "--pilot", str(pilot)])
    study.main()
    audit, = study.load(root/"eligibility.json")
    assert audit["eligible"] == ["AAVE", "ETH"]
    assert "wallets.ended" in audit["skipped"]["UNI"][1]
    assert raw == late.read_bytes()
    cases = study.load(root/"review.json")["cases"]
    assert len(cases) == 2
    for case in cases:
        data = study.load(root/"snapshots"/(case["id"] + ".json"))
        assert case["facts"]["as_of"] == data["as_of"] == "2026-12-15T08:00:00+00:00"
        assert data["stage_a"]["market_as_of"] == EARLY
        assert data["stage_a"]["field_manifest"]["market.price"]["source_timestamp"] == "unknown"
    await study.predict(root, root/"rules", rules_only=True, scheduled=True)
    assert study.report(root, root/"rules")["completed"] == dict.fromkeys(study.ARMS, 0) | {"rules": 2}


@pytest.mark.parametrize("name", ["snapshot", "wallets", "lending"])
@pytest.mark.parametrize("stamp", [LATE, None, "unknown", "2026-12-15T08:00:00"])
def test_receipts_do_not_extend_deadline(tmp_path, name, stamp):
    window(tmp_path, **{name: stamp})
    with pytest.raises(timing.CutoffError, match=name):
        list(study.pilot_snapshots(tmp_path))


@pytest.mark.parametrize("field", ["source_timestamp", "retrieval_time", "available_at"])
def test_future_market_field_never_reaches_review(tmp_path, field):
    path = window(tmp_path)/"snapshot.json"
    record = study.load(path)
    record["data"]["stage_a"]["field_manifest"]["market.price"][field] = LATE
    write(path, record)
    with pytest.raises(timing.CutoffError, match="market.price." + field):
        list(study.pilot_snapshots(tmp_path))


@pytest.mark.parametrize("field", ["chain_time", "checked_at", "as_of", "retrieval_time"])
def test_wallet_clock_skew_is_not_admitted(tmp_path, field):
    path = window(tmp_path)/"wallets.json"
    record = study.load(path)
    record["data"][0][field] = LATE
    write(path, record)
    with pytest.raises(timing.CutoffError, match=field):
        list(study.pilot_snapshots(tmp_path))


@pytest.mark.parametrize("kind", ["event_time", "read_time", "retrieval_time", "field", "as_of", "receipt", "missing"])
def test_imported_snapshot_cannot_bypass_cutoff(tmp_path, kind):
    window(tmp_path)
    data, = study.pilot_snapshots(tmp_path)
    stage = data["stage_a"]
    if kind == "field":
        stage["field_manifest"]["technical.1d.entry"]["retrieval_time"] = LATE
    elif kind == "as_of":
        data["as_of"] = LATE
    elif kind == "missing":
        del stage["observation_window"]
    elif kind == "receipt":
        stage["observation_window"]["received_at"]["lending"] = LATE
    else:
        stage["lending_sources"]["sources"][0][kind] = LATE
    with pytest.raises(timing.CutoffError):
        study.prepare(tmp_path/"round", [data], scheduled=True)
    assert not (tmp_path/"round").exists()


@pytest.mark.parametrize("field,value", [
    ("review_label", "approve"), ("forward_return", 2), ("retrieval_time", LATE),
    ("nested", [{"reference_verdict": "reduce"}]),
])
def test_hidden_labels_and_nested_late_data_are_rejected(tmp_path, field, value):
    window(tmp_path)
    data, = study.pilot_snapshots(tmp_path)
    with pytest.raises(timing.CutoffError, match="Unknown study"):
        timing.check_snapshot(dict(data, outcomes=["profit"]))
    data["technical"]["1d"][field] = value
    with pytest.raises(timing.CutoffError):
        study.prepare(tmp_path/"round", [data], scheduled=True)
    assert not (tmp_path/"round").exists()


def test_time_gate_preserves_original_rows_and_never_restores_invalid_readings():
    boundary, stale = "2026-12-15T07:45:00Z", "2026-12-15T07:44:59.999999Z"
    wallet = dict(usable=True, chain_time=boundary, level="low")
    inputs = [wallet, dict(wallet, chain_time=stale), dict(wallet, chain_time=None),
              dict(wallet, observation={"timestamp": LATE}), dict(wallet, observation={"timestamp": stale}),
              dict(wallet, usable=False)]
    rows = timing.wallets_at_cutoff(inputs, DEADLINE)
    assert [r["cutoff_status"] for r in rows] == [
        "available", "expired", "missing", "late", "expired", "unavailable"]
    assert [r["usable"] for r in rows] == [True, False, False, False, False, False]
    assert rows[0]["chain_age_seconds"] == 900
    assert all("cutoff_at" not in r for r in inputs)
    assert not timing.wallets_at_cutoff([rows[1]], EARLY)[0]["usable"]


def test_exploratory_observation_at_scheduled_time_cannot_change_groups(tmp_path):
    window(tmp_path)
    path = tmp_path/"protocol.json"
    write(path, dict(study.load(path), scheduled=False))
    with pytest.raises(timing.CutoffError, match="predeclared"):
        list(study.pilot_snapshots(tmp_path, scheduled=True))
    data, = study.pilot_snapshots(tmp_path)
    with pytest.raises(timing.CutoffError, match="predeclared"):
        study.prepare(tmp_path/"round", [data], scheduled=True)


def test_schedule_uses_the_actual_instant():
    assert timing.scheduled_cutoff(DEADLINE) == timing.scheduled_cutoff("2026-12-15T16:00:00+08:00")
    timing.scheduled_cutoff("2026-12-18T08:00:00+00:00")
    for invalid in (LATE, EARLY, "2026-12-15T08:00:00.000000001Z",
                    "2026-12-16T08:00:00Z", "2026-12-15T08:00:00"):
        with pytest.raises(timing.CutoffError):
            timing.scheduled_cutoff(invalid)


def test_all_ineligible_leaves_audit_without_verdict_round(tmp_path, monkeypatch):
    pilot, root = tmp_path/"window", tmp_path/"study"
    path = window(pilot)/"lending.json"
    data = study.load(path)
    data["data"]["cases"][0]["retrieval_time"] = LATE
    write(path, data)
    monkeypatch.setattr(sys, "argv", ["study", "prepare", str(root), "--pilot", str(pilot)])
    with pytest.raises(SystemExit) as exc:
        study.main()
    assert exc.value.code != 0
    audit, = study.load(root/"eligibility.json")
    assert "retrieval_time" in audit["skipped"]["ETH"][1]
    assert not (root/"review.json").exists() and not (root/"round.sqlite3").exists()


def test_nested_prediction_availability_and_future_contract_expiry():
    data = dict(snapshot(), as_of=DEADLINE, eth_prediction={"quote": {"close_time": LATE}})
    cutoff = timing.scheduled_cutoff(DEADLINE)
    timing.check_market(data, cutoff)
    data["kalshi"] = {"funding_comparison": {"hyperliquid": {"observed_at": EARLY, "available_at": LATE}}}
    with pytest.raises(timing.CutoffError, match="available_at"):
        timing.check_market(data, cutoff)


@pytest.mark.anyio
async def test_capture_refuses_past_or_shifted_retry_before_network(tmp_path):
    out = tmp_path/"new"
    with pytest.raises(ValueError, match="Past windows"):
        await evidence_window.capture(out, cutoff="2020-01-03T08:00:00Z")
    window(tmp_path)
    with pytest.raises(ValueError, match="retry"):
        await evidence_window.capture(out, tmp_path, cutoff="2026-12-18T08:00:00Z")
    assert not out.exists()


@pytest.mark.anyio
async def test_capture_records_deadline_before_collection(tmp_path, monkeypatch):
    out = tmp_path/"new"
    @asynccontextmanager
    async def offline():
        yield None
    async def collect(root, symbol, client, cache, cutoff):
        protocol = study.load(root/"protocol.json")
        assert protocol["cutoff"] == cutoff.isoformat()
        assert protocol["scheduled"] is True
    for key in ("SOLANA_RPC_URL", "HYPERLEND_ARCHIVE_RPC_URL", "HYPERLEND_PRESTATE_RPC_URL"):
        monkeypatch.setenv(key, "offline")
    for key in ("KALSHI_RESEARCH_EXPORT", "AAVE_PRESTATE_RPC_URL"):
        monkeypatch.setattr(evidence_window.config, key, None)
    monkeypatch.setattr(evidence_window.net, "client", offline)
    monkeypatch.setattr(evidence_window, "collect", collect)
    await evidence_window.capture(out, cutoff="2099-01-02T08:00:00Z")
    assert (out/"finished.json").exists()


@pytest.mark.anyio
async def test_interactive_paper_debate_rejects_late_field_before_model(monkeypatch):
    data = dict(snapshot(), as_of=DEADLINE, market={"price": 100})
    data["stage_a"] = freeze(data, {"market": {"retrieval_time": LATE}})
    async def fake(*args):
        return data
    monkeypatch.setattr(main.facts, "build", fake)
    for name in ("http", "redis"):
        monkeypatch.setattr(main.app.state, name, None, raising=False)
    chain = entry.debate_inputs([], [])
    events = [event async for event in main._analysis_events("SOL", "test", "paper", "economy", chain=chain)]
    assert len(events) == 1 and events[0][0] == "error"
    assert "market.price.retrieval_time" in events[0][1]["message"]
