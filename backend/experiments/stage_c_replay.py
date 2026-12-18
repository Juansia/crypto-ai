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

from app import entry, entry_hype, entry_sol, net, onchain, stage_b_evm, reserve_flows
from app.stage_c_evidence import provenance, immutable, canonical, digest, SCHEMA, WITNESS_VERSION
from app.entry_ethereum import TRANSFER
from experiments import annotation
from experiments.intent_study import LIQUIDATION

WRAP_EVENTS = {"0x" + keccak(text=sig).hex() for sig in ("Deposit(address,uint256)", "Withdrawal(address,uint256)")}


DEFAULT_POOL_SOURCE = "https://eth.drpc.org"
METHOD = "Indexed calls before and after the transaction, checked against canonical ordering and a linked reserve transfer"


class StreamError(Exception):
    """The cursor or active transaction could not be verified on this feed."""


class BlockChanged(StreamError):
    """The numbered replay invalidated the original receipt."""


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


def _address_word(value):
    if not isinstance(value, str) or not re.fullmatch("0x0{24}[0-9a-f]{40}", value.lower()):
        raise StreamError("Malformed reserve address word")
    return value.lower()


def _reserve_ledger(events, asset):
    """Decode the reserve once. Retain both sides for choosing the independent balance check."""
    legs = {}
    skip = set()
    asset = asset.lower()
    last_index = -1
    counts = dict(zero_value=0, self_transfers=0, positive_transfers=0)
    for position, event in enumerate(events):
        if event["address"].lower() != asset or event.get("removed"):
            continue
        topics = [topic.lower() for topic in event["topics"]]
        if topics and topics[0] == TRANSFER:
            if len(topics) != 3 or not re.fullmatch("0x[0-9a-fA-F]{64}", event.get("data") or ""):
                raise StreamError("Malformed reserve Transfer log")
            sender, receiver = map(_address_word, topics[1:3])
            index = int(event["logIndex"], 16) if "logIndex" in event else None
            if index is not None:
                if index <= last_index:
                    raise StreamError("Ambiguous reserve Transfer log index")
                last_index = index
            amount = int(event["data"], 16)
            if amount == 0 or sender == receiver:
                counts["self_transfers" if amount else "zero_value"] += 1
                continue
            counts["positive_transfers"] += 1
            for owner, peer, value in ((sender, receiver, -amount), (receiver, sender, amount)):
                legs.setdefault(owner, []).append(dict(receipt_position=position, log_index=index,
                                                       peer="0x" + peer[-40:], delta_atomic=str(value)))
        elif topics and topics[0] in WRAP_EVENTS:
            if len(topics) != 2:
                raise StreamError("Malformed reserve wrap log")
            skip.add(_address_word(topics[1]))
    return legs, skip, counts


def _reserve_witness(events, asset, participants, account=None, *, ledger=None):
    """Select one address and retain only the reserve movements used to verify its balance."""
    legs, skip, _ = ledger if ledger is not None else _reserve_ledger(events, asset)
    participants = {_address_word(topic) for topic in participants}
    participants.discard("0x" + "0"*64)
    addresses = sorted("0x" + p[-40:] for p in participants)
    candidates = []
    for owner, movements in legs.items():
        net = sum(int(m["delta_atomic"]) for m in movements)
        if not net or not int(owner, 16) or owner in skip:
            continue
        # A fallback address must be one hop away. Mixed flows would let an
        # unrelated transfer supply the balance change used to prove the cursor.
        if owner not in participants and any(m["peer"] not in addresses for m in movements):
            continue
        candidates.append((owner == account, owner in participants, abs(net), owner, net))
    if not candidates:
        raise StreamError("No unambiguous reserve transfer for a linked participant")
    _, participant, _, owner, net = max(candidates)
    proof = dict(version=WITNESS_VERSION, participants=addresses, movements=legs[owner],
                 role="participant" if participant else "direct counterparty",
                 scope="lending_account" if owner == account else "other_participant" if participant else "direct_counterparty")
    return owner, net, proof


def selected_wallet_log(events, asset, participants):
    return _reserve_witness(events, asset, participants)[:2]


