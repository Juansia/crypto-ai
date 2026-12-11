"""Numeric verification gate: every figure the LLM writes must be a known fact.

Rule: a number in the text passes only if it is a correct rounding or
truncation of some fact, at the precision it was written with. "$3,412" and
"$3.4K" both pass against a fact of 3412.54; "$3,400" and "$3,500" do not.

Facts are every numeric value in the facts payload, plus any figure quoted
inside its strings (so a number in a news headline can be repeated).

Conventions:
- Percentages are stored in percent units (45.3, not 0.453).
- An unsigned number is compared by magnitude ("fell 5.2%" matches -5.2).
  An explicit minus sign must match a negative fact.

Optional evidence binding also checks direct claims about RSI, Fear & Greed,
TVL, market cap and 24-hour price change against the corresponding fields.
Other wording still goes through the generic numeric check.
"""
from decimal import Decimal, ROUND_DOWN
import math
import re
from ..kalshi import CITATION, citations

REDACTED = "[unverified]"

# Periods and timeframes, not market figures: "24h", "7-day", "RSI(14)", "SMA50".
# A list of periods counts only when it ends with "and" or "or": "20, 50, and 200-day".
_STRUCTURAL = re.compile(
    r"\b(?:SMA|EMA|RSI|ATR|MACD)(?:-?\d+|\s?\(\d+(?:\s*,\s*\d+)*\))"
    r"|(?:(?<![\w.,$])(?:\d{1,3}-?,\s+)*\d{1,3}-?,?\s+(?:and|or)\s+)?"
    r"\b\d+[\s-]?(?:h|hr|hour|d|day|w|wk|week|mo|month|y|yr|year|period|candle)s?\b",
    re.IGNORECASE,
)
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)
_NUMBER = re.compile(
    r"(?P<neg>(?<![^\s(])[-−])?"   # a minus counts as a sign only after a space, "(" or line start
    r"(?<![\w.])(?<![A-Za-z]-)"         # skip "v3", "L2", "ERC-20"
    r"\$?(?P<num>\d[\d,]*(?:\.\d+)?)"
)
_SUFFIX = re.compile(r"\s?(thousand|million|billion|trillion|[KkMmBbT])\b")
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6,
          "b": 1e9, "billion": 1e9, "t": 1e12, "trillion": 1e12}


def _blank(match: re.Match) -> str:
    return " " * len(match.group(0))


_HYPHENS = str.maketrans({"‐": "-", "‑": "-"})  # some models write "SMA‑20" with a non-breaking hyphen

_FRAME = r"daily|1d|1-day|4h|(?:4|four)[ -]hours?"
_FRAME_BEFORE = rf"(?P<before>{_FRAME})(?:\s+(?:chart|timeframe))?\s*,?\s+"
_FRAME_AFTER = rf"(?:\s+(?:on|for)\s+(?:the\s+)?|\s*\()(?P<after>{_FRAME})\b"
_TRAILING_FRAME = re.compile(_FRAME_AFTER, re.I)
_BOUND_METRIC = re.compile(
    rf"\b(?:{_FRAME_BEFORE})?(?:the\s+)?"
    r"(?:(?P<rsi>RSI(?:\s*\(14\)|-14|14)?)|"
    r"(?P<mood>fear\s*(?:and|&)\s*greed(?:\s+index)?|fear reading)|"
    r"(?P<tvl>TVL|total value locked)|(?P<cap>market cap(?:italization)?)|"
    r"(?P<change>(?:24h|24[ -]hour) (?:price )?change))(?!\w)"
    rf"(?:{_FRAME_AFTER}(?:\s+(?:chart|timeframe))?\)?)?"
    r"\s*(?:(?:is|reads?|stands|sits|comes in|remains|of)\s+)?(?:at\s+)?"
    r"(?:(?:roughly|about|approximately|around)\s+)?[(=:]?\s*[+\-−]?\Z", re.I)
