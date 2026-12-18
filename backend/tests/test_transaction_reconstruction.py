import json

import pytest
from eth_utils import keccak

from app import entry, entry_sol, onchain, risk_grade, stage_c_evidence
from experiments import stage_c_replay as replay


def word(n):
    return "0x" + format(n, "064x")


def transfer(sender, receiver, amount, index=0):
    return dict(address="asset", data=word(amount), logIndex=hex(index),
                topics=[replay.TRANSFER, word(sender), word(receiver)])


@pytest.mark.parametrize("logs", [
    [transfer(1, 2, 0), transfer(2, 3, 500, 1)],
    [transfer(1, 1, 200)],
    [transfer(1, 2, 7), transfer(2, 1, 7, 1), transfer(2, 3, 500, 2)],
    [transfer(1, 2, 7), transfer(2, 3, 500, 1)],
    [dict(transfer(1, 2, 1), removed=True), transfer(2, 3, 7, 1)],
    [transfer(1, 0, 1), transfer(0, 3, 10, 1)],
])
def test_no_zero_unrelated_or_mixed_counterparty_link(logs):
    logs = logs + [dict(address="asset", topics=[next(iter(replay.WRAP_EVENTS)), word(1)])]
    with pytest.raises(replay.StreamError, match="No unambiguous"):
        replay.selected_wallet_log(logs, "asset", {word(1), word(0)})


def test_prefers_account_and_preserves_integer_precision():
    amount = 2**200 + 7
    logs = [transfer(1, 2, amount, 3), transfer(3, 1, amount+2, 8)]
    owner, delta, proof = replay._reserve_witness(logs, "asset", {word(1), word(2)}, word(1))
    assert (owner, delta, proof["scope"]) == (word(1), 2, "lending_account")
    assert [m["delta_atomic"] for m in proof["movements"]] == [str(-amount), str(amount+2)]
    assert [m["log_index"] for m in proof["movements"]] == [3, 8]
    with pytest.raises(replay.StreamError, match="Ambiguous"):
        replay.selected_wallet_log([logs[0], logs[0]], "asset", {word(1)})
    with pytest.raises(replay.StreamError, match="Malformed"):
        replay.selected_wallet_log([transfer(2**160, 1, 2)], "asset", {word(1)})


def witness_case():
    from test_evidence_removal import packet
    case = packet()["cases"][0]
    case["account"] = "0x" + word(1)[-40:]
    logs = [transfer(2, 1, 8, 4), transfer(1, 2, 3, 9),
            dict(address="asset", topics=[next(iter(replay.WRAP_EVENTS)), word(1)])]
    owner, net, proof = replay._reserve_witness(logs, "asset", {word(1)}, word(1))
    trace = case["provenance"]["trace"]
    trace["source_events"] = [dict(log_index=2, action="withdraw", participant=case["account"])]
    trace["stage_c_trace"] = dict(proof, owner="0x" + owner[-40:], contract=case["asset_contract"],
                                   before_atomic="13", after_atomic="8", receipt_delta_in_base_units=str(net))
    case["provenance"] = stage_c_evidence.provenance(case, trace)
    return case


@pytest.mark.parametrize("edit", [
    lambda w: w.update(after_atomic="7"),
    lambda w: w.update(scope="lending_account"),
    lambda w: w["participants"].append("0x"+"aa"*20),
    lambda w: w.update(contract="0x"+"aa"*20),
    lambda w: w["movements"][0].update(peer="0x"+"aa"*20),
    lambda w: w["movements"][0].update(delta_atomic="-7"),
    lambda w: w["movements"].reverse(),
    lambda w: w.pop("movements"),
    lambda w: w.clear(),
])
def test_recheck_witness_before_credit(edit):
    case = witness_case()
    audit = case["provenance"]
    assert stage_c_evidence.witness_check(audit) == "direct_counterparty"
    assert risk_grade.historical(case)["points"] is not None
    assert entry.debate_inputs([case], [])["counts"]["exact_pre_states"] == 1
    edit(audit["trace"]["stage_c_trace"])
    assert stage_c_evidence.witness_check(audit) == "inconsistent"
    assert risk_grade.historical(case)["points"] is None
    assert entry.debate_inputs([case], [])["counts"]["exact_pre_states"] == 0
    with pytest.raises(ValueError, match="Inconsistent"):
        stage_c_evidence.provenance(case, audit["trace"])


