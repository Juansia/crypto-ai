import json

import pytest
from eth_utils import keccak

from app import entry_sol, onchain, stage_c_evidence
from experiments import stage_c_replay as replay


def word(n):
    return "0x" + format(n, "064x")


def test_unwrap_can_use_direct_counterparty_only():
    logs = [dict(address="asset", data=word(n), topics=[replay.TRANSFER, word(a), word(b)])
            for a, b, n in [(2, 1, 3), (3, 4, 100)]]
    logs.append(dict(address="asset", topics=[next(iter(replay.WRAP_EVENTS)), word(1)]))
    assert replay.selected_wallet_log(logs, "asset", {word(1)}) == (word(2), -3)


def test_layout_requires_matching_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("STAGE_C_LAYOUT_DIR", str(tmp_path))
    key = "0x" + keccak(hexstr="0x6001").hex()
    artifact = {"deployedBytecode": {"object": "0x6001"}, "storageLayout": {
        "storage": [{"label": "balances", "slot": "6", "offset": 0, "type": "m"}],
        "types": {"m": {"label": "mapping(address => uint256)"}}}}
    path = tmp_path / (key + ".json")
    path.write_text(json.dumps(artifact))
    assert replay.storage_layout({"runtime_keccak256": key})["fields"][0]["slot"] == "6"
    artifact["deployedBytecode"]["object"] = "0x6002"
    path.write_text(json.dumps(artifact))
    assert replay.storage_layout({"runtime_keccak256": key}) == {"status": "runtime mismatch"}


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["normal", "fallback", "numbered", "ignored", "liquidation", "wrong_order", "wrong_delta", "unrelated"])
async def test_indexed_replay(monkeypatch, mode):
    asset, account = "0x" + "11"*20, "0x" + "22"*20
    row = dict(account=account, asset_contract=asset, tx_hash=word(8), block=20, network="ethereum")
    owner = onchain._topic(account)
    logs = [dict(address=onchain.AAVE_POOL, logIndex="0x3", data=owner,
                 topics=[next(iter(onchain.EVENTS)), onchain._topic(asset), owner]),
            dict(address=asset, data=word(9), topics=[replay.TRANSFER, word(4), word(5)]),
            dict(address=asset, data=word(2), topics=[replay.TRANSFER, word(4), owner])]
    if mode == "liquidation":
        logs[-1]["topics"] = [replay.TRANSFER, word(6), word(10)]
        logs[0].update(topics=[replay.LIQUIDATION.upper(), word(7), onchain._topic(asset), owner],
                       data=word(2) + word(3)[2:] + word(10)[2:] + word(0)[2:])
    if mode == "unrelated":
        logs.pop()
    async def rpc(client, url, method, params):
        if method == "eth_getTransactionReceipt":
            return dict(status="0x1", transactionHash=word(8), blockNumber="0x14",
                        blockHash=word(9), transactionIndex="0x0", logs=logs)
        if method == "eth_getBlockByNumber":
            return dict(hash=word(9), number="0x14", transactions=[word(7 if mode == "wrong_order" else 8)])
        if method == "eth_getStorageAt":
            return word(0)
        def pair(i):
            raw = "0x" + "".join(word(n)[2:] for n in (10**9, 10**8, 0, 8000, 7000, 10**18-1+i))
            return raw, word(0 if mode == "wrong_delta" else i*2)
        if method == "eth_callMany":
            if mode == "fallback":
                raise replay.StreamError("unsupported")
            return [[{"value": v} for v in pair(1 if mode == "ignored" else min(1, params[1]["transactionIndex"]))]]
        if method == "eth_call":
            if mode == "numbered" and params[1] != "0x14":
                raise replay.StreamError("Unsupported object selector")
            return pair(1)[int(params[0]["to"] == asset)]
        assert method == "debug_traceCall"
        if mode == "ignored":
            return {"output": pair(1)[int(params[0]["to"] == asset)]}
        if int(params[2]["txIndex"], 16) > 0:
            raise replay.StreamError("Transaction index out of range")
        return {"output": pair(int(params[2]["txIndex"], 16))[int(params[0]["to"] == asset)]}
    monkeypatch.setattr(replay, "read_rpc", rpc)
    if mode in ("ignored", "wrong_order", "wrong_delta", "unrelated"):
        with pytest.raises(replay.StreamError):
            await replay.trace_case(None, None, row)
        return
    trace = await replay.trace_case(None, None, row)
    if mode == "liquidation":
        assert trace["liquidations"] == [3]
    assert trace["after_method"] == "eth_call"
    assert trace["method"] == ("debug_traceCall" if mode == "fallback" else "eth_callMany")
    assert trace["before_boundary"] == "below_threshold" and trace["after_boundary"] == "at_threshold"
    assert trace["stage_c_trace"]["receipt_delta_in_base_units"] == "2"
    row.update(protocol="aave-v3", event_time="2026-01-01", case_id="1")
    row["provenance"] = stage_c_evidence.provenance(row, trace)
    assert "pre_tx_health_below_liquidation_boundary" in stage_c_evidence.packet(row)["distress_citations"]


def test_solana_order_and_vault_delta():
    row = {"tx_hash": "sig", "target_events": [{"obligation": "A"}]}
    block = {"signatures": ["sig"], "blockhash": "hash"}
    def balance(n):
        return [{"accountIndex": 0, "mint": entry_sol.ASSET_CONTRACT,
                 "uiTokenAmount": {"amount": str(n), "decimals": 9}}]
    transfer = {"programId": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "parsed": {"type": "transfer", "info": {"source": entry_sol.LIQUIDITY_VAULT,
                           "destination": "other", "amount": "3"}}}
    tx = {"transaction": {"message": {"accountKeys": [entry_sol.LIQUIDITY_VAULT], "instructions": [{}, {}]}},
          "meta": {"innerInstructions": [{"index": 1, "instructions": [transfer]}], "preTokenBalances": balance(10**17),
                   "postTokenBalances": balance(10**17-3)}}
    match = {"target_events": [{"obligation": "A", "outer_instruction_index": 1}]}
    result = replay.solana_evidence(row, block, tx, match)
    assert result["tx_index"] == 0 and result["vault_net_lamports"] == "-3"
    assert result["vault_transfers_match"] is True
    assert result["vault_transfers"] == [{"outer": 1, "inner": 0, "lamports": "-3"}]
    transfer["parsed"]["info"]["amount"] = "4"
    assert replay.solana_evidence(row, block, tx, match)["vault_transfers_match"] is False
    assert "pre_state_exact" not in result
    tx["meta"].pop("postTokenBalances")
    assert replay.solana_evidence(row, block, tx, match)["vault_net_lamports"] is None
    row["target_events"][0]["obligation"] = "B"
    with pytest.raises(replay.StreamError):
        replay.solana_evidence(row, block, tx, match)


def test_unknown_topic_does_not_mask_transfer():
    logs = [dict(address="asset", data=word(3), topics=[replay.TRANSFER, word(2), word(10).upper()]),
            dict(address="asset", topics=[word(9), word(10)])]
    assert replay.selected_wallet_log(logs, "asset", {word(10)}) == (word(10), 3)
    logs[0]["topics"].pop()
    with pytest.raises(replay.StreamError, match="Malformed"):
        replay.selected_wallet_log(logs, "asset", {word(10)})
