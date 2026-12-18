"""Read finalized SOL lending cases and Kamino Main Market position risk.

Sources: https://github.com/Kamino-Finance/klend-sdk (instruction account roles),
https://api.kamino.finance/ (refreshed obligations and dated transaction history),
https://solana.com/docs/rpc/http/gettransaction (transaction and CPI instructions).
"""
import asyncio
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx

NETWORK = "solana"
PROTOCOL = "kamino"
ASSET_CONTRACT = "So11111111111111111111111111111111111111112"
MARKET = "7u3HeHxYDLhnCoErrtycNokbQYbWGzLs6JSDqGAv5PfF"
PROGRAM = "KLend2g3cP87fffoy8q1mQqGKjrxjC8boSyAYavgmjD"
RESERVE = "d4A2prbA2whesmvHaL88BH6Ewn5N4bTSU2Ze8P6Bc4Q"
LIQUIDITY_VAULT = "GafNuUXj9rxGLn4y79dPu6MHSuPWeJR6UtTWuexpGh3U"
API = "https://api.kamino.finance"
DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
PUBLIC_RPC_FALLBACK = "https://solana-rpc.publicnode.com"
BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
SCAN_LIMIT = 160
SIGNATURE_PAGE = 256
ARCHIVED_CASES = Path(__file__).resolve().parents[1] / "experiments/results/entry_sol_cases.json"

# These instructions share owner, obligation, market, authority, reserve and mint as
# their first six accounts in Kamino's IDL. Repay is excluded: the payer may be a third party.
INSTRUCTIONS = {
    hashlib.sha256(f"global:{name}{version}".encode()).digest()[:8]: action
    for name, action in [
        ("borrow_obligation_liquidity", "borrow"),
        ("deposit_reserve_liquidity_and_obligation_collateral", "supply"),
        ("withdraw_obligation_collateral_and_redeem_reserve_collateral", "withdraw"),
    ]
    for version in ("", "_v2")
}


