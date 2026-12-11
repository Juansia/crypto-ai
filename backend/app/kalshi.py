"""Read normalized, permissioned perpetual research exports. No exchange client."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from decimal import Decimal
from pathlib import Path
import re

TICKERS = {s: f"KX{s}PERP" for s in ("ETH", "SOL", "HYPE", "AAVE", "UNI")}
# Fixed pilot freshness limits, in minutes. Rates also require a settled window.
FIELDS = {"bid_ask_spread": ("USD/base", 5), "open_interest_usd": ("USD", 60),
          "volume_24h_usd": ("USD", 60), "settled_funding_rate": ("percent/window", 1440)}
CITATION = re.compile(r"\[kalshi\.([^@\]\s]+)@([^\]\s]+)\]")


def instant(value):
    if not isinstance(value, str):
        raise ValueError("Timestamp requires an ISO 8601 string")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("Timestamp requires an offset")
    return dt.astimezone(timezone.utc)


def read_export(path, *, synthetic=False):
    raw = Path(path).read_bytes()
    export = json.loads(raw, parse_float=Decimal)
    export["export_sha256"] = sha256(raw).hexdigest()
    if synthetic and export.get("kind") == "synthetic":
        return export
    rights = export.get("permission", {})
    if (export.get("kind") != "approved_research" or not rights.get("reference")
            or any(rights.get(k) is not True for k in ("storage", "model_inference"))):
        raise ValueError("An approved research export and permission reference are required")
    return export


def field_at(rows, ticker, field, cutoff, *, interval=None, venue="Kalshi"):
    unit, minutes = FIELDS[field]
    result = dict(ticker=ticker, field=field, unit=unit, source=venue, observed_at=None,
                  available_at=None, status="missing", measurement_status="missing_row", value=None)
    candidates = []
    for row in rows:
        if row["ticker"] != ticker or row["field"] != field:
            continue
        observed, available = (instant(row[k]) for k in ("observed_at", "available_at"))
        if not observed <= available < cutoff:
            continue
        if row["unit"] != unit or not row["source"] or type(row["value"]) not in (float, int, Decimal):
            raise ValueError(f"Invalid metadata for {ticker} {field}")
        if not math.isfinite(row["value"]) or (field != "settled_funding_rate" and row["value"] < 0):
            raise ValueError(f"Invalid value for {ticker} {field}")
        window = {}
        recency = observed
        if field in ("settled_funding_rate", "volume_24h_usd"):
            start, end = (instant(row[k]) for k in ("window_start", "window_end"))
            if not start < end <= observed:
                continue
            if field == "volume_24h_usd" and end - start != timedelta(days=1):
                raise ValueError("Expected trailing 24h volume")
            if field == "settled_funding_rate" and row.get("rate_convention") != "positive_longs_pay":
                continue
            if field == "settled_funding_rate" and row.get("settled") is not True:
                continue
            window = dict(window_start=start.isoformat(), window_end=end.isoformat())
            if interval is not None and window != interval:
                continue
            recency = end
        candidates.append(((recency, observed, available), row, window))
    if candidates:
        (recency, observed, available), row, window = max(candidates, key=lambda c: c[0])
        for key, other, other_window in candidates:
            if key == (recency, observed, available) and (
                other_window != window or other["source"] != row["source"]
                or str(other["value"]) != str(row["value"])
            ):
                raise ValueError(f"Conflicting observations for {ticker} {field}")
        fresh = cutoff - recency <= timedelta(minutes=minutes)
        result.update(**window, source=row["source"], observed_at=observed.isoformat(),
                      available_at=available.isoformat(), status="available" if fresh else "stale",
                      measurement_status=("stale_quote" if not fresh else "measured_zero" if row["value"] == 0 else "measured"),
                      decimal_value=str(row["value"]) if fresh else None, value=float(row["value"]) if fresh else None)
        if field == "settled_funding_rate":
            result.update(settled=True, rate_convention=row["rate_convention"])
    return result


def block(export, symbol, as_of):
    cutoff = instant(as_of)
    ticker = TICKERS[symbol]
    fields = {k: field_at(export["rows"], ticker, k, cutoff) for k in FIELDS}
    rate = fields["settled_funding_rate"]
    interval = {k: rate.get(k) for k in ("window_start", "window_end")}
    hl = field_at(export.get("hyperliquid_rows", []), symbol, "settled_funding_rate", cutoff,
                  interval=interval, venue="Hyperliquid")
    aligned = (rate["status"] == hl["status"] == "available" and
               all(rate[k] == hl[k] for k in ("window_start", "window_end")))
    return {"kind": export["kind"], "ticker": ticker, "cutoff": cutoff.isoformat(), "fields": fields,
            "funding_comparison": {"status": "aligned", "hyperliquid": hl} if aligned else
            {"status": "unavailable", "reason": "No matching settled Hyperliquid interval"}}


def citations(text, evidence):
    fields = evidence.get("kalshi", {}).get("fields", {})
    return {m[0]: fields[m[1]] for m in CITATION.finditer(text)
            if m[1] in fields and fields[m[1]]["status"] == "available"
            and m[2] == fields[m[1]]["observed_at"]}

