"""Clean-room lexical proxies, version 1.1. No inference or network access."""
import re
from app.engines.verify import REDACTED, _figures, _grounded, timestamp_field
from app.kalshi import CITATION
from app.stage_a_artifacts import leaves

VERSION="v1.1"


def visible(text):
    return CITATION.sub(" ", text.replace(REDACTED, " "))


def words(text):
    text = visible(text).casefold()
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
    text = re.sub(r"\b(sma|ema|rsi|atr)[ _(-]*(\d+)\b", r"\1\2", text)
    return re.findall(r"[^\W_]+(?:\.\d+)?", text)


def utilization(text, view):
    tokens = set(words(text))
    figures = list(_figures(visible(text)))
    hits = []
    for path, value in leaves(view):
        key = path.split(".")[-1]
        if value is None or timestamp_field(key):
            continue
        name = set(words(key))
        if type(value) in (int, float):
            matched = any(_grounded(number, step, negative, [value])
                          for _, _, number, step, negative in figures)
        else:
            values = set(words(str(value)))
            if not values:
                continue
            matched = values <= tokens
        hits.append(name <= tokens and matched)
    return sum(hits) / len(hits) if hits else None


def shingles(text):
    w=words(text)
    if not w:
        return set()
    n=min(len(w),3)
    return {tuple(w[i:i+n]) for i in range(len(w)-n+1)}


def novelty(left,right):
    a,b=shingles(left),shingles(right)
    return 1-len(a&b)/len(a|b) if a and b else None


def metrics(roles,view):
    def note(role):
        return (roles.get(role,{}).get("checked_note") or {})
    def argument(stage,side):
        return note(stage+"_"+side).get("argument","")
    def sides(stage):
        return " ".join(argument(stage,s) for s in ("bull","bear"))
    risk=note("risk_manager")
    synth=" ".join(risk.get(k,"") for k in ("answer","bull_case","bear_case","risk_notes"))
    used = " ".join((synth, sides("r1"), sides("r2")))
    synthesis_tokens = set(words(synth))
    represented={}
    for side in ("bull","bear"):
        tokens=set(words(argument("r1",side)+" "+argument("r2",side)))
        represented[side]=len(tokens & synthesis_tokens)/len(tokens) if tokens and synthesis_tokens else None
    a,b=represented.values()
    return {"metrics_version":VERSION,"interpretation":"Lexical structural proxies only",
            "snapshot_utilization":utilization(used, view),
            "opposing_r1_novelty":novelty(argument("r1","bull"),argument("r1","bear")) if all(note("r1_"+s) for s in ("bull","bear")) else None,
            "round_novelty":novelty(sides("r1"),sides("r2")) if all(note(r+"_"+s) for r in ("r1","r2") for s in ("bull","bear")) else None,
            "synthesis_coverage":represented,"bull_bear_balance":None if a is None or b is None else 2*a*b/(a+b) if a+b else 0}
