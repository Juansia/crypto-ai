"""Intent study: does an account's prior Aave history help classify leveraging and deleveraging?

The design of the thesis working draft of 3 November 2026, on the terminal's on-chain reader.
Run from the backend folder:
    python -m experiments.intent_study sample 15   # add 15 confirmatory cases per month of 2024 to intent/cases.csv
    python -m experiments.intent_study sample-scoped 5   # the cohort in use: 5 per operation and month, the draft's assets
    python -m experiments.intent_study collect     # history and available exact pre-state for new cases
    python -m experiments.intent_study collect-prestate  # retry legacy/missing exact state with archive RPC
    python -m experiments.intent_study annotation-start  # freeze evidence for two independent reviewers
    python -m experiments.intent_study sheet       # one label sheet per reviewer, to fill in by hand
    python -m experiments.intent_study evaluate    # submitted reviews, adjudication, exact-state cases
    python -m experiments.intent_study evaluate-ai # the same on an AI assistant's labels, saved apart as provisional

The independent workflow preserves both submitted reviews and records adjudication of
disagreements. Exact state requires a Geth-compatible archive/debug RPC configured through
AAVE_PRESTATE_RPC_URL. Legacy snapshots remain identifiable. History and target features
cover Aave and Spark pool events. Classifier comparisons are exploratory.
"""
import asyncio
import csv
import hashlib
import json
import random
import sqlite3
from contextlib import contextmanager
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import httpx
import numpy as np

from app import config, onchain, prestate
from app.engines import sequence

HERE = Path(__file__).parent
CASES, OBSERVATIONS = HERE / "intent" / "cases.csv", HERE / "intent" / "observations.json"
RESULTS = HERE / "results"
REVIEWERS = ("A", "B")
# The draft's leveraging and deleveraging classes, with its "other supported activity" split into the named
# purposes a reviewer can see in pool events (user's decision, 2026-11-16: no catch-all "other").
CLASSES = ("LEVERAGING", "DELEVERAGING", "REFINANCING", "COLLATERAL_ADDED", "COLLATERAL_WITHDRAWN", "SAVINGS",
           "SHORT_TERM_CYCLING", "INSUFFICIENT")
SPLIT = (("train", 1, 8), ("validation", 9, 10), ("test", 11, 12))  # months of 2024 (provisional, from the draft)
WINDOW_BLOCKS = 51_000   # a little over seven days of 12-second blocks; `sequence.split` cuts by time
# LiquidationCall(collateralAsset, debtAsset, user, debtToCover, ...): the liquidated account is the fourth topic.
LIQUIDATION = "0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286"
PERMUTATIONS = 30
RESAMPLES = 2000


async def account_events(http, account: str, block: int) -> list[dict]:
    """The account's pool events in the window that ends with `block`, oldest first."""
    logs = []
    timestamps = {}
    who = onchain._topic(account)
    for first in range(max(0, block - WINDOW_BLOCKS), block + 1, 1000):
        span = {"address": list(onchain.POOLS), "fromBlock": hex(first), "toBlock": hex(min(first + 999, block))}
        own, forced = await asyncio.gather(
            onchain._rpc(http, "eth_getLogs", [{**span, "topics": [list(onchain.EVENTS), None, who]}]),
            onchain._rpc(http, "eth_getLogs", [{**span, "topics": [LIQUIDATION, None, None, who]}]))
        logs.extend(own + forced)
    events = []
    for log in logs:
        height = log["blockNumber"]
        stamp = log.get("blockTimestamp") or timestamps.get(height)
        if stamp is None:
            header = await onchain._rpc(http, "eth_getBlockByNumber", [height, False])
            stamp = header.get("timestamp") if isinstance(header, dict) else None
            if not stamp:
                raise onchain.ChainError(f"Missing timestamp for block {height}")
            timestamps[height] = stamp
        kind, word = onchain.EVENTS.get(log["topics"][0], ("liquidated", 1))
        data = log["data"][2:]
        events.append({"block": int(log["blockNumber"], 16), "log": int(log["logIndex"], 16),
                       "t": int(stamp, 16), "tx": log["transactionHash"], "kind": kind,
                       "platform": onchain.POOLS[log["address"].lower()], "token": "0x" + log["topics"][1][-40:],
                       **({"amount_basis": "collateral"} if kind == "liquidated" else {}),
                       "raw": int(data[word * 64:(word + 1) * 64], 16)})
    return sorted(events, key=lambda event: (event["block"], event["log"]))


async def observe(http, case: dict, archive: prestate.Archive | None = None) -> dict:
    """One case with target events, strictly prior history and its execution-boundary state."""
    block = int(case["block"])
    events = await account_events(http, case["account"], block)
    target, history = sequence.split(events, case["tx_hash"])
    archive = archive or prestate.Archive(http, config.AAVE_PRESTATE_RPC_URL)
    if target and target[0]["block"] == block:
        state = await archive.position(case["account"], case["tx_hash"], block)
    else:
        state = prestate.unavailable("Target pool events are unavailable at the sampled block")
    return {**case, "t": target[0]["t"] if target else None, "target": target, "history": history,
            "state_is_stale": prestate.status(state) == prestate.LEGACY and any(
                e["block"] == block for tx in history for e in tx), **state}


async def collect(refresh_pre_state: bool = False):
    """Collect missing cases. An explicit refresh can upgrade existing non-exact states in place."""
    url = config.AAVE_PRESTATE_RPC_URL
    if refresh_pre_state and not url:
        raise SystemExit("Set AAVE_PRESTATE_RPC_URL to an Ethereum archive Geth RPC with indexed debug_traceCall.")
    with CASES.open(encoding="utf-8", newline="") as file:
        cases = list(csv.DictReader(file))
    saved = json.loads(OBSERVATIONS.read_text()) if OBSERVATIONS.exists() else {"observations": [], "tokens": {}}
    done = {o["id"]: o for o in saved["observations"]}
    tokens = saved["tokens"].copy()
    failed, pre_state_failures = [], Counter()
    changed = False
    async with httpx.AsyncClient(timeout=40) as http:
        archive = prestate.Archive(http, url)
        for case in cases:
            case_id = case["id"]
            existing = done.get(case_id)
            if not refresh_pre_state and existing is None:
                try:
                    observation = await observe(http, case, archive)
                    for transaction in [*observation["history"], observation["target"]]:
                        for event in transaction:
                            await archive.value_event(event)
                    done[case_id] = observation
                    changed = True
                except (onchain.ChainError, httpx.HTTPError) as error:
                    failed.append(f"{case_id}: {error!r}"[:200])   # unavailable, which is not an empty history
                    continue
                state = done[case_id]
            elif refresh_pre_state and existing and existing["target"] and prestate.status(existing) != prestate.EXACT:
                state = await archive.position(existing["account"], existing["tx_hash"], int(existing["block"]))
                if prestate.status(state) == prestate.EXACT:
                    updated = {**existing, "state_is_stale": False, **state}
                    updated["legacy_pre_state"] = existing.get("pre_state")
                    updated["legacy_state_is_stale"] = existing.get("state_is_stale", False)
                    done[case_id] = updated
                    changed = True
            else:
                continue
            if prestate.status(state) == prestate.UNAVAILABLE:
                pre_state_failures[state["pre_state_error"]] += 1

        if not refresh_pre_state:
            addresses = {event["token"] for o in done.values() for event in o["target"] + sum(o["history"], [])}
            for address in sorted(addresses):
                if tokens.get(address) is not None:
                    continue
                try:
                    token = await onchain.token(http, address)
                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                    token = None  # shown by address on the label sheet
                if address not in tokens or token is not None:
                    tokens[address] = token
                    changed = True
    if changed:
        # Keep the old file intact if collection is interrupted during serialization.
        with tempfile.NamedTemporaryFile(dir=OBSERVATIONS.parent, delete=False) as file:
            temporary = Path(file.name)
        try:
            temporary.write_text(json.dumps({**saved, "tokens": tokens, "observations": list(done.values())}, indent=1),
                                 encoding="utf-8")
            temporary.replace(OBSERVATIONS)
        finally:
            temporary.unlink(missing_ok=True)
    found = list(done.values())
    print(f"{len(found)} of {len(cases)} cases observed; {len(failed)} unavailable.")
    print(f"With a target event: {sum(bool(o['target']) for o in found)}; with prior history: "
          f"{sum(bool(o['history']) for o in found)}; state flagged stale: {sum(o['state_is_stale'] for o in found)}.")
    counts = Counter(prestate.status(o) for o in found)
    print(f"Position state: {counts[prestate.EXACT]} exact, {counts[prestate.LEGACY]} legacy, "
          f"{counts[prestate.UNAVAILABLE]} unavailable.")
    for reason, count in pre_state_failures.items():
        print(f"  Exact state unavailable for {count}: {reason}")
    for line in failed:
        print("  unavailable:", line)