def _base58(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        return b""
    number = 0
    for char in value:
        digit = BASE58.find(char)
        if digit < 0:
            return b""
        number = number * 58 + digit
    zeros = len(value) - len(value.lstrip("1"))
    return bytes(zeros) + number.to_bytes((number.bit_length() + 7) // 8, "big")


async def _rpc(http, method, params):
    # Keep URLs (including any configured RPC credentials) out of public status messages.
    configured = os.getenv("SOLANA_RPC_URL")
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    endpoints = (configured,) if configured else (DEFAULT_RPC, PUBLIC_RPC_FALLBACK)
    for endpoint in endpoints:
        try:
            if method == "getProgramAccounts":
                # An empty response on another cluster cannot establish zero mainnet debt.
                genesis = await http.post(endpoint,json={**payload,"method":"getGenesisHash","params":[]},timeout=8)
                genesis.raise_for_status()
                if genesis.json().get("result") != "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d":
                    continue
            response = await http.post(endpoint, json=payload, timeout=8)
            response.raise_for_status()
            result = response.json()
            if isinstance(result, dict) and result.get("result") is not None and "error" not in result:
                return result["result"]
        except (httpx.HTTPError, ValueError):
            continue
    raise ValueError(f"The Solana node did not return {method} data.")


def _cases_in_transaction(tx, signature, before):
    if not tx or not tx.get("meta") or tx["meta"].get("err", True) is not None:
        return []
    timestamp = tx.get("blockTime")
    if type(timestamp) is not int or timestamp >= before.timestamp():
        return []
    transaction = tx["transaction"]
    if not transaction.get("signatures") or transaction["signatures"][0] != signature:
        return []
    inner = {g.get("index"): g["instructions"] for g in tx["meta"].get("innerInstructions") or []}
    instructions = []
    for outer, ix in enumerate(transaction["message"]["instructions"]):
        instructions.append((outer, None, ix))
        instructions.extend((outer, index, child) for index, child in enumerate(inner.get(outer, [])))

    for outer, group in inner.items():
        if outer is None or outer not in range(len(transaction["message"]["instructions"])):
            instructions.extend((None, i, ix) for i, ix in enumerate(group))
    cases = {}
    for outer, index, ix in instructions:
        if ix.get("programId") != PROGRAM:
            continue
        data = _base58(ix.get("data"))
        action = INSTRUCTIONS.get(data[:8])
        accounts = ix.get("accounts", [])
        if not action or len(data) < 16 or len(accounts) < 6:
            continue
        owner, obligation, market, _, reserve, mint = accounts[:6]
        if (market, reserve, mint) != (MARKET, RESERVE, ASSET_CONTRACT):
            continue
        if len(_base58(owner)) != 32 or len(_base58(obligation)) != 32:
            continue
        if owner not in cases:
            cases[owner] = {
                "case_id": f"{NETWORK}:{PROTOCOL}:{signature}:{owner}", "account": owner,
                "tx_hash": signature, "event_time": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
                "source_url": f"https://explorer.solana.com/tx/{signature}",
                "network": NETWORK, "protocol": PROTOCOL, "market": MARKET,
                "asset_contract": ASSET_CONTRACT, "pre_state_exact": False,
                "slot": tx["slot"], "target_events": [],
            }
        cases[owner]["target_events"].append({"action": action, "obligation": obligation, "reserve": reserve,
                                             "instruction_amount_raw": str(int.from_bytes(data[8:16], "little")),
                                             "outer_instruction_index": outer, "inner_instruction_index": index})
    return list(cases.values())


async def _prior_evidence(http, case):
    # Sample dated instructions from each affected obligation. A transaction response
    # cannot supply the obligation account's serialized pre-instruction state.
    obligations = sorted({event["obligation"] for event in case["target_events"]})
    cutoff = datetime.fromisoformat(case["event_time"]).timestamp() * 1000
    lower = cutoff - 7 * 86_400_000
    events = []
    for obligation in obligations[:3]:
        url = f"{API}/v2/kamino-market/{MARKET}/obligations/{obligation}/transactions"
        response = await http.get(url, params={"limit": 64, "sort": "desc"}, timeout=8)
        response.raise_for_status()
        rows = response.json()["transactions"]
        if not isinstance(rows, list):
            raise ValueError("Missing Kamino history")
        for row in rows:
            if (row.get("obligation") == obligation and lower <= row["timestamp"] < cutoff
                    and row["transactionSignature"] != case["tx_hash"]):
                events.append({"event_time": datetime.fromtimestamp(row["timestamp"] / 1000, timezone.utc).isoformat(),
                               "tx_hash": row["transactionSignature"], "action": row["transactionName"],
                               "asset_contract": row["liquidityTokenMint"], "obligation": obligation})
    return sorted(events, key=lambda event: event["event_time"])[-20:]


async def _signatures_before(http, before, search):
    candidates = []
    cursor = None
    for _ in range(search["max_pages"]):
        options = {"limit": SIGNATURE_PAGE, "commitment": "finalized"}
        if cursor:
            options["before"] = cursor
        rows = await _rpc(http, "getSignaturesForAddress", [LIQUIDITY_VAULT, options])
        search["signature_page_sizes"].append(len(rows))
        for row in rows:
            if (row.get("err", True) is None and row.get("blockTime")
                    and row["blockTime"] < before.timestamp() and len(_base58(row.get("signature"))) == 64):
                candidates.append(row["signature"])
        if len(candidates) >= SCAN_LIMIT or len(rows) < SIGNATURE_PAGE:
            break
        cursor = rows[-1]["signature"]
    return candidates[:SCAN_LIMIT]


async def _live_cases(http, before, limit, search):
    """Latest distinct affected owners from a bounded window of finalized vault activity."""
    if before.tzinfo is None or not 1 <= limit <= 5:
        raise ValueError("An aware cutoff and a limit of one to five cases are required.")
    cases = []
    owners = set()
    reason = None
    try:
        signatures = await _signatures_before(http, before, search)
        search["selected_signatures"] = len(signatures)
        options = {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "finalized"}
        for start in range(0, len(signatures), 4):
            batch = signatures[start:start + 4]
            results = await asyncio.gather(*(_rpc(http, "getTransaction", [signature, options])
                                             for signature in batch), return_exceptions=True)
            for signature, tx in zip(batch, results):
                if isinstance(tx, Exception):
                    raise ValueError("Unreadable transaction in cohort window")
                search["transactions_inspected"] += 1
                for case in _cases_in_transaction(tx, signature, before):
                    if case["account"] not in owners:
                        owners.add(case["account"])
                        cases.append(case)
                    if len(cases) == limit:
                        break
                if len(cases) == limit:
                    break
            if len(cases) == limit:
                break
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        search["interrupted"] = True
        reason = "Solana RPC could not complete the finalized Kamino SOL transaction scan."
    histories = await asyncio.gather(*(_prior_evidence(http, case) for case in cases), return_exceptions=True)
    for case, history in zip(cases, histories):
        case["prior_events"] = [] if isinstance(history, BaseException) else history
        case["history_status"] = "unavailable" if isinstance(history, BaseException) else "bounded_obligation_history"
    if len(cases) < limit and not reason:
        reason = f"Fewer than {limit} distinct eligible owners in the latest {SCAN_LIMIT} finalized vault transactions."
    return {"cases": cases, "reason": reason}


def _archived(before):
    if not ARCHIVED_CASES.exists():
        return []
    data = json.loads(ARCHIVED_CASES.read_text(encoding="utf-8"))
    if datetime.fromisoformat(data["collected_at"]) > before:
        return []
    cases = []
    for case in data["cases"]:
        if (case.get("network") != NETWORK or case.get("protocol") != PROTOCOL or case.get("market") != MARKET
                or case.get("asset_contract") != ASSET_CONTRACT or datetime.fromisoformat(case["event_time"]) >= before
                or len(_base58(case.get("account"))) != 32 or len(_base58(case.get("tx_hash"))) != 64
                or case["case_id"] != f"{NETWORK}:{PROTOCOL}:{case['tx_hash']}:{case['account']}"):
            continue
        events = case.get("target_events", [])
        if events and all(event["reserve"] == RESERVE and len(_base58(event.get("obligation"))) == 32 for event in events):
            cases.append({**case, "pre_state_exact": False, "archived_at": data["collected_at"]})
    return cases


async def loan_cases(http, before, limit=5):
    if before.tzinfo is None or not 1 <= limit <= 5:
        raise ValueError("An aware cutoff and a limit of one to five cases are required.")
    archive = _archived(before)
    search = dict(scope="Finalized Kamino WSOL vault signatures with dated archive fallback",
                  vault=LIQUIDITY_VAULT, account_limit=limit, max_pages=4, page_limit=SIGNATURE_PAGE,
                  signature_page_sizes=[], transaction_limit=SCAN_LIMIT, selected_signatures=None,
                  transactions_inspected=0, interrupted=False, archive_matches=len(archive),
                  archive_considered=False)
    try:
        data = await asyncio.wait_for(_live_cases(http, before, limit, search), timeout=40 if archive else 85)
    except asyncio.TimeoutError:
        search["interrupted"] = True
        data = {"cases": [], "reason": "Solana RPC exceeded the live case discovery window."}
    if len(data["cases"]) == limit or not archive:
        return {**data, "search_audit": search}
    search["archive_considered"] = True
    by_owner = {}
    for case in sorted(data["cases"] + archive, key=lambda c: datetime.fromisoformat(c["event_time"]), reverse=True):
        by_owner.setdefault(case["account"], case)
    return {"cases": list(by_owner.values())[:limit], "search_audit": search,
            "source": "Finalized Kamino WSOL instructions and dated archived Kamino cases",
            "reason": "The live scan was incomplete. Available dated WSOL archive cases supplement it."}


async def wallet_risk(http, case):
    """Require complete Main Market owner coverage before assigning a risk tier."""
    from . import stage_b_sol
    try:
        return stage_b_sol.assess(await stage_b_sol.observe(http, case))
    except stage_b_sol.ERRORS:
        return dict(usable=False, level="unknown", debt_free=False, details="Invalid Kamino case.")
