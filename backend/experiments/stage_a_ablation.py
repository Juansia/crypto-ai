"""Post-hoc R1-only/novelty-stop comparisons on immutable primary checkpoints."""
import argparse
import asyncio
from pathlib import Path
from uuid import uuid4
from app import config,llm,net,pipeline
from app.stage_a_artifacts import stamp,now,write,digest,canonical
from app.stage_a_roles import invoke
from app.engines.paper import debate_plan
from app.stage_a_schemas import Risk
from .stage_a_series import read,telemetry,scripted,VERDICTS
from . import stage_a_claims

async def ablate(folder,out,mode,threshold=.15,*,chat=None):
    if not 0<=threshold<=1 or mode not in ("r1-only","novelty-stop"):
        raise ValueError("Invalid ablation configuration")
    r=read(folder/"run.json")
    if r["status"]!="successful":
        raise ValueError("A completed full-debate comparator is required")
    if r["profile"] not in pipeline.SIX_CALL_PROFILES:
        raise ValueError("This ablation requires a six-call debate without advisory reviews")
    roles={s:read(folder/(s+".json")) for s in ("panel","r1_bull","r1_bear","risk_manager")}
    snap=read(folder.parents[2]/"snapshots"/(r["snapshot_id"]+".json"))
    if digest(snap)!=r["snapshot_id"]:
        raise ValueError("Frozen snapshot hash mismatch")
    n=r["metrics"]["opposing_r1_novelty"]
    skip=mode=="r1-only" or (n is not None and n<threshold)
    primary_packet = read(folder.parents[1] / "review" / (r["review_id"]+".json"))
    base={**stamp(now()),"ablation_id":uuid4().hex,"source_batch_id":r["batch_id"],"source_run":r["review_id"],
          "primary_packet_hash":digest(primary_packet),
          "snapshot_id":r["snapshot_id"],"mode":mode,"threshold":threshold,"metrics_version":r["metrics"].get("metrics_version", "v1.0"),
          "r1_opposing_novelty":n,"skip_r2":skip,"provider":r["provider"],"exact_model_id":r["exact_model_id"]}
    out.mkdir(parents=True,exist_ok=False)
    full=r["verdict"]
    used=r["usage"]
    incremental={"input_tokens":0,"output_tokens":0,"attempts":0}
    winner=full
    judge=roles.pop("risk_manager")
    checked=judge["checked_note"]
    if skip:
        if chat is None and r["provider"]!="offline":
            if config.PROVIDERS.get(r["provider"],{}).get("model")!=r["exact_model_id"]:
                raise ValueError("Configured model must match frozen comparator")
        original,tail=judge["user"].split("\n\nDEBATE:\n",1)
        _,plan=tail.rsplit("\n\nTRADE PLAN:\n",1)
        opening={"round":1,**{s:roles["r1_"+s]["checked_note"]["argument"] for s in ("bull","bear")}}
        question=original+"\n\nDEBATE:\n"+canonical([opening])+"\n\nTRADE PLAN:\n"+plan
        def checkpoint(stage,data):
            roles[stage]=data
            write(out/"risk_manager.json",{**base,**data})
        try:
            async with net.client() as http:
                async def provider(system,user,required):
                    return await llm.chat_json(http,system,user,required,provider=r["provider"])
                checked=await invoke(chat or (scripted if r["provider"]=="offline" else provider),
                        "risk_manager",Risk,judge["system"].split(" Return structured atomic claims")[0]
                        +" Evaluate the two opening arguments. There is no second round.",question,
                        ("bull_case","bear_case","verdict","confidence","answer","trade_decision","risk_notes"),
                        snap,r["profile"],checkpoint,temperature=r["temperature"], evidence=pipeline.llm_view(snap),
                        financial=judge.get("financial"), require_lending=judge.get("require_lending"))
            winner=checked["trade_decision"]
            if debate_plan(snap["technical"]["1d"], winner)["status"] == "unavailable":
                winner = "reject"
            used=telemetry(roles)
            incremental=telemetry({"judge":roles["risk_manager"]})
        except Exception as exc:
            write(out/"result.json",{**base,"status":"failed","failure":type(exc).__name__,
                                     "additional_usage":telemetry({"judge":roles.get("risk_manager",{"attempts":[]})})})
            raise
    matrix={a:{b:int((a,b)==(full,winner)) for b in VERDICTS} for a in VERDICTS}
    result={**base,"status":"successful","transitions":matrix,"additional_usage":incremental,
            "supported_rate_delta":None,"support_comparison":"awaiting independent human labels",
            "counterfactual_savings":{k:r["usage"][k]-used[k] if r["usage"][k] is not None and used[k] is not None else None
                                      for k in ("input_tokens","output_tokens")}}
    if skip:
        packet = stage_a_claims.packet(checked, pipeline.llm_view(snap), r["snapshot_id"],
                                       snap["stage_a"]["field_manifest"], base["utc_timestamp"])
        write(out / "review.json", packet)
        write(out / "labels.json", stage_a_claims.submission_template(packet))
    else:
        result["support_comparison"] = "Identical output, reuse the primary review"
    write(out/"result.json",result)
    return result


def compare(out,primary_packet,primary_audit,followup_audit):
    result=read(out/"result.json")
    if not result["skip_r2"]:
        raise ValueError("Identical output already uses the primary review")
    a,b=read(primary_audit),read(followup_audit)
    p=read(primary_packet)
    if digest(p)!=result["primary_packet_hash"] or any(h["kind"]!="import" or h["packet_hash"]!=digest(pkt)
        for h,pkt in [(a,p),(b,read(out/"review.json"))]):
        raise ValueError("Human audit and frozen packet mismatch")
    ready=all(x["pending"]==0 and x["supported_rate"] is not None for x in (a,b))
    write(out/"human_comparison.json",{**result,"supported_rate_delta":b["supported_rate"]-a["supported_rate"] if ready else None,
                                       "support_comparison":"complete" if ready else "incomplete"})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("run",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--ablation",choices=("r1-only","novelty-stop"),required=True)
    p.add_argument("--novelty-threshold",type=float,default=.15)
    p.add_argument("--human-audits",nargs=3,type=Path,metavar=("PRIMARY_PACKET","PRIMARY_AUDIT","ABLATION_AUDIT"))
    a=p.parse_args()
    if a.human_audits:
        compare(a.output,*a.human_audits)
    else:
        asyncio.run(ablate(a.run,a.output,a.ablation,a.novelty_threshold))
