import csv
import json

import httpx
import pytest

from app import config, onchain, prestate
from experiments import intent_study

pytestmark = pytest.mark.anyio
ACCOUNT = "0x" + "11" * 20
TX = "0x" + "22" * 32
BLOCK_HASH = "0x" + "33" * 32
TOKEN = "0x" + "44" * 20
BLOCK = 19_000_000
URL = "https://archive.invalid/credential"
OUTPUT = "0x" + "".join(f"{word:064x}" for word in (2_500 * 10**8, 600 * 10**8, 100 * 10**8,
                                                       8_200, 8_000, 3 * 10**18))


def rpc_result(result):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})


async def test_usd_valuation_reads_parent_state_and_requires_usd_base(monkeypatch):
    archive = prestate.Archive(None, URL)
    base = 123
    async def rpc(method, params):
        if method == "eth_chainId":
            return "0x1"
        assert params[1] == hex(BLOCK - 1)
        values = {"ADDRESSES_PROVIDER()": 11, "getPriceOracle()": 22, "BASE_CURRENCY()": base,
                  "BASE_CURRENCY_UNIT()": 10**8, "getAssetPrice(address)": 2 * 10**8, "decimals()": 6}
        for signature, value in values.items():
            if params[0]["data"][2:10] == prestate.function_signature_to_4byte_selector(signature).hex():
                return f"0x{value:064x}"
        pytest.fail("Unexpected oracle call")
    monkeypatch.setattr(archive, "_rpc", rpc)
    event = {"kind": "repay", "block": BLOCK, "raw": 3_000_000, "token": TOKEN}
    await archive.value_event(event)
    assert "amount_usd" not in event
    base = 0
    await archive.value_event(event)
    assert event["amount_usd"] == 6 and event["price_block"] == BLOCK - 1


@pytest.mark.parametrize("status,prior_height,expected", [
    ("legacy", BLOCK - 1, False), ("legacy", BLOCK, True), ("exact", BLOCK, False)])
async def test_stale_default_depends_on_boundary_and_prior_activity(monkeypatch, status, prior_height, expected):
    archive = prestate.Archive(None, "")
    async def position(*args):
        return {"pre_state": {}, "pre_state_status": status}
    async def events(*args):
        return [{"tx": "prior", "block": prior_height, "log": 0, "t": 5},
                {"tx": TX, "block": BLOCK, "log": 1, "t": 6}]
    monkeypatch.setattr(archive, "position", position)
    monkeypatch.setattr(intent_study, "account_events", events)
    obs = await intent_study.observe(None, {"block": BLOCK, "account": ACCOUNT, "tx_hash": TX}, archive)
    assert obs["state_is_stale"] is expected


def rpc_error(message, code=-32000):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": code, "message": message}})


def receipt(index):
    return {"transactionHash": TX, "blockHash": BLOCK_HASH, "blockNumber": hex(BLOCK),
            "status": "0x1", "transactionIndex": hex(index)}


def cursor_rejected():
    return rpc_error(f"transaction index {2**31 - 1} out of range for block {BLOCK_HASH}")


@pytest.mark.parametrize("index", [0, 2])
async def test_trace_reads_exact_transaction_boundary_in_target_block(index):
    indices = []

    def handle(request):
        rpc = json.loads(request.content)
        if rpc["method"] == "eth_chainId":
            return rpc_result("0x1")
        if rpc["method"] == "eth_getTransactionReceipt":
            assert rpc["params"] == [TX]
            return rpc_result(receipt(index))
        assert rpc["method"] == "debug_traceCall"
        call, block, options = rpc["params"]
        assert call == {"to": onchain.AAVE_POOL, "data": "0xbf92857c" + "0" * 24 + ACCOUNT[2:]}
        assert block == BLOCK_HASH
        assert "blockOverrides" not in options and "stateOverrides" not in options
        assert options["tracer"] == "callTracer"
        indices.append(int(options["txIndex"], 16))
        if len(indices) == 1:
            return cursor_rejected()
        return rpc_result({"output": OUTPUT})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        found = await prestate.Archive(http, URL).position(ACCOUNT, TX, BLOCK)

    # Zero uses block-start state and two includes transactions zero and one, excluding the target.
    assert indices == [2**31 - 1, index]
    assert found["pre_state_status"] == prestate.EXACT
    assert found["pre_state_block_hash"] == BLOCK_HASH
    assert found["pre_state_tx_index"] == index
    assert found["pre_state"] == {"collateral_usd": 2500.0, "debt_usd": 600.0, "available_borrow_usd": 100.0,
                                  "liquidation_threshold_pct": 82.0, "max_ltv_pct": 80.0, "health_factor": 3.0}


