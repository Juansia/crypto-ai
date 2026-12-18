"""Coin-specific lending evidence for Ethereum's Aave V3 Core market.

WETH, AAVE and UNI are underlying reserves in the Aave DAO address book:
https://github.com/aave-dao/aave-address-book/blob/main/src/AaveV3Ethereum.sol
"""
import asyncio
from datetime import datetime, timezone
import json
import math
import re

import httpx

from experiments import annotation, intent_study
from . import config, onchain, prestate, wallet, stage_b_evm as evm
from .assets import ETHEREUM_MARKETS
from .engines import intent

CONTRACTS = {symbol: address for address, symbol in ETHEREUM_MARKETS.items()}
STUDY_START = datetime(2024, 1, 1, tzinfo=timezone.utc)
STUDY_END = datetime(2025, 1, 1, tzinfo=timezone.utc)
LAST_STUDY_BLOCK = 21_525_890  # Ethereum's last block before 2025-01-01 00:00 UTC
LOG_WINDOW = 8_000
MAX_WINDOWS = 24
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")


def _final_reviews(stored, before):
    inputs = intent_study.annotation_inputs(stored)
    db_path = intent_study.RESULTS / annotation.DB_PATH.name
    evaluation = annotation.evaluation(*inputs, path=db_path)
    if evaluation["status"] not in {"ADJUDICATION", "READY"}:
        return {}
    # Both the evidence fingerprint and the submission times must match this run.
    submitted = max(datetime.fromisoformat(s) for s in evaluation["submitted"].values())
    if submitted > before:
        return {}
    first, second = (evaluation["initial_labels"][r] for r in annotation.REVIEWERS)
    final = {key: (value, submitted.isoformat()) for key, value in first.items() if second.get(key) == value}
    if len(final) < len(first):
        view = annotation.adjudicator_view(*inputs, path=db_path)
        if view["round_id"] != evaluation["round_id"]:
            return {}
        for case in view["cases"]:
            decision = case.get("decision")
            if decision and datetime.fromisoformat(decision["decided_at"]) <= before:
                final[case["id"]] = decision["label"], decision["decided_at"]
    return final


def _case(contract, tx, account, timestamp, block, source):
    return {"network": "ethereum", "protocol": "aave-v3", "asset_contract": contract,
            "account": account.lower(), "case_id": f"{tx.lower()}:{account.lower()}",
            "event_time": timestamp, "tx_hash": tx.lower(), "block": int(block),
            "pre_state_exact": False, "review_final": False, "source": source}


def _archived(contract, before):
    if not intent_study.OBSERVATIONS.exists():
        return []
    stored = json.loads(intent_study.OBSERVATIONS.read_text(encoding="utf-8"))
    final = _final_reviews(stored, before)
    cases = []
    for row in stored["observations"]:
        if row["cohort"] != intent_study.CONFIRMATORY or not row.get("t") or row["t"] > before.timestamp():
            continue
        if not any(e["platform"] == "Aave" and e["token"].lower() == contract for e in row["target"]):
            continue
        case = _case(contract, row["tx_hash"], row["account"], row["t"], row["block"], "2024 scoped Aave study")
        case["study_case_id"] = row["id"]
        case["target"] = row["target"]
        case["history"] = row["history"]
        case["pre_state"] = row.get("pre_state")
        case["pre_state_status"] = prestate.status(row)
        case["pre_state_block_hash"] = row.get("pre_state_block_hash")
        case["pre_state_tx_index"] = row.get("pre_state_tx_index")
        case["pre_state_exact"] = prestate.status(row) == prestate.EXACT and row.get("pre_state") is not None
        if case["pre_state_exact"] and row["id"] in final:
            label, reviewed_at = final[row["id"]]
            case.update(review_final=True, review_label=label, reviewed_at=reviewed_at)
        cases.append(case)
    return cases


def _recent(cases, limit):
    selected = {}
    for case in sorted(cases, key=lambda c: (c["event_time"], c["block"], c["case_id"]), reverse=True):
        selected.setdefault(case["account"], case)
        if len(selected) == limit:
            break
    return list(selected.values())


