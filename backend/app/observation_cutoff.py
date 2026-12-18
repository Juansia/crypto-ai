"""Point-in-time gates for research packets and interactive paper-entry evidence."""
from datetime import time, timedelta
from email.utils import parsedate_to_datetime
import re

from . import entry
from .stage_c_evidence import digest


class CutoffError(ValueError):
    """An observation cannot be used for the declared decision time."""


def instant(value, name):
    # datetime.fromisoformat truncates fractional seconds beyond microseconds.
    # Never round a later instant down to the exact deadline.
    if isinstance(value, str) and re.search(r"[.,]\d{6}\d*[1-9]", value):
        raise CutoffError(f"Unsupported sub-microsecond precision for {name}")
    try:
        return entry.timestamp(value)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise CutoffError(f"Missing or invalid timestamp for {name} (UTC offset required)") from exc


def scheduled_cutoff(value):
    cutoff = instant(value, "cutoff")
    if cutoff.weekday() not in (1, 4) or cutoff.time() != time(8):
        raise CutoffError("Study cutoff must be Tuesday or Friday at exactly 08:00 UTC")
    return cutoff


def by_cutoff(value, cutoff, name, *, required=False):
    # Unknown source time stays unknown. A capture receipt is a separate upper
    # bound on availability, not an imputed source time.
    if not required and value in (None, "", "unknown"):
        return
    stamp = instant(value, name)
    if stamp > cutoff:
        raise CutoffError(f"{name} at {stamp.isoformat()} is later than cutoff {cutoff.isoformat()}")
    return stamp


def replay_completion(trace):
    """Older reports could copy an operator-supplied time into saved_at_utc."""
    if "completed_at_utc" not in trace and "receipt_hash" not in trace:
        return None
    body = {k: v for k, v in trace.items() if k != "receipt_hash"}
    if trace.get("receipt_hash") != digest(body) or trace.get("saved_at_utc") != trace.get("completed_at_utc"):
        raise CutoffError("Invalid reconstruction receipt")
    return instant(trace.get("completed_at_utc"), "replay.completed_at_utc")


def capture_times(records, cutoff):
    """Require complete evidence by the deadline, without a clock-skew grace period."""
    ends = {}
    for name in ("snapshot", "lending", "wallets"):
        record = records[name]
        end = by_cutoff(record.get("ended"), cutoff, name + ".ended", required=True)
        if record.get("started") is not None and instant(record["started"], name + ".started") > end:
            raise CutoffError(f"{name} ends before it started")
        ends[name] = end.isoformat()
    return ends


_WALLET_TIMES = ("as_of", "chain_time", "checked_at", "read_time", "retrieval_time",
                 "available_at", "source_timestamp", "observed_at")


def _wallet_stamps(row):
    for field in _WALLET_TIMES:
        yield field, row.get(field)
    observation = row.get("observation") or {}
    for field in ("timestamp", *_WALLET_TIMES):
        yield "observation." + field, observation.get(field)


def check_wallets(wallets, cutoff):
    for i, wallet in enumerate(wallets):
        for key, value in _wallet_stamps(wallet):
            by_cutoff(value, cutoff, f"wallets[{i}].{key}")


def wallets_at_cutoff(wallets, cutoff):
    """Re-evaluate the original chain observations as of the decision, never the replay clock."""
    cutoff = instant(cutoff, "wallet cutoff")
    oldest = cutoff - timedelta(seconds=entry.MAX_CHAIN_AGE)
    checked = []
    for row in wallets:
        item = dict(row)
        try:
            times = {key: instant(value, key) for key, value in _wallet_stamps(row)
                     if value not in (None, "", "unknown")}
            chain = times.get("chain_time")
            if any(t > cutoff for t in times.values()):
                status = "late"
            elif chain is None:
                status = "missing" if row.get("usable") is True else "unavailable"
            elif any(t < oldest for k, t in times.items()
                     if k.split(".")[-1] not in {"checked_at", "available_at", "retrieval_time"}):
                status = "expired"
            else:
                status = "available" if row.get("usable") is True else "unavailable"
            if chain is not None:
                item["chain_age_seconds"] = (cutoff - chain).total_seconds()
        except CutoffError:
            status = "missing"
        item.update(cutoff_status=status, cutoff_at=cutoff.isoformat(), max_chain_age_seconds=entry.MAX_CHAIN_AGE)
        if status != "available":
            item["usable"] = False
            if row.get("usable") is True:
                item.update(debt_free=False, level="unknown", details=f"Chain observation {status} at decision time.")
        checked.append(item)
    return checked


