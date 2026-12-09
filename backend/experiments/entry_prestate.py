"""Attach a researcher's transaction-boundary archive evidence to a new, independently reviewable cohort."""
import argparse
import json
import math
from pathlib import Path

from app import entry
from app.stage_c_evidence import provenance


def attach(symbol, cohort, records):
    _, _, source = entry.saved_inputs(symbol, cohort)
    cases = {c["case_id"]: dict(c) for c in source["cases"]}
    seen = set()
    if not isinstance(records, list) or not records:
        raise ValueError("Supply a list of archival evidence records")
    for record in records:
        case_id = record["case_id"]
        case = cases.get(case_id)
        if case is None or case_id in seen:
            raise ValueError("Each record must identify a unique case in this frozen cohort")
        seen.add(case_id)
        for key in ("network", "protocol", "asset_contract", "account", "tx_hash"):
            if record.get(key) != case[key]:
                raise ValueError(f"{case_id}: {key} differs from the frozen case")
        if record.get("boundary") != "immediately_before_transaction":
            raise ValueError("Supply a transaction-boundary reconstruction")
        if (not isinstance(record.get("position"), dict) or not record["position"]
                or type(record.get("block_or_slot")) is not int or record["block_or_slot"] <= 0
                or type(record.get("transaction_index")) is not int or record["transaction_index"] < 0
                or not isinstance(record.get("source"), str) or not record["source"].strip()
                or not isinstance(record.get("method"), str) or not record["method"].strip()):
            raise ValueError("A position, block or slot, transaction index, source and reconstruction method are required")
        for field in ("collateral_usd", "debt_usd"):
            value = record["position"].get(field)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"The archived position requires a finite nonnegative {field}")
        block = case.get("slot", case.get("block_number", case.get("block")))
        if block is not None and int(block) != record["block_or_slot"]:
            raise ValueError("Block or slot differs from the frozen case")
        tx_index = case.get("transaction_index", case.get("tx_index", case.get("pre_state_tx_index")))
        if tx_index is None and isinstance(case.get("evidence"), dict):
            tx_index = case["evidence"].get("pre_state_tx_index")
        if tx_index is not None and int(tx_index) != record["transaction_index"]:
            raise ValueError("Transaction index differs from the frozen case")
        case["archival_prestate"] = record
        case["provenance"] = provenance(case, reason="Manual position supplied without independently verified transaction replay")
        case["pre_state_exact"] = True
        case["review_final"] = False
        case.pop("review_label", None)
    return entry.freeze(symbol, list(cases.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", choices=entry.ROUTES)
    parser.add_argument("cohort")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    token = attach(args.symbol, args.cohort, json.loads(args.file.read_text(encoding="utf-8")))
    print(f"Open /?entry={args.symbol}&cohort={token} to review the archived evidence.")