async def _last_block(http, before):
    if before >= STUDY_END:
        return LAST_STUDY_BLOCK
    # A request made during the study can only see mined blocks as of that time.
    low, high = 0, LAST_STUDY_BLOCK
    while low < high:
        mid = (low + high + 1) // 2
        block = await onchain._rpc(http, "eth_getBlockByNumber", [hex(mid), False])
        if int(block["timestamp"], 16) <= before.timestamp():
            low = mid
        else:
            high = mid - 1
    return low


async def _reserve_cases(http, before, contract, limit, search):
    end = await _last_block(http, before)
    start_time = STUDY_START.timestamp()
    cases = []
    block_times = {}
    reserve_topic = "0x" + contract[2:].rjust(64, "0")
    for _ in range(MAX_WINDOWS):
        start = max(end - LOG_WINDOW + 1, 0)
        logs = await onchain._rpc(http, "eth_getLogs", [{
            "address": onchain.AAVE_POOL, "fromBlock": hex(start), "toBlock": hex(end),
            "topics": [list(onchain.EVENTS), reserve_topic],
        }])
        search["windows"].append({"first_block": start, "last_block": end, "returned_logs": len(logs)})
        for log in logs:
            topics = log["topics"]
            if (log.get("removed") or log["address"].lower() != onchain.AAVE_POOL
                    or len(topics) < 3 or topics[0] not in onchain.EVENTS or topics[1].lower() != reserve_topic):
                continue
            height = int(log["blockNumber"], 16)
            stamp = log.get("blockTimestamp")  # Some RPC providers omit this extension.
            if stamp is None:
                if height not in block_times:
                    block = await onchain._rpc(http, "eth_getBlockByNumber", [hex(height), False])
                    block_times[height] = block["timestamp"]
                stamp = block_times[height]
            ts = int(stamp, 16)
            if start_time <= ts <= before.timestamp() and ts < STUDY_END.timestamp():
                # Supply/Borrow: onBehalfOf. Repay/Withdraw: user. Never the transaction sender.
                cases.append(_case(contract, log["transactionHash"], "0x" + topics[2][-40:], ts, height,
                                   "2024 Aave V3 reserve logs"))
        picks = _recent(cases, limit)
        if len(picks) == limit or start == 0:
            break
        end = start - 1
    return picks


async def _complete_evidence(http, case):
    """Fetch the target and seven-day history for new cases, or upgrade an archived boundary."""
    if case["source"] == "2024 Aave V3 reserve logs":
        try:
            observation = await intent_study.observe(http, case)
        except (onchain.ChainError, httpx.HTTPError, ValueError, KeyError):
            case["history_status"] = "The target and seven-day history could not be retrieved."
            return
        if not observation["target"]:
            case["history_status"] = "The target could not be confirmed."
            return
        case.update(target=observation["target"], history=observation["history"])
        state = observation
    elif not case["pre_state_exact"] and config.AAVE_PRESTATE_RPC_URL:
        state = await prestate.Archive(http, config.AAVE_PRESTATE_RPC_URL).position(
            case["account"], case["tx_hash"], case["block"])
        if state["pre_state_status"] != prestate.EXACT:
            return  # Preserve the documented legacy boundary and its measured position.
    else:
        return
    for key in ("pre_state", "pre_state_status", "pre_state_block_hash", "pre_state_tx_index", "pre_state_error"):
        if key in state:
            case[key] = state[key]
    case["pre_state_exact"] = state["pre_state_status"] == prestate.EXACT and state.get("pre_state") is not None


async def loan_cases(http, before, symbol, limit=5):
    """Use the frozen study first, then targeted 2024 pool logs for sparse reserves."""
    contract = CONTRACTS[symbol.upper()]
    if before.tzinfo is None or limit < 1:
        raise ValueError("An aware decision time and positive account count are required.")
    search = dict(scope="2024 scoped Aave archive then reserve-specific pool log fallback",
                  reserve=contract, account_limit=limit, max_windows=MAX_WINDOWS,
                  blocks_per_window=LOG_WINDOW, windows=[], archive_matches=None)
    if before < STUDY_START:
        return {"cases": [], "source": "Before the 2024 Ethereum study", "search_audit": search}
    archived = await asyncio.to_thread(_archived, contract, before)
    search["archive_matches"] = len(archived)
    picks = _recent(archived, limit)
    if len(picks) == limit:
        for case in picks:
            await _complete_evidence(http, case)
        return {"cases": picks, "source": "2024 scoped Aave study", "search_audit": search}
    discovered = await _reserve_cases(http, before, contract, limit, search)
    # Prefer the archived evidence when the same transaction–account pair is found again.
    merged = {c["case_id"]: c for c in discovered}
    merged.update({c["case_id"]: c for c in archived})
    picks = _recent(merged.values(), limit)
    # Each observation already requests two log sets concurrently. Larger bursts can
    # exhaust a public node's limit and leave otherwise available histories unread.
    for case in picks:
        await _complete_evidence(http, case)
    return {"cases": picks, "source": "2024 scoped Aave study and reserve-specific Ethereum pool logs",
            "search_audit": search}


TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


async def _risk_events(http, logs, token_transfers=False):
    """Prepare ordered actions for the existing intent classifier; amounts here are raw token units."""
    rows = []
    times = {}
    for event in logs:
        if event.get("removed"):
            continue
        height = int(event["blockNumber"], 16)
        stamp = event.get("blockTimestamp")
        if stamp is None:
            if height not in times:
                block = await onchain._rpc(http, "eth_getBlockByNumber", [hex(height), False])
                times[height] = block["timestamp"]
            stamp = times[height]
        topics = event["topics"]
        row = {"block": height, "log": int(event["logIndex"], 16), "tx": event["transactionHash"],
               "t": int(stamp, 16)}
        if token_transfers:
            to = "0x" + topics[2][-40:].lower()
            row.update(kind="send", platform=None, asset=event["address"].lower(), lender=onchain.LENDERS[to],
                       to=to, to_name=None, amount=int(event["data"], 16))
        else:
            kind, word = onchain.EVENTS[topics[0]]
            row.update(kind=kind, platform=onchain.POOLS[event["address"].lower()], asset="0x" + topics[1][-40:].lower(),
                       amount=int(event["data"][2 + word * 64:2 + (word + 1) * 64], 16))
        rows.append(row)
    return sorted(rows, key=lambda row: (row["block"], row["log"]))


