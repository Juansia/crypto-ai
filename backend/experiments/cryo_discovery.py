"""Audit a bounded cryo logs CSV against the cases returned by lending discovery."""
import argparse
from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path
import re

from app import entry, entry_hype, onchain
from app.stage_c_evidence import canonical, immutable


def hex_field(value, digits):
    value = (value or "").lower().removeprefix("0x")
    if not re.fullmatch(f"[0-9a-f]{{{digits}}}", value):
        raise ValueError("Invalid hex field in cryo log")
    return "0x" + value


def audit(symbol, csv_path, first, last, cases):
    network, protocol, reserve = entry.ROUTES[symbol]
    if network not in ("ethereum", "hyperevm") or not 0 <= first <= last:
        raise ValueError("Expected an EVM reserve and inclusive block range")
    pool, chain = (onchain.AAVE_POOL, 1) if network == "ethereum" else (entry_hype.POOL, entry_hype.CHAIN_ID)
    raw = Path(csv_path).read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    columns = {"chain_id", "block_number", "log_index", "transaction_hash", "address", "topic0", "topic1", "topic2"}
    if not columns.issubset(reader.fieldnames or []):
        raise ValueError("Missing required cryo logs columns")
    logs = {}
    duplicates = other = rows = 0
    for row in reader:
        rows += 1
        block, index = int(row["block_number"]), int(row["log_index"])
        if int(row["chain_id"]) != chain or not first <= block <= last or index < 0:
            raise ValueError("Log outside declared chain or block window")
        key = (block, index)
        signature = tuple((row[k] or "").lower() for k in ("transaction_hash", "address", "topic0", "topic1", "topic2"))
        if key in logs:
            if logs[key] != signature:
                raise ValueError("Conflicting logs at the same block and log index")
            duplicates += 1
            continue
        logs[key] = signature

    links = {(str(c["tx_hash"]).lower(), str(c["account"]).lower(), int(c["block"]))
             for c in cases if (c.get("network"), c.get("protocol"), c.get("asset_contract", "").lower())
             == (network, protocol, reserve)}
    excluded = Counter()
    selected = []
    accounts = set()
    for (block, index), (tx, address, kind, token, owner) in sorted(logs.items(), reverse=True):
        if hex_field(address, 40) != pool or not kind or hex_field(kind, 64) not in onchain.EVENTS:
            other += 1
            continue
        token, owner = hex_field(token, 64), hex_field(owner, 64)
        if any(word[2:26] != "0" * 24 for word in (owner, token)):
            raise ValueError("Malformed indexed lending address")
        account, tx = "0x" + owner[-40:], hex_field(tx, 64)
        if token[-40:] != reserve[2:]:
            excluded["other_reserve"] += 1
        elif int(account, 16) == 0:
            excluded["zero_account"] += 1
        elif account in accounts:
            excluded["repeat_account"] += 1
        elif len(selected) == entry.SIZE:
            excluded["cohort_limit"] += 1
        else:
            accounts.add(account)
            selected.append({"block": block, "log_index": index, "account": account, "tx_hash": tx,
                             "linked": (tx, account, block) in links})
    return {"symbol": symbol, "chain_id": chain, "pool": pool, "reserve": reserve,
            "first_block": first, "last_block": last, "csv_sha256": hashlib.sha256(raw).hexdigest(),
            "input_rows": rows, "duplicate_rows": duplicates, "other_logs": other,
            "found": len(logs) - other, "excluded": sum(excluded.values()), "exclusion_reasons": dict(excluded),
            "selected": len(selected), "linked": sum(c["linked"] for c in selected), "cases": selected}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", choices=("ETH", "AAVE", "UNI", "HYPE"))
    parser.add_argument("csv", type=Path)
    parser.add_argument("first_block", type=int)
    parser.add_argument("last_block", type=int)
    parser.add_argument("lending", type=Path, help="Pilot observations/SYMBOL/lending.json")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    observation = json.loads(args.lending.read_text(encoding="utf-8-sig"))
    if observation["status"] != "ok":
        parser.error("Lending discovery did not complete")
    result = audit(args.symbol, args.csv, args.first_block, args.last_block, observation["data"]["cases"])
    immutable(args.output, canonical(result) + "\n")
    print({key: result[key] for key in ("found", "excluded", "selected", "linked")})
