"""WHYPE lending cases and account risk, read from HyperLend Core on HyperEVM.

Deployment: https://docs.hyperlend.finance/developer-documentation/contract-addresses
Archive: https://docs.hyperlend.finance/developer-documentation/data-and-indexers
Set HYPERLEND_ARCHIVE_RPC_URL to override the public archive. An optional
HYPERLEND_PRESTATE_RPC_URL must support verified transaction-indexed debug_traceCall.
"""
import asyncio
from datetime import datetime, timezone
import os
import re

import httpx

from . import onchain, prestate, stage_b_evm as evm
from .engines import intent, sequence

ASSET_CONTRACT = "0x5555555555555555555555555555555555555555"
POOL = "0x00a89d7a5a02160f20150ebea7a2b5e4879a1a8b"
ARCHIVE = "https://rpc.hyperlend.finance/archive"
CHAIN_ID = 999
DAY = 86_400
ADDRESS = re.compile(r"0x[0-9a-f]{40}")
HASH = re.compile(r"0x[0-9a-f]{64}")
WORD = re.compile(r"0x[0-9a-f]{64}")
ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError)


def _url():
    return os.environ.get("HYPERLEND_ARCHIVE_RPC_URL") or ARCHIVE


async def _rpc(http, method, params):
    response = await http.post(_url(), timeout=12, json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
    })
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or body.get("result") is None or "error" in body:
        raise ValueError(f"HyperLend archive could not serve {method}")
    return body["result"]


async def _block(http, tag):
    block = await _rpc(http, "eth_getBlockByNumber", [tag, False])
    return int(block["number"], 16), int(block["timestamp"], 16)


