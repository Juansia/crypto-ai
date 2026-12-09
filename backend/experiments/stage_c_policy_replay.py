"""Export a blinded frozen decision packet and replay named policies without a network connection."""
import argparse
import json
from pathlib import Path

from app import entry
from app.stage_c_evidence import BOOK, SCHEMA, canonical, digest, immutable


def load(path):
    return json.loads(Path(path).read_bytes())


def export(pilot, report, policy, output):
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
    packet = {"schema_version": SCHEMA, "codebook_version": BOOK, "policy_version": policy,
              "cohort": cohort, "symbol": symbol, "snapshot_time": base["snapshot_time"],
              "reconstruction_time": trace["saved_at_utc"],
              "market": {"trade_decision": base["market_verdict"], "levels": base["levels"]},
              "wallets": base["wallets"], "cases": [{k: c.get(k) for k in keep} for c in cases]}
    immutable(output, canonical(packet) + "\n")


def sensitivity(packet):
    cases, wallets, market = packet["cases"], packet["wallets"], packet["market"]
    pilot = entry.decision(market, cases, wallets)
    named = {v: entry.decision(market, cases, wallets, v) for v in ("pilot_v1", "proposed_v1")}
    variants = []
    for minimum in (1, 3, 5):
        for threshold in (75, 80, 85):
            eligible = pilot["score"] is not None and pilot["reviewed_cases"] >= minimum
            variants.append({"minimum_reviews": minimum, "threshold": threshold,
                             "score": pilot["score"] if eligible else None,
                             "decision": "ENTER" if eligible and pilot["score"] >= threshold else "WAIT"})
    return {"schema_version": SCHEMA, "snapshot_time": packet["snapshot_time"], "input_hash": digest(packet),
            "policy_version": packet["policy_version"], "named_policies": named, "pilot_variants": variants}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    e = sub.add_parser("export")
    e.add_argument("pilot", type=Path)
    e.add_argument("report", type=Path)
    e.add_argument("policy", choices=("pilot_v1", "proposed_v1"))
    r = sub.add_parser("run")
    r.add_argument("packet", type=Path)
    for cmd in (e, r):
        cmd.add_argument("output", type=Path)
    args = p.parse_args()
    if args.action == "export":
        export(args.pilot, args.report, args.policy, args.output)
    else:
        immutable(args.output, canonical(sensitivity(load(args.packet))) + "\n")
