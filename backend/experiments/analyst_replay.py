"""Freeze risk_v4 inputs for manual, offline reproduction in a separate analyst folder."""
from pathlib import Path
import secrets

from app import entry, market_grade, risk_grade
from app.engines import zones
from app.stage_c_evidence import canonical, digest, immutable
from .stage_c_policy_replay import load, origin, validate_risk_packet


def reason_codes(result):
    codes = []
    for reason in result["missing_requirements"]:
        if reason.startswith(("Stage A ", "Stage B ", "Stage C ")):
            codes.append(reason.split()[1])
        elif reason.startswith("A valid stop"):
            codes.append("PLAN")
        else:
            raise ValueError("Unmapped missing requirement")
    if result["blocking_reasons"]:
        codes.append("VETO")
    return sorted(codes)


def _pick(obj, *fields):
    return {k: obj[k] for k in fields if k in obj}


def _blind(packet, linkage=None):
    """Use per-observation codes for all links. Keep the reverse map with the coordinator."""
    from experiments.intent_study import STAGE_C_CODEBOOK

    if linkage is None:
        linkage = {}
    codes = {}
    evm = entry.ROUTES[packet["symbol"]][0] in ("ethereum", "hyperevm")

    def code(kind, value):
        if not isinstance(value, str) or not value:
            return None
        fold = (kind in ("transaction", "reserve") and evm
                or kind == "owner" and value.startswith(("0x", "0X")))
        identity = kind, value.lower() if fold else value
        alias = codes.setdefault(identity, f"{kind}-{len(codes)+1:02d}")
        linkage.setdefault(alias, value)
        return alias

    # Only scalar policy inputs can cross the boundary. Unknown text, including
    # free-form provider errors and embedded identifiers, is never passed through.
    allowed = {*market_grade.STANCE, *market_grade.MANAGER, *STAGE_C_CODEBOOK,
               "at_threshold", "below_threshold", "above_threshold", "none", "low", "elevated",
               "high", "exact", "inexact", "missing", "unknown", "ethereum", "hyperevm", "solana",
               "intent_risk_v1"}

    def scalar(value):
        if value is None or type(value) in (int, float, bool) or isinstance(value, str) and value in allowed:
            return value
        return "unrecognized"

    def fields(row, *keys):
        return {k: scalar(row[k]) for k in keys if k in row}

    market = packet["market"]
    inputs = (market.get("market_grade") or {}).get("inputs") or {}
    z = inputs.get("zones") or {}
    zone = fields(z, "price", "near")
    if z.get("error"):
        zone["error"] = True
    for name in ("support", "resistance", "bars"):
        if name in z:
            zone[name] = [fields(item, "t", "low", "high", "known", "open", "close") for item in z[name]]
    # Zone classification uses only the relative order of known and bar times.
    points = [item for name in ("support", "resistance", "bars") for item in zone.get(name, [])]
    dates = sorted({item[k] for item in points for k in ("known", "t") if k in item})
    for item in points:
        for key in ("known", "t"):
            if key in item:
                item[key] = dates.index(item[key])
    grade = dict(fields(inputs, "entry", "sma_20", "atr_14"), zones=zone,
                 stances=fields(inputs.get("stances") or {}, *market_grade.ROLES))
    plan = market.get("paper_plan") or market.get("levels") or {}
    blind_market = dict(fields(market, "trade_decision"), market_grade={"inputs": grade},
                        levels=fields(plan, "reference_entry", "stop_loss", "take_profit"))
    wallets, cases = [], []
    for row in packet["wallets"]:
        factor, debt = risk_grade.wallet_position(row)
        wallets.append(dict(fields(row, "level", "usable", "debt_free"),
                            case_id=code("case", row["case_id"]), account=code("owner", row.get("account")),
                            details=dict(health_factor=scalar(factor), debt_usd=scalar(debt))))
    for row in packet["cases"]:
        audit = row.get("provenance") or {}
        trace = audit.get("trace") or {}
        audited = audit.get("account")
        if evm and isinstance(audited, str) and audited.lower() == row["account"].lower():
            audited = row["account"]
        evidence = fields(audit, "network", "state_status", "finality_or_receipt_verified",
                          "post_tx_receipt_delta_match")
        evidence.update(account=code("owner", audited),
                        tx_hash_or_signature=code("transaction", audit.get("tx_hash_or_signature")),
                        contract_or_mint=code("reserve", audit.get("contract_or_mint")))
        states = {side: fields(trace.get(side) or {}, "health_factor", "collateral_usd", "debt_usd")
                  for side in ("before", "after")}
        evidence["trace"] = dict(fields(trace, "before_boundary", "after_boundary"),
                                 liquidations=bool(trace.get("liquidations")), **states)
        cases.append(dict(fields(row, "network", "pre_state_exact", "review_final", "review_codebook_version",
                                 "review_label"), provenance=evidence, case_id=code("case", row["case_id"]),
                          account=code("owner", row["account"]), tx_hash=code("transaction", row.get("tx_hash")),
                          asset_contract=code("reserve", row.get("asset_contract"))))
    return dict(_pick(packet, "schema_version", "codebook_version", "policy_version"),
                market=blind_market, cases=cases, wallets=wallets)


