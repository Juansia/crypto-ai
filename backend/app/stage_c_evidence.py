"""Versioned historical evidence. Legacy flags remain available to the pilot policy."""
import hashlib
import json
import os
import tempfile
from pathlib import Path


SCHEMA = "stage_c_v1"
BOOK = "intent_risk_v1"
SOURCES = {
    "ethereum": "https://github.com/aave-dao/aave-address-book/tree/abbbf4a4046af0881317bf1fcaeb31b1722f5c91",
    "hyperevm": "https://github.com/hyperlendx/hyperlend-core/tree/b569c270b948b80a8ba09591ce7bdb15be887a74",
    "solana": "https://github.com/Kamino-Finance/klend-sdk/tree/6a26d6f1b5afb29953ffd139ee8c0c4ca5f26ce6",
}
POOL_ABI = "https://github.com/aave-dao/aave-v3-origin/tree/8305565ae342f1773c42cd2e4593f175fe5968a0"


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def immutable(path, content):
    """Publish complete files once, accepting byte-identical retries."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = tmp.name
        tmp.write(data)
    try:
        try:
            if os.name == 'nt':
                os.rename(name, path)  # Windows rename fails if the destination already exists.
            else:
                os.link(name, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError(f"Different frozen content already exists at {path}")
    finally:
        Path(name).unlink(missing_ok=True)


def provenance(case, trace=None, reason=None):
    network = case["network"]
    old = case.get("evidence") or {}
    position = case.get("pre_state") or old.get("pre_state") or {}
    if case.get("archival_prestate"):
        position = case["archival_prestate"]["position"]
    if trace:
        position = trace["before"]
    available = position.get("collateral_usd") is not None and position.get("debt_usd") is not None
    status = "exact" if trace else "inexact" if available else "missing"
    return {"schema_version": SCHEMA, "network": network, "protocol": case["protocol"],
            "contract_or_mint": case["asset_contract"], "address_book_ref_or_commit": SOURCES[network],
            "abi_ref": POOL_ABI if network == "ethereum" else SOURCES[network],
            "account": case["account"], "tx_hash_or_signature": case["tx_hash"],
            "block_height_or_slot": case.get("slot", case.get("block")), "event_time": case["event_time"],
            "tx_index": trace["tx_index"] if trace else case.get("pre_state_tx_index"),
            "block_hash": trace["block_id"] if trace else None,
            "finality_or_receipt_verified": bool(trace), "post_tx_receipt_delta_match": bool(trace),
            "pre_tx_collateral": position.get("collateral_usd"), "pre_tx_debt": position.get("debt_usd"),
            "valuation_unit": "USD", "pre_tx_health_or_ltv": position.get("health_factor"),
            "state_status": status, "failure_reason": None if trace else reason or case.get("pre_state_error")
            or old.get("pre_state_error") or ("Finalized ordered obligation, reserve and oracle history unavailable"
            if network == "solana" else "Transaction-boundary receipt delta unverified"),
            "trace": trace}


def packet(case):
    nested = case.get("evidence") or {}
    audit = case.get("provenance") or provenance(case)
    fields = ("action", "kind", "platform", "token", "asset_contract", "raw", "amount", "account",
              "obligation", "reserve", "tx_hash", "tx", "t", "log", "block", "event_time",
              "outer_instruction_index", "inner_instruction_index", "instruction_amount_raw")
    def events(rows):
        if rows is None:
            return None
        return [events(row) if isinstance(row, list) else {k: row[k] for k in fields if k in row} for row in rows]
    target = events(case.get("target", case.get("target_events", nested.get("target"))))
    history = events(case.get("history", case.get("prior_events", nested.get("history"))))
    citations = distress_citations(audit)
    return {"schema_version": SCHEMA, "codebook_version": BOOK, "id": case["case_id"],
            "event_time": case["event_time"], "account": case["account"], "tx_hash": case["tx_hash"],
            "network": case["network"], "protocol": case["protocol"], "target": target,
            "prior_activity": history, "history_status": case.get("history_status", nested.get("history_complete")),
            "provenance": audit, "distress_citations": citations}


def distress_citations(audit):
    citations = []
    if audit["state_status"] == "exact" and audit.get("pre_tx_debt") and audit.get("pre_tx_health_or_ltv") is not None:
        boundary = (audit.get("trace") or {}).get("before_boundary")
        if (boundary == "below_threshold" if boundary else audit["pre_tx_health_or_ltv"] < 1):
            citations.append("pre_tx_health_below_liquidation_boundary")
    for event in (audit.get("trace") or {}).get("liquidations", []):
        citations.append(f"liquidation_log_{event}")
    return citations