_UNIT_AFTER = re.compile(r"\s*(%|percent\b|bps\b|basis points?\b|dollars?\b|USD\b)", re.I)
_CONDITIONAL = re.compile(r"\b(?:if|unless|when|assuming|suppose)\b[^,;.!?\n]*$", re.I)
_DERIVED_METRIC = re.compile(r"(?:/|\bto|\bper|\b(?:change|growth|drop|increase|decline)\s+in)\s*$", re.I)
_FIELDS = {"mood": ("sentiment", "fear_greed"), "tvl": ("defi", "tvl"),
           "cap": ("market", "market_cap"), "change": ("market", "change_24h_pct")}


def _figures(text: str):
    """Yield (start, end, value, tolerance, negative) for each market figure in `text`."""
    plain = text.translate(_HYPHENS)  # one character for one, so offsets hold
    masked = _LIST_MARKER.sub(_blank, _STRUCTURAL.sub(_blank, plain))
    for match in _NUMBER.finditer(masked):
        digits = match.group("num").rstrip(",")
        end = match.start("num") + len(digits)
        suffix = _SUFFIX.match(masked, end)
        scale = _SCALE[suffix.group(1).lower()] if suffix else 1.0
        plain = digits.replace(",", "")
        decimals = len(plain.split(".")[1]) if "." in plain else 0
        tolerance = scale * 10 ** -decimals * (1 + 1e-9)  # one unit in the last written digit
        yield (match.start(), suffix.end() if suffix else end,
               float(plain) * scale, tolerance, bool(match.group("neg")))


def fact_values(facts) -> list[float]:
    """Every number in a nested facts payload, including figures inside its strings."""
    if isinstance(facts, bool) or facts is None:
        return []
    if isinstance(facts, (int, float)):
        return [float(facts)]
    if isinstance(facts, str):
        return [-value if negative else value for _, _, value, _, negative in _figures(facts)]
    if isinstance(facts, dict) and "kalshi" in facts:
        # Provenance timestamps and source IDs are not market figures.
        block = facts["kalshi"]
        fields = list(block["fields"].values())
        peer = block["funding_comparison"].get("hyperliquid")
        if peer:
            fields.append(peer)
        return (fact_values({k: v for k, v in facts.items() if k != "kalshi"}) +
                [row["value"] for row in fields if row["status"] == "available"])
    children = facts.values() if isinstance(facts, dict) else facts
    return [v for child in children for v in fact_values(child)]


def _grounded(stated: float, tolerance: float, negative: bool, values: list[float]) -> bool:
    """True when a figure from `_figures` is a correct rounding of some fact."""
    if negative:
        return any(v < 0 and abs(-v - stated) <= tolerance for v in values)
    return any(abs(abs(v) - stated) <= tolerance for v in values)


def _matches_cited_precision(stated, tolerance, negative, values):
    if not math.isfinite(stated) or not tolerance:
        return False
    step = Decimal(10) ** round(math.log10(tolerance))
    quoted = Decimal(str(stated)) / step
    for value in values:
        if negative and value >= 0:
            continue
        magnitude = Decimal(str(abs(value))) / step
        if abs(magnitude - quoted) <= Decimal("0.5") or magnitude.to_integral_value(rounding=ROUND_DOWN) == quoted:
            return True
    return False


