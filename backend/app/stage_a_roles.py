"""Audit one logical role before its output is reused; concurrent roles own separate logs."""
import json
from contextvars import ContextVar
from pathlib import Path
from functools import lru_cache
from hashlib import sha256
from uuid import uuid4
from .stage_a_artifacts import digest, leaves, now, stamp, write
from .stage_a_schemas import Panel, Argument, Risk, ResearchBrief, RiskReview, ReviewedRisk, checked
from .llm import LLMError

active_role = ContextVar("stage_a_role",default=None)
LIVE_ROOT = Path(__file__).resolve().parents[1] / "experiments/results/stage_a_live"
CITATIONS = (" Return structured atomic claims alongside each narrative. For every factual figure cite the "
             "exact leaf path in FACTS (dot notation), the exact value as a string, and its unit or window. "
             "For qualitative inferences cite relevant fields. Separate each independently verifiable proposition.")


@lru_cache(maxsize=1)
def prompt_source_version():
    return sha256(Path(__file__).with_name("pipeline.py").read_bytes()).hexdigest()


def audited(chat, snapshot, profile, checkpoint=None, temperature=.2, evidence_log=None):
    if checkpoint is None:
        directory = LIVE_ROOT / uuid4().hex

        def save_live(stage, record):
            # The provider identifies itself before its first HTTP request.
            if "provider" in record:
                if not (directory / "snapshot.json").exists():
                    write(directory / "snapshot.json", snapshot)
                write(directory / (stage + ".json"), {**stamp(record["started"]), **record})

    async def wrapped(system,user,required,*,reviewer=None):
        schema = Panel if "macro" in required else Argument if "argument" in required else Risk
        if "thesis" in required:
            stage, schema = "research_lead", ResearchBrief
        elif "recommendation" in required:
            # Only fixed role identifiers can become checkpoint file names.
            if reviewer not in ("aggressive", "conservative", "neutral"):
                raise ValueError("Unknown risk reviewer")
            stage, schema = "review_" + reviewer, RiskReview
        elif "disagreement" in required:
            stage, schema = "risk_manager", ReviewedRisk
        elif schema is Argument:
            side = "bull" if "bullish" in system.lower().split("researcher")[0] else "bear"
            stage = ("r2" if "OPPONENT ROUND" in user else "r1")+"_"+side
        else:
            stage = "panel" if schema is Panel else "risk_manager"
        result = await invoke(chat,stage,schema,system,user,required,snapshot,profile,checkpoint or save_live,
                              allow_legacy=checkpoint is None and evidence_log is None,temperature=temperature,
                              evidence_log=evidence_log)
        return result
    return wrapped


async def invoke(chat,stage,schema,system,user,required,snapshot,profile,checkpoint,*,allow_legacy=False,temperature=.2,evidence_log=None,require_lending=False):
    evidence = json.JSONDecoder().raw_decode(user.split("FACTS:\n",1)[1])[0]
    system += CITATIONS
    financial = profile == "trading_agents"
    if financial:
        system += (" Cite both technical.<frame>.entry and technical.<frame>.sma_20 for comparisons. "
                   "Use explicit wording such as 'Daily reference entry is above SMA20' or "
                   "'4h reference entry is below SMA20' only when supported. Quote 24h price change "
                   "in signed percent units. Keep each factual statement in a separate sentence.")
    needs_lending = (require_lending or schema in (RiskReview, ReviewedRisk)) and evidence.get("lending", {}).get("linked_cases", 0)
    if needs_lending:
        system += " Include a claim citing a lending field, its exact count and unit 'count'."
    record = {"stage":stage,"started":now(),"profile":profile,"status":"attempted","attempts":[],
              "temperature":temperature,
              "prompt_source_sha256":prompt_source_version(),"schema_sha256":digest(schema.model_json_schema()),
              "system":system,"user":user,"template_version":digest(system),"field_manifest":sorted(k for k,_ in leaves(evidence))}
    def flush():
        if checkpoint:
            checkpoint(stage,record)
    token=active_role.set((schema,record,flush))
    try:
        flush()
        raw=await chat(system,user,required)
        record["raw_note"]=raw
        if "claims" in raw or schema is Panel and "claims" in raw.get("macro",{}):
            raw=schema.model_validate(raw).model_dump()
            clean,diff=checked(raw,evidence,snapshot["stage_a"]["field_manifest"],financial=financial)
            if schema in (ResearchBrief, RiskReview, ReviewedRisk) and not any(
                c["snapshot_field_paths"] and "[unverified]" not in c["claim_text"] for c in clean["claims"]
            ):
                record.update(checked_note=clean, masking_diff=diff)
                raise LLMError(f"{stage} supplied no usable evidence citation. Run the analysis again.")
        else:
            if schema in (ResearchBrief, RiskReview, ReviewedRisk):
                raise LLMError(f"{stage} returned an incomplete review.")
            if not allow_legacy:
                if profile == "trading_agents":
                    raise LLMError(f"{stage} returned no structured evidence.")
                raise ValueError("Missing structured claims")
            # Historical injected chat adapters keep their original signature and output.
            return raw
        if needs_lending:
            if not any(p.startswith("lending.") for c in clean["claims"]
                       if "[unverified]" not in c["claim_text"] for p in c["snapshot_field_paths"]):
                record.update(checked_note=clean, masking_diff=diff)
                raise LLMError(f"{stage} needs a checked citation to the supplied lending cohort.")
        if evidence_log is not None:
            evidence_log.capture(stage, clean, diff)
        record.update(checked_note=clean,masking_diff=diff,status="successful")
        return clean
    except BaseException as exc:
        record.update(status="failed",error=type(exc).__name__)
        raise
    finally:
        record["ended"]=now()
        active_role.reset(token)
        flush()