SAMPLE_DAY, SAMPLE_BLOCKS, SAMPLE_CHUNK = 25, 1000, 250   # one window a month; the pilot's were on the 15th
SAMPLE_SALT = "confirmatory1:"


def choose(pairs: list[tuple[str, str, str]], taken: set[str], count: int,
           salt: str = SAMPLE_SALT) -> list[tuple[str, str, str]]:
    """`count` (transaction, account, kind) pairs in a fixed pseudo-random order, skipping transactions already used.

    The order is the SHA-256 of a salt plus the transaction and account, so the choice cannot follow what
    the cases look like and anyone can reproduce it.
    """
    # Assign a multi-operation pair by seeded rank, independently of log order.
    fresh = {}
    for tx, account, kind in sorted(set(pairs), key=lambda p: hashlib.sha256((salt + "|".join(p)).encode()).digest()):
        if tx not in taken:
            fresh.setdefault((tx, account), (tx, account, kind))
    ranked = sorted(fresh.values(), key=lambda p: hashlib.sha256((salt + p[0] + p[1]).encode()).hexdigest())
    return ranked[:count]


async def _block_at(http, when: datetime) -> int:
    """A block within a few of the one mined at `when`, found by correcting a guess with the real timestamps."""
    block, stamp = 19_011_775, 1_705_315_571   # a 2024 block and its time, from the pilot
    for _ in range(4):
        block += round((when.timestamp() - stamp) / 12)
        stamp = int((await onchain._rpc(http, "eth_getBlockByNumber", [hex(block), False]))["timestamp"], 16)
    return block


async def sample(per_month: int):
    """Add `per_month` confirmatory cases for each month of 2024 to intent/cases.csv."""
    rows = list(csv.DictReader(CASES.open(encoding="utf-8")))
    if any(row["cohort"] != "pilot" for row in rows):
        sys.exit("intent/cases.csv already has confirmatory cases; sampling again would change the cohort.")
    taken, added = {row["tx_hash"] for row in rows}, []
    async with httpx.AsyncClient(timeout=40) as http:
        for month in range(1, 13):
            start = await _block_at(http, datetime(2024, month, SAMPLE_DAY, tzinfo=timezone.utc))
            pairs = []
            for first in range(start, start + SAMPLE_BLOCKS, SAMPLE_CHUNK):
                logs = await onchain._rpc(http, "eth_getLogs", [{
                    "address": onchain.AAVE_POOL, "fromBlock": hex(first), "toBlock": hex(first + SAMPLE_CHUNK - 1),
                    "topics": [list(onchain.EVENTS) + [LIQUIDATION]]}])
                for log in logs:
                    kind = onchain.EVENTS.get(log["topics"][0], ("liquidated",))[0]
                    account = "0x" + log["topics"][3 if kind == "liquidated" else 2][-40:]
                    pairs.append((log["transactionHash"], account, kind, int(log["blockNumber"], 16)))
            blocks = {(tx, account): block for tx, account, _, block in pairs}
            picked = choose([p[:3] for p in pairs], taken, per_month)
            for number, (tx, account, kind) in enumerate(picked, 1):
                added.append({"id": f"C{month:02d}{number:02d}_{account}", "cohort": "main", "tx_hash": tx,
                              "account": account, "block": blocks[tx, account], "stratum": kind})
            taken |= {tx for tx, _, _ in picked}
            print(f"2024-{month:02d}: {len(set(blocks))} transaction-account pairs in the window, {len(picked)} taken")
    with CASES.open("a", newline="", encoding="utf-8") as file:
        csv.DictWriter(file, fieldnames=list(rows[0])).writerows(added)
    print(f"Added {len(added)} cases to {CASES}. Next: collect, then sheet.")


# The second cohort (user's decision, 2026-11-16, before any label existed): the draft's scope, balanced.
# The first cohort ("main") stays in cases.csv as a record and is used by nothing.
CONFIRMATORY = "scoped"
SCOPED_DAY, SCOPED_SALT = 5, "confirmatory2:"   # its own windows: the pilot used the 15th, the first cohort the 25th
USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
ETH_LIKE = ("0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2", "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0")  # WETH, wstETH
SCOPE = {"borrow": (USDC,), "repay": (USDC,), "supply": ETH_LIKE, "withdraw": ETH_LIKE}   # Table 4.1's anchors


