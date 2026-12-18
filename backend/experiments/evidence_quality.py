"""Describe frozen acquisition attempts, including failures and excluded observations."""
from collections import Counter
from pathlib import Path

from app import entry, observation_cutoff as timing
from app.stage_a_artifacts import digest, leaves
from .stage_c_policy_replay import load

# The same planned fields are checked even when a request failed or omitted a key.
FIELDS = ("market.price", "perp.funding_1h_pct", "perp.funding_apr_pct") + tuple(
    f"technical.{frame}.{name}" for frame in ("1d", "4h")
    for name in ("entry", "sma_20", "sma_50", "sma_200", "atr_14", "atr_pct")
)
RECORDS = ("snapshot", "lending", "wallets")


def at_deadline(value, cutoff):
    if value in (None, "", "unknown"):
        return "unknown"
    try:
        when = timing.instant(value, "field")
    except timing.CutoffError:
        return "invalid"
    if cutoff is None:
        return "no_cutoff"
    return "by_cutoff" if when <= cutoff else "future"


def inspect_fields(snapshot, *, cutoff):
    """Retain the original manifest. Never replace an absent timestamp with a receipt."""
    manifest = (snapshot.get("stage_a") or {}).get("field_manifest", {})
    values = dict(leaves({k: v for k, v in snapshot.items() if k not in ("stage_a", "chart_cache")}))
    states = {}
    for path in sorted(set(FIELDS) | set(values) | set(manifest)):
        field = manifest.get(path) or {}
        states[path] = {
            "present": values.get(path) is not None,
            "source": field.get("source", "unknown"), "unit": field.get("unit", "unknown"),
            "observation_interval": field.get("observation_interval", "unknown"),
            "source_timestamp": at_deadline(field.get("source_timestamp"), cutoff),
            "retrieval_time": at_deadline(field.get("retrieval_time"), cutoff),
            "available_at": at_deadline(field.get("available_at"), cutoff),
            "recorded": field,
        }
    return states


def _optional(path):
    return load(path) if path.is_file() else {}


def observations(pilot):
    """Yield one record per planned or captured asset, even if no component succeeded."""
    root = Path(pilot) / "observations"
    protocol = _optional(root.parent / "protocol.json")
    eligibility = _optional(root.parent / "eligibility.json")
    if isinstance(eligibility, list):
        matches = [r for r in eligibility if r["window"] == root.parent.name and
                   r["cutoff"] == protocol.get("cutoff")]
        if len(matches) > 1:
            raise ValueError("Ambiguous eligibility for the same window and cutoff")
        eligibility = matches[0] if matches else {}
    symbols = set(protocol.get("coins", [])) | {p.name for p in root.glob("*") if p.is_dir()}
    if not symbols or not symbols <= entry.ROUTES.keys():
        raise ValueError(f"No planned assets or unknown symbols in {pilot}")
    # The exploratory pilots used the protocol time only for event selection.
    design = protocol.get("design", "")
    legacy = "scheduled" not in protocol and (
        design.startswith("Exploratory feasibility pilot") or "last of its three observation end times" in design)
    for symbol in sorted(symbols):
        records = {k: _optional(root/symbol/(k+".json")) for k in RECORDS}
        cutoff = protocol.get("cutoff")
        if legacy:
            ends = [r.get("ended") for r in records.values()]
            cutoff = max(timing.instant(t, "receipt") for t in ends).isoformat() if all(ends) else None
        if protocol.get("scheduled"):
            cutoff = timing.scheduled_cutoff(cutoff)
        elif cutoff is not None:
            cutoff = timing.instant(cutoff, "cutoff")
        exclusion = eligibility.get("skipped", {}).get(symbol)
        yield dict(symbol=symbol, records=records, cutoff=cutoff, legacy=legacy,
                   scheduled=protocol.get("scheduled") is True,
                   selection_cutoff=protocol.get("cutoff"), retry_of=protocol.get("retry_of"),
                   eligibility=("excluded" if exclusion is not None else
                                "eligible" if symbol in eligibility.get("eligible", []) else "unrecorded"),
                   exclusion=exclusion)


def status(row):
    return row.get("status", "ok" if row.get("data") is not None else "missing")


def field_audit(attempt):
    records = attempt["records"]
    market = records["snapshot"]
    snapshot = market.get("data") or {}
    cutoff = attempt["cutoff"]
    return {
        "symbol": attempt["symbol"], "cutoff": cutoff.isoformat() if cutoff else None,
        "cutoff_basis": "legacy joint receipts" if attempt["legacy"] else "declared" if cutoff else "unknown",
        "scheduled": attempt["scheduled"],
        "deadline_eligible": (not attempt["legacy"] and cutoff is not None and attempt["eligibility"] == "eligible"),
        "event_selection_cutoff": attempt["selection_cutoff"], "retry_of": attempt["retry_of"],
        "eligibility": attempt["eligibility"], "exclusion": attempt["exclusion"],
        "capture": {k: dict(status=status(row), error=row.get("error"), started=row.get("started"),
                            ended=row.get("ended"), receipt=at_deadline(row.get("ended"), cutoff))
                    for k, row in records.items()},
        "input_hash": digest(records), "market_as_of": snapshot.get("as_of"),
        "market_as_of_status": at_deadline(snapshot.get("as_of"), cutoff),
        "fields": inspect_fields(snapshot, cutoff=cutoff),
    }


def _metrics(attempts):
    metrics = {}
    for key in FIELDS:
        rows = [a["fields"][key] for a in attempts]
        available = [r for r in rows if r["present"]]
        metrics[key] = {
            "expected": len(rows), "present": len(available), "absent": len(rows)-len(available),
            "source_timestamp": dict(Counter(r["source_timestamp"] for r in available)),
            "retrieval_time": dict(Counter(r["retrieval_time"] for r in available)),
            "available_at": dict(Counter(r["available_at"] for r in available)),
            "known_source_times": sum(r["source_timestamp"] in ("by_cutoff", "future", "no_cutoff") for r in available),
            "timely_retrieval": sum(r["retrieval_time"] == "by_cutoff" for r in available),
        }
    return metrics


def field_summary(attempts):
    """Use all attempts for planned indicators. Extra fields are descriptive only."""
    eligibility = Counter(a["eligibility"] for a in attempts)
    return dict(asset_attempts=len(attempts),
                deadline_eligible=sum(a["deadline_eligible"] for a in attempts),
                scheduled_eligible=sum(a["scheduled"] and a["deadline_eligible"] for a in attempts),
                legacy_attempts=sum(a["cutoff_basis"] == "legacy joint receipts" for a in attempts),
                market_status=dict(Counter(a["capture"]["snapshot"]["status"] for a in attempts)),
                eligibility=dict(eligibility), planned_fields=_metrics(attempts),
                by_eligibility={group: _metrics([a for a in attempts if a["eligibility"] == group])
                                for group in sorted(eligibility)})