def _target(packet):
    return entry.decision(packet["market"], packet["cases"], packet["wallets"], "risk_v4",
                          minimum_reviews=5, threshold=80)


def _answer(result):
    return dict(decision=result["decision"], score=result["score"], reasons=reason_codes(result))


def _check_blinding(packet, blind, result, blinded):
    # Withheld totals and zero-point blocks can hide an altered individual
    # reading. Check each linked grade, including vetoes and missing inputs.
    same = (_answer(result) == _answer(blinded)
            and all(result[k] == blinded[k] for k in (
                "market_points", "wallet_points", "coverage_points", "usable_wallets", "reviewed_cases"))
            and all(result["market_grade"][k] == blinded["market_grade"][k]
                    for k in ("components", "missing")))
    for raw, coded in zip(packet["cases"], blind["cases"], strict=True):
        for section in ("wallet_breakdown", "history_breakdown"):
            if result[section].get(raw["case_id"]) != blinded[section].get(coded["case_id"]):
                same = False
    if not same:
        raise ValueError("Blinding altered the reference result")


def _rule_hash(folder):
    return digest([(folder/name).read_text(encoding="utf-8") for name in ("instructions.md", "zone_rule.py")])


def check_rules(out, key):
    actual = _rule_hash(out/"analyst")
    if any(target["rule_hash"] != actual for target in key.values()):
        raise ValueError("Analyst policy changed")


def make_kit(out, packets, references=None):
    """Use pre-existing replay results if supplied. Never give analysts the coordinator folder."""
    if not packets or references is not None and len(references) != len(packets):
        raise ValueError("Provide packets and either no references or one reference per packet")
    source = "saved_replay" if references else "recomputed_risk_v4"
    seen, material, key, linkage = set(), {}, {}, {}
    origins = set()
    for index, path in enumerate(packets):
        packet = load(path)
        when = validate_risk_packet(packet)
        origins.add(origin(packet))
        if len(origins) != 1:
            raise ValueError("Keep scheduled, interactive and legacy observations separate")
        pair = (packet["symbol"], when)
        if pair in seen:
            raise ValueError("Duplicate symbol and observation time")
        seen.add(pair)
        links = {}
        blind = _blind(packet, links)
        result, blinded = _target(packet), _target(blind)
        target = _answer(result)
        _check_blinding(packet, blind, result, blinded)
        if references:
            ref = load(references[index])
            original = ref.get("named_policies", {}).get("risk_v4", {})
            if (ref.get("input_hash") != digest(packet) or ref.get("policy_version") != "risk_v4"
                    or ref.get("snapshot_time") != packet["snapshot_time"]
                    or original.get("policy_version") != "risk_v4" or original.get("threshold") != 80
                    or target != _answer(original)):
                raise ValueError("Saved reference does not match the frozen inputs and risk_v4 policy")
        fingerprint = digest(blind)
        case_id = "case-" + secrets.token_hex(12)
        linkage[case_id] = dict(symbol=packet["symbol"], snapshot_time=when,
                                origin=origin(packet), identifiers=links)
        material[case_id] = blind
        key[case_id] = dict(target, packet_hash=fingerprint, input_hash=digest(packet), reference_source=source)
    out.mkdir(parents=True, exist_ok=False)
    folder = out/"analyst"
    for name, value in material.items():
        immutable(folder/(name+".json"), canonical(value)+"\n")
    from experiments.intent_study import STAGE_C_CODEBOOK
    immutable(folder/"instructions.md", GUIDE.replace("{labels}", ", ".join(sorted(STAGE_C_CODEBOOK))))
    immutable(folder/"zone_rule.py", Path(zones.__file__).read_text(encoding="utf-8") + ZONE_DRIVER)
    fields = "case_id,analyst_id,decision,score,reasons\n"
    immutable(folder/"responses.csv", fields+"".join(f"{name},,,,\n" for name in key))
    rule_hash = _rule_hash(folder)
    immutable(out/"coordinator/linkage.json", canonical(linkage)+"\n")
    immutable(out/"coordinator/key.json", canonical({k: dict(v, rule_hash=rule_hash) for k, v in key.items()})+"\n")


