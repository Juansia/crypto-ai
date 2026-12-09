"""Assemble one paper-entry decision from a selected market and a coin-specific lending cohort."""
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from experiments import annotation
from .assets import ETHEREUM_MARKETS
from . import market_grade
from . import stage_c_evidence as evidence


POLICIES = ("pilot_v1", "proposed_v1", market_grade.VERSION, market_grade.ZONED)
SIZE = 5
THRESHOLD = 80
MARKET_POINTS = {"approve": 50, "reduce": 35, "reject": 0}
ROUTES = {
    **{symbol: ("ethereum", "aave-v3", token) for token, symbol in ETHEREUM_MARKETS.items()},
    "SOL": ("solana", "kamino", "So11111111111111111111111111111111111111112"),
    "HYPE": ("hyperevm", "hyperlend", "0x5555555555555555555555555555555555555555"),
}
ROUND_DIR = Path(__file__).resolve().parents[1] / "experiments/results/entry_rounds"


def timestamp(value):
    if type(value) in (int, float):
        return datetime.fromtimestamp(value, timezone.utc)
    time = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if time.utcoffset() is None:
        raise ValueError("A timezone is required")
    return time.astimezone(timezone.utc)


def select_cases(symbol, rows, cutoff):
    network, protocol, asset = ROUTES[symbol]
    selected = []
    for case in rows:
        token = case.get("asset_contract", "")
        if network != "solana":
            token = token.lower()
        if (case.get("network"), case.get("protocol"), token) != (network, protocol, asset):
            continue
        if not all(case.get(key) for key in ("case_id", "account", "tx_hash", "event_time")):
            continue
        when = timestamp(case["event_time"])
        if when <= cutoff:
            selected.append({**case, "event_time": when.isoformat(),
                             "account": case["account"] if network == "solana" else case["account"].lower()})
    selected.sort(key=lambda case: (case["event_time"], case["case_id"]), reverse=True)
    unique = {}
    ids = set()
    for case in selected:
        if case["account"] not in unique and case["case_id"] not in ids:
            unique[case["account"]] = case
            ids.add(case["case_id"])
    return list(unique.values())[:SIZE]


def round_path(symbol, cohort):
    if symbol not in ROUTES or not re.fullmatch("[0-9a-f]{64}", cohort or ""):
        raise ValueError("Invalid entry cohort")
    return ROUND_DIR / symbol / (cohort + ".sqlite3")


def saved_inputs(symbol, cohort):
    inputs = annotation.frozen_inputs(round_path(symbol, cohort))
    if inputs is None:
        raise KeyError("Unknown saved entry cohort")
    return inputs


