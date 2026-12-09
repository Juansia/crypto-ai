"""Clean-room lexical proxies, version 1.0. No inference or network access."""
import re
from app.stage_a_artifacts import leaves

VERSION="v1.0"


def words(text):
    return re.findall(r"[^\W_]+(?:\.\d+)?",text.casefold())


def shingles(text):
    w=words(text)
    if not w:
        return set()
    n=min(len(w),3)
    return {tuple(w[i:i+n]) for i in range(len(w)-n+1)}


def novelty(left,right):
    a,b=shingles(left),shingles(right)
    return 1-len(a&b)/len(a|b) if a or b else None


def metrics(roles,view):
    def note(role):
        return (roles.get(role,{}).get("checked_note") or {})
    def argument(stage,side):
        return note(stage+"_"+side).get("argument","")
    def sides(stage):
        return " ".join(argument(stage,s) for s in ("bull","bear"))
    risk=note("risk_manager")
    synth=" ".join(risk.get(k,"") for k in ("answer","bull_case","bear_case","risk_notes"))
    used=set(words(synth+" "+sides("r1")+" "+sides("r2")))
    facts={p:set(words(p.split(".")[-1]))|set(words(str(v))) for p,v in leaves(view) if v is not None}
    represented={}
    for side in ("bull","bear"):
        tokens=set(words(argument("r1",side)+" "+argument("r2",side)))
        represented[side]=len(tokens&set(words(synth)))/len(tokens) if tokens and synth else None
    a,b=represented.values()
    return {"metrics_version":VERSION,"interpretation":"Lexical structural proxies only",
            "snapshot_utilization":sum(v<=used for v in facts.values())/len(facts) if facts else None,
            "opposing_r1_novelty":novelty(argument("r1","bull"),argument("r1","bear")) if all(note("r1_"+s) for s in ("bull","bear")) else None,
            "round_novelty":novelty(sides("r1"),sides("r2")) if all(note(r+"_"+s) for r in ("r1","r2") for s in ("bull","bear")) else None,
            "synthesis_coverage":represented,"bull_bear_balance":None if a is None or b is None else 2*a*b/(a+b) if a+b else 0}
