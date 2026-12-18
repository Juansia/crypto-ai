from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from app import entry_ethereum as eth
from experiments import annotation


NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)
ACCOUNT = "0x" + "11" * 20
TX = "0x" + "7f" * 32


@pytest.mark.skipif(not eth.intent_study.OBSERVATIONS.is_file(), reason="Requires the private Aave observations")
def test_archive_counts_real_contract_matches():
    cases = eth._archived(eth.CONTRACTS["ETH"], NOW)
    assert len({case["account"] for case in cases}) >= 5
    assert all(case["asset_contract"] == eth.CONTRACTS["ETH"] for case in cases)
    assert all(isinstance(case["block"], int) for case in cases)
    assert len(eth._recent(cases, 5)) == 5
    assert eth._archived(eth.CONTRACTS["ETH"], eth.STUDY_START) == []


def test_prior_review_and_exact_evidence_gate(tmp_path, monkeypatch):
    import json

    tx = {"platform": "Aave", "token": eth.CONTRACTS["AAVE"]}
    case = {"id": "one", "account": ACCOUNT, "tx_hash": TX, "block": 20_000_000, "t": 1710000000,
            "target": [tx], "history": [], "cohort": eth.intent_study.CONFIRMATORY, "pre_state_status": "exact",
            "pre_state": {"health_factor": 2}}
    observations = tmp_path / "observations.json"
    observations.write_text(json.dumps({"observations": [case]}))
    monkeypatch.setattr(eth.intent_study, "OBSERVATIONS", observations)
    monkeypatch.setattr(eth.intent_study, "RESULTS", tmp_path)
    # Source includes the full version of the packet in this miniature review round.
    inputs = lambda stored: ([{"id": "one"}], ["UP", "DOWN"], stored)
    monkeypatch.setattr(eth.intent_study, "annotation_inputs", inputs)
    args = inputs({"observations": [case]})
    db = tmp_path / annotation.DB_PATH.name
    monkeypatch.setattr(annotation, "_timestamp", lambda: "2026-03-01T00:00:00+00:00")
    rnd = annotation.create_round(*args, path=db)["round_id"]
    for reviewer, label in [("A", "UP"), ("B", "DOWN")]:
        annotation.save_label(reviewer, rnd, "one", label, "checked", *args, path=db)
        annotation.submit(reviewer, rnd, *args, path=db, identity=reviewer)
    assert not eth._archived(eth.CONTRACTS["AAVE"], NOW)[0]["review_final"]
    monkeypatch.setattr(annotation, "_timestamp", lambda: "2026-04-01T00:00:00+00:00")
    annotation.adjudicate(rnd, "one", "UP", "reviewed", "third", *args, path=db)
    assert eth._archived(eth.CONTRACTS["AAVE"], NOW)[0]["review_final"]
    assert not eth._archived(eth.CONTRACTS["AAVE"], datetime(2026, 3, 2, tzinfo=timezone.utc))[0]["review_final"]
    case["pre_state_status"] = "legacy"
    observations.write_text(json.dumps({"observations": [case]}))
    assert not eth._archived(eth.CONTRACTS["AAVE"], NOW)[0]["review_final"]


@pytest.mark.anyio
async def test_target_logs_require_exact_asset_pool_account_and_cutoff(monkeypatch):
    contract = eth.CONTRACTS["UNI"]
    topics = [next(iter(eth.onchain.EVENTS)), eth.onchain._topic(contract), eth.onchain._topic(ACCOUNT)]
    log = {"address": eth.onchain.AAVE_POOL, "topics": topics, "blockNumber": hex(eth.LAST_STUDY_BLOCK),
           "transactionHash": TX}
    wrong_reserve = {**log, "topics": [topics[0], eth.onchain._topic(eth.CONTRACTS["ETH"]), topics[2]]}
    removed = {**log, "removed": True, "transactionHash": "0x" + "12"*32}
    mock = AsyncMock(side_effect=[[wrong_reserve, removed, log], {"timestamp": hex(int(eth.STUDY_END.timestamp()) - 10)}])
    monkeypatch.setattr(eth.onchain, "_rpc", mock)
    monkeypatch.setattr(eth.config, "AAVE_PRESTATE_RPC_URL", "")
    observation = {"target": [log], "history": [], "pre_state": None, "pre_state_status": "unavailable"}
    monkeypatch.setattr(eth.intent_study, "observe", AsyncMock(return_value=observation))
    monkeypatch.setattr(eth, "_archived", lambda *args: [])
    result = await eth.loan_cases(None, NOW, "UNI", limit=1)
    target = result["cases"][0]
    assert target["account"] == ACCOUNT and target["tx_hash"] == TX and not target["review_final"]
    assert target["asset_contract"] == contract and target["protocol"] == "aave-v3"
    assert target["target"] == [log] and target["history"] == []
    query = mock.await_args_list[0].args[2][0]
    assert query["address"] == eth.onchain.AAVE_POOL and query["topics"][1] == eth.onchain._topic(contract)


