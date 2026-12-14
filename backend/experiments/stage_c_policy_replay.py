"""Export a blinded frozen decision packet and replay named policies without a network connection."""
import argparse
import json
from pathlib import Path

from app import entry, market_grade
from app.stage_c_evidence import BOOK, SCHEMA, canonical, digest, immutable


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def export(pilot, report, policy, output):
    if policy not in entry.POLICIES:
        raise ValueError("Unknown entry policy")
    trace = load(report)
    symbol = trace["asset"]
    base = load(pilot / "review_materials" / "replay" / f"{symbol}.json")
    cohort = trace["trace_cohort"]
    _, _, source = entry.saved_inputs(symbol, cohort)
    cases = entry.historical_cases(symbol, {"cohort": cohort, "cases": source["cases"]})
    if {c["case_id"] for c in base["cases"]} != {c["case_id"] for c in cases}:
        raise ValueError("Replay and observation cover different cases")
    keep = ("case_id", "account", "tx_hash", "event_time", "network", "asset_contract",
            "pre_state_exact", "review_final", "review_label", "review_codebook_version", "provenance")
    folder = pilot / "observations" / symbol

    def observation(name):
        path = folder / (name + ".json")
        return load(path) if path.exists() else {}

    snapshot = observation("snapshot").get("data") or {}
    if snapshot and (snapshot.get("symbol") != symbol or snapshot.get("as_of") != base["snapshot_time"]):
        raise ValueError("Snapshot does not match the replay")
    # Older packets implicitly used economy. Never mix roles from two profiles.
    requested = base.get("profile")
    if requested not in (None, "economy", "trading_agents"):
        raise ValueError("Unsupported frozen market profile")
    events, profile = {}, None
    for name in ((requested,) if requested else ("economy", "trading_agents")):
        note = observation(name)
        if note.get("status") != "ok":
            continue
        candidate = dict(note.get("events") or [])
        synthesis = candidate.get("synthesis")
        if not synthesis or not synthesis.get("trade_decision"):
            continue
        if synthesis["trade_decision"] != base["market_verdict"]:
            raise ValueError(f"{name} verdict differs from the frozen packet")
        events, profile = candidate, name
        break
    daily = (snapshot.get("technical") or {}).get("1d")
    inputs = market_grade.inputs(events.get("specialists"), daily, snapshot.get("zones"))
    wallets = base["wallets"]
    readings = observation("wallets").get("data") or []
    if readings:
        linked = {r["case_id"]: r for r in readings}
        if len(linked) != len(readings) or set(linked) != {w["case_id"] for w in wallets}:
            raise ValueError("Wallet cohort mismatch")
        for w in wallets:
            reading = linked[w["case_id"]]
            if any(reading.get(k) != w.get(k) for k in ("account", "level", "usable", "debt_free")):
                raise ValueError("Wallet reading differs from the frozen packet")
            pos = (reading.get("account_data") or {}).get("position") or reading.get("details")
            if isinstance(pos, dict):
                w["details"] = {k: pos[k] for k in ("health_factor", "debt_usd") if k in pos}
            w["health_factor"] = reading.get("health_factor")
    packet = {"schema_version": SCHEMA, "codebook_version": BOOK, "policy_version": policy,
              "cohort": cohort, "symbol": symbol, "snapshot_time": base["snapshot_time"],
              "reconstruction_time": trace["saved_at_utc"],
              "market": {"profile": profile, "trade_decision": base["market_verdict"], "levels": base["levels"],
                         "market_grade": {"inputs": inputs}},
              "wallets": wallets, "cases": [{k: c.get(k) for k in keep} for c in cases]}
    immutable(output, canonical(packet) + "\n")


def sensitivity(packet):
    cases, wallets, market = packet["cases"], packet["wallets"], packet["market"]
    policy = packet["policy_version"]
    named = {v: entry.decision(market, cases, wallets, v)
             for v in dict.fromkeys(("pilot_v1", "proposed_v1", "risk_v4", policy))}
    vetoes = entry.safety_vetoes(market, cases, entry.linked_wallets(cases, wallets))
    variants = []
    for minimum in (1, 3, 5):
        for threshold in ((None,) if policy == "proposed_v1" else (75, 80, 85)):
            result = entry.decision(market, cases, wallets, policy, minimum_reviews=minimum, threshold=threshold)
            blockers = list(dict.fromkeys(result.get("blocking_reasons", []) + vetoes))
            ceiling = 80 + 4 * result["reviewed_cases"] if threshold is not None else None
            variants.append({"minimum_reviews": minimum, "threshold": threshold,
                             "coverage_ceiling": ceiling,
                             "threshold_reachable_by_coverage": threshold <= ceiling if ceiling is not None else None,
                             "score": result["score"], "missing_requirements": result["missing_requirements"],
                             "blocking_reasons": blockers, "decision": "WAIT" if blockers else result["decision"]})
    return {"schema_version": SCHEMA, "snapshot_time": packet["snapshot_time"], "input_hash": digest(packet),
            "policy_version": policy, "named_policies": named, "variants": variants,
            **({"pilot_variants": variants} if policy == "pilot_v1" else {})}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    e = sub.add_parser("export")
    e.add_argument("pilot", type=Path)
    e.add_argument("report", type=Path)
    e.add_argument("policy", choices=entry.POLICIES)
    r = sub.add_parser("run")
    r.add_argument("packet", type=Path)
    for cmd in (e, r):
        cmd.add_argument("output", type=Path)
    args = p.parse_args()
    if args.action == "export":
        export(args.pilot, args.report, args.policy, args.output)
    else:
        immutable(args.output, canonical(sensitivity(load(args.packet))) + "\n")