@pytest.mark.parametrize("failure", ["ignores_index", "unsupported", "bad_trace", "wrong_block", "wrong_chain"])
async def test_unproven_or_inconsistent_endpoint_has_no_state(failure):
    trace_calls = []

    def handle(request):
        rpc = json.loads(request.content)
        if rpc["method"] == "eth_chainId":
            return rpc_result("0x5" if failure == "wrong_chain" else "0x1")
        if rpc["method"] == "eth_getTransactionReceipt":
            result = receipt(2)
            if failure == "wrong_block":
                result["blockNumber"] = hex(BLOCK + 1)
            return rpc_result(result)
        assert rpc["method"] == "debug_traceCall"
        trace_calls.append(rpc["params"][2]["txIndex"])
        if failure == "ignores_index":
            return rpc_result({"output": OUTPUT})  # plausible ABI output from end-of-block state
        if failure == "unsupported":
            return rpc_error(f"Method is unsupported for {URL}", -32601)
        if len(trace_calls) == 1:
            return cursor_rejected()
        return rpc_result({"output": "0x1234"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        found = await prestate.Archive(http, URL).position(ACCOUNT, TX, BLOCK)

    assert found["pre_state_status"] == prestate.UNAVAILABLE
    assert found["pre_state"] is None
    assert "credential" not in repr(found) and "pre_state_block_hash" not in found
    if failure in {"ignores_index", "unsupported"}:
        assert trace_calls == [hex(2**31 - 1)]
    elif failure != "bad_trace":
        assert trace_calls == []


async def test_observe_uses_same_block_history_without_falling_back_to_previous_block(monkeypatch):
    monkeypatch.setattr(config, "AAVE_PRESTATE_RPC_URL", "")
    prior = {"tx": "previous", "block": BLOCK, "log": 15, "t": 1_710_000_000}
    target = {**prior, "tx": TX, "log": 16}
    future = {**prior, "tx": "future", "log": 17}

    async def events(_http, account, block):
        assert (account, block) == (ACCOUNT, BLOCK)
        return [prior, target, future]

    def no_http(_request):
        pytest.fail("No previous-block fallback is allowed")

    monkeypatch.setattr(intent_study, "account_events", events)
    async with httpx.AsyncClient(transport=httpx.MockTransport(no_http)) as http:
        observation = await intent_study.observe(http, {"account": ACCOUNT, "block": str(BLOCK), "tx_hash": TX})

    assert observation["target"] == [target]
    assert observation["history"] == [[prior]]
    assert prestate.status(observation) == prestate.UNAVAILABLE
    assert observation["pre_state"] is None


async def test_refresh_keeps_legacy_state_on_failure_and_upgrades_on_retry(tmp_path, monkeypatch):
    cases, observations = tmp_path / "cases.csv", tmp_path / "observations.json"
    case = {"id": "sample", "tx_hash": TX, "account": ACCOUNT, "block": str(BLOCK)}
    with cases.open("w", encoding="utf8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=case)
        writer.writeheader()
        writer.writerow(case)
    old = {**case, "target": [{"token": TOKEN}], "history": [[{"token": TOKEN}]], "state_is_stale": True,
           "pre_state": {"collateral_usd": 20}, "t": 1_710_000_000}
    initial = json.dumps({"tokens": {TOKEN: {"symbol": "TEST", "decimals": 18}}, "observations": [old]})
    observations.write_text(initial)
    monkeypatch.setattr(intent_study, "CASES", cases)
    monkeypatch.setattr(intent_study, "OBSERVATIONS", observations)
    monkeypatch.setattr(config, "AAVE_PRESTATE_RPC_URL", URL)

    attempted = []
    exact = {"pre_state_status": prestate.EXACT, "pre_state": {"collateral_usd": 22},
             "pre_state_block_hash": BLOCK_HASH, "pre_state_tx_index": 2, "pre_state_error": None}

    async def read(_archive, account, tx, block):
        assert (account, tx, block) == (ACCOUNT, TX, BLOCK)
        attempted.append(True)
        return prestate.unavailable("temporary failure") if len(attempted) == 1 else exact

    monkeypatch.setattr(prestate.Archive, "position", read)
    await intent_study.collect()
    assert attempted == [] and observations.read_text() == initial
    assert prestate.status(old) == prestate.LEGACY
    await intent_study.collect(refresh_pre_state=True)
    assert len(attempted) == 1 and observations.read_text() == initial
    await intent_study.collect(refresh_pre_state=True)
    assert len(attempted) == 2
    expected = {**old, **exact, "state_is_stale": False,
                "legacy_pre_state": old["pre_state"], "legacy_state_is_stale": True}
    assert json.loads(observations.read_text())["observations"] == [expected]
    await intent_study.collect(refresh_pre_state=True)
    assert len(attempted) == 2
