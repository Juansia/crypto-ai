"""Exercise the five-coin API, including independent submissions for a frozen cohort."""
from datetime import datetime, timezone
import json

from fastapi.testclient import TestClient
import pytest

from app import entry, entry_ethereum, entry_hype, entry_sol, main
from experiments import entry_prestate


class Cache(dict):
    async def get(self, key):
        return super().get(key)

    async def set(self, key, value, ex):
        self[key] = value


def row(symbol, i):
    network, protocol, token = entry.ROUTES[symbol]
    return dict(network=network, protocol=protocol, asset_contract=token, case_id=f"case-{i}",
                tx_hash=f"tx-{i}", account=f"owner-{i}", event_time=f"2024-12-{i+1:02}T00:00:00+00:00",
                pre_state_exact=False, block=500 + i)


def result(client, symbol, cohort):
    response = client.get(f"/api/entry/{symbol}", params={"cohort": cohort})
    assert response.status_code == 200
    blocks = response.text.strip().split("\n\n")
    assert blocks[-1].startswith("event: result\n")
    return json.loads(blocks[-1].split("\ndata: ")[1])


def test_explicit_reconstruction_preserves_original_cohort(tmp_path, monkeypatch):
    from experiments import stage_c_replay
    from app.stage_c_evidence import provenance
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path)
    monkeypatch.setattr(main.app.state, "http", object(), raising=False)
    monkeypatch.setattr(main.app.state, "redis", Cache(), raising=False)
    original = entry.freeze("ETH", [row("ETH", i) for i in range(5)])
    async def reconstruct(symbol, rows, url):
        return [dict(c, provenance=provenance(c, reason="Archive missing")) for c in rows], [], None
    monkeypatch.setattr(stage_c_replay, "reconstruct_cases", reconstruct)
    client = TestClient(main.app)
    response = client.post(f"/api/entry/ETH/cohorts/{original}", params={"reconstruct": True, "policy_version": "zones_v3"})
    assert response.status_code == 200
    saved = response.json()["cohort"]
    assert saved != original
    rows = client.get("/api/entry/ETH/cases", params={"cohort": saved}).json()["cases"]
    assert all(c["provenance"]["failure_reason"] == "Archive missing" for c in rows)
    assert all("provenance" not in c for c in entry.saved_inputs("ETH", original)[2]["cases"])


