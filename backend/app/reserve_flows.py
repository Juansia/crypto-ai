"""Direct ERC-20 movements at one lending address in one canonical receipt.

Keep the account separate from the address used to verify the replay cursor.
Use Ethereum ETL's transfer field names and exact decimal strings for uint256.
"""
from collections import Counter
import re

from .stage_c_evidence import _address, _atomic, digest

VERSION = "account_transfers_v1"
ZERO = "0x" + "0" * 40
POOL_FIELDS = {
    "supply": ("supplier", 2, 1), "borrow": ("initiator", 4, 1),
    "withdraw": ("recipient", 1, 0), "repay": ("repayer", 2, 0),
}


def pool_action(event, kind):
    """Decode an already linked Aave-compatible pool event. The named party may act for another account."""
    role, words, amount_index = POOL_FIELDS[kind]
    topics = event["topics"]
    data = event["data"].lower()
    if len(topics) != 4 or not re.fullmatch(f"0x[0-9a-f]{{{64 * words}}}", data):
        raise ValueError("Malformed linked pool event")
    participant = data[:66] if amount_index else topics[3].lower()
    if not re.fullmatch("0x0{24}[0-9a-f]{40}", participant) or not int(participant, 16):
        raise ValueError("Invalid pool participant")
    start = 2 + amount_index * 64
    result = dict(log_index=int(event["logIndex"], 16), action=kind, participant_role=role,
                  participant="0x" + participant[-40:], amount_atomic=str(int(data[start:start + 64], 16)))
    if kind == "repay":
        flag = int(data[66:], 16)
        if flag not in (0, 1):
            raise ValueError("Invalid repayment flag")
        result["used_atokens"] = bool(flag)
    return result


def _summary(account, transfers):
    amounts = Counter()
    peers = set()
    previous, last_log = -1, -1
    for item in transfers:
        i, log = item["receipt_position"], item["log_index"]
        if type(i) is not int or i <= previous:
            raise ValueError("Duplicate or unordered receipt positions")
        previous = i
        if log is not None:
            if type(log) is not int or log <= last_log:
                raise ValueError("Duplicate or unordered transfer indices")
            last_log = log
        sender, receiver = (_address(item[k]) for k in ("from_address", "to_address"))
        amount = _atomic(item["value"])
        if (not amount or sender == receiver or account not in (sender, receiver)
                or (sender, receiver) != (item["from_address"], item["to_address"])):
            raise ValueError("Expected a positive direct account transfer")
        incoming = account == receiver
        peer = sender if incoming else receiver
        direction = "in" if incoming else "out"
        if peer == ZERO:
            amounts["zero_address_" + direction] += amount
        else:
            peers.add(peer)
            amounts["gross_" + direction] += amount
    # No peer movements is different from a measured round trip with net zero.
    return dict(transfer_count=len(transfers), peer_count=len(peers),
                gross_in=str(amounts["gross_in"]) if peers else None,
                gross_out=str(amounts["gross_out"]) if peers else None,
                net=str(amounts["gross_in"] - amounts["gross_out"]) if peers else None,
                zero_address_in=str(amounts["zero_address_in"]), zero_address_out=str(amounts["zero_address_out"]))


def capture(case, receipt, actions, legs, wrapped, counts):
    """Snapshot account transfers before asking the provider for historical state."""
    account = _address(case["account"])
    if account == ZERO:
        raise ValueError("A lending account cannot be the zero address")
    transfers = []
    for leg in legs:
        signed = int(leg["delta_atomic"])
        sender, receiver = (leg["peer"], account) if signed > 0 else (account, leg["peer"])
        transfers.append(dict(receipt_position=leg["receipt_position"], log_index=leg["log_index"],
                              from_address=sender, to_address=receiver, value=str(abs(signed))))
    data = dict(version=VERSION, network=case["network"], account=account, unit="base units",
                token_address=_address(case["asset_contract"]), transaction_hash=case["tx_hash"].lower(),
                event_time=case.get("event_time"),
                block_number=case["block"], block_hash=receipt["blockHash"].lower(),
                transaction_index=int(receipt["transactionIndex"], 16),
                receipt_logs_hash=digest(receipt["logs"]), pool_events=actions,
                pool_log_indices=[a["log_index"] for a in actions],
                receipt_counts=counts, wrap_activity=wrapped, transfers=transfers, **_summary(account, transfers))
    return dict(data, flow_hash=digest(data))


