"""Verify historical EVM positions or record finalized Solana ordering and missing historical state."""
import argparse
import asyncio
import json
import os
import re
from eth_utils import keccak
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app import entry, entry_hype, entry_sol, net, onchain, stage_b_evm
from app.stage_c_evidence import provenance, immutable, canonical, SCHEMA
from app.entry_ethereum import TRANSFER
from experiments import annotation
from experiments.intent_study import LIQUIDATION

WRAP_EVENTS = {"0x" + keccak(text=sig).hex() for sig in ("Deposit(address,uint256)", "Withdrawal(address,uint256)")}


DEFAULT_POOL_SOURCE = "https://eth.drpc.org"
METHOD = "Indexed calls before and after the transaction, checked against canonical ordering and a linked reserve transfer"


class StreamError(Exception):
    """The cursor or active transaction could not be verified on this feed."""


async def read_rpc(http, url, name, params):
    try:
        response = await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": name, "params": params})
        response.raise_for_status()
        body = response.json()
    except httpx.HTTPStatusError as error:
        raise StreamError(f"{name} HTTP status {error.response.status_code}") from None
    except (httpx.HTTPError, ValueError) as error:
        raise StreamError(f"{name} failed: {type(error).__name__}") from None
    if not isinstance(body, dict) or "result" not in body or body.get("error"):
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(error, dict) and re.search(r"(?:index|transaction).*out of (?:range|bounds)", str(error.get("message")), re.I):
            raise StreamError("Transaction index out of range")
        raise StreamError(f"{name} returned no usable result (trace API code {code})")
    return body["result"]


def selected_wallet_log(events, asset, participants):
    """Find a token owner whose full balance change can be read from the transaction logs."""
    delta = {}
    skip = set()
    asset = asset.lower()
    participants = {topic.lower() for topic in participants}
    linked = set(participants)
    for event in events:
        if event["address"].lower() != asset or event.get("removed"):
            continue
        topics = [topic.lower() for topic in event["topics"]]
        if topics and topics[0] == TRANSFER:
            if len(topics) < 3:
                raise StreamError("Malformed reserve Transfer log")
            sender, receiver = topics[1:3]
            # A participant may unwrap or forward everything. A direct counterparty
            # can still witness the cursor. Never follow unrelated transfer chains.
            if sender in participants or receiver in participants:
                linked.update((sender, receiver))
            amount = int(event["data"], 16)
            delta[sender] = delta.get(sender, 0) - amount
            delta[receiver] = delta.get(receiver, 0) + amount
        elif len(topics) == 2 and topics[0] in WRAP_EVENTS:
            # A WETH deposit or withdrawal changes the reserve's balances without a Transfer record.
            skip.add(topics[1])
    candidates = [(k in participants, abs(v), k, v) for k, v in delta.items()
                  if v and k not in skip and k in linked and int(k, 16)]
    if not candidates:
        raise StreamError("No unambiguous reserve transfer for a linked participant")
    _, _, owner, amount = max(candidates)
    return owner, amount