async def sample_scoped(per_stratum: int):
    """Add `per_stratum` cases per operation and month of 2024, limited to the draft's assets, to intent/cases.csv."""
    rows = list(csv.DictReader(CASES.open(encoding="utf-8")))
    if any(row["cohort"] == CONFIRMATORY for row in rows):
        sys.exit("intent/cases.csv already has the scoped cohort; sampling again would change it.")
    taken, added = {row["tx_hash"] for row in rows}, []
    async with httpx.AsyncClient(timeout=40) as http:
        for month in range(1, 13):
            start = await _block_at(http, datetime(2024, month, SCOPED_DAY, tzinfo=timezone.utc))
            pairs, blocks = {kind: [] for kind in SCOPE}, {}
            for first in range(start, start + SAMPLE_BLOCKS, SAMPLE_CHUNK):
                logs = await onchain._rpc(http, "eth_getLogs", [{
                    "address": onchain.AAVE_POOL, "fromBlock": hex(first), "toBlock": hex(first + SAMPLE_CHUNK - 1),
                    "topics": [list(onchain.EVENTS)]}])
                for log in logs:
                    kind, token = onchain.EVENTS[log["topics"][0]][0], "0x" + log["topics"][1][-40:]
                    if token in SCOPE.get(kind, ()):
                        account = "0x" + log["topics"][2][-40:]
                        pairs[kind].append((log["transactionHash"], account, kind))
                        blocks[log["transactionHash"], account] = int(log["blockNumber"], 16)
            counts = {}
            # Allocate each transaction to one eligible stratum before drawing quotas.
            assigned = {}
            for candidate in sorted((p for group in pairs.values() for p in group),
                                    key=lambda p: hashlib.sha256((SCOPED_SALT + "|".join(p)).encode()).digest()):
                assigned.setdefault(candidate[0], candidate[2])
            for kind in SCOPE:
                pairs[kind] = [p for p in pairs[kind] if assigned[p[0]] == kind]
                picked = choose(pairs[kind], taken, per_stratum, SCOPED_SALT)
                for number, (tx, account, _) in enumerate(picked, 1):
                    added.append({"id": f"S{month:02d}{kind[0]}{number:02d}_{account}", "cohort": CONFIRMATORY, "tx_hash": tx,
                                  "account": account, "block": blocks[tx, account], "stratum": kind})
                taken |= {tx for tx, _, _ in picked}
                counts[kind] = f"{len(picked)} of {len(set(pairs[kind]))}"
            print(f"2024-{month:02d}: taken {counts}")
    with CASES.open("a", newline="", encoding="utf-8") as file:
        csv.DictWriter(file, fieldnames=list(rows[0])).writerows(added)
    print(f"Added {len(added)} cases to {CASES}. Next: collect, then sheet.")


def _describe(events: list[dict], tokens: dict) -> str:
    parts = []
    for event in events:
        meta = tokens.get(event["token"])
        amount = f"{event['raw'] / 10 ** meta['decimals']:,.4f} {meta['symbol']}" if meta else f"{event['raw']} of {event['token']}"
        if event["kind"] == "liquidated" and event.get("amount_basis") != "collateral":
            amount = f"{meta['symbol'] if meta else event['token']} collateral (legacy amount unavailable)"
        parts.append(f"{event['kind']} {amount} ({event['platform']})")
    return "; ".join(parts)


def case_packet(observation: dict, tokens: dict) -> dict:
    """The same evidence text for CSV exports and independent reviewer pages."""
    from app import prestate

    o = observation
    state_status = prestate.status(o)
    pre = o.get("pre_state")
    if pre is None:
        state = "Pre-transaction position unavailable"
    else:
        health = "no debt" if pre["health_factor"] is None else f"{pre['health_factor']:.2f}"
        boundary = "Exact pre-transaction state" if state_status == "exact" else "Legacy previous-block snapshot"
        state = (f"{boundary}: collateral ${pre['collateral_usd']:,.0f}, "
                 f"debt ${pre['debt_usd']:,.0f}, health factor {health}")
    history = " | ".join(
        f"{datetime.fromtimestamp(tx[0]['t'], timezone.utc):%m-%d %H:%M} {_describe(tx, tokens)}"
        for tx in o["history"]) or "none found in the 7 days before"
    return {"id": o["id"], "cohort": o["cohort"],
            "time_utc": f"{datetime.fromtimestamp(o['t'], timezone.utc):%Y-%m-%d %H:%M}",
            "transaction": f"https://etherscan.io/tx/{o['tx_hash']}", "account": o["account"],
            "target": _describe(o["target"], tokens), "state_before": state,
            "state_is_stale": "yes" if o.get("state_is_stale") else "no",
            "state_status": state_status, "history": history}


def annotation_inputs(stored: dict | None = None):
    """Fingerprint all displayed and model evidence for a scoped annotation round."""
    from app import prestate

    if stored is None:
        stored = json.loads(OBSERVATIONS.read_text())
    observations = sorted((o for o in stored["observations"] if o["cohort"] == CONFIRMATORY and o["target"]),
                          key=lambda o: o["id"])
    cases = [case_packet(o, stored["tokens"]) for o in observations]
    source = {"codebook": CODEBOOK, "history_cap": sequence.CAP, "history_days": sequence.DAYS,
              "observations": [{"id": o["id"], "account": o["account"], "tx_hash": o["tx_hash"],
                                "t": o["t"], "target": o["target"], "history": o["history"],
                                "pre_state": o.get("pre_state"), "state_status": prestate.status(o),
                                "pre_state_block_hash": o.get("pre_state_block_hash"),
                                "pre_state_tx_index": o.get("pre_state_tx_index"),
                                "state_is_stale": o.get("state_is_stale", False)} for o in observations]}
    return cases, CLASSES, source


def annotation_start():
    from experiments import annotation

    result = annotation.create_round(*annotation_inputs(), path=RESULTS / annotation.DB_PATH.name)
    print(json.dumps(result, indent=1))


def csv_exclusion(o):
    if prestate.status(o) == prestate.EXACT and "legacy_pre_state" not in o:
        return "Exact-only observation has no original previous-block evidence"
    if any(e["kind"] == "liquidated" and e.get("amount_basis") != "collateral"
           for tx in [o["target"], *o["history"]] for e in tx):
        return "Archived liquidation amount requires source verification and fresh review"
    return None


def csv_evidence(o: dict) -> dict:
    """Use the original evidence for the CSV-based annotation and evaluation commands."""
    if "legacy_pre_state" not in o:
        if prestate.status(o) == prestate.EXACT:
            raise ValueError(f"{o['id']} has no legacy evidence for CSV review. Use the frozen annotation round.")
        return o
    original = o["legacy_pre_state"]
    return {**o, "pre_state": original, "state_is_stale": o["legacy_state_is_stale"],
            "pre_state_status": prestate.LEGACY if original is not None else prestate.UNAVAILABLE}


def sheet():
    """A label sheet per reviewer. Existing rows are never rewritten (they may hold labels); new cases are appended."""
    stored = json.loads(OBSERVATIONS.read_text())
    RESULTS.mkdir(exist_ok=True)
    packets = [case_packet(csv_evidence(o), stored["tokens"]) for o in stored["observations"]
               if o["target"] and not csv_exclusion(o)]
    for reviewer in REVIEWERS:
        path = RESULTS / f"intent_labels_{reviewer}.csv"
        with _sheet_lock(path):
            _append_packets(path, packets)


@contextmanager
def _sheet_lock(path):
    # A process-safe lock shared by append and read/modify/replace operations.
    db = sqlite3.connect(path.with_suffix(".lock.sqlite3"), timeout=30)
    try:
        db.execute("BEGIN IMMEDIATE")
        yield
    finally:
        db.close()