def test_transfer_ledger_stays_out_of_independent_analyst_kit(tmp_path):
    from experiments import analyst_replay
    from test_evidence_removal import packet

    original = packet()
    case = witness_case()
    original["cases"][0] = case
    original["wallets"][0]["account"] = case["account"]
    path = tmp_path/"private.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    analyst_replay.make_kit(tmp_path/"kit", [path])
    public, = (tmp_path/"kit/analyst").glob("*.json")
    material = public.read_text(encoding="utf-8")
    witness = case["provenance"]["trace"]["stage_c_trace"]
    assert "movements" not in material and "source_events" not in material
    assert case["account"] not in material and witness["owner"] not in material


def test_legacy_delta_is_distinct_from_current_transfer_evidence():
    case = witness_case()
    audit = case["provenance"]
    check = audit["trace"]["stage_c_trace"]
    for k in ("movements", "scope", "version", "participants"):
        del check[k]
    assert stage_c_evidence.witness_check(audit) == "inconsistent"
    del audit["witness_version"]
    assert stage_c_evidence.witness_check(audit) == "legacy_other_address"
    check["owner"] = case["account"]
    assert stage_c_evidence.witness_check(audit) == "legacy_account"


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
@pytest.mark.parametrize("mode", ["normal", "fallback", "numbered", "ignored", "liquidation", "wrong_order",
                                  "wrong_delta", "unrelated", "foreign_log"])
async def test_indexed_replay(monkeypatch, mode):
    asset, account = "0x" + "11"*20, "0x" + "22"*20
    row = dict(account=account, asset_contract=asset, tx_hash=word(8), block=20, network="ethereum")
    owner = onchain._topic(account)
    logs = [dict(address=onchain.AAVE_POOL, logIndex="0x3", data=owner + word(2)[2:],
                 topics=[next(iter(onchain.EVENTS)), onchain._topic(asset), owner, word(0)]),
            dict(address=asset, data=word(9), topics=[replay.TRANSFER, word(4), word(5)]),
            dict(address=asset, data=word(2), topics=[replay.TRANSFER, word(4), owner])]
    if mode == "liquidation":
        logs[-1]["topics"] = [replay.TRANSFER, word(6), word(10)]
        logs[0].update(topics=[replay.LIQUIDATION.upper(), word(7), onchain._topic(asset), owner],
                       data=word(2) + word(3)[2:] + word(10)[2:] + word(0)[2:])
    if mode == "unrelated":
        logs.pop()
    if mode == "foreign_log":
        logs[-1]["transactionHash"] = word(99)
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
    if mode in ("ignored", "wrong_order", "wrong_delta", "unrelated", "foreign_log"):
        with pytest.raises(replay.StreamError):
            await replay.trace_case(None, None, row)
        return
    receipt = {}
    trace = await replay.trace_case(None, None, row, receipt_evidence=receipt)
    direct = receipt["reserve_flow"]
    assert direct["net"] == (None if mode == "liquidation" else "2")
    assert direct["pool_events"][0]["participant_role"] == ("liquidator" if mode == "liquidation" else "supplier")
    if mode == "liquidation":
        assert trace["liquidations"] == [3]
    assert trace["after_method"] == "eth_call"
    assert trace["method"] == ("debug_traceCall" if mode == "fallback" else "eth_callMany")
    assert trace["before_boundary"] == "below_threshold" and trace["after_boundary"] == "at_threshold"
    assert trace["stage_c_trace"]["receipt_delta_in_base_units"] == "2"
    row.update(protocol="aave-v3", event_time="2026-01-01", case_id="1")
    row["provenance"] = stage_c_evidence.provenance(row, trace)
    scope = "other_participant" if mode == "liquidation" else "lending_account"
    assert stage_c_evidence.witness_check(row["provenance"]) == scope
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
    transfer["parsed"]["info"]["amount"] = "0"
    tx["meta"]["postTokenBalances"] = balance(10**17)
    assert replay.solana_evidence(row, block, tx, match)["vault_transfers_match"] is None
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
