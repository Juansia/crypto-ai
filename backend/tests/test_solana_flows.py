"""Synthetic, offline Solana vault evidence. No market valuation or owner inference."""
import copy

import pytest

from app import entry_sol as sol
from app.solana_flows import TOKEN_PROGRAM, VAULT, verify_vault_flow
from experiments.stage_c_replay import StreamError, reconstruct_cases, solana_evidence


AMOUNT = 2**60 + 123


def transfer(value, *, height=2, checked=False):
    source, destination = ("token-account", VAULT) if value > 0 else (VAULT, "token-account")
    info = dict(source=source, destination=destination, authority="delegate")
    if checked:
        info.update(mint=sol.ASSET_CONTRACT, tokenAmount=dict(amount=str(abs(value)), decimals=9))
    else:
        info.update(amount=str(abs(value)))
    return dict(stackHeight=height, programId=TOKEN_PROGRAM,
                parsed=dict(type="transferChecked" if checked else "transfer", info=info))


@pytest.fixture
def inputs():
    def balances(amount):
        return [dict(accountIndex=i, mint=sol.ASSET_CONTRACT, owner=owner, programId=TOKEN_PROGRAM,
                     uiTokenAmount=dict(amount=str(value), decimals=9))
                for i, owner, value in [(0, "vault-owner", amount), (1, "account", AMOUNT + 99 - amount)]]

    row = dict(tx_hash="sig", account="account", slot=4)
    match = dict(row, target_events=[dict(outer_instruction_index=1, inner_instruction_index=1,
                                        reserve=sol.RESERVE, obligation="obligation")])
    block = dict(signatures=["other", "sig"], blockhash="block")
    # A router calls the target lending program between two separate token movements.
    message = dict(accountKeys=[{"pubkey": VAULT}, "token-account"],
                   instructions=[transfer(4, height=1), dict(programId="router")])
    children = [transfer(5), dict(stackHeight=2, programId=sol.PROGRAM), transfer(-AMOUNT, height=3, checked=True),
                transfer(8, height=3), transfer(-2)]
    meta = dict(err=None, innerInstructions=[dict(index=1, instructions=children)],
                preTokenBalances=balances(AMOUNT + 20), postTokenBalances=balances(35))
    tx = dict(meta=meta, transaction=dict(signatures=["sig"], message=message), slot=4)
    return row, block, tx, match


def test_exact_large_units_and_router_scope(inputs):
    original = copy.deepcopy(inputs)
    evidence = solana_evidence(*inputs)
    assert inputs == original
    flow = evidence["vault_flow"]
    assert flow["gross_in"] == "17" and flow["gross_out"] == str(AMOUNT + 2)
    assert flow["net"] == str(15 - AMOUNT) == evidence["vault_net_lamports"]
    assert flow["before"] == str(AMOUNT + 20) and flow["after"] == "35"
    assert flow["transfer_count"] == flow["owner_counts"]["matches_lending_account"] == 5
    assert flow["context_counts"] == dict(target_subtree=2, same_outer_unresolved=0, outside_target=3)
    assert [m["inner"] for m in flow["movements"]] == [None, 0, 2, 3, 4]
    assert evidence["vault_transfers_match"] is True and "pre_state_exact" not in evidence
    assert flow["movements"][2]["lamports"] == str(-AMOUNT)
    assert "token-account" not in str(flow) and "delegate" not in str(flow)