def _append_packets(path, packets):
    listed = {row[0] for row in csv.reader(path.open(encoding="utf-8-sig")) if row} if path.exists() else set()
    with path.open("a", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        if not listed:
            writer.writerow(["id", "cohort", "time_utc", "transaction", "account", "target_transaction",
                             "state_before (boundary stated in each row)", "state_is_stale", "history (oldest first)",
                             f"label ({' / '.join(CLASSES)})", "evidence"])
        for packet in packets:
            if packet["id"] in listed:
                continue
            writer.writerow([packet[key] for key in SHEET[:9]] + ["", ""])
    print(f"{path}: {len(listed)} rows kept, new cases appended")


def read_labels() -> dict[str, dict[str, str]]:
    """{reviewer: {observation id: label}} for the labels actually filled in."""
    labels = {}
    for reviewer in REVIEWERS:
        path = RESULTS / f"intent_labels_{reviewer}.csv"
        rows = csv.reader(path.open(encoding="utf-8-sig")) if path.exists() else []
        labels[reviewer] = {row[0]: row[9].strip().upper() for row in rows if len(row) > 9 and row[9].strip().upper() in CLASSES}
    return labels


SHEET = ("id", "cohort", "time_utc", "transaction", "account", "target", "state_before", "state_is_stale", "history",
         "label", "evidence")   # the label sheet's columns, in order


def label_cases(reviewer: str) -> list[dict]:
    """One reviewer's confirmatory cases as the labelling page shows them. Only that reviewer's own labels."""
    path = RESULTS / f"intent_labels_{reviewer}.csv"
    rows = list(csv.reader(path.open(encoding="utf-8-sig")))[1:] if path.exists() else []
    excluded = set()
    if OBSERVATIONS.exists():
        stored = json.loads(OBSERVATIONS.read_text())
        excluded = {o["id"] for o in stored["observations"] if csv_exclusion(o)}
    return [dict(zip(SHEET, row + [""] * (len(SHEET) - len(row)))) for row in rows
            if len(row) > 1 and row[1] == CONFIRMATORY and row[0] not in excluded]


def save_label(reviewer: str, case_id: str, label: str, evidence: str) -> None:
    """Write one label a reviewer chose on the labelling page into that reviewer's sheet. An empty label clears it."""
    if reviewer not in REVIEWERS or label not in CLASSES + ("",):
        raise ValueError("unknown reviewer or label")
    path = RESULTS / f"intent_labels_{reviewer}.csv"
    with _sheet_lock(path):
        _save_sheet_row(path, case_id, label, evidence)


def _save_sheet_row(path, case_id, label, evidence):
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.reader(source))
    row = next((row for row in rows[1:] if row and row[0] == case_id), None)
    if row is None:
        raise KeyError(case_id)
    row += [""] * (len(SHEET) - len(row))
    row[9], row[10] = label, evidence
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", newline="", encoding="utf-8") as file:
        temporary = Path(file.name)
        try:
            csv.writer(file).writerows(rows)
            file.close()
            temporary.replace(path)
        finally:
            file.close()
            temporary.unlink(missing_ok=True)


def reference(labels: dict) -> dict[str, str]:
    """The reference label of every observation both reviewers labelled; a disagreement is insufficient evidence."""
    first, second = (labels[reviewer] for reviewer in REVIEWERS)
    return {key: first[key] if first[key] == second[key] else "INSUFFICIENT" for key in first.keys() & second.keys()}


def kappa(first: list[str], second: list[str]) -> float | None:
    """Cohen's kappa between two reviewers' labels; None when chance agreement is already total."""
    observed = sum(a == b for a, b in zip(first, second)) / len(first)
    chance = sum((first.count(c) / len(first)) * (second.count(c) / len(second)) for c in CLASSES)
    return None if chance == 1 else (observed - chance) / (1 - chance)


def macro_f1(truth: list[str], predicted: list[str]) -> float:
    """F1 averaged over classes represented in this reference sample."""
    scores = []
    for label in CLASSES:
        hit = sum(t == p == label for t, p in zip(truth, predicted))
        claimed, actual = predicted.count(label), truth.count(label)
        if actual:
            scores.append(2 * hit / (claimed + actual))
    return sum(scores) / len(scores)


def fit(rows: list[list[float]], labels: list[str], l2: float = 1.0, steps: int = 400, rate: float = 0.5, balanced: bool = False):
    """A regularised multinomial logistic regression. Returns a function from rows to predicted labels."""
    x = np.array(rows, dtype=float)
    mean, spread = x.mean(axis=0), x.std(axis=0)
    # A scale floor preserves binary and rare log-count magnitudes.
    spread = np.maximum(spread, 1.0)
    x = np.hstack([(x - mean) / spread, np.ones((len(x), 1))])
    y = np.eye(len(CLASSES))[[CLASSES.index(label) for label in labels]]
    sample_weights = np.ones(len(labels))
    if balanced:
        counts = Counter(labels)
        sample_weights = np.array([len(labels) / (len(counts) * counts[label]) for label in labels])
    weights = np.zeros((x.shape[1], len(CLASSES)))
    for _ in range(steps):
        scores = x @ weights
        p = np.exp(scores - scores.max(axis=1, keepdims=True))
        p /= p.sum(axis=1, keepdims=True)
        gradient = x.T @ ((p - y) * sample_weights[:, None])
        gradient[:-1] += l2 * weights[:-1]
        weights -= rate * gradient / len(x)

    def predict(new_rows: list[list[float]]) -> list[str]:
        z = np.hstack([(np.array(new_rows, dtype=float) - mean) / spread, np.ones((len(new_rows), 1))])
        return [CLASSES[i] for i in (z @ weights).argmax(axis=1)]
    return predict


def _part(observation: dict) -> str | None:
    moment = datetime.fromtimestamp(observation["t"], timezone.utc)
    return next((name for name, first, last in SPLIT if moment.year == 2024 and first <= moment.month <= last), None)


def bootstrap(accounts: list[str], truth: list[str], ours: list[str], base: list[str], seed: int = 0) -> list[float]:
    """95% interval of macro-F1(ours) - macro-F1(base), resampling whole accounts, the same ones for both models."""
    rng, groups = random.Random(seed), {}
    for index, account in enumerate(accounts):
        groups.setdefault(account, []).append(index)
    names, differences = sorted(groups), []
    for _ in range(RESAMPLES):
        picked = [i for name in rng.choices(names, k=len(names)) for i in groups[name]]
        differences.append(macro_f1([truth[i] for i in picked], [ours[i] for i in picked])
                           - macro_f1([truth[i] for i in picked], [base[i] for i in picked]))
    differences.sort()
    return [differences[int(0.025 * RESAMPLES)], differences[int(0.975 * RESAMPLES) - 1]]


def is_router(observation: dict) -> bool:
    """An account with no position that only ever withdraws: a shared gateway or router, not one investor's position."""
    pre, history = observation["pre_state"], observation["history"]
    events = observation["target"] + [event for transaction in history for event in transaction]
    return (pre is not None and pre["collateral_usd"] < 1 and pre["debt_usd"] < 1 and len(history) >= 3
            and all(event["kind"] == "withdraw" for event in events))


# Groups for the reliability question: each test case falls on one side of every split.
GROUPS = {
    "history": lambda o: "with prior history" if o["history"] else "no prior history",
    "account": lambda o: "gateway or router account" if is_router(o) else "ordinary account",
    "state": lambda o: "state flagged stale" if o["state_is_stale"] else "state not stale",
}


