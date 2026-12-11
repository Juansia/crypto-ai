"""Freeze, run and report independent four-arm Stage A experiments."""
import argparse
import asyncio
from collections import Counter, defaultdict
import json
import hashlib
from functools import lru_cache
from pathlib import Path
import random
import re
from uuid import uuid4

from app import config, kalshi, llm, net, pipeline
from app.stage_a_artifacts import canonical, digest, now, stamp, write
from app.stage_a_snapshot import freeze
from . import kalshi_rq1 as legacy, stage_a_claims, stage_a_metrics

REFERENCE="nvidia/nemotron-3.5-super-vl:free"
ARMS=[(p,k) for p in ("combined","economy") for k in ("base","plus")]
VERDICTS=("approve","reduce","reject")


def read(path):
    return json.loads(Path(path).read_bytes())


@lru_cache(maxsize=1)
def implementation_digest():
    # HEAD alone cannot identify uncommitted or untracked research code.
    root = Path(__file__).resolve().parents[1]
    files = [*root.glob("app/**/*.py"), *root.glob("experiments/stage_a_*.py"),
             root / "experiments/kalshi_rq1.py", root / "requirements.txt"]
    return digest({p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in files})


def telemetry(roles):
    attempts=[a for r in roles.values() for a in r["attempts"]]
    out={"attempts":len(attempts)}
    for key in ("input_tokens","output_tokens"):
        vals=[a[key] for a in attempts if a.get(key) is not None]
        out[key]=sum(vals) if attempts and len(vals)==len(attempts) else None
        out["reported_"+key]=sum(vals) if vals else None
    return out


async def scripted(system,user,required):
    raw=await legacy.scripted_chat(system,user,required)
    def claim(text):
        return {"claim_text":text,"cited_values":[],"snapshot_field_paths":[],"unit_or_window":"qualitative"}
    if "macro" in required:
        for role in required[:-1]:
            raw[role]["claims"]=[claim(raw[role]["analysis"])]
    else:
        raw["claims"]=[claim(raw.get("argument",raw.get("answer","")))]
    return raw


async def execute(folder,record,snapshot,chat,*,prior=None):
    from app.stage_a_roles import active_role
    prior = prior or {}
    roles={}
    path=folder/"run.json"
    rec={**record,"status":"attempted","started":now(),"implementation_sha256":implementation_digest(),
         "checkpoint_hashes":{}}
    write(path,rec)
    def cumulative():
        # Count all parent attempts, including failed roles never reached on this continuation.
        return telemetry({**prior, **roles})

    def checkpoint(stage,data):
        if stage not in roles and stage in prior:
            old = prior[stage]
            data["attempts"] = list(old["attempts"])
            data["inherited_attempts"] = len(old["attempts"])
        roles[stage]=data
        saved={**stamp(data["started"]),**data}
        write(folder/(stage+".json"),saved)
        rec["checkpoint_hashes"][stage]=digest(saved)
        write(path,{**rec,"usage":cumulative(),"completed_stages":sorted(k for k,v in roles.items() if v["status"]=="successful")})

    async def recover(system,user,required):
        _, current, flush = active_role.get()
        old = prior.get(current["stage"])
        if old:
            fields = ("system","user","profile","temperature","schema_sha256","prompt_source_sha256")
            if any(old[k] != current[k] for k in fields):
                raise ValueError("Checkpoint prompt or schema changed")
            if old["status"] == "successful":
                current.update(reused_checkpoint=digest(old), provider=rec["provider"],
                               exact_model_id=rec["exact_model_id"], request_settings=rec["request_settings"])
                flush()
                return old["raw_note"]  # invoke validates and masks the original again
        return await chat(system,user,required)
    try:
        async for event,item in pipeline.run_debate(recover if prior else chat,snapshot,rec["question"],paper_mode=True,
                                                    profile=rec["profile"],checkpoint=checkpoint,
                                                    temperature=rec.get("temperature",.2)):
            if event=="synthesis":
                rec.update(verdict=item["trade_decision"],output=item)
        rec["status"]="successful"
    except Exception as exc:
        rec.update(status="failed",failure=str(exc) if isinstance(exc,llm.LLMError) else type(exc).__name__)
    view=pipeline.llm_view(snapshot)
    rec.update(ended=now(),usage=cumulative(),metrics=stage_a_metrics.metrics(roles,view),
               completed_stages=sorted(k for k,v in roles.items() if v["status"]=="successful"))
    write(path,rec)
    return roles