def check_market(snapshot, cutoff):
    by_cutoff(snapshot.get("as_of"), cutoff, "market.as_of", required=True)
    stage = snapshot.get("stage_a", {})
    for key in ("market_as_of", "utc_timestamp"):
        by_cutoff(stage.get(key), cutoff, "stage_a." + key)
    for path, item in stage.get("field_manifest", {}).items():
        for key in ("source_timestamp", "retrieval_time", "available_at", "decision_cutoff"):
            by_cutoff(item.get(key), cutoff, f"{path}.{key}")
    # Check original timestamps too. Rebuilding the manifest can lose metadata.
    for group in ("market", "zones", "eth_prediction"):
        for key in ("observed_at", "source_timestamp", "retrieval_time", "available_at"):
            by_cutoff((snapshot.get(group) or {}).get(key), cutoff, group + "." + key)
    for i, row in enumerate(snapshot.get("headlines", [])):
        stamp = row.get("published")
        if stamp not in (None, "", "unknown"):
            try:
                stamp = parsedate_to_datetime(stamp)
            except (TypeError, ValueError, OverflowError):
                pass  # Also accept ISO-8601.
            by_cutoff(stamp, cutoff, f"headlines[{i}].published")
    kalshi = snapshot.get("kalshi") or {}
    rows = dict(kalshi.get("fields", {}))
    rows["hyperliquid"] = kalshi.get("funding_comparison", {}).get("hyperliquid") or {}
    for key, row in rows.items():
        for field in ("observed_at", "available_at"):
            by_cutoff(row.get(field), cutoff, f"kalshi.fields.{key}.{field}")


_STUDY_FIELDS = frozenset({
    "symbol", "name", "as_of", "market", "technical", "tokenomics", "defi", "perp",
    "sentiment", "headlines", "headlines_status", "chart", "zones", "stage_a",
    "kalshi", "eth_prediction", "lending",
})
_HELD_OUT = frozenset({
    "review_label", "review_final", "reviewer_id", "reviewer_labels", "reference_verdict",
    "adjudication", "verdict", "trade_decision", "outcome", "outcomes", "realized_return",
    "forward_return", "future_return", "exit_price", "exit_time", "pnl",
})


def _check_study_fields(value, path, cutoff):
    if isinstance(value, list):
        for i, item in enumerate(value):
            _check_study_fields(item, f"{path}[{i}]", cutoff)
    elif isinstance(value, dict):
        for key, item in value.items():
            name = f"{path}.{key}"
            if key.casefold() in _HELD_OUT:
                raise CutoffError(f"Held-out evidence in study input: {name}")
            if key in ("source_timestamp", "retrieval_time", "available_at", "observed_at"):
                by_cutoff(item, cutoff, name)
            _check_study_fields(item, name, cutoff)


def check_snapshot(snapshot, *, scheduled=False):
    """Recheck fused inputs at both review creation and prediction, including imports."""
    stage = snapshot["stage_a"]
    window = stage.get("observation_window")
    cutoff = instant(snapshot.get("as_of"), "as_of")
    unexpected = snapshot.keys() - _STUDY_FIELDS
    if unexpected:
        raise CutoffError(f"Unknown study fields: {sorted(unexpected)}")
    for key, value in snapshot.items():
        if key not in {"stage_a", "chart"}:  # Excluded from the reviewer and model views.
            _check_study_fields(value, key, cutoff)
    if scheduled:
        scheduled_cutoff(cutoff)
        if (not window or window.get("scheduled") is not True or
                not re.fullmatch("[0-9a-f]{64}", str(window.get("input_hash")))):
            raise CutoffError("Scheduled studies require a predeclared observation window, input hash and receipts")
    if window is not None:
        if instant(window.get("cutoff"), "observation_window.cutoff") != cutoff:
            raise CutoffError("Snapshot as_of differs from the declared cutoff")
        for key in ("snapshot", "lending", "wallets"):
            by_cutoff(window.get("received_at", {}).get(key), cutoff, key + ".ended", required=True)
    check_market(snapshot, cutoff)
    chain = stage["lending_sources"]
    if chain["counts"] != snapshot["lending"]:
        raise ValueError("Inconsistent lending evidence")
    sources = chain["sources"]
    if (scheduled or window is not None) and len(sources) != snapshot["lending"]["linked_cases"]:
        raise CutoffError("Missing linked lending source records")
    if scheduled or window is not None:
        if sum(s.get("wallet_level") is not None for s in sources) != chain["counts"]["usable_wallets"]:
            raise CutoffError("Usable wallet count does not match the linked readings")
    for i, source in enumerate(sources):
        by_cutoff(source.get("event_time"), cutoff, f"lending[{i}].event_time", required=True)
        for key, value in _wallet_stamps(source):
            by_cutoff(value, cutoff, f"lending[{i}].{key}")
        if source.get("wallet_level") is not None:
            read = instant(source.get("read_time"), f"lending[{i}].read_time")
            if cutoff - read > timedelta(seconds=entry.MAX_CHAIN_AGE):
                raise CutoffError(f"Expired lending[{i}].read_time at decision cutoff")
    return cutoff