async def snapshot(client, url, state, record, participants, transaction_count, *, ledger=None):
    block_hash = state["blockHash"]
    block = {"blockHash": block_hash, "requireCanonical": True}
    call = onchain.position_call(record["account"])
    if record["network"] == "hyperevm":
        call["to"] = entry_hype.POOL
    owner, expected, proof = _reserve_witness(state["logs"], record["asset_contract"], participants,
                                              onchain._topic(record["account"]), ledger=ledger)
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
        if not confirmed or (confirmed.get("hash") or "").lower() != block_hash.lower():
            raise BlockChanged("Block changed during numbered replay")
    return {
        "block_id": block_hash, "tx_index": boundary, "pool": call["to"], "trace_input": call["data"],
        "method": method, "after_method": after_method, "cursor_check": cursor_check,
        "before": before[1]["position"], "after": after[1]["position"],
        "before_boundary": before[1]["liquidation_status"], "after_boundary": after[1]["liquidation_status"],
        "before_output": before[0], "after_output": after[0],
        "stage_c_trace": {"contract": record["asset_contract"], "owner": "0x" + owner[-40:],
                           **proof,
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


async def trace_case(client, url, row, *, receipt_evidence=None):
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
    if "event_time" in row and (block.get("timestamp") is None or
            int(block["timestamp"], 16) != entry.timestamp(row["event_time"]).timestamp()):
        raise StreamError("Canonical block time differs from the frozen event")
    asset = onchain._topic(row["asset_contract"])
    owner = onchain._topic(account)
    participants = {owner}
    actions, liquidations = [], []
    last_log = -1
    for event in info["logs"]:
        if event.get("removed"):
            raise StreamError("Receipt contains a removed log")
        if (event.get("transactionHash", tx).lower() != tx.lower()
                or event.get("blockHash", info["blockHash"]).lower() != info["blockHash"].lower()
                or "blockTimestamp" in event and int(event["blockTimestamp"], 16) != int(block["timestamp"], 16)
                or int(event.get("blockNumber", info["blockNumber"]), 16) != row["block"]
                or int(event.get("transactionIndex", info["transactionIndex"]), 16) != index):
            raise StreamError("Log does not belong to the frozen transaction")
        if "logIndex" in event:
            log_index = int(event["logIndex"], 16)
            if log_index <= last_log:
                raise StreamError("Duplicate or unordered receipt log index")
            last_log = log_index
        if event["address"].lower() != pool.lower():
            continue
        topics = [t.lower() for t in event["topics"]]
        if len(topics) == 4 and topics[0] == LIQUIDATION and topics[3] == owner:
            liquidations.append(int(event["logIndex"], 16))
            if asset not in topics[1:3]:
                continue
            # The liquidator is the third unindexed ABI word.
            participant = _address_word("0x" + event["data"][130:194])
            action = dict(log_index=int(event["logIndex"], 16), action="liquidated",
                          participant_role="liquidator", participant="0x" + participant[-40:])
        elif len(topics) >= 3 and topics[0] in onchain.EVENTS and topics[1:3] == [asset, owner]:
            action = reserve_flows.pool_action(event, onchain.EVENTS[topics[0]][0])
        else:
            continue
        participants.add(onchain._topic(action["participant"]))
        actions.append(action)
    if not actions:
        raise StreamError("No linked pool event for this wallet and reserve")
    ledger = _reserve_ledger(info["logs"], row["asset_contract"])
    if receipt_evidence is not None:
        # A linked receipt remains observable even if the provider lacks indexed state.
        # Its transfer evidence must never substitute for the position replay.
        legs, wrapped, counts = ledger
        flow = reserve_flows.capture(
            row, info, actions, legs.get(owner, []), owner in wrapped, counts)
        if "event_time" in row:
            reserve_flows.verify(flow, provenance(row))
        receipt_evidence["reserve_flow"] = flow
    try:
        result = await snapshot(client, url, info, row, participants, len(block["transactions"]), ledger=ledger)
    except BlockChanged:
        if receipt_evidence is not None:
            receipt_evidence.pop("reserve_flow", None)
        raise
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
    from app.solana_flows import vault_flows

    events = match["target_events"]
    if not isinstance(tx["meta"].get("innerInstructions"), list):
        raise StreamError("Incomplete or ambiguous inner instruction order")
    signatures = tx["transaction"].get("signatures")
    route = {"market": entry_sol.MARKET, "asset_contract": entry_sol.ASSET_CONTRACT,
             "network": entry_sol.NETWORK, "protocol": entry_sol.PROTOCOL}
    if (tx["meta"].get("err") is not None or
            (signatures is not None and (not signatures or signatures[0] != row["tx_hash"])) or
            ("slot" in row and tx.get("slot") != row["slot"]) or
            any(r.get(k, v) != v for r in (row, match) for k, v in route.items()) or
            any(k in row and k in match and row[k] != match[k] for k in ("account", "slot", "tx_hash"))):
        raise StreamError("Finalized transaction does not match the linked Solana case")
    if block["signatures"].count(row["tx_hash"]) != 1 or not block.get("blockhash"):
        raise StreamError("Ambiguous finalized signature order")
    if "event_time" in row:
        stamp = tx.get("blockTime")
        if (type(stamp) is not int or stamp != entry.timestamp(row["event_time"]).timestamp()
                or block.get("blockTime") not in (None, stamp)):
            raise StreamError("Finalized time differs from the frozen Solana event")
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
    try:
        flows = vault_flows(tx, events, row.get("account", match.get("account")))
    except (KeyError, TypeError, AttributeError, IndexError, ValueError) as error:
        raise StreamError(f"Invalid vault evidence: {error}") from error
    return {"finality_or_receipt_verified": True, "block_hash": block["blockhash"], "tx_index": index,
            "ordered_instructions": events, **flows}


async def reconstruct_cases(symbol, original, url):
    network, protocol, reserve = entry.ROUTES[symbol]
    for row in original:
        asset = row.get("asset_contract", "")
        if network != "solana":
            asset = asset.lower()
        if (row.get("network"), row.get("protocol"), asset) != (network, protocol, reserve):
            raise ValueError("Case network, protocol or reserve differs from asset route")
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
            receipt_evidence = {}
            try:
                if symbol == "SOL":
                    options = {"commitment": "finalized", "maxSupportedTransactionVersion": 0}
                    block = await entry_sol._rpc(client, "getBlock", [row["slot"], {**options, "transactionDetails": "signatures", "rewards": False}])
                    tx = await entry_sol._rpc(client, "getTransaction", [row["tx_hash"], {**options, "encoding": "jsonParsed"}])
                    linked = entry_sol._cases_in_transaction(tx, row["tx_hash"], datetime.max.replace(tzinfo=timezone.utc))
                    match = next((c for c in linked if c["account"] == row["account"] and c["slot"] == row["slot"]), None)
                    if not match or any(e["outer_instruction_index"] is None for e in match["target_events"]):
                        raise StreamError("Finalized transaction does not confirm frozen owner and reserve")
                    receipt_evidence = solana_evidence(row, block, tx, match)
                    packet["target_events"] = match["target_events"]
                    raise StreamError("Missing finalized ordered obligation, reserve and oracle account versions")
                if chain_error:
                    raise StreamError(chain_error)
                item = await trace_case(client, url, row, receipt_evidence=receipt_evidence)
                flow = receipt_evidence.pop("reserve_flow")
                audit = provenance(row, item)
                reserve_flows.verify(flow, audit)
                packet["provenance"] = {**audit, "reserve_flow": flow}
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
                packet["provenance"] = {**provenance(row, reason=card["detail"]), **receipt_evidence}
                packet.update(pre_state_exact=False, review_final=False, pre_state_error=card["detail"],
                              pre_state_status=packet["provenance"]["state_status"])
                packet.pop("review_label", None)
            card["provenance"] = packet["provenance"]
            updated.append(packet)
            items.append(card)
            print(card["tx_hash"], card["status"], flush=True)
    return updated, items, source_name


def replay_report(symbol, cohort, pinned, updated, items, source_name, observed_at=None):
    """Use the same completion clock and evidence format for a fresh web or CLI reconstruction."""
    state = entry.saved_inputs(symbol, pinned)
    read = annotation.evaluation(*state, path=entry.round_path(symbol, pinned))
    rows = entry.historical_cases(symbol, {"cases": updated, "cohort": pinned})
    completed = datetime.now(timezone.utc).isoformat()
    report = {"schema_version": SCHEMA, "saved_at_utc": completed, "completed_at_utc": completed,
              "observed_at": observed_at, "asset": symbol,
              "source_cohort": cohort, "trace_cohort": pinned, "provider": source_name,
              "method": "Finalized instruction order and reserve vault balances" if symbol == "SOL" else METHOD,
              "exact_in_this_run": sum(c["status"] == "replayed" for c in items),
              "exact_positions": sum(row["pre_state_exact"] for row in rows),
              "qualifying_positions": sum(row["pre_state_exact"] and row["review_final"] for row in rows),
              "review_status": read["status"], "labels_by_reviewer": read["counts"],
              "cases": items}
    report["receipt_hash"] = digest(report)
    return report


async def replay(cohort, url, output, symbol="ETH", observed_at=None):
    _, _, start = entry.saved_inputs(symbol, cohort)
    updated, items, source_name = await reconstruct_cases(symbol, start["cases"], url)
    pinned = entry.freeze(symbol, updated)
    report = replay_report(symbol, cohort, pinned, updated, items, source_name, observed_at)
    output.parent.mkdir(exist_ok=True, parents=True)
    immutable(output, canonical(report) + "\n")
    print(f'{report["exact_in_this_run"]}/{len(updated)} traced · {pinned}')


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
