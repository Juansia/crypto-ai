"""Audit one logical role before its output is reused; concurrent roles own separate logs."""
from pydantic import ValidationError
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
    return digest({name: sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                   for name in ("pipeline.py", "stage_a_roles.py", "question_scope.py")})


def audited(chat, snapshot, profile, checkpoint=None, temperature=.2, evidence_log=None, *,
            audit_diffs, financial=None, require_lending=None, legacy_replay=False):
    if legacy_replay and (checkpoint is not None or evidence_log is not None or financial or require_lending):
        raise ValueError("Legacy replay only supports archived six-call notes")
    if checkpoint is None:
        directory = LIVE_ROOT / uuid4().hex

        def save_live(stage, record):
            # The provider identifies itself before its first HTTP request.
            if "provider" in record:
                if not (directory / "snapshot.json").exists():
                    write(directory / "snapshot.json", snapshot)
                write(directory / (stage + ".json"), {**stamp(record["started"]), **record})

    schemas = {"panel": Panel, "research_lead": ResearchBrief,
               "risk_manager": ReviewedRisk if profile == "trading_agents" else Risk,
               **{f"r{n}_{side}": Argument for n in (1, 2) for side in ("bull", "bear")},
               **{"review_" + name: RiskReview for name in ("aggressive", "conservative", "neutral")}}

    async def wrapped(system, user, required, *, stage, evidence):
        if stage not in schemas:
            raise ValueError("Unknown debate role")
        schema = schemas[stage]
        return await invoke(chat, stage, schema, system, user, required, snapshot, profile, checkpoint or save_live,
                            evidence=evidence, temperature=temperature, evidence_log=evidence_log,
                            financial=financial, require_lending=require_lending, audit_diffs=audit_diffs,
                            legacy_replay=legacy_replay)
    return wrapped


async def invoke(chat, stage, schema, system, user, required, snapshot, profile, checkpoint, *,
                 evidence, temperature=.2, evidence_log=None, require_lending=None, financial=None, audit_diffs=None,
                 legacy_replay=False):
    if legacy_replay and (profile == "trading_agents" or evidence_log is not None or financial or require_lending):
        raise ValueError("Legacy replay cannot bypass structured verification")
    system += CITATIONS
    if financial is None:
        financial = profile == "trading_agents"
    if require_lending is None:
        require_lending = schema in (RiskReview, ReviewedRisk)
    if financial:
        system += (" Cite both technical.<frame>.entry and the matching technical.<frame>.sma_20, sma_50 or sma_200 for comparisons. "
                   "Use explicit wording such as 'Daily reference entry is above SMA20' or "
                   "'4h reference entry is below SMA20' only when supported. Quote 24h price change "
                   "in signed percent units. Keep each factual statement in a separate sentence.")
    needs_lending = bool(require_lending and (evidence.get("lending") or {}).get("linked_cases", 0))
    if require_lending:
        system += (" If FACTS supplies lending.linked_cases greater than zero, include a claim "
                   "citing a lending field, its exact count and unit 'count'.")
    record = {"stage":stage,"started":now(),"profile":profile,"status":"attempted","attempts":[],
              "temperature":temperature, "financial":financial, "require_lending":require_lending,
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
        if (legacy_replay and "provider" not in record and schema in (Panel, Risk, Argument)
                and isinstance(raw, dict) and all(key in raw for key in required)
                and "claims" not in raw and not any(isinstance(v, dict) and "claims" in v for v in raw.values())):
            record["status"] = "archived_replay"
            return raw
        try:
            raw = schema.model_validate(raw).model_dump()
        except ValidationError as error:
            raise LLMError(f"{stage} returned an invalid structured response.") from error
        clean, diff = checked(raw, evidence, snapshot["stage_a"]["field_manifest"], financial=financial)
        record.update(checked_note=clean, masking_diff=diff)
        if audit_diffs is not None:
            audit_diffs[stage] = diff
        sections = [clean[key] for key in ("macro", "technical", "onchain", "sentiment")] if schema is Panel else [clean]
        paths = {p for section in sections for claim in section["claims"]
                 if "[unverified]" not in claim["claim_text"] for p in claim["snapshot_field_paths"]}
        if schema in (ResearchBrief, RiskReview, ReviewedRisk) and not paths:
            raise LLMError(f"{stage} supplied no usable evidence citation. Run the analysis again.")
        if needs_lending and not any(p.startswith("lending.") for p in paths):
            raise LLMError(f"{stage} needs a checked citation to the supplied lending cohort.")
        if evidence_log is not None:
            evidence_log.capture(stage, clean, diff)
        record["status"] = "successful"
        return clean
    except BaseException as exc:
        record.update(status="failed",error=type(exc).__name__)
        raise
    finally:
        record["ended"]=now()
        active_role.reset(token)
        flush()
