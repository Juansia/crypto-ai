"""Cross-check Stage C reserve movements against block-based Cryo erc20_transfers CSVs.

Export the complete reserve for the replay blocks, including block_hash and value_string.
Use --blocks, never --txs. Cryo revision 80eedf5355ca7b141d48123126515e6c9dd7d290
filters transaction-based requests by Approval in crates/freeze/src/datasets/erc20_transfers.rs.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re

from app import entry, entry_hype, observation_cutoff, reserve_flows, stage_c_evidence as evidence
from experiments.cryo_discovery import hex_field


REQUIRED = {"chain_id", "block_number", "transaction_index", "log_index", "transaction_hash",
            "erc20", "from_address", "to_address", "value_string"}


def _uint(value):
    if not re.fullmatch(r"0|[1-9][0-9]{0,77}", value or "") or int(value) >= 2**256:
        raise ValueError("Expected unsigned decimal integer, including exact value_string in base units")
    return int(value)


def _transfers(paths, chain, reserve, cases):
    """Stream CSV shards. Only retain rows for the requested transactions and their block identities."""
    blocks = {case["block"] for case in cases}
    txs = {hex_field(case["tx_hash"], 64) for case in cases}
    files, seen, block_hashes, slots = [], set(), {}, {}
    events = defaultdict(list)
    for path in paths:
        sha = hashlib.sha256()
        def lines():
            for raw in stream:
                sha.update(raw)
                yield raw.decode("utf-8-sig")

        rows = selected = 0
        with Path(path).open("rb") as stream:
            reader = csv.DictReader(lines(), strict=True)
            fields = reader.fieldnames or []
            if len(set(fields)) != len(fields) or not REQUIRED <= set(fields):
                raise ValueError("Missing or duplicate Cryo columns. Export --u256-types string")
            for row in reader:
                rows += 1
                if None in row or None in row.values() or _uint(row["chain_id"]) != chain:
                    raise ValueError("Malformed row or wrong chain in Cryo export")
                block, index = _uint(row["block_number"]), _uint(row["log_index"])
                tx, slot = hex_field(row["transaction_hash"], 64), _uint(row["transaction_index"])
                token = hex_field(row["erc20"], 40)
                sender, receiver = (hex_field(row[k], 40) for k in ("from_address", "to_address"))
                amount = _uint(row["value_string"])
                block_hash = hex_field(row["block_hash"], 64) if row.get("block_hash") else None
                if block not in blocks and tx not in txs:
                    continue
                if (block, index) in seen:
                    raise ValueError("Duplicate or conflicting block and log index in Cryo export")
                seen.add((block, index))
                if block_hash and block_hashes.setdefault(block, block_hash) != block_hash:
                    raise ValueError("Conflicting block hashes in Cryo export")
                if slots.setdefault((block, slot), tx) != tx:
                    raise ValueError("Conflicting transaction hashes in Cryo export")
                if tx in txs:
                    events[tx].append((block, slot, block_hash, index, token, sender, receiver, amount))
                    selected += token == reserve
        files.append(dict(sha256=sha.hexdigest(), rows=rows, target_reserve_rows=selected))
    return files, events, slots, block_hashes, seen


def _compare_witness(case, reserve, export, sealed):
    audit = case["provenance"]
    scope = evidence.witness_check(audit)
    if case["status"] == "unavailable":
        return dict(status="unavailable", scope=scope)
    trace = audit.get("trace") or {}
    witness = trace.get("stage_c_trace")
    if (case["status"] != "replayed" or audit["state_status"] != "exact"
            or audit.get("finality_or_receipt_verified") is not True
            or audit.get("post_tx_receipt_delta_match") is not True
            or not witness or scope == "inconsistent" or witness != case.get("stage_c_trace")
            or trace["block_id"] != audit["block_hash"] or case["block_id"] != audit["block_hash"]
            or trace["tx_index"] != audit["tx_index"] or case["tx_index"] != audit["tx_index"]):
        raise ValueError("Inconsistent Stage C witness or transaction boundary")
    if scope.startswith("legacy_"):
        return dict(status="legacy_no_ledger", scope=scope)
    if not sealed:
        raise ValueError("Expected a sealed Stage C replay for versioned movement evidence")
    expected = {m["log_index"]: (m["peer"].lower(), int(m["delta_atomic"])) for m in witness["movements"]}
    return dict(scope=scope, **_compare_legs(case, reserve, export, audit["tx_index"], audit["block_hash"],
                                             witness["owner"].lower(), expected))


def _compare_account(case, reserve, export, sealed):
    """Use the original lending account even when the witness was someone else or replay failed."""
    audit = case["provenance"]
    if "reserve_flow" not in audit:
        return dict(status="unrecorded")
    if not sealed:
        raise ValueError("Expected a sealed Stage C replay for reserve flow evidence")
    flow = reserve_flows.verify(audit["reserve_flow"], audit, case)
    account = flow["account"]
    expected = {}
    for leg in flow["transfers"]:
        sender, receiver = leg["from_address"].lower(), leg["to_address"].lower()
        amount = int(leg["value"])
        expected[leg["log_index"]] = (sender, amount) if receiver == account else (receiver, -amount)
    return dict(transfer_count=len(flow["transfers"]), **_compare_legs(
        case, reserve, export, flow["transaction_index"], flow["block_hash"], account, expected))


def _compare_legs(case, reserve, export, slot, block_hash, owner, expected):
    events, slots, block_hashes, seen = export
    block, tx = case["block"], hex_field(case["tx_hash"], 64)
    block_hash = hex_field(block_hash, 64)
    if (type(slot) is not int or slot < 0 or slots.get((block, slot), tx) != tx
            or block_hashes.get(block, block_hash) != block_hash
            or any((b, i) != (block, slot) for b, i, *_ in events[tx])):
        return dict(status="mismatch", reason="transaction_boundary")
    if None in expected:
        return dict(status="missing_log_index")
    observed, pinned = {}, True
    for _, _, block_id, index, token, sender, receiver, amount in events[tx]:
        # Mint and burn legs count. Zero-value and self transfers never change a balance.
        if token != reserve or sender == receiver or not amount or owner not in (sender, receiver):
            continue
        pinned &= block_id is not None
        observed[index] = (sender, amount) if receiver == owner else (receiver, -amount)
    absent = sorted(i for i in expected if (block, i) not in seen)
    unexpected = sorted(observed.keys() - expected.keys())
    changed = sorted(i for i in expected if (block, i) in seen and expected[i] != observed.get(i))
    if changed or unexpected:
        status = "mismatch"
    elif not expected:
        # A CSV can omit activity. No matching records cannot prove the absence of transfers.
        status = "unconfirmed_empty"
    elif absent:
        status = "missing"
    else:
        status = "matched" if pinned else "missing_block_hash"
    return dict(status=status, expected=len(expected), observed=len(observed),
                absent=absent, unexpected=unexpected, changed=changed,
                expected_delta_atomic=str(sum(v for _, v in expected.values())) if expected else None,
                observed_delta_atomic=str(sum(v for _, v in observed.values())) if observed else None)


def audit(replay_path, csv_paths):
    raw = Path(replay_path).read_bytes()
    replay = json.loads(raw)
    symbol, cases = replay["asset"], replay["cases"]
    if (replay.get("schema_version") != evidence.SCHEMA or symbol not in ("ETH", "UNI", "AAVE", "HYPE")
            or not cases or not csv_paths):
        raise ValueError("Expected one EVM Stage C replay and one or more transfer exports")
    sealed = observation_cutoff.replay_completion(replay) is not None
    network, protocol, reserve = entry.ROUTES[symbol]
    chain = 1 if network == "ethereum" else entry_hype.CHAIN_ID
    seen, ids = set(), set()
    for case in cases:
        p = case["provenance"]
        tx, account = hex_field(case["tx_hash"], 64), hex_field(case["account"], 40)
        if (type(case["block"]) is not int or case["block"] < 0
                or (p["network"], p["protocol"], hex_field(p["contract_or_mint"], 40)) != (network, protocol, reserve)
                or (p["block_height_or_slot"], hex_field(p["tx_hash_or_signature"], 64),
                    hex_field(p["account"], 40)) != (case["block"], tx, account)
                or (tx, account) in seen or case["case_id"] in ids):
            raise ValueError("Duplicate case or inconsistent EVM replay identity")
        seen.add((tx, account))
        ids.add(case["case_id"])
    files, *export = _transfers(csv_paths, chain, reserve, cases)
    results = [dict(case_index=i, account_flow=_compare_account(c, reserve, export, sealed),
                    **_compare_witness(c, reserve, export, sealed))
               for i, c in enumerate(cases)]
    counts = Counter(row["status"] for row in results)
    eligible = len(cases) - counts["legacy_no_ledger"] - counts["unavailable"]
    account_counts = Counter(r["account_flow"]["status"] for r in results)
    captured = len(cases) - account_counts["unrecorded"]
    active = sum(r["account_flow"].get("transfer_count", 0) > 0 for r in results)
    return dict(schema_version="stage_c_cryo_v1", asset=symbol, chain_id=chain, reserve=reserve,
                replay_sha256=hashlib.sha256(raw).hexdigest(), sealed=sealed, csv_files=files,
                records=len(cases), movement_ledgers=eligible, counts=dict(counts),
                matched_fraction=counts["matched"]/eligible if eligible else None, cases=results,
                account_flows=dict(counts=dict(account_counts), records_with_flow=captured,
                                   records_with_transfers=active, records_without_transfers=captured-active,
                                   matched_fraction=account_counts["matched"]/active if active else None),
                limits="Witness and lending-account checks are separate. Signed transfer deltas include zero-address "
                       "movements. Exports may be incomplete or share a provider. Empty results cannot prove absence. "
                       "No ownership, position, cutoff or scoring credit follows from a match.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay", type=Path)
    parser.add_argument("csv", type=Path, nargs="+")
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        result = audit(args.replay, args.csv)
        evidence.immutable(args.output, evidence.canonical(result) + "\n")
    except (OSError, ValueError, csv.Error, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))
    print({"witness": result["counts"], "account_flow": result["account_flows"]["counts"]})


if __name__ == "__main__":
    main()
