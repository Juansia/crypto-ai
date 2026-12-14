"""Conservative checks for explicit factual statements in the full debate."""
import math
import re
from decimal import Decimal

FRAME = r"(?P<frame>daily|1d|1-day|4h|four[- ]hour|4-hour)"
SMA = r"SMA\s*[-(]?\s*(?:200|50|20)\)?|(?:200|50|20)[- ](?:day|period) (?:simple )?moving average"
RELATION = re.compile(
    rf"\b{FRAME}\s+(?:reference\s+)?(?:entry|close|price)\s+"
    rf"(?:is|was|sits|stands|closed|trades|remains|lies|is trading)\s+(?:currently\s+)?(?P<side>above|below|equal to|at)\s+"
    rf"(?:(?:its|the)\s+)?(?P<average>{SMA})(?!\w)", re.I)
LEVEL = re.compile(
    rf"\b{FRAME}\s+(?P<metric>reference entry|entry|stop[- ]loss|take[- ]profit|{SMA}|(?:ATR|RSI)(?:\(14\)|14)?)"
    r"(?!\w)\s*(?:(?:is|was|sits|stands|remains|trades|comes in|currently sits|is currently|reads)(?:\s+at)?|of|at|=|:)?\s*\$?(?P<num>[+−-]?\d[\d,]*(?:\.\d+)?)"
    r"(?P<scale>[kKmMbB]\b)?(?P<pct>\s*%)?", re.I)
CHANGE = re.compile(
    r"\b(?:(?:24h|24[- ]hour)\s+(?:price\s+)?(?:change\s*)?|(?:price\s+)?change\s+(?=rose|gained|fell|dropped))"
    r"(?:(?P<verb>rose|gained|fell|dropped)(?:\s+by)?|is|was|of|:|=)?"
    r"\s*(?P<sign>[+−-]?)(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>%|percent\b|bps\b|basis points?\b)", re.I)
CONDITIONAL = re.compile(r"\b(if|unless|when|assuming|suppose|whether)\b[^,.!?;]*$", re.I)


def matches(value, number, scale=1):
    """Allow rounding at the displayed precision, never a sign reversal."""
    raw = Decimal(str(value)) / scale
    shown = Decimal(number.replace(",", "").replace("−", "-"))
    step = Decimal(1).scaleb(shown.as_tuple().exponent)
    return raw.is_signed() == shown.is_signed() and abs(raw - shown) <= step / 2


def issues(sentence, fields, cited):
    for rule in (RELATION, LEVEL, CHANGE):
        for m in rule.finditer(sentence):
            if rule is CHANGE and re.search(r"\b(?:\d+[hdw]|weekly|monthly|annual)\s+$", sentence[:m.start()], re.I):
                continue
            if CONDITIONAL.search(sentence[:m.start()]):
                continue
            if rule is CHANGE:
                paths = ["market.change_24h_pct"]
            else:
                frame = "1d" if m["frame"].lower() in ("daily", "1d", "1-day") else "4h"
                base = f"technical.{frame}."
                if rule is RELATION:
                    period = re.search(r"\d+", m["average"])[0]
                    paths = [base + "entry", base + "sma_" + period]
                else:
                    metric = m["metric"].lower()
                    key = next((k for word, k in (("entry", "entry"), ("stop", "stop_loss"),
                               ("profit", "take_profit"), ("atr", "atr_14"), ("rsi", "rsi_14"))
                                if word in metric), None)
                    if key is None:
                        key = "sma_" + re.search(r"\d+", metric)[0]
                    paths = [base + key]
            if any(p not in cited or type(fields.get(p)) not in (int, float)
                   or not math.isfinite(fields[p]) for p in paths):
                yield "Missing matching citation for " + ", ".join(paths)
                continue
            value = fields[paths[0]]
            if rule is RELATION:
                mean = fields[paths[1]]
                expected = "above" if value > mean else "below" if value < mean else "equal to"
                side = m["side"].lower()
                if ("equal to" if side == "at" else side) != expected:
                    yield "Incorrect moving-average comparison for " + frame
            elif rule is LEVEL:
                scale = {"": 1, "k": 1000, "m": 10**6, "b": 10**9}[(m["scale"] or "").lower()]
                if m["pct"] or not matches(value, m["num"], scale):
                    yield "Wrong level or unit for " + paths[0]
            else:
                verb = (m["verb"] or "").lower()
                down = verb in ("fell", "dropped")
                minus = m["sign"] in ("-", "−")
                if verb and m["sign"] and down != minus:
                    yield "Conflicting price direction and sign"
                signed = ("-" if down or minus else "") + m["num"]
                if m["unit"].lower().startswith("b") or not matches(value, signed):
                    yield "Wrong sign, scale or unit for the 24-hour change"


def screen(text, fields, cited):
    reasons = []
    pieces = re.split(r"((?<=[.!?])\s+|\n+)", text)
    for i in range(0, len(pieces), 2):
        found = list(issues(pieces[i], fields, cited))
        if found:
            reasons.extend(found)
            pieces[i] = "[unverified]"
    return "".join(pieces), reasons