def register(root,series,provider,model):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}",series):
        raise ValueError("Invalid series identifier")
    home=root/series
    home.mkdir(parents=True,exist_ok=True)
    p=home/"series.json"
    if p.exists():
        info=read(p)
        if (info["provider"],info["exact_model_id"])!=(provider,model):
            raise ValueError("Provider/model changed: use a new series_id")
    else:
        with p.open("x",encoding="utf-8") as f:
            f.write(canonical({**stamp(now()),"series_id":series,"provider":provider,"exact_model_id":model}))
    return home


async def run(root,windows,export_path,series,seed,*,smoke=False,temperature=.2):
    if not 0 <= temperature <= 2:
        raise ValueError("temperature must be between zero and two")
    provider="offline" if smoke else config.LLM_PROVIDER
    model="scripted" if smoke else config.LLM_MODEL
    if series=="nemotron-reference" and (model!=REFERENCE or provider!="openrouter"):
        raise ValueError("Reference series requires OpenRouter and its specified Nemotron model")
    export=kalshi.read_export(export_path,synthetic=smoke)
    if smoke!=(export["kind"]=="synthetic"):
        raise ValueError("Wrong export for the run mode")
    home=register(root,series,provider,model)
    pool={}
    plans=[]
    for date,source in windows:
        for symbol in legacy.COINS:
            key=(symbol,date)
            if key in pool:
                raise ValueError("Duplicate observation date and coin")
            observation={}
            pool[key]=observation
            try:
                snap=read(source/"observations"/symbol/"snapshot.json")["data"].copy()
                if snap["symbol"]!=symbol or kalshi.instant(snap["as_of"]).date().isoformat()!=date:
                    raise ValueError("Snapshot symbol or UTC date mismatch")
                snap.pop("kalshi",None)
                snap.pop("eth_prediction",None)
                snap["stage_a"]=freeze(snap)
                observation["base"]=snap
                evidence,audit=legacy.audited_block(export,symbol,snap["as_of"])
                enriched={**snap,"kalshi":evidence}
                enriched["stage_a"]=freeze(enriched)
                enriched["stage_a"]["kalshi_export_sha256"]=export["export_sha256"]
                enriched["stage_a"]["permission_reference"]=export.get("permission",{}).get("reference")
                observation["plus"]=enriched
                observation["cutoff_audit"]=audit
            except (OSError, ValueError, KeyError, TypeError) as exc:
                observation["failure"]=(str(exc) if isinstance(exc,legacy.CutoffMismatch)
                                        else f"Invalid frozen input for {symbol} {date}: {type(exc).__name__}")
        for replicate in range(3):
            batch=uuid4().hex
            batchdir=home/batch
            order_seed=seed+len(plans)
            conditions=[(s,p,a) for s in legacy.COINS for p,a in ARMS]
            random.Random(order_seed).shuffle(conditions)
            runs=[]
            for order,(symbol,profile,arm) in enumerate(conditions):
                code=uuid4().hex
                observation=pool[symbol,date]
                snap=observation.get(arm)
                sid=digest(snap) if snap else None
                if sid:
                    sp=home/"snapshots"/(sid+".json")
                    if not sp.exists():
                        write(sp,snap)
                record={**stamp(now()),"batch_id":batch,"replicate":replicate,"series_id":series,
                        "provider":provider,"exact_model_id":model,"temperature":temperature,"request_settings":
                        ({} if smoke else config.PROVIDERS[provider]["extra"]),"order_seed":order_seed,
                        "order_seed_scope":"condition order only","order":order,"symbol":symbol,"profile":profile,
                        "arm":arm,"observation_date":date,"cutoff":snap["as_of"] if snap else None,
                        "snapshot_id":sid,"base_snapshot_id":digest(observation["base"]) if "base" in observation else None,
                        "question":f"Assess the seven-day daily paper long setup for {symbol}.","status":"planned",
                        "kind":"offline_fixture" if smoke else "provider_research","review_id":code}
                folder=batchdir/"runs"/code
                if arm=="plus" and "cutoff_audit" in observation:
                    record["cutoff_audit"]=observation["cutoff_audit"]
                if snap is None:
                    record.update(status="failed",failure=observation["failure"],usage=telemetry({}),completed_stages=[])
                write(folder/"run.json",record)
                runs.append((folder,record,snap))
            plans.append((batchdir,runs))
    async with net.client() as http:
        async def chat(system,user,required):
            return await llm.chat_json(http,system,user,required,provider=provider)
        for batchdir,runs in plans:
            for folder,r,snap in runs:
                if snap is None:
                    continue
                roles=await execute(folder,r,snap,scripted if smoke else chat)
                if read(folder/"run.json")["status"]=="successful":
                    packet=stage_a_claims.packet(roles["risk_manager"]["checked_note"],pipeline.llm_view(snap),
                        r["snapshot_id"],snap["stage_a"]["field_manifest"],r["utc_timestamp"])
                    write(batchdir/"review"/(r["review_id"]+".json"),packet)
                    write(batchdir/"labels"/(r["review_id"]+".json"),stage_a_claims.submission_template(packet))
            summarize(batchdir)
    return [str(p) for p,_ in plans]