@pytest.mark.anyio
@pytest.mark.parametrize("debt,hf,level,usable,debt_free", [
    (0, None, "none", True, True), (None, None, "none", False, False),
    (10, 1.1, "high", True, False), (10, None, "none", False, False),
])
async def test_wallet_denies_unobserved_risk(monkeypatch, debt, hf, level, usable, debt_free):
    record = {"position": {"debt_usd": debt, "health_factor": hf}, "as_of": NOW.isoformat(),
              "alert": {"level": level, "health_factor_only": level, "reasons": []}}
    monkeypatch.setattr(eth, "_risk_record", AsyncMock(return_value=record))
    risk = await eth.wallet_risk(None, None, {"network": "ethereum", "protocol": "aave-v3", "account": ACCOUNT})
    assert (risk["usable"], risk["debt_free"]) == (usable, debt_free)


@pytest.mark.anyio
@pytest.mark.parametrize("debt,hf,logs,expect_full", [
    (0, None, [], False), (100, 1.03, [], False), (100, 1.4, [], False), (100, 1.8, [{}], True),
])
async def test_irrelevant_dashboard_transfers_are_optional(monkeypatch, debt, hf, logs, expect_full):
    rpc = AsyncMock(side_effect=[{"number": hex(24_000_000), "timestamp": hex(int(NOW.timestamp()))}, logs])
    monkeypatch.setattr(eth.onchain, "_rpc", rpc)
    monkeypatch.setattr(eth.onchain, "position", AsyncMock(return_value={"debt_usd": debt, "health_factor": hf}))
    full = AsyncMock(return_value={"alert": {"level": "elevated"}})
    monkeypatch.setattr(eth.wallet, "build", full)
    await eth._risk_record(None, None, ACCOUNT)
    assert full.await_count == int(expect_full)
    assert rpc.await_count == (2 if hf is not None and hf >= 1.1 else 1)


@pytest.mark.anyio
@pytest.mark.parametrize("sent_to_lender,level", [(False, "elevated"), (True, "low")])
async def test_protocol_logs_respect_ordered_borrow_evidence(monkeypatch, sent_to_lender, level):
    stamp = int(NOW.timestamp())
    tokens = [eth.CONTRACTS["AAVE"], eth.CONTRACTS["ETH"]]
    pool_logs = []
    for i, kind in enumerate(("borrow", "supply")):
        sig = next(topic for topic, (name, _) in eth.onchain.EVENTS.items() if name == kind)
        pool_logs.append({"address": eth.onchain.AAVE_POOL, "blockNumber": hex(200 + i * 2),
                          "transactionHash": f"pool-{i}", "logIndex": "0x1",
                          "blockTimestamp": hex(stamp - 100 + 24 * i), "data": "0x" + "0"*127 + "1",
                          "topics": [sig, eth.onchain._topic(tokens[i]), eth.onchain._topic(ACCOUNT)]})
    lender = next(iter(eth.onchain.LENDERS))
    send = {"address": tokens[0], "blockNumber": hex(201), "transactionHash": "transfer",
            "logIndex": "0x1", "blockTimestamp": hex(stamp - 88), "data": "0x01",
            "topics": [eth.TRANSFER, eth.onchain._topic(ACCOUNT), eth.onchain._topic(lender)]}
    rpc = AsyncMock(side_effect=[pool_logs, [send] if sent_to_lender else []])
    monkeypatch.setattr(eth.onchain, "_rpc", rpc)
    alert = await eth._adjusted_alert(None, ACCOUNT, 202, stamp, 1.65)
    assert alert["level"] == level
    assert rpc.await_args_list[-1].args[2][0]["address"] == [tokens[0]]