def permutation_gain(accounts, truth, ordered, controls):
    """Mean paired gain with a joint bootstrap over account clusters and permutation seeds."""
    reference = np.asarray(truth)
    predictions = np.asarray([ordered, *controls])
    _, account_index = np.unique(accounts, return_inverse=True)
    n = int(account_index.max()) + 1
    rng = np.random.default_rng(0)
    weights = rng.multinomial(n, np.full(n, 1 / n), size=RESAMPLES)[:, account_index]
    total = np.zeros((RESAMPLES, len(predictions)))
    supported = np.zeros(RESAMPLES)
    for label in sorted(set(truth)):
        actual = reference == label
        predicted = predictions == label
        support = weights @ actual
        denominator = support[:, None] + weights @ predicted.T
        hits = weights @ (predicted & actual).T
        total += np.divide(2 * hits, denominator, out=np.zeros_like(total),
                           where=(support[:, None] > 0) & (denominator > 0))
        supported += support > 0
    scores = total / supported[:, None]
    seed_counts = rng.multinomial(len(controls), np.full(len(controls), 1 / len(controls)), size=RESAMPLES)
    differences = scores[:, 0] - (scores[:, 1:] * seed_counts).sum(axis=1) / len(controls)
    ordered_score = macro_f1(truth, ordered)
    gains = [ordered_score - macro_f1(truth, row) for row in controls]
    return {"cases": len(truth), "difference": float(np.mean(gains)), "interval_95": np.quantile(
                differences, [0.025, 0.975]).tolist(), "seed_differences": gains}


def _test_scores(test, labels, predictions, groups, runs):
    truth = [labels[o["id"]] for o in test]
    accounts = [o["account"].lower() for o in test]
    samples = {model: runs.get(model, [row]) for model, row in predictions.items()}

    def gain(model, baseline, indices):
        if not indices:
            return {"cases": 0, "difference": None, "interval_95": None}
        ref = [truth[i] for i in indices]
        owners = [accounts[i] for i in indices]
        ours = [predictions[model][i] for i in indices]
        if baseline in runs:
            controls = [[row[i] for i in indices] for row in runs[baseline]]
            return permutation_gain(owners, ref, ours, controls)
        base = [predictions[baseline][i] for i in indices]
        return {"cases": len(indices), "difference": macro_f1(ref, ours) - macro_f1(ref, base),
                "interval_95": bootstrap(owners, ref, ours, base)}

    by_group = {}
    for name, group_of in (groups or {}).items():
        sides = [group_of(o) for o in test]
        by_group[name] = {}
        for side in sorted(set(sides)):
            ix = [i for i, value in enumerate(sides) if value == side]
            correct = {model: sum(sum(row[i] == truth[i] for i in ix) for row in rows) / len(rows)
                       for model, rows in samples.items()}
            by_group[name][side] = {"cases": len(ix), "correct": correct}

    focal = {}
    for label in ("LEVERAGING", "DELEVERAGING"):
        actual = truth.count(label)
        focal[label] = {"support": actual, "f1": {
            model: float(np.mean([2 * sum(p == t == label for p, t in zip(row, truth)) /
                                  (actual + row.count(label)) for row in rows])) if actual else None
            for model, rows in samples.items()}}
    all_cases = range(len(test))
    return {
        "test": len(test), "test_accounts": len(set(accounts)), "per_class": focal,
        "macro_f1": {model: float(np.mean([macro_f1(truth, row) for row in rows])) for model, rows in samples.items()},
        "accuracy": {model: sum(sum(t == p for t, p in zip(truth, row)) for row in rows) /
                     (len(truth) * len(rows)) for model, rows in samples.items()},
        "history_gain": gain("M3", "M2", all_cases),
        "order_gain": gain("M4", "SHUFFLED", all_cases),
        "state_gain": gain("M2", "M1", all_cases),
        "ordered_slots_gain": gain("M4", "M3", all_cases),
        "history_model_vs_rules": gain("M3", "RULES", all_cases),
        "earlier_order_gain": gain("M4", "LATEST_FIXED", [i for i, o in enumerate(test) if len(o["history"]) >= 3]),
        "order_gain_two_or_more": gain("M4", "SHUFFLED", [i for i, o in enumerate(test) if len(o["history"]) >= 2]),
        "by_group": by_group,
    }


def _split_record(observation: dict) -> dict:
    return {"id": observation["id"], "account": observation["account"].lower(),
            "transaction": observation["tx_hash"].lower()}


def rule_prediction(observation):
    """Apply the borrow rules using only events visible by the end of the target transaction."""
    from app.engines import intent

    target = observation["target"]

    def events_for(rows):
        return [{"t": e["t"], "tx": e.get("tx", observation["tx_hash"]), "kind": e["kind"],
                 "platform": e.get("platform"), "asset": e["token"].lower(), "amount": e.get("raw", 0),
                 "amount_usd": e.get("amount_usd")} for e in rows]

    events = events_for(target)
    kinds = {e["kind"] for e in events}
    history = observation.get("history", [])
    cutoff = min(e["t"] for e in events)
    recent = events_for([e for tx in history for e in tx if 0 <= cutoff - e["t"] <= intent.WINDOW])
    labels = {"repaid": "SHORT_TERM_CYCLING", "leverage_expansion": "LEVERAGING", "refinancing": "REFINANCING"}
    if kinds == {"repay"}:
        # An observed same-token draw followed by repayment in the target can establish a short cycle.
        draws = intent.classify(recent + events, require_materiality=True)
        target_hashes = {e["tx"].lower() for e in events}
        if any(d["intent"] == "repaid" and d["evidence_tx"].lower() in target_hashes for d in draws):
            return "SHORT_TERM_CYCLING"
        return "DELEVERAGING"
    borrows = intent.classify(events, require_materiality=True)
    if borrows:
        predictions = set()
        for draw in borrows:
            prediction = labels.get(draw["intent"], "INSUFFICIENT")
            if draw["intent"] == "unclassified" and kinds == {"borrow"} and recent:
                # A new draw following a material, different-token Aave repayment is a debt-switch signal.
                last = recent[-1]
                if (last["kind"] == "repay" and last["platform"] == "Aave" and last["asset"] != draw["asset"]
                        and last["amount_usd"] is not None):
                    principal = next((e["amount_usd"] for e in events if e["kind"] == "borrow"
                                      and e["asset"] == draw["asset"] and e["tx"] == draw["tx"]), None)
                    if principal and last["amount_usd"] >= intent.MIN_ACTION_FRACTION * principal:
                        prediction = "REFINANCING"
            predictions.add(prediction)
        return predictions.pop() if len(predictions) == 1 else "INSUFFICIENT"
    debt = (observation.get("pre_state") or {}).get("debt_usd")
    if debt is not None and kinds in ({"supply"}, {"withdraw"}):
        if debt == 0:
            return "SAVINGS"
        return "COLLATERAL_ADDED" if "supply" in kinds else "COLLATERAL_WITHDRAWN"
    return "INSUFFICIENT"