def difference(batchdir, left, right):
    successful = all(r["status"]=="successful" for r in (left,right))
    complete = successful and all(r["usage"][k] is not None for r in (left,right)
                                  for k in ("input_tokens","output_tokens"))
    delta = {k:right["usage"][k]-left["usage"][k] if complete else None
             for k in ("input_tokens","output_tokens")}
    delta.update(paired_verdict=successful, supported_rate_delta=None)
    audits=[]
    if successful:
        for r in (left,right):
            path=batchdir/"human"/(r["review_id"]+".json")
            if path.exists():
                h=read(path)
                if h["kind"]=="import" and h["packet_hash"]==digest(read(batchdir/"review"/path.name)):
                    audits.append(h)
    if len(audits)==2 and all(h["pending"]==0 and h["supported_rate"] is not None for h in audits):
        delta["supported_rate_delta"]=audits[1]["supported_rate"]-audits[0]["supported_rate"]
    return delta


def summarize(batchdir):
    runs=[read(f) for f in sorted(batchdir.glob("runs/*/run.json"))]
    counts=defaultdict(Counter)
    pairs=defaultdict(dict)
    for r in runs:
        cell=counts[r["profile"]+"/"+r["arm"]]
        cell["planned"]+=1
        cell["attempted"]+=bool(r.get("started")) or r["status"] in ("successful","attempted")
        for status in ("failed","successful"):
            cell[status]+=r["status"]==status
        pairs[(r["symbol"],r["profile"])][r["arm"]]=r
    transitions={p:{a:{b:0 for b in VERDICTS} for a in VERDICTS} for p in ("combined","economy")}
    diffs=[]
    for (symbol,profile),pair in sorted(pairs.items()):
        a,b=pair["base"],pair["plus"]
        delta={"symbol":symbol,"profile":profile,**difference(batchdir,a,b)}
        if delta["paired_verdict"]:
            transitions[profile][a["verdict"]][b["verdict"]]+=1
        diffs.append(delta)
    profiles=[{"symbol":symbol,"arm":arm,**difference(batchdir,pairs[symbol,"combined"][arm],pairs[symbol,"economy"][arm])}
              for symbol in sorted({r["symbol"] for r in runs}) for arm in ("base","plus")]
    report={**stamp(runs[0]["utc_timestamp"]),"batch_id":runs[0]["batch_id"],"counts":counts,"pairs":diffs,
            "economy_minus_combined":profiles,"verdict_transitions":transitions,
            "pair_denominators":{}}
    for profile in ("combined","economy"):
        group = [d for d in diffs if d["profile"] == profile]
        report["pair_denominators"][profile] = {
            "planned":len(group), "verdict":sum(d["paired_verdict"] for d in group),
            "provider_tokens":sum(d["input_tokens"] is not None for d in group),
            "human_claim_support":sum(d["supported_rate_delta"] is not None for d in group),
        }
    write(batchdir/"summary.json",report)
    return report


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    cmd=sub.add_parser("run")
    cmd.add_argument("root",type=Path)
    cmd.add_argument("export",type=Path)
    cmd.add_argument("--window",action="append",nargs=2,required=True,metavar=("UTC_DATE","FROZEN_FOLDER"))
    cmd.add_argument("--series-id",required=True)
    cmd.add_argument("--seed",type=int,required=True)
    cmd.add_argument("--temperature",type=float,default=.2)
    cmd.add_argument("--smoke",action="store_true")
    sub.add_parser("report").add_argument("batch",type=Path)
    a=p.parse_args()
    if a.command=="report":
        summarize(a.batch)
    else:
        batches=asyncio.run(run(a.root,[(d,Path(f)) for d,f in a.window],a.export,a.series_id,a.seed,
                                smoke=a.smoke,temperature=a.temperature))
        failed=False
        for directory in map(Path,batches):
            counts=read(directory/"summary.json")["counts"].values()
            print(f"{directory}: {sum(c['successful'] for c in counts)}/{sum(c['planned'] for c in counts)} successful")
            failures=Counter(r["failure"] for f in directory.glob("runs/*/run.json")
                             if (r:=read(f))["status"]=="failed")
            for reason,count in failures.items():
                print(f"  {count} failed: {reason}")
            failed |= bool(failures)
        raise SystemExit(int(failed))