def cohort_id(symbol, cases):
    body = json.dumps([symbol, cases], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(body.encode()).hexdigest()


def freeze(symbol, cases):
    from experiments.intent_study import CLASSES, CODEBOOK
    if len(cases) != SIZE or len({c["account"] for c in cases}) != SIZE or len({c["case_id"] for c in cases}) != SIZE:
        raise ValueError("Five distinct linked accounts are required to freeze a cohort")
    cohort = cohort_id(symbol, cases)
    packets = [{"id": case["case_id"], "entry_case": {k: v for k, v in case.items()
                if k not in ("review_final", "review_label", "label", "review")}} for case in cases]
    codebook, classes = CODEBOOK, CLASSES
    if all("provenance" in c for c in cases):
        from experiments.intent_study import STAGE_C_CODEBOOK
        codebook, classes = STAGE_C_CODEBOOK, tuple(STAGE_C_CODEBOOK)
        packets = [{"id": c["case_id"], "entry_case": evidence.packet(c)} for c in cases]
    annotation.create_round(packets, classes, {"symbol": symbol, "cases": cases, "codebook": codebook},
                            path=round_path(symbol, cohort))
    return cohort


async def get_cases(http, redis, symbol, cutoff, cohort=None):
    if cohort:
        *_, source = saved_inputs(symbol, cohort)
        return {"cases": select_cases(symbol, source["cases"], cutoff), "cohort": cohort, "source": "Frozen case cohort"}
    if symbol == "SOL":
        from . import entry_sol as adapter
        data = await adapter.loan_cases(http, cutoff)
    elif symbol == "HYPE":
        from . import entry_hype as adapter
        data = await adapter.loan_cases(http, cutoff)
    else:
        from . import entry_ethereum as adapter
        data = await adapter.loan_cases(http, cutoff, symbol)
    cases = select_cases(symbol, data["cases"], cutoff)
    token = None
    if len(cases) == SIZE:
        token = cohort_id(symbol, cases)
        await redis.set(f"entry:discovery:{symbol}:{token}", json.dumps(cases), ex=3600)
    return {**data, "discovered": len(data["cases"]), "discovery_scope": "adapter candidates before entry selection",
            "cases": cases, "discovery_id": token}


async def wallet_reads(http, redis, symbol, cases):
    if symbol != "SOL":
        from . import entry_hype, entry_ethereum, stage_b_evm
        call = (entry_hype.wallet_risks(http, cases, datetime.now(timezone.utc)) if symbol == "HYPE"
                else entry_ethereum.wallet_risks(http, cases))
        try:
            snapshots = await asyncio.wait_for(call, timeout=100)
        except asyncio.TimeoutError:
            snapshots = [stage_b_evm.unknown("Pinned cohort read timed out.") for _ in cases]
        return [{**risk, "case_id": case["case_id"], "account": case["account"]}
                for case, risk in zip(cases, snapshots)]

    async def read(case):
        try:
            from .entry_sol import wallet_risk
            call = wallet_risk(http, case)
            risk = await asyncio.wait_for(call, timeout=100)
        except Exception as error:
            risk = {"usable": False, "details": str(error) or "Wallet request timed out"}
        return {**risk, "case_id": case["case_id"], "account": case["account"]}

    return list(await asyncio.gather(*(read(case) for case in cases)))


def historical_cases(symbol, data):
    labels = {}
    book = None
    cohort = data.get("cohort")
    if cohort:
        inputs = saved_inputs(symbol, cohort)
        book = evidence.BOOK if "DISTRESS_LIQUIDATION" in inputs[1] else None
        path = round_path(symbol, cohort)
        review = annotation.evaluation(*inputs, path=path)
        labels = dict(review["labels"])
        if review["status"] == "ADJUDICATION":
            a, b = (review["initial_labels"][r] for r in annotation.REVIEWERS)
            labels.update({k: value for k, value in a.items() if b.get(k) == value})
            adjudication = annotation.adjudicator_view(*inputs, path=path)
            labels.update({c["id"]: c["decision"]["label"] for c in adjudication["cases"] if c["decision"]})
    return [{**c, "review_codebook_version": book if c["case_id"] in labels else None,
             "review_final": c.get("review_final") is True or c["case_id"] in labels,
             "review_label": labels.get(c["case_id"], c.get("review_label"))} for c in data["cases"]]


def decision(market, cases, risks, policy_version="pilot_v1"):
    if policy_version not in POLICIES:
        raise ValueError("Unknown entry policy")
    verdict = market.get("trade_decision")
    plan = market.get("paper_plan") or market.get("levels") or {}
    levels = [plan.get(k) for k in ("stop_loss", "reference_entry", "take_profit")]
    valid = all(type(x) in (float, int) and math.isfinite(x) for x in levels) and 0 < levels[0] < levels[1] < levels[2]
    a = MARKET_POINTS.get(verdict)
    by_id = {r["case_id"]: r for r in risks}
    usable = [by_id[c["case_id"]] for c in cases if c["case_id"] in by_id
              and by_id[c["case_id"]].get("account") == c["account"] and by_id[c["case_id"]].get("usable") is True
              and (by_id[c["case_id"]].get("level") in ("low", "elevated", "high")
                   or by_id[c["case_id"]].get("debt_free") is True)]
    qualified = sum(r.get("level") == "low" or r.get("debt_free") is True for r in usable)
    reviewed = sum(c.get("pre_state_exact") is True and c.get("review_final") is True for c in cases)
    missing = []
    graded = policy_version in (market_grade.VERSION, market_grade.ZONED)
    blockers = []
    if graded:
        grade = market_grade.grade(verdict, (market.get("market_grade") or {}).get("inputs"), policy_version)
        a = grade["points"]
        if grade["missing"]:
            missing.append("Stage A needs valid inputs for " + ", ".join(grade["missing"]) + ".")
        if verdict == "reject":
            blockers.append("The risk manager rejected this trade. Entry is blocked regardless of points.")
    elif a is None:
        missing.append("A requires a completed risk-manager verdict.")
    if not valid:
        missing.append("A requires a valid daily stop, entry and target.")
    if len(cases) != SIZE:
        missing.append(f"Found {len(cases)} of {SIZE} distinct coin-linked accounts.")
    if len(usable) != SIZE:
        missing.append(f"Read usable current risk for {len(usable)} of {SIZE} accounts.")
    if not reviewed:
        missing.append("C requires at least one exact pre-transaction position with a finalized independent review.")
    total = None if missing else a + qualified * 6 + reviewed * 4
    if policy_version == "proposed_v1":
        from experiments.intent_study import STAGE_C_CODEBOOK
        exact = [c for c in cases if c.get("provenance", {}).get("state_status") == "exact"
                 and c.get("review_final") is True and c.get("review_codebook_version") == evidence.BOOK
                 and c.get("review_label") in STAGE_C_CODEBOOK]
        missing = [m for m in missing if not m.startswith("C requires")]
        if len({c["account"] for c in cases}) != SIZE or len({c["case_id"] for c in cases}) != SIZE:
            missing.append("Five distinct linked accounts and cases are required.")
        if len(exact) != SIZE:
            missing.append(f"Only {len(exact)} of 5 exact cases have finalized risk-codebook reviews.")
        blockers = []
        if not missing:
            if verdict != "approve":
                blockers.append(f"Stage A verdict is {verdict}.")
            blockers.extend(f"{r['account']}: elevated or high wallet risk." for r in usable
                            if r.get("level") != "low" and r.get("debt_free") is not True)
            blockers.extend(f"{c['case_id']}: {c['review_label']}" for c in exact
                            if c["review_label"] in ("UNRESOLVED_RISK", "DISTRESS_LIQUIDATION"))
        return {"policy_version": policy_version, "decision": "WAIT" if missing or blockers else "ENTER",
                "score": None, "review_coverage": 100 * len(exact) / SIZE, "coverage_points": 0,
                "market_points": None, "wallet_points": None, "usable_wallets": len(usable),
                "reviewed_cases": len(exact), "missing_requirements": missing, "blocking_reasons": blockers,
                "missing": missing + blockers}
    return {"policy_version": policy_version, "review_coverage": 100 * reviewed / SIZE,
            "missing_requirements": missing, "decision": "ENTER" if total is not None and total >= THRESHOLD and not blockers else "WAIT",
            "score": total, "threshold": THRESHOLD, "market_points": a if valid or graded else None,
            **({"market_grade": grade, "blocking_reasons": blockers} if graded else {}),
            "wallet_points": qualified * 6 if len(usable) == SIZE else None,
            "coverage_points": reviewed * 4, "usable_wallets": len(usable), "reviewed_cases": reviewed,
            "missing": missing + blockers}
