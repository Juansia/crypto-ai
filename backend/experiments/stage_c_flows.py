"""Offline Stage C money-flow audit of one replay. No inference or grading."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from app import entry, observation_cutoff as timing, reserve_flows
from app.flow_labels import load_tagpack
from app.stage_c_evidence import SCHEMA, canonical, immutable, witness_check


def _identity(row, route):
    p = row["provenance"]
    network, protocol, reserve = route
    def normalize(value):
        return value if network == "solana" else value.lower()
    block = row["slot" if network == "solana" else "block"]
    if (p["network"] != network or p["protocol"] != protocol or normalize(p["contract_or_mint"]) != reserve
            or block != p["block_height_or_slot"] or normalize(row["account"]) != normalize(p["account"])
            or normalize(row["tx_hash"]) != normalize(p["tx_hash_or_signature"])
            or row.get("event_time") != p.get("event_time")):
        raise ValueError("Replay case and provenance identities differ")
    return normalize(row["tx_hash"]), normalize(row["account"])


def _actor_totals(edges, labels):
    # Count a movement once even if both endpoints were selected as lending cases.
    # Matching display names or deposit patterns never justify grouping.
    by_actor = defaultdict(Counter)
    counts = Counter()
    for edge in edges:
        sender, receiver = edge["from_address"], edge["to_address"]
        value = int(edge["value"])
        if reserve_flows.ZERO in (sender, receiver):
            edge["relation"] = "zero_address"
        else:
            a, b = (labels.get(address, {}).get("entity_id") for address in (sender, receiver))
            if a and b and a == b:
                edge["relation"] = "same_actor"
                by_actor[a]["internal"] += value
            elif a and b:
                edge["relation"] = "distinct_actors"
                by_actor[a]["out"] += value
                by_actor[b]["in"] += value
            else:
                edge["relation"] = "unresolved"
                if a:
                    by_actor[a]["unresolved_out"] += value
                if b:
                    by_actor[b]["unresolved_in"] += value
        counts[edge["relation"]] += 1
    totals = []
    for actor, amounts in sorted(by_actor.items()):
        # This net is conditional on explicit actor assignments at the analysis cutoff.
        net = amounts["in"] - amounts["out"] if amounts["in"] or amounts["out"] else None
        totals.append(dict(entity_id=actor, internal=str(amounts["internal"]),
                           attributed_in=str(amounts["in"]), attributed_out=str(amounts["out"]),
                           attributed_net=str(net) if net is not None else None,
                           unresolved_in=str(amounts["unresolved_in"]), unresolved_out=str(amounts["unresolved_out"])))
    return dict(counts), totals


def analyze(path, *, cutoff=None, labels=None):
    return analyze_bytes(Path(path).read_bytes(), cutoff=cutoff, labels=labels)


def analyze_bytes(raw, *, cutoff=None, labels=None):
    replay = json.loads(raw)
    asset = replay["asset"]
    if replay["schema_version"] != SCHEMA or not replay["cases"] or asset not in entry.ROUTES:
        raise ValueError("Expected a Stage C replay")
    completed = timing.replay_completion(replay)
    deadline = timing.instant(cutoff, "analysis cutoff") if cutoff is not None else completed
    route = entry.ROUTES[asset]
    network, _, reserve = route
    if labels is not None and cutoff is None:
        raise ValueError("Address attribution requires an explicit observation cutoff")
    if labels is not None and network == "solana":
        raise ValueError("A vault transaction cannot be attributed to the borrower. Omit the TagPack for SOL.")
    seen, ids, rows, edges, blocks, locations = set(), set(), [], {}, {}, {}
    log_slots, vaults, account_views = {}, {}, {}
    for number, row in enumerate(replay["cases"]):
        tx, account = _identity(row, route)
        if (tx, account) in seen or not row["case_id"] or row["case_id"] in ids:
            raise ValueError("Missing or duplicate case identity")
        ids.add(row["case_id"])
        seen.add((tx, account))
        p = row["provenance"]
        result = dict(case_index=number)
        rows.append(result)
        if deadline is not None and (completed is None or completed > deadline):
            result["status"] = "unverified_time" if completed is None else "after_cutoff"
            continue
        scope = witness_check(p)
        if scope == "inconsistent":
            raise ValueError("Inconsistent balance evidence")
        result.update(position_status=p["state_status"], balance_scope=scope)
        key = "vault_flow" if network == "solana" else "reserve_flow"
        if key not in p:
            result["status"] = "no_flow_ledger"
            continue
        if completed is None:
            raise ValueError("A flow ledger requires a verified replay completion receipt")
        if timing.instant(row["event_time"], "transaction time") > completed:
            raise ValueError("Transaction follows the evidence capture")
        if network == "solana":
            from app.solana_flows import verify_vault_flow
            flow = verify_vault_flow(p)
            # Owner and instruction context are case-specific. Absolute vault legs are shared.
            identity = (row["slot"], p["block_hash"], p["tx_index"], flow["before"], flow["after"],
                        p["vault_transfers"])
            if (vaults.setdefault(tx, identity) != identity
                    or blocks.setdefault(row["slot"], p["block_hash"]) != p["block_hash"]
                    or locations.setdefault((row["slot"], p["tx_index"]), tx) != tx):
                raise ValueError("Conflicting finalized vault transactions")
            result.update(status="vault_only", flow=flow)
            continue
        flow = reserve_flows.verify(p[key], p, row)
        account_views[tx, account] = {m["receipt_position"] for m in flow["transfers"]}
        identity = (flow["block_number"], flow["block_hash"], flow["transaction_index"], flow["receipt_logs_hash"])
        if (blocks.setdefault(flow["block_number"], flow["block_hash"]) != flow["block_hash"]
                or locations.setdefault(tx, identity) != identity
                or locations.setdefault((identity[0], identity[2]), tx) != tx):
            raise ValueError("Conflicting canonical receipt identities")
        result.update(status="account_transfers" if flow["transfers"] else "no_direct_transfers",
                      flow={k: v for k, v in flow.items() if k != "transfers"})
        for log in flow["pool_log_indices"]:
            if log_slots.setdefault((identity[0], log), (tx, "pool")) != (tx, "pool"):
                raise ValueError("Conflicting pool log identity")
        for movement in flow["transfers"]:
            event = dict(movement, token_address=reserve, transaction_hash=tx, block_number=identity[0],
                         transaction_index=identity[2], block_hash=identity[1])
            event_id = tx, movement["receipt_position"]
            log = movement["log_index"]
            if log is not None and log_slots.setdefault((identity[0], log), event_id) != event_id:
                raise ValueError("Conflicting transfer log identity")
            if edges.setdefault(event_id, event) != event:
                raise ValueError("Conflicting copies of one transfer")
    ordered = sorted(edges.values(), key=lambda e: (e["block_number"], e["transaction_index"], e["receipt_position"]))
    for movement in ordered:
        for field in ("from_address", "to_address"):
            view = account_views.get((movement["transaction_hash"], movement[field]))
            if view is not None and movement["receipt_position"] not in view:
                raise ValueError("One selected account omitted a shared transfer")
    peers = {e[k] for e in ordered for k in ("from_address", "to_address")} - {reserve_flows.ZERO}
    tags = {key: labels.lookup(network, key, deadline) for key in sorted(peers)} if labels else {}
    relations, actors = _actor_totals(ordered, tags)
    return dict(schema_version="stage_c_flows_v1", asset=asset, network=network, reserve=reserve,
                scope="transaction_vault" if network == "solana" else "direct_lending_account",
                units="lamports" if network == "solana" else "reserve base units",
                replay_sha256=sha256(raw).hexdigest(), completed_at=completed.isoformat() if completed else None,
                cutoff=deadline.isoformat() if deadline else None, cases=rows,
                coverage=dict(Counter(row["status"] for row in rows)),
                unique_transfers=len(ordered) if network != "solana" and locations else None,
                unique_vault_transfers=sum(len(v[-1]) for v in vaults.values()) if vaults else None,
                transfers=ordered, tagpack=labels.metadata if labels else None, addresses=tags,
                relation_counts=relations, actor_totals=actors,
                limits="One selected replay only. Attributed net depends on explicit distinct actor IDs at cutoff. "
                       "A transfer does not establish a trade, motive or account control. No scoring credit.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("replay", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--cutoff", help="UTC-offset timestamp. Defaults to verified replay completion for unlabeled audits.")
    ap.add_argument("--tagpack", type=Path)
    ap.add_argument("--sha256")
    ap.add_argument("--available-at")
    ap.add_argument("--trust-source", action="append")
    args = ap.parse_args(argv)
    options = (args.tagpack, args.sha256, args.available_at, args.trust_source)
    if any(options) and not all(options):
        ap.error("Attribution requires --tagpack, --sha256, --available-at and --trust-source")
    try:
        index = load_tagpack(args.tagpack, expected_sha256=args.sha256, available_at=args.available_at,
                             trusted_sources=args.trust_source) if args.tagpack else None
        report = analyze(args.replay, cutoff=args.cutoff, labels=index)
        immutable(args.output, canonical(report) + "\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        ap.error(str(exc))
    print(report["asset"], report["coverage"])


if __name__ == "__main__":
    main()