@pytest.mark.parametrize("symbol", list(entry.ROUTES))
def test_from_coin_selection_to_after_independent_review(symbol, tmp_path, monkeypatch):
    cases = [row(symbol, i) for i in range(5)]
    async def discover(*args):
        return {"cases": cases + [cases[0], dict(cases[1], asset_contract="foreign-token")]}
    async def risk(*args):
        return {"usable": True, "debt_free": False, "slot": 123,
                "observation": {"timestamp": int(datetime.now(timezone.utc).timestamp())},
                "level": "elevated" if args[-1]["case_id"] == "case-0" else "low"}
    async def block_time(http, method, params):
        assert method == "getBlockTime" and params == [123]
        return int(datetime.now(timezone.utc).timestamp())
    monkeypatch.setattr(entry_sol, "_rpc", block_time)
    async def batch(http, rows, cutoff=None):
        return [await risk(c) for c in rows]
    async def market(asset, question, mode, profile, *, chain):
        assert chain["counts"]["linked_cases"] == chain["counts"]["usable_wallets"] == 5
        assert asset == symbol and mode == "paper" and profile == "economy"
        yield "synthesis", {"trade_decision": "approve",
                            "paper_plan": {"reference_entry": 100, "stop_loss": 90, "take_profit": 115}}
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path)
    monkeypatch.setattr(main.app.state, "http", object(), raising=False)
    monkeypatch.setattr(main.app.state, "redis", Cache(), raising=False)
    monkeypatch.setattr(main, "_analysis_events", market)
    adapter = {"SOL": entry_sol, "HYPE": entry_hype}.get(symbol, entry_ethereum)
    monkeypatch.setattr(adapter, "loan_cases", discover)
    monkeypatch.setattr(adapter, "wallet_risk", risk)
    monkeypatch.setattr(entry_hype, "wallet_risks", batch)
    if symbol in ("ETH", "AAVE", "UNI"):
        monkeypatch.setattr(adapter, "wallet_risks", batch)
    client = TestClient(main.app)
    discovery = client.get(f"/api/entry/{symbol}/cases").json()
    assert len(discovery["cases"]) == 5 and discovery["discovery_id"]
    token = client.post(f"/api/entry/{symbol}/cohorts/{discovery['discovery_id']}").json()["cohort"]
    assert result(client, symbol, token)["score"] is None
    archives = []
    for case in cases[:3]:
        archived = {k: case[k] for k in ("network", "protocol", "asset_contract", "account", "tx_hash", "case_id")}
        archives.append({**archived, "block_or_slot": case["block"], "transaction_index": 0,
                         "boundary": "immediately_before_transaction", "source": "fixture", "method": "test replay",
                         "position": {"debt_usd": 10, "collateral_usd": 20}})
    new = entry_prestate.attach(symbol, token, archives)
    scope = {"asset": symbol, "cohort": new}
    for reviewer in ["A", "B"]:
        path = "/api/intent-labels/" + reviewer
        view = client.get(path, params=scope).json()
        for case in view["cases"]:
            saved = client.put(path + "/" + case["id"], params=scope, json={
                "round_id": view["round_id"], "label": "REFINANCING", "evidence": "fixture"})
            assert saved.status_code == 200
        assert client.post(path + "/submission", params=scope, json={
            "round_id": view["round_id"], "reviewer_id": reviewer}).status_code == 200
        if reviewer == "A":
            assert result(client, symbol, new)["score"] is None
    scored = result(client, symbol, new)
    assert (scored["decision"], scored["score"], scored["wallet_points"], scored["coverage_points"]) == ("ENTER", 86, 24, 12)
    assert result(client, symbol, token)["decision"] == "WAIT"
    other = "UNI" if symbol != "UNI" else "SOL"
    assert client.get(f"/api/entry/{other}", params={"cohort": new}).status_code == 404


def test_cutoff_contract_case_sensitivity_and_invalid_market_levels():
    valid = row("SOL", 0)
    invalid = [dict(valid, asset_contract=valid["asset_contract"].lower()), row("SOL", 4), row("HYPE", 0)]
    assert len(entry.select_cases("SOL", [valid, *invalid], datetime(2024, 12, 2, tzinfo=timezone.utc))) == 1
    verdict = entry.decision({"trade_decision": "approve", "paper_plan": {"reference_entry": float("nan")}}, [], [])
    assert verdict["score"] is None and verdict["decision"] == "WAIT"
    missing_verdict = entry.decision({"levels": {"reference_entry": 100, "stop_loss": 90, "take_profit": 115}}, [], [])
    assert missing_verdict["market_points"] is None
    assert missing_verdict["missing"][0] == "A requires a completed risk-manager verdict."


@pytest.mark.parametrize("verdict,expected_score,decision", [("approve", 80, "ENTER"), ("reduce", 65, "WAIT"), ("reject", 30, "WAIT")])
def test_threshold_and_missing_risk(verdict, expected_score, decision):
    cases = [dict(row("UNI", i), pre_state_exact=True, review_final=i < 3) for i in range(5)]
    risks = [{"case_id": c["case_id"], "account": c["account"], "usable": True,
              "level": "low" if i < 3 else "high"} for i, c in enumerate(cases)]
    market = {"trade_decision": verdict, "paper_plan": {"reference_entry": 100, "stop_loss": 90, "take_profit": 115}}
    scored = entry.decision(market, cases, risks)
    assert (scored["score"], scored["decision"]) == (expected_score, decision)
    risks[-1]["usable"] = False
    assert entry.decision(market, cases, risks)["score"] is None
