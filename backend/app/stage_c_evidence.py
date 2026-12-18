"""Versioned historical evidence. Legacy flags remain available to the pilot policy."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


SCHEMA = "stage_c_v1"
WITNESS_VERSION = "reserve_movements_v1"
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


def _atomic(value, *, signed=False):
    if not isinstance(value, str) or not re.fullmatch(r"-?[1-9][0-9]*" if signed else r"0|[1-9][0-9]*", value):
        raise ValueError("Invalid atomic amount")
    number = int(value)
    if abs(number) >= 2**256:
        raise ValueError("Amount outside uint256 range")
    return number


def _address(value):
    if not isinstance(value, str) or not re.fullmatch("0x[0-9a-fA-F]{40}", value):
        raise ValueError("Invalid EVM address")
    return value.lower()


def _witness_check(audit, witness):
    owner = _address(witness["owner"])
    account = _address(audit["account"])
    if (not int(owner, 16) or not int(account, 16) or
            _address(witness["contract"]) != _address(audit["contract_or_mint"])):
        return "inconsistent"
    change = _atomic(witness["receipt_delta_in_base_units"], signed=True)
    if _atomic(witness["after_atomic"]) - _atomic(witness["before_atomic"]) != change:
        return "inconsistent"
    if not any(k in witness for k in ("version", "participants", "movements", "scope")):
        # Older receipts have amounts but no underlying transfer list.
        return "legacy_account" if owner == account else "legacy_other_address"
    if witness["version"] != WITNESS_VERSION or not isinstance(witness["participants"], list):
        return "inconsistent"
    participants = {_address(a) for a in witness["participants"]}
    events = audit["trace"]["source_events"]
    if not isinstance(events, list) or not events:
        return "inconsistent"
    event_participants = {account}
    last_pool_log = -1
    for event in events:
        index = event["log_index"]
        if type(index) is not int or index <= last_pool_log:
            return "inconsistent"
        last_pool_log = index
        if "participant" in event:
            event_participants.add(_address(event["participant"]))
    if participants != event_participants or any(not int(a, 16) for a in participants):
        return "inconsistent"
    participant = owner in participants
    scope = "lending_account" if owner == account else "other_participant" if participant else "direct_counterparty"
    if witness["scope"] != scope or witness["role"] != ("participant" if participant else "direct counterparty"):
        return "inconsistent"
    last_position, last_log, total = -1, -1, 0
    for movement in witness["movements"]:
        position, index = movement["receipt_position"], movement["log_index"]
        if type(position) is not int or position <= last_position:
            return "inconsistent"
        last_position = position
        if index is not None:
            if type(index) is not int or index <= last_log:
                return "inconsistent"
            last_log = index
        peer = _address(movement["peer"])
        if peer == owner or (not participant and peer not in participants):
            return "inconsistent"
        total += _atomic(movement["delta_atomic"], signed=True)
    return scope if total == change else "inconsistent"


def witness_check(audit):
    """Reconcile saved movements with the independent balance delta. Never infer shared control."""
    if audit.get("network") == "solana":
        matched = audit.get("vault_transfers_match")
        return "vault_matched" if matched is True else "vault_mismatch" if matched is False else "vault_unknown"
    try:
        trace = audit.get("trace") or {}
        if "stage_c_trace" not in trace:
            return "inconsistent" if "witness_version" in audit else "unrecorded"
        witness = trace["stage_c_trace"]
        if "witness_version" in audit and (audit["witness_version"] != WITNESS_VERSION
                                           or witness.get("version") != WITNESS_VERSION):
            return "inconsistent"
        return _witness_check(audit, witness)
    except (AttributeError, KeyError, ValueError, TypeError):
        return "inconsistent"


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
    result = {"schema_version": SCHEMA, "network": network, "protocol": case["protocol"],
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
    if trace and "stage_c_trace" in trace:
        if isinstance(trace["stage_c_trace"], dict) and "version" in trace["stage_c_trace"]:
            result["witness_version"] = WITNESS_VERSION
        if witness_check(result) == "inconsistent":
            raise ValueError("Inconsistent reserve balance evidence")
    return result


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
