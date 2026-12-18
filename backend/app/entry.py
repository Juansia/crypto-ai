"""Assemble one paper-entry decision from a selected market and a coin-specific lending cohort."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from experiments import annotation
from .assets import ETHEREUM_MARKETS
from . import market_grade
from . import risk_grade
from . import stage_c_evidence as evidence


POLICIES = ("pilot_v1", "proposed_v1", market_grade.VERSION, market_grade.ZONED, risk_grade.VERSION)
SIZE = 5
MAX_CHAIN_AGE = 900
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


def account_key(case, network=None):
    address = case.get("account")
    if not isinstance(address, str) or not address.strip():
        raise ValueError("Missing linked account")
    if (network or case.get("network")) in ("ethereum", "hyperevm"):
        return address.lower()
    return address


def freeze(symbol, cases):
    from experiments.intent_study import CLASSES, CODEBOOK
    cases = [{**c, "account": account_key(c, ROUTES[symbol][0])} for c in cases]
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


def current_read(risk, stamp, now):
    """Only live Stage B enforces wall-clock freshness. Replay uses saved evidence."""
    if not risk.get("usable"):
        return risk
    valid = type(stamp) is int and 0 < stamp < 253402300800
    age = int(now.timestamp()) - stamp if valid else None
    result = {**risk, "checked_at": now.isoformat(), "chain_age_seconds": age,
              "max_chain_age_seconds": MAX_CHAIN_AGE,
              "chain_time": datetime.fromtimestamp(stamp, timezone.utc).isoformat() if valid else None}
    if age is None or age > MAX_CHAIN_AGE or age < -30:
        result.update(usable=False, debt_free=False, level="unknown",
                      details="Chain observation time is missing, too old or in the future. No points assigned.")
    return result


async def wallet_reads(http, redis, symbol, cases):
    if symbol != "SOL":
        from . import entry_hype, entry_ethereum, stage_b_evm
        call = (entry_hype.wallet_risks(http, cases, datetime.now(timezone.utc)) if symbol == "HYPE"
                else entry_ethereum.wallet_risks(http, cases))
        try:
            snapshots = await asyncio.wait_for(call, timeout=100)
        except asyncio.TimeoutError:
            snapshots = [stage_b_evm.unknown("Pinned cohort read timed out.") for _ in cases]
        if len(snapshots) != len(cases):
            raise ValueError("Wallet snapshot count differs from the selected cases")
        now = datetime.now(timezone.utc)
        return [{**current_read(risk, (risk.get("observation") or {}).get("timestamp"), now),
                 "case_id": case["case_id"], "account": case["account"]}
                for case, risk in zip(cases, snapshots)]

    async def read(case):
        try:
            from .entry_sol import wallet_risk
            call = wallet_risk(http, case)
            risk = await asyncio.wait_for(call, timeout=100)
        except asyncio.TimeoutError:
            risk = {"usable": False, "details": "Wallet request timed out"}
        except Exception as error:
            risk = {"usable": False, "details": str(error) or type(error).__name__}
        return {**risk, "case_id": case["case_id"], "account": case["account"]}

    rows = await asyncio.gather(*(read(case) for case in cases))
    from . import entry_sol
    async def slot_time(slot):
        try:
            return await asyncio.wait_for(entry_sol._rpc(http, "getBlockTime", [slot]), timeout=20)
        except (ValueError, asyncio.TimeoutError):
            return None
    slots = sorted({r["slot"] for r in rows if r.get("usable") and type(r.get("slot")) is int})
    stamps = dict(zip(slots, await asyncio.gather(*(slot_time(s) for s in slots))))
    now = datetime.now(timezone.utc)
    return [current_read(r, stamps.get(r.get("slot")), now) for r in rows]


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
             "review_final": c["case_id"] in labels,
             "review_label": labels.get(c["case_id"])} for c in data["cases"]]


def linked_wallets(cases, risks):
    def identity(address):
        if not isinstance(address, str):
            return ""
        return address.lower() if address.startswith(("0x", "0X")) else address
    counts = Counter(r["case_id"] for r in risks)
    owners = Counter(identity(c["account"]) for c in cases)
    ids = Counter(c["case_id"] for c in cases)
    by_id = {r["case_id"]: r for r in risks}
    usable = []
    for c in cases:
        key, owner = c["case_id"], identity(c["account"])
        r = by_id.get(key, {})
        if key in (None, "") or not owner or ids[key]!=1 or owners[owner]!=1 or counts[key]!=1:
            continue
        if identity(r.get("account") or "") != owner or r.get("usable") is not True:
            continue
        free = r.get("debt_free") is True
        if (free and r.get("level") in ("none", "low")) or (
                not free and r.get("level") in ("low", "elevated", "high")):
            usable.append(r)
    return usable


def debate_inputs(cases, risks, cohort=None):
    """Freeze observed inputs. Independent reviewer labels stay on the scoring side."""
    usable = linked_wallets(cases, risks)
    by_id = {r["case_id"]: r for r in usable}
    sources = []
    for case in cases:
        risk = by_id.get(case["case_id"], {})
        provenance = case.get("provenance") or {}
        status = provenance.get("state_status", "exact" if case.get("pre_state_exact") else "unknown")
        if evidence.witness_check(provenance) == "inconsistent":
            status = "unverified"
        verified = status == "exact" and provenance.get("state_status") == "exact"
        citations = evidence.distress_citations(provenance) if verified else []
        sources.append({"receipt_replay_exact": verified,
                        "distress_citations": citations, "case_id": case["case_id"],
                        "account": case["account"], "transaction": case["tx_hash"],
                        "event_time": case["event_time"], "block_or_slot": case.get("block", case.get("slot")),
                        "state_status": status,
                        "trace_block_hash": provenance.get("block_hash"), "wallet_level": risk.get("level"),
                        "read_time": risk.get("chain_time") or risk.get("as_of"),
                        "read_block": (risk.get("observation") or {}).get("block", risk.get("slot")),
                        "recent_leverage": risk.get("recent_leverage")})
    flags = [r["recent_leverage"] for r in usable if type(r.get("recent_leverage")) is bool]
    verified = [s for s in sources if s["receipt_replay_exact"]]
    counts = {"distress_cases": sum(bool(s["distress_citations"]) for s in verified) if verified else None,
              "linked_cases": len(cases), "usable_wallets": len(usable),
              "high_risk_wallets": sum(r["level"] == "high" for r in usable) if usable else None,
              "exact_pre_states": sum(s["state_status"] == "exact" for s in sources) if cases else None,
              "leverage_assessed": len(flags), "leverage_flags": sum(flags) if flags else None}
    return {"counts": counts, "cohort": cohort, "sources": sources}


def safety_vetoes(market, cases, usable, *, strict=False):
    """Shared gates for proposed_v1 and offline sensitivity, independent of completeness."""
    blockers = []
    if market.get("trade_decision") != "approve":
        blockers.append("The risk manager must approve entry.")
    for risk in usable:
        factor, _ = risk_grade.wallet_position(risk)
        if risk.get("level") == "high" or (risk_grade.valid_number(factor) and factor < 1.1):
            blockers.append(f"{risk['account']}: High current risk blocks entry.")
        elif strict and risk.get("level") == "elevated":
            blockers.append(f"{risk['account']}: elevated wallet risk.")
    for case in cases:
        trace = (case.get("provenance") or {}).get("trace") or {}
        label = case.get("review_label") if case.get("review_final") is True else None
        if trace.get("liquidations"):
            blockers.append(f"{case['account']}: Liquidation recorded blocks entry.")
        elif label in ("DISTRESS_LIQUIDATION", "UNRESOLVED_RISK", "INSUFFICIENT"):
            blockers.append(f"{case['account']}: {label} blocks entry.")
        if risk_grade.boundary_breach(trace):
            blockers.append(f"{case['account']}: Position at or below the liquidation boundary. Entry blocked.")
    return blockers


def decision(market, cases, risks, policy_version="pilot_v1", *, minimum_reviews=None, threshold=THRESHOLD):
    if minimum_reviews is not None and (type(minimum_reviews) is not int or not 1 <= minimum_reviews <= SIZE):
        raise ValueError("Review minimum must fit the cohort")
    if policy_version not in POLICIES:
        raise ValueError("Unknown entry policy")
    verdict = market.get("trade_decision")
    plan = market.get("paper_plan") or market.get("levels") or {}
    levels = [plan.get(k) for k in ("stop_loss", "reference_entry", "take_profit")]
    valid = all(type(x) in (float, int) and math.isfinite(x) for x in levels) and 0 < levels[0] < levels[1] < levels[2]
    a = MARKET_POINTS.get(verdict)
    if policy_version == risk_grade.VERSION:
        return risk_grade.decision(market, cases, risks, valid, SIZE, threshold, minimum_reviews=minimum_reviews)
    usable = linked_wallets(cases, risks)
    wallet_breakdown = {}
    for r in usable:
        qualifies = r.get("level") == "low" or r.get("debt_free") is True
        wallet_breakdown[r["case_id"]] = {"qualifies": qualifies,
            "points": None if policy_version == "proposed_v1" else (6 if qualifies else 0)}
    qualified = sum(row["qualifies"] for row in wallet_breakdown.values())
    reviewed = sum(c.get("pre_state_exact") is True and c.get("review_final") is True
                   and evidence.witness_check(c.get("provenance") or {}) != "inconsistent" for c in cases)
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
    if reviewed < (minimum_reviews or 1):
        missing.append(f"C requires at least {minimum_reviews or 1} exact position(s) with finalized independent review.")
    total = None if missing else a + qualified * 6 + reviewed * 4
    if policy_version == "proposed_v1":
        from experiments.intent_study import STAGE_C_CODEBOOK
        exact = [c for c in cases if c.get("provenance", {}).get("state_status") == "exact"
                 and evidence.witness_check(c["provenance"]) != "inconsistent"
                 and c.get("review_final") is True and c.get("review_codebook_version") == evidence.BOOK
                 and c.get("review_label") in STAGE_C_CODEBOOK]
        missing = [m for m in missing if not m.startswith("C requires")]
        if len({account_key(c) for c in cases}) != SIZE or len({c["case_id"] for c in cases}) != SIZE:
            missing.append("Five distinct linked accounts and cases are required.")
        if len(exact) < (minimum_reviews or SIZE):
            missing.append(f"Only {len(exact)} of 5 exact cases have finalized risk-codebook reviews.")
        blockers = safety_vetoes(market, cases, usable, strict=True)
        return {"policy_version": policy_version, "decision": "WAIT" if missing or blockers else "ENTER",
                "score": None, "review_coverage": 100 * len(exact) / SIZE, "coverage_points": 0,
                "market_points": None, "wallet_points": None, "usable_wallets": len(usable),
                "wallet_breakdown": wallet_breakdown,
                "reviewed_cases": len(exact), "missing_requirements": missing, "blocking_reasons": blockers,
                "missing": missing + blockers}
    return {"policy_version": policy_version, "review_coverage": 100 * reviewed / SIZE,
            "missing_requirements": missing, "decision": "ENTER" if total is not None and total >= threshold and not blockers else "WAIT",
            "score": total, "threshold": threshold, "market_points": a if valid or graded else None,
            **({"market_grade": grade, "blocking_reasons": blockers} if graded else {}),
            "wallet_points": qualified * 6 if len(usable) == SIZE else None,
            "wallet_breakdown": wallet_breakdown,
            "coverage_points": reviewed * 4, "usable_wallets": len(usable), "reviewed_cases": reviewed,
            "missing": missing + blockers}