def compare(observations: list[dict], labels: dict[str, str], groups: dict | None = None) -> dict:
    """Fit on January-August, tune on September-October and report two exploratory November-December tests.

    The unseen-account subset excludes every account recorded in training or validation months,
    including earlier cases without labels. Both tests use the same fitted models and predictions.
    Transaction groups crossing temporal partitions are excluded in full. Saved manifests make the
    membership and exclusions auditable. This does not establish common ownership across addresses.
    """
    dated = [o for o in observations if o.get("t") is not None and _part(o)]
    transaction_parts = {}
    for observation in dated:
        transaction_parts.setdefault(observation["tx_hash"].lower(), set()).add(_part(observation))
    crossing = {tx for tx, parts in transaction_parts.items() if len(parts) > 1}
    excluded_transactions = [_split_record(o) for o in dated if o["tx_hash"].lower() in crossing]
    usable = [o for o in dated if o["id"] in labels and labels[o["id"]] in CLASSES
              and o["target"] and o["tx_hash"].lower() not in crossing]
    parts = {name: [o for o in usable if _part(o) == name] for name, _, _ in SPLIT}
    train, test = parts["train"], parts["test"]
    seen = {name: {o["account"].lower() for o in dated if _part(o) == name}
            for name in ("train", "validation")}
    seen_before_test = seen["train"] | seen["validation"]
    unseen_indices = [index for index, o in enumerate(test) if o["account"].lower() not in seen_before_test]
    unseen_test = [test[index] for index in unseen_indices]
    exclusions = [{**_split_record(o), "seen_in": [name for name, accounts in seen.items()
                                                   if o["account"].lower() in accounts]}
                  for o in test if o["account"].lower() in seen_before_test]
    unseen = {
        "status": "UNAVAILABLE", "test": len(unseen_test),
        "test_accounts": len({o["account"].lower() for o in unseen_test}),
        "macro_f1": None, "accuracy": None, "history_gain": None, "order_gain": None,
        "excluded_cases": len(exclusions), "excluded": exclusions,
        "definition": "November-December accounts absent from all January-October observations.",
    }
    result = {
        "status": "BLOCKED", "design": "exploratory", "feature_version": 3,
        "scope": "Scoped targets are USDC debt operations or WETH/wstETH collateral operations.",
        "temporal_gap": "September and October separate training and test by 61 days; history spans seven days.", "train": len(train), "test": len(test),
        "test_accounts": len({o["account"].lower() for o in test}), "macro_f1": None,
        "accuracy": None, "history_gain": None, "order_gain": None, "by_group": {},
        "split_manifest": {**{name: [_split_record(o) for o in rows] for name, rows in parts.items()},
                           "unseen_accounts": [_split_record(o) for o in unseen_test],
                           "excluded_cross_partition_transactions": excluded_transactions},
        "unseen_accounts": unseen,
    }
    if not train or not test:
        reasons = []
        if not train:
            reasons.append("No eligible labelled training cases after split checks.")
        if not test:
            reasons.append("No eligible labelled test cases after split checks.")
        result["blocked_by"] = reasons
        unseen["blocked_by"] = reasons
        return result

    predictions = {"RULES": [rule_prediction(o) for o in test]}
    train_labels = [labels[o["id"]] for o in train]
    validation = parts["validation"]
    validation_labels = [labels[o["id"]] for o in validation]
    settings, runs = {}, {}
    for model in ("M1", "M2", "M3", "M4"):
        x = [sequence.features(o, model) for o in train]
        v = [sequence.features(o, model) for o in validation]
        # Deterministic ties favour stronger shrinkage, then ordinary class weights.
        candidates = [(l2, balanced) for l2 in (10.0, 1.0, 0.1) for balanced in (False, True)] if v else [(1.0, False)]
        best = -1
        for l2, balanced in candidates:
            predict = fit(x, train_labels, l2=l2, balanced=balanced)
            score = macro_f1(validation_labels, predict(v)) if v else 0
            if score > best:
                best, selected = score, predict
                settings[model] = {"l2": l2, "balanced": balanced, "validation_macro_f1": score if v else None}
        predictions[model] = selected([sequence.features(o, model) for o in test])

    for model in ("SHUFFLED", "LATEST_FIXED"):
        runs[model] = []
        for seed in range(PERMUTATIONS):
            rng = random.Random(seed)
            x = [sequence.features(o, model, rng) for o in train]
            predict = fit(x, train_labels, l2=settings["M4"]["l2"], balanced=settings["M4"]["balanced"])
            runs[model].append(predict([sequence.features(o, model, rng) for o in test]))
        predictions[model] = runs[model][0]
    result["model_selection"] = {"validation_cases": len(validation), "models": settings,
                                 "controls_use": "M4 settings", "permutation_seeds": list(range(PERMUTATIONS)),
                                 "per_case_control_predictions": "seed 0; reported scores average all seeds"}
    result.update(status="EVALUATED", **_test_scores(test, labels, predictions, groups, runs))
    result["predictions"] = {
        o["id"]: {"reference": labels[o["id"]], "models": {model: values[index] for model, values in predictions.items()}}
        for index, o in enumerate(test)
    }
    if unseen_test:
        unseen_predictions = {model: [values[index] for index in unseen_indices] for model, values in predictions.items()}
        unseen_runs = {model: [[row[i] for i in unseen_indices] for row in samples] for model, samples in runs.items()}
        unseen.update(status="EVALUATED", **_test_scores(unseen_test, labels, unseen_predictions, groups, unseen_runs))
    else:
        unseen["blocked_by"] = ["No eligible test account is absent from both training and validation months."]
    return result


def summary(observations: list[dict], review: dict, evaluation: dict | None, provisional: dict | None = None) -> dict:
    """What the dashboard shows: counts per cohort, labels filled in so far, the last `evaluate` result and,
    kept apart from it, the last `evaluate-ai` result (`provisional`)."""
    from app import prestate

    def cohort(rows: list[dict]) -> dict:
        return {"cases": len(rows), "accounts": len({o["account"] for o in rows}),
                "with_target": sum(bool(o["target"]) for o in rows),
                "with_history": sum(bool(o["history"]) for o in rows),
                "at_cap": sum(len(o["history"]) >= sequence.CAP for o in rows),
                "stale": sum(o.get("state_is_stale", False) for o in rows),
                "state_status": dict(Counter(prestate.status(o) for o in rows)),
                "strata": dict(sorted(Counter(o["stratum"] for o in rows).items(), key=lambda item: -item[1])),
                "split": {name: sum(_part(o) == name for o in rows if o["target"]) for name, _, _ in SPLIT}}
    pilot = [o for o in observations if o["cohort"] == "pilot"]
    confirmatory = [o for o in observations if o["cohort"] == CONFIRMATORY]
    wanted = {o["id"] for o in confirmatory if o["target"]}
    return {"pilot": cohort(pilot), "confirmatory": cohort(confirmatory),
            "superseded": sum(o["cohort"] not in ("pilot", CONFIRMATORY) for o in observations),
            "history_cap": sequence.CAP, "history_days": sequence.DAYS,
            "labels": review["counts"],
            "labelled_by_both": review["labelled_by_both"], "label_rows": len(wanted),
            "evaluation": evaluation, "provisional": provisional}


