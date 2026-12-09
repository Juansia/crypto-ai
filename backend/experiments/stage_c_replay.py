"""Verify historical EVM positions or record finalized Solana ordering and missing historical state."""
import argparse
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app import entry, entry_hype, entry_sol, net, onchain
from app.stage_c_evidence import provenance, immutable, canonical, SCHEMA
from app.entry_ethereum import TRANSFER
from experiments import annotation


DEFAULT_POOL_SOURCE = "https://eth.drpc.org"
METHOD = "eth_callMany at the transaction index and next index, with a pinned block hash and reserve-token balance change verified against receipt transfers"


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
        code = (body.get("error") or {}).get("code") if isinstance(body, dict) else None
        raise StreamError(f"{name} returned no usable result (trace API code {code})")
    return body["result"]


def selected_wallet_log(events, asset):
    """Find a token owner whose full balance change can be read from the transaction logs."""
    delta = {}
    skip = set()
    for event in events:
        if event["address"].lower() != asset or event.get("removed"):
            continue
        topics = event["topics"]
        if topics[0] == TRANSFER:
            sender, receiver = topics[1:3]
            amount = int(event["data"], 16)
            delta[sender] = delta.get(sender, 0) - amount
            delta[receiver] = delta.get(receiver, 0) + amount
        elif len(topics) == 2:
            # A WETH deposit or withdrawal changes the reserve's balances without a Transfer record.
            skip.add(topics[1])
    candidates = [(abs(v), k, v) for k, v in delta.items() if v and k not in skip]
    if not candidates:
        raise StreamError("No unambiguous wallet transfer to read under both cursor settings")
    _, owner, amount = max(candidates)
    return owner, amount


async def snapshot(client, url, state, record):
    block_hash = state["blockHash"]
    block = {"blockHash": block_hash, "requireCanonical": True}
    call = onchain.position_call(record["account"])
    if record["network"] == "hyperevm":
        call["to"] = entry_hype.POOL
    owner, expected = selected_wallet_log(state["logs"], record["asset_contract"])
    balance_call = {
        "to": record["asset_contract"], "data": "0x70a08231" + owner[2:]}
    boundary = int(state["transactionIndex"], 16)
    values = []
    for idx in (boundary, boundary + 1):
        measurement = await read_rpc(client, url, "eth_callMany", [
            [{"transactions": [call, balance_call]}], {"blockNumber": block, "transactionIndex": idx}])
        position, balance = measurement[0]
        if position.get("error") or balance.get("error"):
            raise StreamError("The position or wallet balance read failed at the pinned cursor")
        raw = position["value"]
        values.append((raw, onchain.decode_position(raw), int(balance["value"], 16)))
    before, after = values
    if after[2] - before[2] != expected:
        raise StreamError("The account trace did not reproduce the wallet movement recorded on the receipt")
    return {
        "block_id": block_hash, "tx_index": boundary, "pool": call["to"], "trace_input": call["data"],
        "before": before[1], "after": after[1], "before_output": before[0], "after_output": after[0],
        "stage_c_trace": {"contract": record["asset_contract"], "owner": "0x" + owner[-40:], "receipt_delta_in_base_units": str(expected),
                           "before_atomic": str(before[2]), "after_atomic": str(after[2])},
    }


async def trace_case(client, url, row):
    tx = row["tx_hash"]
    account = row["account"].lower()
    info = await read_rpc(client, url, "eth_getTransactionReceipt", [tx])
    if (not info or info["status"] != "0x1" or info["transactionHash"].lower() != tx.lower()
            or int(info["blockNumber"], 16) != row["block"]):
        raise StreamError("Receipt does not match the frozen transaction")
    pool = entry_hype.POOL if row["network"] == "hyperevm" else onchain.AAVE_POOL
    actions = [
        event for event in info["logs"] if event["address"].lower() == pool
        and len(event["topics"]) >= 3 and event["topics"][0] in onchain.EVENTS
        and event["topics"][1] == onchain._topic(row["asset_contract"])
        and event["topics"][2] == onchain._topic(account) and not event.get("removed")
    ]
    if not actions:
        raise StreamError("No linked Aave pool event for this wallet and reserve on the transaction receipt")
    result = await snapshot(client, url, info, row)
    result["source_events"] = [{"log_index": int(event["logIndex"], 16),
                              "action": onchain.EVENTS[event["topics"][0]][0]} for event in actions]
    result["liquidations"] = [int(log["logIndex"], 16) for log in info["logs"]
        if log["address"].lower() == pool and len(log["topics"]) == 4
        and log["topics"][0] == "0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286"
        and log["topics"][3] == onchain._topic(account) and not log.get("removed")]
    return result


async def reconstruct_cases(symbol, original, url):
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
                    index = block["signatures"].index(row["tx_hash"])
                    tx = await entry_sol._rpc(client, "getTransaction", [row["tx_hash"], {**options, "encoding": "jsonParsed"}])
                    linked = entry_sol._cases_in_transaction(tx, row["tx_hash"], datetime.max.replace(tzinfo=timezone.utc))
                    match = next((c for c in linked if c["account"] == row["account"] and c["slot"] == row["slot"]), None)
                    if not match or any(e["outer_instruction_index"] is None for e in match["target_events"]):
                        raise StreamError("Finalized transaction does not confirm frozen owner and reserve")
                    packet["target_events"] = match["target_events"]
                    sol_order = {"finality_or_receipt_verified": True, "block_hash": block["blockhash"], "tx_index": index,
                                 "ordered_instructions": match["target_events"]}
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
            except (StreamError, ValueError, KeyError, IndexError, TypeError, httpx.HTTPError) as error:
                card.update(status="unavailable", detail=str(error) if isinstance(error, (StreamError, ValueError, KeyError, IndexError)) else type(error).__name__)
                packet["provenance"] = {**provenance(row, reason=card["detail"]), **sol_order}
                packet.update(pre_state_exact=False, review_final=False)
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
              "method": METHOD, "exact_in_this_run": sum(c["status"] == "replayed" for c in items),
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