ZONE_DRIVER = '''

if __name__ == "__main__":
    import json
    from pathlib import Path
    for path in sorted(Path(__file__).parent.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        state = classify(data["market"]["market_grade"]["inputs"]["zones"])
        print(path.stem, state or "Unavailable", POINTS.get(state))
'''


GUIDE = """# Independent paper-entry replay

Use only this folder. Each JSON filename identifies one asset at one observation time.
Do not refresh prices, rerun a model or consult anyone's decisions. Use the recorded manager
verdict as an input. Compute the final recommendation independently with the rules below.
Identifiers are local codes. Match them only within one file. Equivalent address forms
have already been normalized. Zone times preserve ordering only. Keep the material private.

Run `python zone_rule.py` here with Python 3.10+ for the frozen zone classification and its
points. No packages or Internet are needed. This helper only computes the zone component.
Use a copy of responses.csv. Keep the case IDs unchanged. Use one analyst ID throughout.
Enter ENTER or WAIT, a numeric score or WITHHELD, and every applicable reason code separated
by spaces. Leave reasons empty if none apply. Return only your completed CSV.

## Market (50 points) and plan

Record A if a required market input is missing or invalid. Use market.market_grade.inputs.
Require positive entry, sma_20 and atr_14, a zone point value, a manager verdict and four
stances (macro, technical, onchain, sentiment). Start at 1. Add 20 for approve, 10 for
reduce or 0 for reject. Add 4 per bullish, 2 per neutral and 0 per bearish stance. Add the
zone points. Clamp (entry − sma_20) / atr_14 to [−2, 2]. Add 2 to this value, multiply
by 1.25 and round to a whole point, ties upward. Add that trend score to the running total.
Record PLAN if market.levels fails 0 < stop_loss < reference_entry < take_profit.

## Current accounts (30 points)

Record B unless there are five cases and five scorable wallets. Match a unique case ID
and account code. Exclude duplicated case IDs, repeated case
owners or readings without usable=true. A debt_free=true wallet needs tier none or low,
no health factor and zero or absent debt for 6 points. Otherwise require low, elevated or
high tier, nonnegative health factor h and positive debt if recorded. Missing debt_free
means false. Use details for health and debt. Discard invalid wallets.

Use buffer(h) = min(1, max(0, h − 1)). High tier or h < 1.1 earns 0 and triggers VETO.
Otherwise give 6 × buffer(h), capped at 3 if elevated or h < 1.5. Round each wallet
to tenths, ties upward.

## Reviewed transactions (20 points)

Record C unless five distinct case IDs have verified replays and finalized reviews.
Require pre_state_exact, state_status exact, finality_or_receipt_verified and
post_tx_receipt_delta_match. Match nonempty account, network, tx_hash and asset_contract
to the provenance account, network, tx_hash_or_signature and contract_or_mint. Match
all four codes exactly.
Both trace states need nonnegative collateral_usd and debt_usd. Zero debt requires
no health factor and gives buffer 1. Otherwise require a nonnegative health factor
and use the same buffer formula. Exclude unverifiable cases.

A final review requires review_final=true, review_codebook_version intent_risk_v1 and
a review_label from {labels}. Give each reviewed case its before buffer plus three times
its after buffer. Round each case to tenths, ties upward. Give zero and record VETO for
any verified case with liquidations, either boundary at_threshold or below_threshold,
either health factor ≤ 1, or review_final=true with a DISTRESS_LIQUIDATION,
UNRESOLVED_RISK or INSUFFICIENT label. Check these vetoes even if the codebook
version is missing or the case cannot earn review points.

## Final decision under risk_v4

A, B, C or PLAN withholds the total. Otherwise sum all components to one decimal place.
Record VETO for reduce, reject, any wallet or historical block, or a numeric total below
80. A missing manager verdict alone counts as A. Record every applicable code even if
a score is withheld. ENTER requires a numeric score ≥ 80 and no veto. Otherwise use WAIT.
"""