def evaluate():
    """Evaluate the submitted, adjudicated round using exact-state observations."""
    from app import prestate
    from experiments import annotation

    stored = json.loads(OBSERVATIONS.read_text())
    observations = stored["observations"]
    review = annotation.evaluation(*annotation_inputs(stored), path=RESULTS / annotation.DB_PATH.name)
    scoped = [o for o in observations if o["cohort"] == CONFIRMATORY and o["target"]]
    eligible = [o for o in scoped if prestate.status(o) == "exact" and o.get("pre_state") is not None]
    eligible_ids = {o["id"] for o in eligible}
    excluded = [{"id": o["id"], "state_status": prestate.status(o)} for o in scoped if o["id"] not in eligible_ids]
    status = {"observations": len(observations), "confirmatory": len(scoped),
              "eligible_exact_state": len(eligible), "excluded_state": excluded,
              "annotation": {key: value for key, value in review.items() if key not in ("labels", "initial_labels")},
              "label_source": "Two submitted independent reviews with recorded adjudication",
              "labels": review.get("counts", {reviewer: 0 for reviewer in REVIEWERS}),
              "labelled_by_both": review["labelled_by_both"]}
    blocked = []
    if review["status"] != "READY":
        blocked.append(f"Annotation round is {review['status']}. Submit both reviews and resolve all disagreements.")
    parts = {name: sum(_part(o) == name for o in eligible) for name, _, _ in SPLIT}
    if not (parts["train"] and parts["test"]):
        blocked.append(f"Exact pre-transaction state is required in training and test months; found {parts}. "
                       "Configure AAVE_PRESTATE_RPC_URL and run collect-prestate.")
    initial = review.get("initial_labels")
    if initial:
        both = sorted(initial["A"].keys() & initial["B"].keys())
        first, second = [initial["A"][key] for key in both], [initial["B"][key] for key in both]
        if both:
            status["agreement"] = {"cases": len(both), "raw": sum(a == b for a, b in zip(first, second)) / len(both),
                                   "cohens_kappa": kappa(first, second)}
    if blocked:
        status |= {"status": "BLOCKED", "blocked_by": blocked, "macro_f1": None}
    else:
        exact_labels = {key: label for key, label in review["labels"].items() if key in eligible_ids}
        status |= compare(scoped, exact_labels, GROUPS)
    RESULTS.mkdir(exist_ok=True)
    destination = RESULTS / "intent_study.json"
    with tempfile.NamedTemporaryFile(dir=RESULTS, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(status, indent=1), encoding="utf-8")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    print(json.dumps(status, indent=1))


AI_LABELS = "intent_labels_AI.csv"   # id, label, evidence: written by an AI assistant, never by `sheet`
AI_SOURCE = "AI assistant (Claude), one pass over the label sheet's evidence. Not a human reference label."


def read_ai_labels() -> dict[str, str]:
    path = RESULTS / AI_LABELS
    rows = csv.reader(path.open(encoding="utf-8-sig")) if path.exists() else []
    return {row[0]: row[1].strip().upper() for row in rows if len(row) > 1 and row[1].strip().upper() in CLASSES}


def csv_population(observations):
    scoped = [o for o in observations if o["cohort"] == CONFIRMATORY and o["target"]]
    excluded = {o["id"]: reason for o in scoped if (reason := csv_exclusion(o))}
    return [csv_evidence(o) for o in scoped if o["id"] not in excluded], excluded


def evaluate_ai():
    """The same comparison with an AI assistant's labels as the reference: a provisional run of the pipeline.

    It is written to its own file and never to intent_study.json, which holds only the result on the two
    human reviewers' labels. There is one labeller, so there is no agreement to report.
    """
    observations = json.loads(OBSERVATIONS.read_text())["observations"]
    labels = read_ai_labels()
    confirmatory, excluded = csv_population(observations)
    missing = sum(o["id"] not in labels for o in confirmatory)
    status = {"excluded_csv_evidence": excluded, "label_source": AI_SOURCE, "confirmatory": len(confirmatory), "labelled": len(confirmatory) - missing,
              "classes": {part: dict(Counter(labels[o["id"]] for o in confirmatory if o["id"] in labels and _part(o) == part))
                          for part, _, _ in SPLIT}}
    if missing or not confirmatory:
        status |= {"status": "BLOCKED", "blocked_by": [f"{missing} confirmatory cases have no AI label."], "macro_f1": None}
    else:
        status |= {"status": "EVALUATED", **compare(confirmatory, labels, GROUPS)}
    (RESULTS / "intent_study_ai.json").write_text(json.dumps(status, indent=1))
    print(json.dumps(status, indent=1))


# The annotator panel (user's decision, 2026-11-16): one human and two AI models, each labelling alone.
PANEL = {"human": "Human reviewer (sheet A)", "claude": "Claude (AI assistant)", "chatgpt": "ChatGPT (AI model)"}
GPT_LABELS = "intent_labels_GPT.csv"   # id, label, evidence: ChatGPT's answer to `export-prompt`, saved unedited


def _marked(name: str) -> dict[str, str]:
    path = RESULTS / name
    rows = csv.reader(path.open(encoding="utf-8-sig")) if path.exists() else []
    return {row[0]: row[1].strip().upper() for row in rows if len(row) > 1 and row[1].strip().upper() in CLASSES}


def read_panel() -> dict[str, dict[str, str]]:
    return {"human": read_labels()["A"], "claude": _marked(AI_LABELS), "chatgpt": _marked(GPT_LABELS)}


def majority(votes: list[str]) -> str:
    """The label at least two of three annotators chose; with three different answers the evidence is insufficient."""
    label, count = Counter(votes).most_common(1)[0]
    return label if count >= 2 else "INSUFFICIENT"


def fleiss(table: list[list[str]]) -> float | None:
    """Fleiss' kappa for cases each labelled by the same number of annotators; None when chance agreement is total."""
    raters, total = len(table[0]), len(table) * len(table[0])
    observed = sum(sum(n * (n - 1) for n in Counter(votes).values()) for votes in table) / (len(table) * raters * (raters - 1))
    chance = sum((sum(votes.count(c) for votes in table) / total) ** 2 for c in CLASSES)
    return None if chance == 1 else (observed - chance) / (1 - chance)


def panel_agreement(panel: dict[str, dict[str, str]], ids: list[str]) -> dict:
    """Agreement between every pair of annotators and overall, on the cases all of them labelled. Pure."""
    names = list(panel)
    pairs = {}
    for index, first in enumerate(names):
        for second in names[index + 1:]:
            a, b = [panel[first][i] for i in ids], [panel[second][i] for i in ids]
            pairs[f"{first}-{second}"] = {"raw": sum(x == y for x, y in zip(a, b)) / len(ids), "cohens_kappa": kappa(a, b)}
    table = [[panel[name][i] for name in names] for i in ids]
    return {"cases": len(ids), "pairs": pairs, "fleiss_kappa": fleiss(table),
            "interpretation": "Mixed-panel Fleiss kappa is descriptive. Human-human agreement is in the independent review report.",
            "all_agree": sum(len(set(votes)) == 1 for votes in table),
            "two_agree": sum(len(set(votes)) == 2 for votes in table),
            "none_agree": sum(len(set(votes)) == len(votes) for votes in table)}


