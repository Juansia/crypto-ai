"""Conservative checks for explicit factual statements in the full debate."""
import math
import re
from decimal import Decimal

FRAME = r"(?P<frame>daily|1d|1-day|4h|four[- ]hour|4-hour)"
SMA = r"SMA\s*[-(]?\s*20\)?|20[- ](?:day|period) (?:simple )?moving average"
RELATION = re.compile(
    rf"\b{FRAME}\s+(?:reference\s+)?(?:entry|close|price)\s+"
    rf"(?:is|was|sits|stands|closed|trades)\s+(?P<side>above|below|equal to|at)\s+"
    rf"(?:(?:its|the)\s+)?(?:{SMA})(?!\w)", re.I)
LEVEL = re.compile(
    rf"\b{FRAME}\s+(?P<metric>reference entry|entry|stop[- ]loss|take[- ]profit|{SMA}|(?:ATR|RSI)(?:\(14\)|14)?)"
    r"(?!\w)\s*(?:is|was|of|at|=|:)?\s*\$?(?P<num>\d[\d,]*(?:\.\d+)?)"
    r"(?P<scale>[kKmMbB]\b)?(?P<pct>\s*%)?", re.I)
CHANGE = re.compile(
    r"\b(?:24h|24[- ]hour)\s+(?:price\s+)?(?:change\s*(?:is|was|of|:|=)?|(?P<verb>rose|gained|fell|dropped)(?: by)?)"
    r"\s*(?P<sign>[+−-]?)(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>%|percent\b|bps\b|basis points?\b)", re.I)
CONDITIONAL = re.compile(r"\b(if|unless|when|assuming|suppose|whether|should)\b[^.!?;]*$", re.I)


def matches(value, number, scale=1):
    """Allow rounding or truncation at the displayed precision, never a sign reversal."""
    raw = Decimal(str(value)) / scale
    shown = Decimal(number.replace(",", ""))
    step = Decimal(1).scaleb(shown.as_tuple().exponent)
    return abs(raw - shown) <= step / 2 or int(raw / step) == int(shown / step)


def issue(sentence, fields, cited):
    for rule in (RELATION, LEVEL, CHANGE):
        for m in rule.finditer(sentence):
            if CONDITIONAL.search(sentence[:m.start()]):
                continue
            if rule is CHANGE:
                paths = ["market.change_24h_pct"]
            else:
                frame = "1d" if m["frame"].lower() in ("daily", "1d", "1-day") else "4h"
                base = f"technical.{frame}."
                if rule is RELATION:
                    paths = [base + "entry", base + "sma_20"]
                else:
                    metric = m["metric"].lower()
                    key = next((k for word, k in (("entry", "entry"), ("stop", "stop_loss"),
                               ("profit", "take_profit"), ("atr", "atr_14"), ("rsi", "rsi_14"))
                                if word in metric), "sma_20")
                    paths = [base + key]
            if any(p not in cited or type(fields.get(p)) not in (int, float)
                   or not math.isfinite(fields[p]) for p in paths):
                return "Missing matching citation for " + ", ".join(paths)
            value = fields[paths[0]]
            if rule is RELATION:
                mean = fields[paths[1]]
                expected = "above" if value > mean else "below" if value < mean else "equal to"
                side = m["side"].lower()
                if ("equal to" if side == "at" else side) != expected:
                    return "Incorrect moving-average comparison for " + frame
            elif rule is LEVEL:
                scale = {"": 1, "k": 1000, "m": 10**6, "b": 10**9}[(m["scale"] or "").lower()]
                if m["pct"] or not matches(value, m["num"], scale):
                    return "Wrong level or unit for " + paths[0]
            else:
                verb = (m["verb"] or "").lower()
                down = verb in ("fell", "dropped")
                minus = m["sign"] in ("-", "−")
                if verb and m["sign"] and down != minus:
                    return "Conflicting price direction and sign"
                signed = ("-" if down or minus else "") + m["num"]
                if m["unit"].lower().startswith("b") or not matches(value, signed):
                    return "Wrong sign, scale or unit for the 24-hour change"
    return None


def screen(text, fields, cited):
    reasons = []
    pieces = re.split(r"((?<=[.!?])\s+|\n+)", text)
    for i in range(0, len(pieces), 2):
        reason = issue(pieces[i], fields, cited)
        if reason:
            reasons.append(reason)
            pieces[i] = "[unverified]"
    return "".join(pieces), list(dict.fromkeys(reasons))