def _bound_match(text, start, end, stated, tolerance, negative, evidence):
    """Return None when a figure is outside the explicit metric/value grammar."""
    prefix = text[:start].translate(_HYPHENS)
    match = _BOUND_METRIC.search(prefix)
    if not match or _CONDITIONAL.search(prefix[:match.start()]) or _DERIVED_METRIC.search(prefix[:match.start()]):
        return None
    metric = next(key for key in ("rsi", *_FIELDS) if match[key])
    if metric == "rsi":
        trailing = _TRAILING_FRAME.match(text[end:].translate(_HYPHENS))
        frames = [f for f in (match["before"], match["after"], trailing and trailing["after"]) if f]
        scoped = {"1d" if f.lower() in {"daily", "1d", "1-day"} else "4h" for f in frames}
        if len(scoped) > 1:
            return None
        expected = [evidence.get("technical", {}).get(f, {}).get("rsi_14") for f in scoped or ("1d", "4h")]
    else:
        section, field = _FIELDS[metric]
        expected = [evidence.get(section, {}).get(field)]

    # A quoted index is in index points; a 24h change is in percent units.
    unit = _UNIT_AFTER.match(text[end:])
    dollar_metric = metric in ("tvl", "cap")
    allowed = {"dollar", "dollars", "usd"} if dollar_metric else {"%", "percent"} if metric == "change" else set()
    if (unit and unit[1].lower() not in allowed) or ("$" in text[start:end] and not dollar_metric):
        return False
    if negative or prefix.endswith(("-", "−")):
        stated = -stated
    # A source value may be rounded or truncated at the quoted precision.
    # In particular an integer index score must match exactly at integer precision.
    if not math.isfinite(stated) or tolerance == 0:
        return False
    unit_size = Decimal(10) ** round(math.log10(tolerance))
    units = Decimal(str(stated)) / unit_size
    for value in expected:
        if type(value) in (int, float) and math.isfinite(value):
            raw = Decimal(str(value)) / unit_size
            if abs(raw - units) <= Decimal("0.5") or raw.to_integral_value(rounding=ROUND_DOWN) == units:
                return True
    return False


_LENDING_COUNT = r"distress cases?|linked cases?|usable wallets?|high[- ]risk wallets?|exact pre[- ]states?|leverage assessed|leverage flags?"
_COUNT_BEFORE = re.compile(rf"\b({_LENDING_COUNT})\s*(?:(?:is|are|of|at)\s+|[:=]\s*)?$", re.I)
_COUNT_AFTER = re.compile(rf"^\s+({_LENDING_COUNT})\b", re.I)


def _lending_match(text, start, end, value, evidence, cited_paths):
    match = _COUNT_BEFORE.search(text[:start]) or _COUNT_AFTER.match(text[end:])
    if not match:
        return None
    term = match[1].lower().replace("-", "_").replace(" ", "_")
    field = term if term == "leverage_assessed" else term.rstrip("s") + "s"
    expected = evidence.get("lending", {}).get(field)
    return (type(expected) is int and expected == value and "$" not in text[start:end]
            and not _UNIT_AFTER.match(text[end:]) and
            (cited_paths is None or "lending." + field in cited_paths))


def check(text: str, values: list[float], *, evidence: dict | None = None,
          require_cited_value: bool = False, cited_paths=None) -> tuple[str, list[str]]:
    """Return `text` with ungrounded figures replaced by REDACTED, plus those figures."""
    bad, out, cursor = [], [], 0
    if "[kalshi." in text and evidence is not None:
        valid = citations(text, evidence)
        def validate(match):
            if match[0] in valid:
                return match[0]
            bad.append(match[0])
            return REDACTED
        text = CITATION.sub(validate, text)
    masked = CITATION.sub(_blank, text) if evidence is not None else text
    for start, end, stated, tolerance, negative in _figures(masked):
        bound = _bound_match(text, start, end, stated, tolerance, negative, evidence) if evidence is not None else None
        if evidence is not None:
            lending = _lending_match(text, start, end, -stated if negative else stated, evidence, cited_paths)
            if lending is not None:
                bound = lending
        if (bound is False or (require_cited_value and not _matches_cited_precision(stated, tolerance, negative, values))
                or (bound is None and not _grounded(stated, tolerance, negative, values))):
            bad.append(text[start:end])
            out.append(text[cursor:start] + REDACTED)
            cursor = end
    return "".join(out) + text[cursor:], bad


def gate(obj, values: list[float], *, evidence: dict | None = None):
    """Apply `check` to every string inside a parsed LLM response. Returns (clean_obj, bad_figures)."""
    if isinstance(obj, str):
        return check(obj, values, evidence=evidence)
    if isinstance(obj, dict):
        clean, bad = {}, []
        for key, child in obj.items():
            clean[key], found = gate(child, values, evidence=evidence)
            bad += found
        return clean, bad
    if isinstance(obj, list):
        pairs = [gate(child, values, evidence=evidence) for child in obj]
        return [p[0] for p in pairs], [b for p in pairs for b in p[1]]
    return obj, []