def disagreement(panel: dict[str, dict[str, str]], observations: list[dict]) -> dict:
    """Where the annotators part ways: per class, per kind of target operation, and the most common clashes. Pure."""
    names, ids = list(panel), [o["id"] for o in observations]
    votes = {i: [panel[name][i] for name in names] for i in ids}
    per_class = {}
    for label in CLASSES:   # of the cases where anyone chose this class, how many did all choose it for
        chosen = [i for i in ids if label in votes[i]]
        if chosen:
            per_class[label] = {"chosen_by_any": len(chosen), "chosen_by_all": sum(set(votes[i]) == {label} for i in chosen),
                                "by": {name: sum(panel[name][i] == label for i in ids) for name in names}}
    per_operation = {}
    for o in observations:
        side = per_operation.setdefault(o["stratum"], {"cases": 0, "all_agree": 0})
        side["cases"] += 1
        side["all_agree"] += len(set(votes[o["id"]])) == 1
    clashes = {}
    for index, first in enumerate(names):
        for second in names[index + 1:]:
            pairs = Counter((panel[first][i], panel[second][i]) for i in ids if panel[first][i] != panel[second][i])
            clashes[f"{first}-{second}"] = [{"first": a, "second": b, "cases": count} for (a, b), count in pairs.most_common(5)]
    return {"per_class": per_class, "per_operation": per_operation, "clashes": clashes}


def evaluate_panel():
    """Exploratory comparison against the human panel member, with AI agreement reported separately.

    Saved apart from intent_study.json (two human reviewers) and intent_study_ai.json (one AI labeller).
    """
    observations = json.loads(OBSERVATIONS.read_text())["observations"]
    panel = read_panel()
    confirmatory, excluded = csv_population(observations)
    ids = [o["id"] for o in confirmatory]
    labelled = {name: sum(i in found for i in ids) for name, found in panel.items()}
    status = {"excluded_csv_evidence": excluded, "label_source": "Single human panel member (sheet A)", "annotators": PANEL, "confirmatory": len(ids), "labelled": labelled}
    missing = [f"{PANEL[name]} has labelled {count} of {len(ids)} cases." for name, count in labelled.items() if count < len(ids)]
    if missing or not ids:
        status |= {"status": "BLOCKED", "blocked_by": missing or ["No confirmatory cases."], "macro_f1": None}
    else:
        reference_labels = panel["human"]
        unanimous = {i for i in ids if len({found[i] for found in panel.values()}) == 1}
        groups = GROUPS | {"labels": lambda o: "all 3 annotators agreed" if o["id"] in unanimous else "annotators split"}
        status |= {"status": "EVALUATED", "agreement": panel_agreement(panel, ids),
                   "disagreement": disagreement(panel, confirmatory),
                   "classes": {part: dict(Counter(reference_labels[o["id"]] for o in confirmatory if _part(o) == part))
                               for part, _, _ in SPLIT},
                   **compare(confirmatory, reference_labels, groups)}
    (RESULTS / "intent_study_panel.json").write_text(json.dumps(status, indent=1))
    print(json.dumps(status, indent=1))


CODEBOOK = {   # what each class needs; the same wording as the labelling page
    "LEVERAGING": "Raising leverage or building the position with borrowed money, such as supply and borrow in turns.",
    "DELEVERAGING": "A voluntary cut in leverage: debt repaid and not borrowed again, or collateral released to repay.",
    "REFINANCING": "One debt replaced by another: repay and borrow together, or a move between Aave and Spark.",
    "COLLATERAL_ADDED": "Collateral supplied to a position that has debt, with no new borrowing linked to it.",
    "COLLATERAL_WITHDRAWN": "Collateral taken out of a position that has debt, with no repayment linked to it.",
    "SAVINGS": "A supply or withdrawal by an account with no debt: no financing involved.",
    "SHORT_TERM_CYCLING": "Borrowed and repaid, or opened and closed, within about a day, often repeatedly.",
    "INSUFFICIENT": "Missing, mixed or equally plausible explanations. A legitimate answer; do not guess.",
}
PROMPT = """# Task: label the financial goal of Aave V3 transactions

You are one of three independent annotators in a master's thesis study. The attached file
`intent_cases_for_external_model.csv` has {count} rows. Each row is one Ethereum Aave V3 transaction
paired with one affected account. Give every row exactly one label.

## What each column holds
- `id`: the case identifier. Copy it unchanged.
- `time_utc`: when the target transaction happened.
- `target_transaction`: the Aave pool events of the transaction to label (supply, borrow, repay, withdraw; amount and asset).
- `state_before`: the account's collateral, debt and health factor, with the observation boundary stated in the value.
- `state_is_stale`: "yes" when a previous-block snapshot misses earlier account activity in the target block, so `state_before` is out of date.
- `history`: the account's Aave and Spark pool events in the 7 days before, oldest first, at most the last 20
  transactions, separated by " | ". "none found" means none was retrieved, not that the account was inactive elsewhere.

## Labels (use the code exactly as written)
{codebook}

## Rules
- Label the goal the evidence supports, not the name of the operation. A borrow alone does not show leveraging;
  a repayment alone does not show deleveraging; a withdrawal alone does not show either.
- Use only the columns given. Do not look anything up and do not assume what happened outside them.
- An account with no position that only withdraws, many times, is usually a shared gateway or router contract:
  the real owner is unknown, so use INSUFFICIENT.
- When two explanations fit equally well, use INSUFFICIENT.
- Label every row. Do not skip, merge or reorder rows.

## Output
Return one CSV file, and nothing else, with this header and one line per case:

id,label,evidence

`label` is one of the {classes} codes above. `evidence` is one short sentence naming the events that decided it.
Put double quotes around `evidence` if it contains a comma. The file must have exactly {count} data rows.
"""


STAGE_C_CODEBOOK = {**CODEBOOK, "DISTRESS_LIQUIDATION": "Documented liquidation or a verified breach of the liquidation boundary. Cite a listed distress evidence ID.",
                    "UNRESOLVED_RISK": "A material historical risk finding remains unresolved. Describe the supporting evidence."}


def export_prompt():
    """Write the cases and a prompt for a second AI annotator (for example ChatGPT). No labels of anyone go out."""
    cases = label_cases("A")
    keep = ("id", "time_utc", "target", "state_before", "state_is_stale", "history")
    with (RESULTS / "intent_cases_for_external_model.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["id", "time_utc", "target_transaction", "state_before", "state_is_stale", "history"])
        writer.writerows([case[key] for key in keep] for case in cases)
    codebook = "\n".join(f"- `{label}`: {needs}" for label, needs in CODEBOOK.items())
    (RESULTS / "intent_prompt_for_external_model.md").write_text(
        PROMPT.format(count=len(cases), codebook=codebook, classes=len(CLASSES)), encoding="utf-8")
    print(f"{len(cases)} cases and the prompt written to {RESULTS}")


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "stage-c":
        from experiments.stage_c_review import main
        main(sys.argv[2:])
    elif command == "sample":
        asyncio.run(sample(int(sys.argv[2]) if len(sys.argv) > 2 else 15))
    elif command == "sample-scoped":
        asyncio.run(sample_scoped(int(sys.argv[2]) if len(sys.argv) > 2 else 5))
    elif command == "collect":
        asyncio.run(collect())
    elif command == "collect-prestate":
        asyncio.run(collect(refresh_pre_state=True))
    else:
        {"sheet": sheet, "evaluate": evaluate, "evaluate-ai": evaluate_ai, "export-prompt": export_prompt,
         "evaluate-panel": evaluate_panel, "annotation-start": annotation_start}[command]()