@pytest.mark.anyio
async def test_full_replay_preserves_order_and_flows_without_credit(monkeypatch, inputs, tmp_path):
    from app.stage_c_evidence import canonical, digest, SCHEMA
    from experiments.stage_c_flows import analyze
    from test_entry_sol import CASE, OBLIGATION, OWNER, SIGNATURE, b58

    _, block, tx, _ = inputs
    tx.update(blockTime=10)
    tx["transaction"]["signatures"] = [SIGNATURE]
    block["signatures"][1] = SIGNATURE
    raw = bytes([121, 127, 18, 204, 73, 245, 225, 65]) + AMOUNT.to_bytes(8, "little")
    target = tx["meta"]["innerInstructions"][0]["instructions"][1]
    target.update(data=b58(raw), accounts=[OWNER, OBLIGATION, sol.MARKET, OBLIGATION, sol.RESERVE, sol.ASSET_CONTRACT])
    row = dict(CASE, tx_hash=SIGNATURE, event_time="1970-01-01T00:00:10+00:00", slot=4, case_id="fixture")

    async def fixture_rpc(client, method, params):
        return {"getBlock": block, "getTransaction": tx}[method]

    monkeypatch.setattr(sol, "_rpc", fixture_rpc)
    cases, cards, _ = await reconstruct_cases("SOL", [row], "")
    audit = cases[0]["provenance"]
    assert audit["vault_flow"]["context_counts"]["target_subtree"] == 2
    assert audit["vault_transfers_match"] is True and audit["state_status"] == "missing"
    assert cards[0]["status"] == "unavailable" and cases[0]["pre_state_exact"] is False
    assert "vault_flow" not in row
    assert verify_vault_flow(audit) == audit["vault_flow"]
    completed = "2026-12-18T08:00:00Z"
    replay = dict(asset="SOL", schema_version=SCHEMA, cases=cards,
                  saved_at_utc=completed, completed_at_utc=completed)
    path = tmp_path / "replay.json"
    path.write_text(canonical(dict(replay, receipt_hash=digest(replay))), encoding="utf-8")
    report = analyze(path)
    assert report["coverage"] == {"vault_only": 1}
    assert report["unique_vault_transfers"] == 5 and report["unique_transfers"] is None
    assert not report["actor_totals"] and not report["transfers"]
    for field, change in (("event_time", "1970-01-01T00:00:11Z"), ("account", "different"),
                          ("tx_hash_or_signature", "foreign"), ("block_height_or_slot", 5),
                          ("ordered_instructions", []), ("contract_or_mint", "foreign")):
        with pytest.raises(ValueError):
            verify_vault_flow(dict(audit, **{field: change}))


@pytest.mark.parametrize("tx_time,block_time", [(None, 10), (9, 10), (10, 11)])
def test_frozen_time_must_match_finalized_transaction(inputs, tx_time, block_time):
    row, block, tx, match = inputs
    row["event_time"] = "1970-01-01T00:00:10Z"
    block["blockTime"] = block_time
    tx["blockTime"] = tx_time
    with pytest.raises(StreamError, match="Finalized time"):
        solana_evidence(row, block, tx, match)


@pytest.mark.parametrize("expected", [True, False, None])
def test_offline_verification_includes_honest_mismatch_and_absence(inputs, expected):
    meta = inputs[2]["meta"]
    if expected is False:
        meta["postTokenBalances"][0]["uiTokenAmount"]["amount"] = "34"
    elif expected is None:
        meta.pop("postTokenBalances")
    audit = solana_evidence(*inputs)
    assert audit["vault_transfers_match"] is expected
    assert verify_vault_flow(audit) == audit["vault_flow"]
    for changed in (True, False, None, 1, 0):
        if changed is not expected:
            with pytest.raises(ValueError):
                verify_vault_flow(dict(audit, vault_transfers_match=changed))


@pytest.mark.parametrize("edit", [
    lambda a: a.update(vault_net_lamports="0"),
    lambda a: a.update(post_tx_receipt_delta_match=1),
    lambda a: a["vault_transfers"].pop(),
    lambda a: a["vault_flow"].update(version="foreign"),
    lambda a: a["vault_flow"].update(transfer_count=6),
    lambda a: a["vault_flow"].update(gross_in="19"),
    lambda a: a["vault_flow"].update(net=None),
    lambda a: a["vault_flow"].update(after="36"),
    lambda a: a["vault_flow"]["owner_counts"].update(matches_lending_account=4),
    lambda a: a["vault_flow"]["context_counts"].update(target_subtree=4),
    lambda a: a["vault_flow"]["movements"].reverse(),
    lambda a: a["vault_flow"]["movements"][0].update(lamports="0"),
    lambda a: a["vault_flow"]["movements"][0].update(lamports="-4"),
    lambda a: a["vault_flow"]["movements"][0].update(lamports=4),
    lambda a: a["vault_flow"]["movements"][0].update(peer_owner_status="secret owner"),
    lambda a: a["vault_flow"]["movements"][0].update(context="invalid"),
    lambda a: a["vault_flow"]["movements"][0].update(outer=True),
    lambda a: a["vault_flow"].pop("flow_hash"),
])
def test_offline_verification_rejects_edits(inputs, edit):
    audit = solana_evidence(*inputs)
    edit(audit)
    with pytest.raises(ValueError):
        verify_vault_flow(audit)


def test_absent_heights_do_not_assign_router_siblings_to_borrower(inputs):
    for ix in inputs[2]["meta"]["innerInstructions"][0]["instructions"]:
        ix.pop("stackHeight")
    flow = solana_evidence(*inputs)["vault_flow"]
    assert flow["context_counts"] == dict(target_subtree=0, same_outer_unresolved=3, outside_target=2)


