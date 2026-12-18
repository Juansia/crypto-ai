"""Check Stage C pool actions against Stage B's filtered pool logs. No token-flow imputation."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from app import entry, entry_hype, onchain, observation_cutoff, reserve_flows
from app.stage_c_evidence import SCHEMA, canonical, digest, immutable, witness_check
from experiments import stage_b_audit


def _check(row, target, asset):
    receipt = row.get("receipt")
    if not receipt or not receipt.get("logs"):
        return dict(status="missing_pool_logs")
    if target.get("status") != "replayed":
        return dict(status="position_unavailable")
    account = target["account"].lower()
    tx = target["tx_hash"].lower()
    network, protocol, token = entry.ROUTES[asset]
    pool, chain = (entry_hype.POOL, entry_hype.CHAIN_ID) if asset == "HYPE" else (onchain.AAVE_POOL, 1)
    case = row["selection"]
    audit = target["provenance"]
    observed = row["stage_b"]["observation"]
    trace = audit["trace"]
    logs = stage_b_audit.matching_logs(case, receipt, observed)
    if (len(logs) != len(receipt["logs"]) or audit["state_status"] != "exact"
            or audit.get("finality_or_receipt_verified") is not True
            or audit.get("post_tx_receipt_delta_match") is not True or
            any((c["network"], c["protocol"], c["account"].lower(), c["event_time"]) !=
                (network, protocol, account, target["event_time"]) for c in (case, audit))
            or case["asset_contract"].lower() != token or audit["contract_or_mint"].lower() != token
            or case["tx_hash"].lower() != tx or audit["tx_hash_or_signature"].lower() != tx
            or observed["pool"].lower() != pool.lower() or observed["chain_id"] != chain
            or case.get("block", target["block"]) != target["block"]
            or not (int(receipt["blockNumber"], 16) == target["block"] == audit["block_height_or_slot"])
            or not (int(receipt["transactionIndex"], 16) == target["tx_index"] == trace["tx_index"] == audit["tx_index"])
            or not (receipt["blockHash"].lower() == target["block_id"].lower() == trace["block_id"].lower()
                    == audit["block_hash"].lower())
            or trace["pool"].lower() != pool.lower() or target["pool"].lower() != pool.lower()
            or trace["source_events"] != target["source_events"] or witness_check(audit) == "inconsistent"):
        return dict(status="identity_mismatch")
    actions = []
    for log in logs:
        if (log["transactionIndex"] != receipt["transactionIndex"] or
                "blockTimestamp" in log and int(log["blockTimestamp"], 16) != entry.timestamp(case["event_time"]).timestamp()):
            return dict(status="identity_mismatch")
        kind = onchain.EVENTS[log["topics"][0].lower()][0]
        actions.append(reserve_flows.pool_action(log, kind))
    events = [a for a in trace["source_events"] if a["action"] != "liquidated"]
    indices = [a["log_index"] for a in actions]
    if (len(events) != len(actions) or indices != sorted(set(indices)) or min(indices) < 0
            or any(old.get(k, v) != v for old, new in zip(events, actions) for k, v in new.items())
            or any("log_index" not in e or "action" not in e for e in events)):
        return dict(status="event_mismatch")
    public = [dict({k: v for k, v in a.items() if k != "participant"},
                   same_address=a["participant"] == account,
                   matched_fields=sorted(old.keys() & a.keys())) for old, a in zip(events, actions)]
    return dict(status="matched", events=public, balance_scope=witness_check(audit))


def compare(packet_path, replay_path):
    first, second = Path(packet_path).read_bytes(), Path(replay_path).read_bytes()
    saved, replay = json.loads(first), json.loads(second)
    packet, asset = saved["packet"], replay["asset"]
    if (saved["sha256"] != digest(packet) or packet["schema"] != "stage_b_v1" or replay["schema_version"] != SCHEMA
            or asset not in ("AAVE", "ETH", "UNI", "HYPE") or packet["symbol"] != asset):
        raise ValueError("Expected a matching, intact EVM packet and replay")
    sealed = observation_cutoff.replay_completion(replay) is not None
    selected = {r["selection"]["case_id"]: r for r in packet["rows"]}
    ids = {r["case_id"] for r in replay["cases"]}
    if (not ids or not all(ids) or len(ids) != len(replay["cases"]) or len(selected) != len(packet["rows"])
            or len({(r["account"].lower(), r["tx_hash"].lower()) for r in replay["cases"]}) != len(ids)):
        raise ValueError("Missing or duplicate case identity")
    rows = []
    for index, target in enumerate(replay["cases"]):
        row = selected.get(target["case_id"])
        outcome = _check(row, target, asset) if row else {"status": "missing_selection"}
        rows.append(dict(case_index=index, **outcome))
    events = [event for row in rows for event in row.get("events", [])]
    return dict(asset=asset, sealed_replay=sealed, packet_sha256=hashlib.sha256(first).hexdigest(),
                replay_sha256=hashlib.sha256(second).hexdigest(), replay_cases=len(rows),
                extra_selections=len(set(selected)-ids), counts=dict(Counter(r["status"] for r in rows)),
                actions=dict(Counter(e["action"] for e in events)), matched_events=len(events),
                same_address=sum(e["same_address"] for e in events),
                different_address=sum(not e["same_address"] for e in events), cases=rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("output", type=Path)
    ap.add_argument("--pair", nargs=2, action="append", required=True, metavar=("STAGE_B", "REPLAY"))
    args = ap.parse_args(argv)
    try:
        results = [compare(*pair) for pair in args.pair]
        if len({item["replay_sha256"] for item in results}) != len(results):
            ap.error("A replay may only be counted once")
        out = dict(schema_version="pool_action_comparison_v1", results=results,
                   limits="Only matched_fields were compared between sources. Other fields come from Stage B logs. "
                          "Filtered logs cannot establish account transfers, common control, independent provider "
                          "agreement or timely availability.")
        immutable(args.output, canonical(out)+"\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        ap.error(str(exc))
    print([(x["asset"], x["counts"]) for x in results])


if __name__ == "__main__":
    main()
