"""Experimental paper-entry policy. All component scores are in tenths of a point."""
import math
from decimal import Decimal, ROUND_HALF_UP

from . import market_grade, stage_c_evidence

VERSION = "risk_v4"


def valid_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def buffer(factor):
    # Zero at liquidation, full credit at twice the liquidation boundary.
    return min(Decimal(1), max(Decimal(0), Decimal(str(factor)) - 1))


def rounded(value):
    return float(Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def wallet_position(risk):
    position = (risk.get("account_data") or {}).get("position") or {}
    if not position and isinstance(risk.get("details"), dict):
        position = risk["details"]
    return position.get("health_factor", risk.get("health_factor")), position.get("debt_usd")


def wallet(risk):
    level = risk.get("level")
    if type(risk.get("debt_free", False)) is not bool:
        return dict(points=None, reason="Invalid debt-free indicator.")
    free = risk.get("debt_free") is True
    allowed = ("none", "low") if free else ("low", "elevated", "high")
    if level not in allowed:
        return dict(points=None, reason="Missing or inconsistent wallet risk tier.")
    factor, debt = wallet_position(risk)
    if free and factor is None and debt in (None, 0):
        return dict(points=6, reason="Verified debt-free in the checked pool.")
    if free or not valid_number(factor) or (debt is not None and
            (not valid_number(debt) or debt == 0)):
        return dict(points=None, reason="Missing or inconsistent debt and health evidence.")
    if level == "high" or factor < 1.1:
        return dict(points=0, reason="High current risk blocks entry.", block=True)
    cap = 3 if level == "elevated" or factor < 1.5 else 6
    points = rounded(min(cap, 6 * buffer(factor)))
    return dict(points=points, reason=f"Health ratio {factor:.4g} · Risk tier caps this wallet at {cap}/6.")


def historical_buffer(position):
    debt = position.get("debt_usd")
    factor = position.get("health_factor")
    if not valid_number(debt) or not valid_number(position.get("collateral_usd")):
        return None
    if debt == 0:
        return Decimal(1) if factor is None else None
    return buffer(factor) if valid_number(factor) else None


def boundary_breach(trace):
    for side in ("before", "after"):
        if trace.get(side + "_boundary") in ("below_threshold", "at_threshold"):
            return True
        factor = (trace.get(side) or {}).get("health_factor")
        if valid_number(factor) and factor <= 1:
            return True
    return False


def historical(case):
    from experiments.intent_study import STAGE_C_CODEBOOK
    audit = case.get("provenance") or {}
    trace = audit.get("trace") or {}
    label = case.get("review_label") if case.get("review_final") is True else None
    def matches(field, key):
        left, right = audit.get(field), case.get(key)
        if not isinstance(left, str) or not isinstance(right, str):
            return False
        return left.lower() == right.lower() if case.get("network") in ("ethereum", "hyperevm") else left == right

    if not (case.get("pre_state_exact") is True and audit.get("state_status") == "exact"
            and audit.get("finality_or_receipt_verified") is True
            and audit.get("post_tx_receipt_delta_match") is True
            and all(case.get(k) for k in ("account", "tx_hash", "network", "asset_contract"))
            and matches("account", "account")
            and matches("tx_hash_or_signature", "tx_hash")
            and audit.get("network") == case.get("network")
            and matches("contract_or_mint", "asset_contract")):
        return dict(points=None, reason="Requires a verified transaction replay for this wallet.")
    if stage_c_evidence.witness_check(audit) == "inconsistent":
        return dict(points=None, reason="Reserve transfers do not reconcile with the saved balance check.")
    before = historical_buffer(trace.get("before") or {})
    after = historical_buffer(trace.get("after") or {})
    if before is None or after is None:
        return dict(points=None, reason="Incomplete or inconsistent historical balances.")
    reviewed = case.get("review_codebook_version") == stage_c_evidence.BOOK and label in STAGE_C_CODEBOOK
    if trace.get("liquidations") or label in ("DISTRESS_LIQUIDATION", "UNRESOLVED_RISK", "INSUFFICIENT"):
        finding = "Liquidation recorded" if trace.get("liquidations") else label
        return dict(points=0, reason=f"{finding} blocks entry.", block=True, reviewed=reviewed)
    if boundary_breach(trace):
        return dict(points=0, reason="Position at or below the liquidation boundary. Entry blocked.", block=True, reviewed=reviewed)
    if not reviewed:
        return dict(points=None, reason="Complete the independent risk reviews and resolve disagreements.")
    points = rounded(before + 3 * after)
    return dict(points=points, reviewed=True, before_points=float(before), after_points=float(3*after),
                reason=f"{label.replace('_', ' ').title()} · Before {float(before):.2f}/1, after {float(3*after):.2f}/3.")


def decision(market, cases, usable, valid_plan, size, threshold, *, minimum_reviews=None):
    from .entry import linked_wallets
    if type(size) is not int or size <= 0:
        raise ValueError("Cohort size must be positive")
    minimum = size if minimum_reviews is None else minimum_reviews
    if type(minimum) is not int or not 1 <= minimum <= size:
        raise ValueError("Review minimum must fit the cohort")
    usable = linked_wallets(cases, usable)
    verdict = market.get("trade_decision")
    grade = market_grade.grade(verdict, (market.get("market_grade") or {}).get("inputs"), market_grade.ZONED)
    wallets = {r["case_id"]: wallet(r) for r in usable}
    history = {c["case_id"]: historical(c) for c in cases}
    missing, blockers = [], []
    if grade["missing"]:
        missing.append("Stage A needs " + ", ".join(grade["missing"]) + ".")
    if not valid_plan:
        missing.append("A valid stop, entry and target are required.")
    if verdict in ("reduce", "reject"):
        blockers.append("The risk manager must approve entry.")
    valid_wallets = sum(row["points"] is not None for row in wallets.values())
    reviewed = sum(row.get("reviewed") is True and valid_number(row["points"]) for row in history.values())
    if len(cases) != size or valid_wallets != size:
        missing.append(f"Stage B needs {size} distinct usable wallets. Scored {valid_wallets}.")
    if len(history) != size or reviewed < minimum:
        missing.append(f"Stage C needs {minimum} verified, independently reviewed cases. Complete {reviewed}/{size}.")
    for case in cases:
        for rows in (wallets, history):
            row = rows.get(case["case_id"], {})
            if row.get("block"):
                blockers.append(f"{case['account']}: {row['reason']}")
    b = round(sum(row["points"] or 0 for row in wallets.values()), 1) if valid_wallets == size else None
    c = None
    if len(history) == size and reviewed >= minimum:
        c = round(sum(row["points"] for row in history.values() if row.get("reviewed")), 1)
    total = None if missing else round(grade["points"] + b + c, 1)
    if total is not None and total < threshold:
        blockers.append(f"Score is below the {threshold}-point entry threshold.")
    return dict(policy_version=VERSION, decision="WAIT" if missing or blockers else "ENTER",
                score=total, threshold=threshold, market_grade=grade, market_points=grade["points"],
                wallet_points=b, coverage_points=c, wallet_breakdown=wallets, history_breakdown=history,
                usable_wallets=valid_wallets, reviewed_cases=reviewed, review_coverage=100*reviewed/size,
                missing_requirements=missing, blocking_reasons=blockers, missing=missing+blockers)