@pytest.mark.parametrize("change,status", [
    ("one_side", "unknown"), ("no_owner", "unknown"), ("delegate", "different_owner"),
    ("changed", "ownership_changed"),
])
def test_owner_context_requires_both_boundaries(inputs, change, status):
    meta = inputs[2]["meta"]
    if change == "one_side":
        meta["preTokenBalances"].pop()
    elif change == "no_owner":
        meta["postTokenBalances"][1].pop("owner")
    elif change == "changed":
        meta["postTokenBalances"][1]["owner"] = "different-account"
    else:
        for side in ("preTokenBalances", "postTokenBalances"):
            meta[side][1]["owner"] = "delegate"
    assert solana_evidence(*inputs)["vault_flow"]["owner_counts"][status] == 5


def test_missing_balance_zero_and_counterflows_are_distinct(inputs):
    tx = inputs[2]
    tx["transaction"]["message"]["instructions"] = [{"programId": sol.PROGRAM}]
    inputs[3]["target_events"] = [dict(outer_instruction_index=0)]
    meta = tx["meta"]
    meta["preTokenBalances"][0]["uiTokenAmount"]["amount"] = "35"
    meta["innerInstructions"] = [dict(index=0, instructions=[transfer(-3), transfer(3)])]
    result = solana_evidence(*inputs)
    assert result["vault_flow"]["net"] == "0" and result["vault_transfers_match"] is True
    assert result["vault_flow"]["context_counts"]["target_subtree"] == 2
    meta["innerInstructions"][0]["instructions"] = [transfer(0)]
    result = solana_evidence(*inputs)
    assert result["vault_net_lamports"] == "0" and result["vault_flow"]["net"] is None
    assert result["vault_transfers_match"] is None
    meta.pop("postTokenBalances")
    meta["innerInstructions"][0]["instructions"] = [transfer(4)]
    result = solana_evidence(*inputs)
    assert result["vault_net_lamports"] is None and result["vault_flow"]["net"] == "4"
    assert result["vault_transfers_match"] is None


@pytest.mark.parametrize("amount", ["-1", "+3", "01", True, 2.0, "2.0", "1e2", str(2**64)])
def test_noncanonical_amounts_are_rejected(inputs, amount):
    inputs[2]["transaction"]["message"]["instructions"][0]["parsed"]["info"]["amount"] = amount
    with pytest.raises(StreamError, match="lamport amount"):
        solana_evidence(*inputs)


@pytest.mark.parametrize("bad", [
    "duplicate_group", "duplicate_balance", "wrong_mint", "decimals", "wrong_peer_mint",
    "wrong_vault_mint", "target_index", "target_order", "wrong_program", "bad_slot",
    "failed_tx", "signature", "wrong_asset", "impossible_debit", "impossible_height", "unparsed",
])
def test_ambiguous_or_inconsistent_inputs_do_not_reconcile(inputs, bad):
    _, _, tx, match = inputs
    meta = tx["meta"]
    group = meta["innerInstructions"][0]
    balances = meta["preTokenBalances"]
    checked = group["instructions"][2]["parsed"]["info"]
    if bad == "duplicate_group":
        meta["innerInstructions"].append(group)
    elif bad == "duplicate_balance":
        balances.append(balances[0])
    elif bad == "wrong_mint":
        checked["mint"] = "wrong"
    elif bad == "decimals":
        checked["tokenAmount"]["decimals"] = 6
    elif bad == "wrong_peer_mint":
        balances[1]["mint"] = "wrong"
    elif bad == "wrong_vault_mint":
        balances[0]["mint"] = "wrong"
    elif bad == "target_index":
        match["target_events"][0]["outer_instruction_index"] = True
    elif bad == "target_order":
        match["target_events"] *= 2
    elif bad == "wrong_program":
        group["instructions"][1]["programId"] = "different-program"
    elif bad == "bad_slot":
        tx["slot"] = 99
    elif bad == "failed_tx":
        meta["err"] = "failed"
    elif bad == "signature":
        tx["transaction"]["signatures"] = ["wrong"]
    elif bad == "wrong_asset":
        match["asset_contract"] = "wrong"
    elif bad == "impossible_debit":
        balances[0]["uiTokenAmount"]["amount"] = "0"
    elif bad == "impossible_height":
        group["instructions"][2]["stackHeight"] = 4
    elif bad == "unparsed":
        group["instructions"].append(dict(programId=TOKEN_PROGRAM, accounts=[VAULT]))
    with pytest.raises(StreamError):
        solana_evidence(*inputs)