async def _anchor(http, before):
    if before.tzinfo is None:
        raise ValueError("A UTC decision time is required")
    chain, (height, stamp) = await asyncio.gather(
        _rpc(http, "eth_chainId", []), _block(http, "latest"))
    if int(chain, 16) != CHAIN_ID:
        raise ValueError("Unexpected chain ID")
    cutoff = int(before.timestamp())
    if stamp <= cutoff:
        if cutoff - stamp > 900:
            raise ValueError("Archive head is more than fifteen minutes behind the decision")
        return height, stamp
    # Usually a dashboard request lands only a few blocks after the supplied cutoff.
    hi = height
    stride = max(8, stamp - cutoff)
    while True:
        lo, lo_time = await _block(http, hex(max(0, height - stride)))
        if lo_time <= cutoff:
            break
        if lo == 0:
            raise ValueError("Decision predates this chain")
        hi, stride = lo, stride * 2
    while lo + 1 < hi:
        mid, mid_time = await _block(http, hex((lo + hi) // 2))
        if mid_time <= cutoff:
            lo, lo_time = mid, mid_time
        else:
            hi = mid
    return lo, lo_time


def _topic(address):
    return "0x" + "0" * 24 + address[2:]


async def _events(http, start, end, topics, *, search=None):
    logs = await _rpc(http, "eth_getLogs", [{
        "address": POOL, "fromBlock": hex(start), "toBlock": hex(end), "topics": topics,
    }])
    if not isinstance(logs, list):
        raise ValueError("Invalid event list")
    if search is not None:
        search["windows"].append({"first_block": start, "last_block": end, "returned_logs": len(logs)})
    events = []
    for log in logs:
        if log.get("removed") or log["address"].lower() != POOL:
            continue
        words = [w.lower() for w in log["topics"]]
        if len(words) < 3 or words[0] not in onchain.EVENTS or not all(
                WORD.fullmatch(w) and w[2:26] == "0" * 24 for w in words[1:3]):
            raise ValueError("Invalid HyperLend event topics")
        kind, amount_word = onchain.EVENTS[words[0]]
        account, token = "0x" + words[2][-40:], "0x" + words[1][-40:]
        number = int(log["blockNumber"], 16)
        tx = log["transactionHash"].lower()
        if not start <= number <= end or not HASH.fullmatch(tx) or int(account, 16) == 0:
            raise ValueError("Invalid pool event provenance")
        raw = log["data"][2 + 64 * amount_word: 2 + 64 * (amount_word + 1)]
        if len(raw) != 64:
            raise ValueError("Malformed pool event amount")
        events.append({
            "tx": tx, "kind": kind, "account": account, "token": token,
            "block": number, "log": int(log["logIndex"], 16),
            "t": int(log["blockTimestamp"], 16), "raw": str(int(raw, 16)),
        })
    return events


async def _account_history(http, accounts, end, since):
    """Read all four pool events for the cohort. Stop at the time boundary or a bounded scan."""
    topics = [list(onchain.EVENTS), None, [_topic(a) for a in accounts]]
    events = []
    for _ in range(12):
        # Public archive accepts at most 100,000 blocks per query.
        spans = [(max(0, stop - 99_999), stop) for stop in range(end, max(-1, end - 300_000), -100_000)]
        start = spans[-1][0]
        results = await asyncio.gather(
            _block(http, hex(start)), *(_events(http, a, b, topics) for a, b in spans))
        for group in results[1:]:
            events.extend(e for e in group if e["account"] in accounts and e["t"] >= since)
        if start == 0 or results[0][1] <= since:
            return sorted(events, key=lambda e: (e["block"], e["log"]))
        end = start - 1
    raise ValueError("Cohort history exceeded the archive scan window")


async def _boundary_position(http, event):
    """Reth's eth_callMany replays exactly the first transactionIndex transactions.

    Verify the target receipt and require an observed change across this one
    transaction. A provider silently ignoring the cursor cannot pass this test.
    https://github.com/paradigmxyz/reth/blob/v1.8.2/crates/rpc/rpc-eth-api/src/helpers/call.rs#L220-L269
    """
    try:
        receipt = await _rpc(http, "eth_getTransactionReceipt", [event["tx"]])
        block_hash = receipt["blockHash"].lower()
        if (receipt["transactionHash"].lower() != event["tx"] or receipt["status"] != "0x1"
                or int(receipt["blockNumber"], 16) != event["block"] or not HASH.fullmatch(block_hash)):
            raise ValueError("Mismatched receipt")
        idx = int(receipt["transactionIndex"], 16)
        bundle = [{"transactions": [{"to": POOL, "data": "0xbf92857c" + _topic(event["account"])[2:]}]}]
        block_id = {"blockHash": block_hash, "requireCanonical": True}

        async def read(cursor):
            result = await _rpc(http, "eth_callMany", [
                bundle, {"blockNumber": block_id, "transactionIndex": cursor}])
            if result[0][0].get("error"):
                raise ValueError("Unsuccessful position read")
            raw = result[0][0]["value"]
            return raw, onchain.decode_position(raw)

        previous, following = await asyncio.gather(read(idx), read(idx + 1))
        if previous[0] == following[0]:
            return prestate.unavailable("Replay did not demonstrate a position change at this transaction")
        return {"pre_state": previous[1], "pre_state_status": prestate.EXACT, "pre_state_error": None,
                "pre_state_block_hash": block_hash, "pre_state_tx_index": idx,
                "pre_state_method": "eth_callMany before/after cursor check"}
    except ERRORS:
        return prestate.unavailable("Could not verify HyperLend transaction-indexed account data")


async def loan_cases(http, before, limit=5):
    limit = max(1, min(5, limit))
    search = dict(scope="HyperLend WHYPE pool logs", reserve=ASSET_CONTRACT, account_limit=limit,
                  max_windows=8, blocks_per_window=4096, windows=[], interrupted=False)
    accounts = {}
    reason = None
    try:
        head, _ = await _anchor(http, before)
        end = head
        for _ in range(search["max_windows"]):
            start = max(0, end - search["blocks_per_window"] + 1)
            logs = await _events(http, start, end, [list(onchain.EVENTS), _topic(ASSET_CONTRACT)], search=search)
            for event in sorted(logs, key=lambda e: (e["block"], e["log"]), reverse=True):
                if event["token"] == ASSET_CONTRACT and event["t"] <= before.timestamp():
                    accounts.setdefault(event["account"], event)
                if len(accounts) == limit:
                    break
            if len(accounts) == limit or start == 0:
                break
            end = start - 1
    except ERRORS:
        search["interrupted"] = True
        reason = "WHYPE discovery could not finish the archive scan."
    if not accounts:
        return {"cases": [], "reason": reason or "No WHYPE pool cases in the bounded archive window.",
                "search_audit": search}
    try:
        history = await _account_history(http, accounts, head, min(e["t"] for e in accounts.values()) - 7 * DAY)
    except ERRORS:
        history = None
    override = os.environ.get("HYPERLEND_PRESTATE_RPC_URL")
    archive = prestate.Archive(http, override, chain_id=CHAIN_ID, pool=POOL) if override else None
    cases = []
    for account, event in accounts.items():
        target, prior = sequence.split([e for e in history or [] if e["account"] == account], event["tx"])
        state = await _boundary_position(http, event)
        if state["pre_state_status"] != prestate.EXACT and archive:
            state = await archive.position(account, event["tx"], event["block"])
        complete = history is not None and bool(target)
        cases.append({
            "case_id": f"hyperevm:{event['tx']}:{account}", "account": account, "tx_hash": event["tx"],
            "event_time": datetime.fromtimestamp(event["t"], timezone.utc).isoformat(),
            "network": "hyperevm", "protocol": "hyperlend", "asset_contract": ASSET_CONTRACT,
            "source_url": f"https://hyperevmscan.io/tx/{event['tx']}", "block": event["block"],
            "pre_state_exact": state["pre_state_status"] == prestate.EXACT,
            "evidence": {**state, "target": target or [event], "history": prior if complete else None,
                         "history_complete": complete, "pool": POOL},
        })
    return {"cases": cases, "reason": reason, "search_audit": search}


def _recent_leverage(events):
    """Match a borrow followed by another reserve's supply before repayment or another borrow."""
    loan = None
    for event in events:
        if event["kind"] == "borrow":
            loan = event
        elif event["kind"] == "repay":
            loan = None
        elif (loan and event["kind"] == "supply" and event["token"] != loan["token"]
              and event["t"] - loan["t"] <= intent.WINDOW):
            return True
    return False


def _unknown(details):
    return {"usable": False, "debt_free": False, "level": "unknown", "details": details}


async def wallet_risks(http, cases, before, *, pinned=None, audit=False):
    if not cases:
        return []
    async def rpc(method, params):
        return await _rpc(http, method, params)

    try:
        block, stamp = (await _anchor(http, before) if pinned is None
                        else await _block(http, hex(pinned)))
        if pinned is not None and (block != pinned or stamp > before.timestamp()):
            raise ValueError("Invalid requested observation")
        observation = await evm.anchor(rpc, CHAIN_ID, POOL, hex(block))
        if observation["timestamp"] != stamp:
            raise ValueError("Block timestamp changed")
        observation["implementation"] = await evm.implementation(rpc, observation)
        accounts = [str(c.get("account","")).lower() for c in cases]
        valid = [a for a in accounts if ADDRESS.fullmatch(a)]
        reads = dict(zip(valid, await evm.positions(rpc, POOL, valid, hex(block))))
    except evm.ERRORS:
        return [_unknown("HyperEVM decision block unavailable.") for _ in cases]
    risks = []
    need_history = {}
    for case in cases:
        account = str(case.get("account", "")).lower()
        if (not ADDRESS.fullmatch(account) or case.get("network") != "hyperevm"
            or case.get("protocol") != "hyperlend" or case.get("asset_contract") != ASSET_CONTRACT):
            risks.append(_unknown("Case does not identify a WHYPE HyperLend account."))
            continue
        try:
            pos = reads[account]["position"]
            hf = pos["health_factor"]
            free = pos["debt_usd"] == 0 and hf is None
            if not free and (hf is None or pos["debt_usd"] <= 0):
                raise ValueError("Inconsistent account debt")
        except ERRORS:
            risks.append({**_unknown("HyperLend position unavailable at the decision block."),
                          "observation": observation, "account_data": reads[account]})
            continue
        base = intent.alert(hf, [], stamp, raw_wad=int(reads[account]["words"][5]))["level"]
        risks.append({"usable": True, "debt_free": free, "level": base, "health_factor": hf,
                      "observation": observation, "account_data": reads[account], "base_level": base,
                      "details": f"HyperLend core pool at block {block}", "block": block,
                      "as_of": datetime.fromtimestamp(stamp, timezone.utc).isoformat()})
        if base in ("low", "elevated"):
            need_history[account] = len(risks) - 1
    if need_history:
        try:
            events = await _account_history(http, need_history, block, stamp - 30 * DAY)
        except ERRORS:
            for idx in need_history.values():
                risks[idx].update(_unknown("The 30-day HyperLend leverage check is incomplete."))
        else:
            for acct, idx in need_history.items():
                history = [e for e in events if e["account"] == acct]
                leverage = _recent_leverage(history)
                if audit:
                    risks[idx]["history"] = history
                if leverage:
                    risks[idx]["level"] = "elevated" if risks[idx]["level"] == "low" else "high"
                risks[idx]["recent_leverage"] = leverage
    try:
        await evm.confirm(rpc, observation)
    except evm.ERRORS:
        return [_unknown("HyperEVM observation block could not be confirmed.") for _ in cases]
    return risks


async def wallet_risk(http, case):
    return (await wallet_risks(http, [case], datetime.now(timezone.utc)))[0]