async def snapshot(client, url, state, record, participants, transaction_count):
    block_hash = state["blockHash"]
    block = {"blockHash": block_hash, "requireCanonical": True}
    call = onchain.position_call(record["account"])
    if record["network"] == "hyperevm":
        call["to"] = entry_hype.POOL
    owner, expected = selected_wallet_log(state["logs"], record["asset_contract"].lower(), participants)
    balance_call = {
        "to": record["asset_contract"], "data": "0x70a08231" + owner[2:]}
    boundary = int(state["transactionIndex"], 16)
    async def read(idx, method, selector):
        if method == "eth_callMany":
            measurement = await read_rpc(client, url, method, [
                [{"transactions": [call, balance_call]}], {"blockNumber": selector, "transactionIndex": idx}])
            if not isinstance(measurement, list) or len(measurement) != 1:
                raise StreamError("Invalid callMany bundle")
            pair = measurement[0]
            key = "value"
        elif method == "eth_call":
            pair = [{"output": await read_rpc(client, url, method, [request, selector])} for request in (call, balance_call)]
            key = "output"
        else:
            pair = [await read_rpc(client, url, method, [request, block_hash, {
                "txIndex": hex(idx), "tracer": "callTracer", "tracerConfig": {"onlyTopCall": True}
            }]) for request in (call, balance_call)]
            key = "output"
        if not isinstance(pair, list) or len(pair) != 2 or any(not isinstance(item, dict) or not isinstance(item.get(key), str) for item in pair):
            raise StreamError("Incomplete indexed RPC response")
        position, balance = pair
        if position.get("error") or balance.get("error"):
            raise StreamError("Indexed position or balance call failed")
        raw = position[key]
        if not re.fullmatch(r"0x[0-9a-fA-F]{64}", balance[key]):
            raise StreamError("Invalid reserve balance response")
        return raw, stage_b_evm.parse(raw), int(balance[key], 16)

    failures = []
    for method, selector in (("eth_callMany", block), ("eth_callMany", state["blockNumber"]),
                             ("debug_traceCall", block), ("debug_traceCall", state["blockNumber"])):
        try:
            before = await read(boundary, method, selector)
            try:
                probe = await read(transaction_count + 1, method, selector)
            except StreamError as error:
                if "out of range" not in str(error).lower() and "out of bounds" not in str(error).lower():
                    raise
                cursor_check = "rejected"
            else:
                # Reth can clamp a cursor beyond the block. Require the canonical end state
                # and an independent, nonzero balance delta across the actual transaction.
                if method != "eth_callMany" or probe != await read(None, "eth_call", selector):
                    raise StreamError("Unverified transaction cursor")
                cursor_check = "clamped to verified block end"
            after_method = "eth_call" if boundary + 1 == transaction_count else method
            after = await read(boundary + 1, after_method, selector)
            if after[2] - before[2] != expected:
                raise StreamError("Trace does not match receipt balance delta")
            break
        except (StreamError, ValueError) as error:
            failures.append(str(error))
    else:
        raise StreamError("Indexed replay failed: " + " / ".join(failures))
    if selector == state["blockNumber"]:
        confirmed = await read_rpc(client, url, "eth_getBlockByNumber", [selector, False])
        if confirmed["hash"].lower() != block_hash.lower():
            raise StreamError("Block changed during numbered replay")
    return {
        "block_id": block_hash, "tx_index": boundary, "pool": call["to"], "trace_input": call["data"],
        "method": method, "after_method": after_method, "cursor_check": cursor_check,
        "before": before[1]["position"], "after": after[1]["position"],
        "before_boundary": before[1]["liquidation_status"], "after_boundary": after[1]["liquidation_status"],
        "before_output": before[0], "after_output": after[0],
        "stage_c_trace": {"contract": record["asset_contract"], "owner": "0x" + owner[-40:],
                           "role": "participant" if owner in participants else "direct counterparty",
                           "receipt_delta_in_base_units": str(expected),
                           "before_atomic": str(before[2]), "after_atomic": str(after[2])},
    }