def verify(flow, audit, case=None):
    """Recheck the saved evidence, including ties to any successful position replay."""
    if (flow["version"] != VERSION or flow.get("flow_hash") != digest(
            {k: v for k, v in flow.items() if k != "flow_hash"})):
        raise ValueError("Missing or changed reserve flow evidence")
    account = _address(audit["account"])
    if (account == ZERO or account != flow["account"] or flow["network"] != audit["network"]
            or flow["token_address"] != _address(audit["contract_or_mint"])
            or flow["transaction_hash"] != audit["tx_hash_or_signature"].lower()
            or flow["event_time"] != audit.get("event_time")
            or flow["block_number"] != audit["block_height_or_slot"]
            or not re.fullmatch("0x[0-9a-f]{64}", flow["transaction_hash"])
            or not re.fullmatch("0x[0-9a-f]{64}", flow["block_hash"])
            or not re.fullmatch("[0-9a-f]{64}", flow["receipt_logs_hash"])
            or any(type(flow[k]) is not int or flow[k] < 0 for k in ("block_number", "transaction_index"))):
        raise ValueError("Reserve flow belongs to a different case")
    for source in (audit, case or {}):
        if (any(source.get(k) is not None and source[k].lower() != flow["block_hash"]
                for k in ("block_id", "block_hash", "pre_state_block_hash"))
                or any(source.get(k) is not None and (type(source[k]) is not int or source[k] != flow["transaction_index"])
                       for k in ("tx_index", "transaction_index", "pre_state_tx_index"))):
            raise ValueError("Different transaction boundary in reserve flow and replay")
    totals = _summary(account, flow["transfers"])
    if (flow["unit"] != "base units" or type(flow["wrap_activity"]) is not bool
            or any(type(flow[k]) != type(v) or flow[k] != v for k, v in totals.items())
            or not flow["pool_log_indices"] or flow["pool_log_indices"] != sorted(set(flow["pool_log_indices"]))
            or any(type(i) is not int or i < 0 for i in flow["pool_log_indices"])
            or any(t["log_index"] in flow["pool_log_indices"] for t in flow["transfers"])
            or [e["log_index"] for e in flow["pool_events"]] != flow["pool_log_indices"]
            or set(flow["receipt_counts"]) != {"zero_value", "self_transfers", "positive_transfers"}
            or any(type(v) is not int or v < 0 for v in flow["receipt_counts"].values())
            or flow["receipt_counts"]["positive_transfers"] < len(flow["transfers"])):
        raise ValueError("Reserve movement totals or indices disagree")
    for event in flow["pool_events"]:
        kind = event["action"]
        if kind == "liquidated":
            role = "liquidator"
        elif kind in POOL_FIELDS:
            role = POOL_FIELDS[kind][0]
            _atomic(event["amount_atomic"])
        else:
            raise ValueError("Unknown pool action")
        if (event["participant_role"] != role or _address(event["participant"]) == ZERO
                or kind == "repay" and type(event.get("used_atokens")) is not bool):
            raise ValueError("Inconsistent pool event role or repayment flag")
    trace = audit.get("trace")
    if case is not None and "status" in case:
        if (bool(trace) != (case["status"] == "replayed") or bool(trace) != (audit["state_status"] == "exact")
                or case.get("event_time") != flow["event_time"]
                or trace and (case.get("source_events") != flow["pool_events"]
                              or case.get("stage_c_trace") != trace.get("stage_c_trace")
                              or audit.get("finality_or_receipt_verified") is not True
                              or audit.get("post_tx_receipt_delta_match") is not True)):
            raise ValueError("Inconsistent position status or replay evidence")
    if trace:
        if (trace["block_id"].lower() != flow["block_hash"] or trace["tx_index"] != flow["transaction_index"]
                or trace["source_events"] != flow["pool_events"]):
            raise ValueError("Reserve flow and position use different transaction boundaries")
        witness = trace["stage_c_trace"]
        if witness["owner"].lower() == account:
            legs = []
            for t in flow["transfers"]:
                incoming = t["to_address"] == account
                legs.append(dict(receipt_position=t["receipt_position"], log_index=t["log_index"],
                                 peer=t["from_address"] if incoming else t["to_address"],
                                 delta_atomic=t["value"] if incoming else "-" + t["value"]))
            if witness["movements"] != legs:
                raise ValueError("Account movements differ from the balance check")
        else:
            # The two ledgers must agree on their shared transfers, even if
            # either address also interacts with other parties in the receipt.
            owner = witness["owner"].lower()
            direct = [(t["receipt_position"], t["log_index"],
                       int(t["value"]) if t["to_address"] == owner else -int(t["value"]))
                      for t in flow["transfers"] if owner in (t["from_address"], t["to_address"])]
            shared = [(m["receipt_position"], m["log_index"], int(m["delta_atomic"]))
                      for m in witness["movements"] if m["peer"].lower() == account]
            if shared != direct:
                raise ValueError("Shared transfers differ from the balance check")
    return flow