async def _adjusted_alert(http, address, height, stamp, factor, *, evidence=None, raw_wad=None):
    # Ethereum slots are at least 12 seconds apart. This supersets the last 30 days.
    floor = max(0, height - intent.RECENT // 12 - 1)
    span = {"fromBlock": hex(floor), "toBlock": hex(height)}
    who = onchain._topic(address)
    pool = await onchain._rpc(http, "eth_getLogs", [
        {**span, "address": list(onchain.POOLS), "topics": [list(onchain.EVENTS), None, who]}])
    events = await _risk_events(http, pool)
    borrows = intent.classify(events)
    possible = sorted({b["asset"] for b in borrows if b["intent"] == "leverage_expansion"
                       and stamp - intent.RECENT <= b["t"] <= stamp})
    if possible:
        # A prior transfer of the borrowed token to a known lender can explain the
        # loan as refinancing instead. Include these ERC-20 logs before assigning points.
        transfers = await onchain._rpc(http, "eth_getLogs", [{
            **span, "address": possible, "topics": [TRANSFER, who, [onchain._topic(a) for a in onchain.LENDERS]],
        }])
        pool_txs = {event["tx"] for event in events}
        sends = await _risk_events(http, transfers, token_transfers=True)
        events.extend(event for event in sends if event["tx"] not in pool_txs)
        borrows = intent.classify(sorted(events, key=lambda row: (row["block"], row["log"])))
    adjusted = intent.alert(factor, borrows, stamp, raw_wad=raw_wad)
    if evidence is not None:
        evidence.update(span=span, events=sorted(events,key=lambda e:(e["block"],e["log"])),
                        classified_borrows=borrows)
    # Contracts suffice for asset identity and the risk tier. Do not infer long/short
    # direction from a raw address or display amounts without token decimals.
    adjusted["reasons"] = (["Recent Aave borrowing was followed by a different-asset collateral supply."]
                           if adjusted["level"] != adjusted["health_factor_only"] else [])
    return adjusted


async def _risk_record(http, redis, address):
    """Read the position and risk-relevant actions at the same Ethereum block."""
    block = await onchain._rpc(http, "eth_getBlockByNumber", ["latest", False])
    height = int(block["number"], 16)
    stamp = int(block["timestamp"], 16)
    position = await onchain.position(http, address, hex(height))
    alert = intent.alert(position["health_factor"], [], stamp)
    if position["debt_usd"] > 0 and alert["level"] in {"low", "elevated"}:
        try:
            alert = await _adjusted_alert(http, address, height, stamp, position["health_factor"])
        except (onchain.ChainError, httpx.HTTPError, KeyError, ValueError, TypeError):
            # The existing full wallet provider includes Blockscout transfer evidence.
            return await wallet.build(http, redis, address)
    return {"position": position, "alert": alert,
            "as_of": datetime.fromtimestamp(stamp, timezone.utc).isoformat()}


async def wallet_risk(http, redis, case):
    """Read the adjusted alert for this Ethereum Aave V3 account."""
    if case["network"] != "ethereum" or case["protocol"] != "aave-v3" or not ADDRESS.fullmatch(case["account"]):
        raise ValueError("An Ethereum Aave V3 account is required.")
    record = await _risk_record(http, redis, case["account"])
    return risk_label(record)


def risk_label(record):
    position, alert = record["position"], record["alert"]
    debt, factor, level = position.get("debt_usd"), position.get("health_factor"), alert["level"]
    debt_valid = isinstance(debt, (float, int)) and math.isfinite(debt) and debt >= 0
    debt_free = debt_valid and debt == 0 and factor is None and level == "none"
    factor_valid = isinstance(factor, (float, int)) and math.isfinite(factor) and factor >= 0
    usable = debt_free or (debt_valid and debt > 0 and factor_valid and level in {"low", "elevated", "high"})
    return {"usable": usable, "level": level, "debt_free": debt_free, "as_of": record["as_of"],
            "details": {"health_factor": factor, "debt_usd": debt,
                        "base_level": alert["health_factor_only"], "reasons": alert["reasons"]}}


async def wallet_risks(http, cases, *, tag="latest", audit=False):
    """One observation per cohort. Never substitute a newer wallet or history read."""
    async def rpc(method, params):
        return await onchain._rpc(http, method, params)

    async def classify(case, data):
        evidence = {"observation": observation, "account_data": data}
        if "position" not in data:
            return {**evm.unknown("Pool account read failed."), **evidence}
        pos = data["position"]
        hf = pos["health_factor"]
        raw_wad = int(data["words"][5])
        alert = intent.alert(hf, [], observation["timestamp"], raw_wad=raw_wad)
        history = {}
        if alert["level"] in ("low", "elevated"):
            try:
                alert = await asyncio.wait_for(_adjusted_alert(http, case["account"], observation["block"],
                    observation["timestamp"], hf, evidence=history, raw_wad=raw_wad), timeout=60)
            except evm.ERRORS:
                return {**evm.unknown("Incomplete pinned leverage history."), **evidence}
        if "classified_borrows" in history:
            evidence["recent_leverage"] = any(b["intent"] == "leverage_expansion"
                                              and 0 <= observation["timestamp"] - b["t"] <= intent.RECENT
                                              for b in history["classified_borrows"])
        if audit:
            evidence["history"] = history
        return {**risk_label(dict(position=pos, alert=alert, as_of=observation["as_of"])), **evidence}

    if not cases:
        return []
    try:
        observation = await evm.anchor(rpc, 1, onchain.AAVE_POOL, tag)
        observation["implementation"] = await evm.implementation(rpc, observation)
        valid = [i for i,c in enumerate(cases) if c.get("network")=="ethereum" and
                 c.get("protocol")=="aave-v3" and c.get("asset_contract") in ETHEREUM_MARKETS
                 and ADDRESS.fullmatch(c.get("account") or "")]
        reads = await evm.positions(rpc, onchain.AAVE_POOL, [cases[i]["account"] for i in valid],
                                    hex(observation["block"]))
        results = [evm.unknown("Invalid Ethereum reserve or account.") for _ in cases]
        labels = await asyncio.gather(*(classify(cases[i],d) for i,d in zip(valid,reads)))
        for i,label in zip(valid,labels):
            results[i] = label
        await evm.confirm(rpc, observation)
        return results
    except evm.ERRORS:
        return [evm.unknown("Ethereum block could not be pinned or confirmed.") for _ in cases]