def storage_layout(implementation):
    """Only associate a compiler layout with byte-identical deployed runtime code."""
    root = os.getenv("STAGE_C_LAYOUT_DIR")
    code_hash = implementation.get("runtime_keccak256")
    if not root or not isinstance(code_hash, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", code_hash):
        return {"status": "unavailable"}
    code_hash = code_hash.lower()
    try:
        artifact = json.loads((Path(root) / (code_hash + ".json")).read_text(encoding="utf-8"))
        runtime = artifact["deployedBytecode"]["object"]
        if "0x" + keccak(hexstr=runtime).hex() != code_hash:
            return {"status": "runtime mismatch"}
        layout = artifact["storageLayout"]
        fields = [{"label": f["label"], "slot": str(int(f["slot"])), "offset": int(f["offset"]),
                   "type": layout["types"][f["type"]]["label"]} for f in layout["storage"]]
        if not fields:
            return {"status": "empty layout"}
        return {"status": "runtime matched", "fields": fields,
                "layout_keccak256": "0x" + keccak(text=canonical(layout)).hex()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {"status": "missing or invalid artifact"}


async def trace_case(client, url, row):
    tx = row["tx_hash"]
    account = row["account"].lower()
    info = await read_rpc(client, url, "eth_getTransactionReceipt", [tx])
    if (not info or info["status"] != "0x1" or info["transactionHash"].lower() != tx.lower()
            or int(info["blockNumber"], 16) != row["block"]):
        raise StreamError("Receipt does not match the frozen transaction")
    pool = entry_hype.POOL if row["network"] == "hyperevm" else onchain.AAVE_POOL
    block = await read_rpc(client, url, "eth_getBlockByNumber", [hex(row["block"]), False])
    index = int(info["transactionIndex"], 16)
    if (not block or block["hash"].lower() != info["blockHash"].lower() or int(block["number"], 16) != row["block"]
            or not 0 <= index < len(block["transactions"]) or block["transactions"][index].lower() != tx.lower()
            or any(source.get(k) not in (None, index) for source in (row, row.get("evidence") or {}, row.get("provenance") or {})
                   for k in ("pre_state_tx_index", "tx_index", "transaction_index"))
            or any(source.get(k) is not None and source[k].lower() != block["hash"].lower() for source in (row, row.get("evidence") or {}, row.get("provenance") or {})
                   for k in ("pre_state_block_hash", "block_hash"))):
        raise StreamError("Canonical block or transaction order differs from the receipt or frozen case")
    asset = onchain._topic(row["asset_contract"])
    owner = onchain._topic(account)
    participants = {owner}
    actions, liquidations = [], []
    for event in info["logs"]:
        if event["address"].lower() != pool.lower() or event.get("removed"):
            continue
        topics = [t.lower() for t in event["topics"]]
        if len(topics) == 4 and topics[0] == LIQUIDATION and topics[3] == owner:
            liquidations.append(int(event["logIndex"], 16))
            if asset not in topics[1:3]:
                continue
            kind = "liquidated"
            # The liquidator is the third unindexed ABI word.
            participants.add("0x" + event["data"][130:194].lower())
        elif len(topics) >= 3 and topics[0] in onchain.EVENTS and topics[1:3] == [asset, owner]:
            kind = onchain.EVENTS[topics[0]][0]
            if kind in ("supply", "borrow"):
                participants.add(event["data"][:66].lower())
            elif len(topics) >= 4:
                participants.add(topics[3])
        else:
            continue
        actions.append({"log_index": int(event["logIndex"], 16), "action": kind})
    if not actions:
        raise StreamError("No linked pool event for this wallet and reserve")
    result = await snapshot(client, url, info, row, participants, len(block["transactions"]))
    async def rpc(method, params):
        try:
            return await read_rpc(client, url, method, params)
        except StreamError as error:
            raise ValueError("Storage metadata unavailable") from error
    result["block_end_implementation"] = await stage_b_evm.implementation(
        rpc, {"pool": pool, "block": row["block"]})
    result["block_end_layout"] = storage_layout(result["block_end_implementation"])
    result["source_events"] = actions
    result["liquidations"] = liquidations
    return result


def solana_evidence(row, block, tx, match):
    events = match["target_events"]
    groups = tx["meta"].get("innerInstructions")
    if groups is None or len({g["index"] for g in groups}) != len(groups):
        raise StreamError("Incomplete or ambiguous inner instruction order")
    if block["signatures"].count(row["tx_hash"]) != 1 or not block.get("blockhash"):
        raise StreamError("Ambiguous finalized signature order")
    index = block["signatures"].index(row["tx_hash"])
    prior = row.get("provenance") or {}
    if (row.get("transaction_index") not in (None, index) or prior.get("tx_index") not in (None, index)
            or prior.get("block_hash") not in (None, block["blockhash"])):
        raise StreamError("Finalized transaction index differs from the frozen case")
    frozen = row.get("target_events") or []
    if frozen and (len(frozen) != len(events) or any(
            any(old[k] != new.get(k) for k in ("action", "obligation", "reserve", "outer_instruction_index",
                                              "inner_instruction_index", "instruction_amount_raw") if k in old)
            for old, new in zip(frozen, events))):
        raise StreamError("Finalized instructions differ from frozen evidence")
    # Compare the same vault on both sides. Missing balances are unknown, never zero.
    keys = tx["transaction"]["message"].get("accountKeys", [])
    keys = [k.get("pubkey") if isinstance(k, dict) else k for k in keys]
    def balance(side):
        rows = [r for r in tx["meta"].get(side) or [] if r.get("mint") == entry_sol.ASSET_CONTRACT
                and 0 <= r["accountIndex"] < len(keys) and keys[r["accountIndex"]] == entry_sol.LIQUIDITY_VAULT]
        if len(rows) == 1 and rows[0]["uiTokenAmount"]["decimals"] == 9:
            return int(rows[0]["uiTokenAmount"]["amount"])
    before, after = balance("preTokenBalances"), balance("postTokenBalances")
    delta = str(after - before) if None not in (before, after) else None
    # Preserve execution order, including nested token transfers under a router.
    # The vault covers the entire transaction, possibly involving several owners.
    outer = tx["transaction"]["message"]["instructions"]
    inner = {g["index"]: g["instructions"] for g in groups}
    if any(type(i) is not int or not 0 <= i < len(outer) for i in inner):
        raise StreamError("Invalid parent instruction index")
    transfers = []
    for i, parent in enumerate(outer):
        for j, ix in enumerate([parent, *inner.get(i, [])]):
            parsed = ix.get("parsed") or {}
            if (ix.get("programId") != "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
                    or not isinstance(parsed, dict) or parsed.get("type") not in ("transfer", "transferChecked")):
                continue
            info = parsed["info"]
            direction = int(info["destination"] == entry_sol.LIQUIDITY_VAULT) - int(info["source"] == entry_sol.LIQUIDITY_VAULT)
            if direction:
                amount = int(info["amount"] if parsed["type"] == "transfer" else info["tokenAmount"]["amount"])
                transfers.append({"outer": i, "inner": j-1 if j else None, "lamports": str(direction * amount)})
    matched = (sum(int(t["lamports"]) for t in transfers) == int(delta)) if transfers and delta is not None else None
    return {"finality_or_receipt_verified": True, "block_hash": block["blockhash"], "tx_index": index,
            "ordered_instructions": events, "vault_net_lamports": delta,
            "vault_transfers": transfers, "post_tx_receipt_delta_match": matched is True,
            "vault_transfers_match": matched}


async def reconstruct_cases(symbol, original, url):
    if any(row.get("network") != entry.ROUTES[symbol][0] for row in original):
        raise ValueError("Case network differs from asset route")
    updated = []
    items = []
    source_name = "Solana finalized RPC" if symbol == "SOL" else urlparse(url).hostname
    async with net.client() as client:
        chain_error = None
        if symbol != "SOL":
            try:
                expected = hex(entry_hype.CHAIN_ID) if symbol == "HYPE" else "0x1"
                if await read_rpc(client, url, "eth_chainId", []) != expected:
                    chain_error = f"Wrong chain; expected {expected}"
            except (httpx.HTTPError, StreamError, ValueError) as error:
                chain_error = f"Chain verification failed: {error}" if isinstance(error, StreamError) else type(error).__name__
        for row in original:
            packet = row.copy()
            card = {k: row[k] for k in ("case_id", "tx_hash", "account", "block", "slot", "event_time") if k in row}
            sol_order = {}
            try:
                if symbol == "SOL":
                    options = {"commitment": "finalized", "maxSupportedTransactionVersion": 0}
                    block = await entry_sol._rpc(client, "getBlock", [row["slot"], {**options, "transactionDetails": "signatures", "rewards": False}])
                    tx = await entry_sol._rpc(client, "getTransaction", [row["tx_hash"], {**options, "encoding": "jsonParsed"}])
                    linked = entry_sol._cases_in_transaction(tx, row["tx_hash"], datetime.max.replace(tzinfo=timezone.utc))
                    match = next((c for c in linked if c["account"] == row["account"] and c["slot"] == row["slot"]), None)
                    if not match or any(e["outer_instruction_index"] is None for e in match["target_events"]):
                        raise StreamError("Finalized transaction does not confirm frozen owner and reserve")
                    packet["target_events"] = match["target_events"]
                    sol_order = solana_evidence(row, block, tx, match)
                    raise StreamError("Missing finalized ordered obligation, reserve and oracle account versions")
                if chain_error:
                    raise StreamError(chain_error)
                item = await trace_case(client, url, row)
                packet["provenance"] = provenance(row, item)
                card.update(status="replayed", **item)
                packet.update(pre_state=card["before"], pre_state_exact=True,
                              pre_state_method=METHOD,
                              pre_state_status="exact",
                              pre_state_block_hash=card["block_id"], pre_state_tx_index=card["tx_index"],
                              pre_state_provider=source_name, review_final=False)
                for key in ("review_label", "reviewed_at", "pre_state_error", "archival_prestate"):
                    packet.pop(key, None)
            except (StreamError, ValueError, KeyError, IndexError, TypeError, AttributeError, httpx.HTTPError) as error:
                card.update(status="unavailable", detail=str(error) if isinstance(error, (StreamError, ValueError, KeyError, IndexError)) else type(error).__name__)
                packet["provenance"] = {**provenance(row, reason=card["detail"]), **sol_order}
                packet.update(pre_state_exact=False, review_final=False, pre_state_error=card["detail"],
                              pre_state_status=packet["provenance"]["state_status"])
                packet.pop("review_label", None)
            card["provenance"] = packet["provenance"]
            updated.append(packet)
            items.append(card)
            print(card["tx_hash"], card["status"], flush=True)
    return updated, items, source_name


async def replay(cohort, url, output, symbol="ETH", observed_at=None):
    _, _, start = entry.saved_inputs(symbol, cohort)
    updated, items, source_name = await reconstruct_cases(symbol, start["cases"], url)
    pinned = entry.freeze(symbol, updated)
    state = entry.saved_inputs(symbol, pinned)
    read = annotation.evaluation(*state, path=entry.round_path(symbol, pinned))
    rows = entry.historical_cases(symbol, {"cases": updated, "cohort": pinned})
    report = {"schema_version": SCHEMA, "saved_at_utc": observed_at or datetime.now(timezone.utc).isoformat(), "asset": symbol,
              "source_cohort": cohort, "trace_cohort": pinned, "provider": source_name,
              "method": "Finalized instruction order and reserve vault balances" if symbol == "SOL" else METHOD,
              "exact_in_this_run": sum(c["status"] == "replayed" for c in items),
              "exact_positions": sum(row["pre_state_exact"] for row in rows),
              "qualifying_positions": sum(row["pre_state_exact"] and row["review_final"] for row in rows),
              "review_status": read["status"], "labels_by_reviewer": read["counts"],
              "cases": items}
    output.parent.mkdir(exist_ok=True, parents=True)
    immutable(output, canonical(report) + "\n")
    print(f'{report["exact_in_this_run"]}/{len(rows)} traced; {pinned}')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort")
    parser.add_argument("output", type=Path)
    parser.add_argument("--symbol", choices=entry.ROUTES, default="ETH")
    parser.add_argument("--observed-at")
    parser.add_argument("--url")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new trace output file")
    url = args.url or (entry_hype._url() if args.symbol == "HYPE" else DEFAULT_POOL_SOURCE)
    stamp = entry.timestamp(args.observed_at).isoformat() if args.observed_at else None
    asyncio.run(replay(args.cohort, url, args.output, args.symbol, stamp))
