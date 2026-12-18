"""HTTP API. Start with: uvicorn app.main:app --reload"""
import asyncio
import hashlib
import json
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import asyncpg
import httpx
import redis.asyncio
from experiments import annotation
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import config, entry, eth_prediction, facts, llm, memory, net, onchain, pipeline, wallet
from .assets import ASSETS, related_markets
from . import market_grade, question_scope, stage_a_roles
from . import observation_cutoff
from .debate_context import load_llmlingua2
from .stage_a_snapshot import freeze as freeze_market_snapshot

# Compute once per worker deployment. Include verification, schemas and fact builders
# as well as prompt sources so cached reports follow the running implementation.
_source = Path(__file__).resolve().parent
ANALYSIS_VERSION = hashlib.sha256(b"".join(
    path.relative_to(_source).as_posix().encode() + hashlib.sha256(path.read_bytes()).digest()
    for path in sorted(_source.rglob("*.py"))
)).hexdigest()

ANALYSIS_TTL = 600  # seconds a finished analysis is reused, to protect the daily LLM limit

SCHEMA = """
CREATE TABLE IF NOT EXISTS analyses (
    id SERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    symbol TEXT NOT NULL,
    question TEXT NOT NULL,
    facts JSONB NOT NULL,
    specialists JSONB NOT NULL,
    report JSONB NOT NULL,
    latency_ms INTEGER NOT NULL
);
ALTER TABLE analyses ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'single';
ALTER TABLE analyses ADD COLUMN IF NOT EXISTS debate JSONB;
ALTER TABLE analyses ADD COLUMN IF NOT EXISTS model TEXT"""
MODES = {"single": pipeline.run, "debate": pipeline.run_debate,  # 2 and 6 model requests per note
         "paper": partial(pipeline.run_debate, paper_mode=True),
         "analogues": pipeline.run_debate}  # the debate, with the most similar past weeks added to the facts


def make_http() -> httpx.AsyncClient:
    return net.client(timeout=30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = make_http()
    app.state.redis = redis.asyncio.from_url(config.REDIS_URL, decode_responses=True)
    app.state.db = await asyncpg.create_pool(config.DATABASE_URL)
    await app.state.db.execute(SCHEMA)
    app.state.chat = partial(llm.chat_json, app.state.http, provider=config.LLM_PROVIDER)
    app.state.compressor = None
    app.state.compressor_lock = asyncio.Lock()
    yield
    await app.state.db.close()
    await app.state.redis.aclose()
    await app.state.http.aclose()


app = FastAPI(title="Crypto Research Terminal", lifespan=lifespan)


@app.get("/api/assets")
async def assets():
    return [{"symbol": symbol, "name": asset["name"]} for symbol, asset in ASSETS.items()]


@app.get("/api/facts/{symbol}")
async def get_facts(symbol: str):
    symbol = symbol.upper()
    if symbol not in ASSETS:
        raise HTTPException(404, f"Unknown asset. Supported: {', '.join(ASSETS)}")
    try:
        return await facts.build(app.state.http, app.state.redis, symbol)
    except httpx.HTTPError as error:
        raise HTTPException(502, f"A data source failed: {error!r}")


@app.get("/api/wallet/{address}")
async def get_wallet(address: str):
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise HTTPException(400, "Enter an Ethereum address: 0x followed by 40 hex characters")
    try:
        return await wallet.build(app.state.http, app.state.redis, address)
    except (httpx.HTTPError, onchain.ChainError) as error:
        raise HTTPException(502, f"An on-chain data source failed: {error!r}")


def _event(name: str, data) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


async def _analysis_events(symbol: str, question: str, mode: str, profile: str, *, interactive=False, chain=None):
    """Server-sent events: facts, specialists, a debate event per round in debate mode, synthesis (or error)."""
    state = app.state
    model_path = config.LLMLINGUA2_MODEL_PATH if profile in ("compact", "combined") else ""
    cache_input = json.dumps([question.strip(), config.LLM_PROVIDER, config.LLM_MODEL, model_path,
                              stage_a_roles.prompt_source_version(), ANALYSIS_VERSION])
    key = f"analysis:v6:{interactive}:{mode}:{profile}:{symbol}:" + hashlib.sha256(cache_input.encode()).hexdigest()
    if profile == pipeline.REVIEW_PROFILE:
        key += ":cited-debate-v2"
    eth_paper = symbol == "ETH" and mode == "paper"
    if eth_paper:
        key += ":eth-prediction-v1"
    cached = None if chain is not None or config.KALSHI_RESEARCH_EXPORT else await state.redis.get(key)
    if cached:
        for name, data in json.loads(cached):
            yield name, data
        return

    started = time.monotonic()
    usage = llm.TokenUsage()

    async def chat(*args):
        with llm.track_usage(usage):
            return await state.chat(*args)

    try:
        if interactive and not await question_scope.allowed(chat, symbol, question):
            yield "error", {"message": question_scope.REFUSAL, "token_usage": usage.summary()}
            return
        if model_path and state.compressor is None:
            async with state.compressor_lock:
                if state.compressor is None:
                    try:
                        state.compressor = await asyncio.to_thread(load_llmlingua2, model_path)
                    except (ImportError, OSError, ValueError, RuntimeError) as error:
                        raise llm.LLMError(f"Cannot load the configured LLMLingua-2 model: {error}") from error
        payload = await facts.build(state.http, state.redis, symbol)
        if eth_paper:
            try:
                prediction = await asyncio.wait_for(eth_prediction.fetch(state.http, payload["market"]["price"]), 8)
            except asyncio.TimeoutError:
                prediction = {"series": eth_prediction.SERIES, "status": "unavailable"}
            payload = {**payload, "eth_prediction": prediction,
                       "as_of": datetime.now(timezone.utc).isoformat()}
        if mode == "analogues":   # needs the table built by: python -m app.memory
            payload["analogues"] = await memory.retrieve(
                state.db, symbol, payload["technical"]["1d"], datetime.fromisoformat(payload["as_of"]))
        if chain is not None:
            payload = {**payload, "lending": chain["counts"]}
        if chain is not None or eth_paper or mode == "analogues":
            payload["stage_a"] = {**payload.get("stage_a", {}), **freeze_market_snapshot(payload)}
        if chain is not None:
            payload["stage_a"]["lending_sources"] = chain
            observation_cutoff.check_snapshot(payload)
        events = [("facts", payload)]
        yield "facts", payload
        options = {} if mode == "single" else {"profile": profile, "compressor": state.compressor}
        panel = {}
        async for name, data in MODES[mode](chat, payload, question, scope_symbol=symbol, **options):
            if name == "specialists":
                panel = data
            if name == "synthesis":
                data = {**data, "token_usage": usage.summary()}
                if mode != "single":
                    inputs = market_grade.inputs(panel, (payload.get("technical") or {}).get("1d"), payload.get("zones"))
                    data["market_grade"] = market_grade.grade(data.get("trade_decision"), inputs, market_grade.ZONED)
            events.append((name, data))
            yield name, data
    except (httpx.HTTPError, llm.LLMError, asyncpg.PostgresError, observation_cutoff.CutoffError) as error:
        yield "error", {"message": str(error) or repr(error), "token_usage": usage.summary()}
        return

    stages = dict(events)
    debate = [data for name, data in events if name == "debate"]
    await state.db.execute(
        "INSERT INTO analyses (symbol, question, facts, specialists, report, latency_ms, mode, debate, model)"
        " VALUES ($1, $2, $3::jsonb, $4::jsonb, $5::jsonb, $6, $7, $8::jsonb, $9)",
        symbol, question, json.dumps(payload), json.dumps(stages["specialists"]), json.dumps(stages["synthesis"]),
        round((time.monotonic() - started) * 1000), mode, json.dumps(debate) if debate else None, config.LLM_MODEL,
    )
    if chain is None and not config.KALSHI_RESEARCH_EXPORT:
        ttl = ANALYSIS_TTL
        if eth_paper:
            quote = prediction.get("quote", {})
            close = datetime.fromisoformat(quote["close_time"]) if quote else None
            ttl = min(60, int((close - datetime.now(timezone.utc)).total_seconds())) if close else 15
        if ttl > 0:
            await state.redis.set(key, json.dumps(events), ex=ttl)


async def _analysis(symbol: str, question: str, mode: str, profile: str):
    async for name, data in _analysis_events(symbol, question, mode, profile, interactive=True):
        yield _event(name, data)


def _entry_symbol(symbol):
    symbol = symbol.upper()
    if symbol not in entry.ROUTES:
        raise HTTPException(404, "Unknown entry asset")
    return symbol


@app.get("/api/entry/{symbol}/cases")
async def entry_cases(symbol: str, cohort: str | None = None):
    symbol = _entry_symbol(symbol)
    try:
        data = await asyncio.wait_for(entry.get_cases(app.state.http, app.state.redis, symbol,
                                      datetime.now(timezone.utc), cohort), timeout=100)
        if cohort:
            data["cases"] = entry.historical_cases(symbol, data)
        return data
    except KeyError as error:
        raise HTTPException(404, "Unknown entry cohort") from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except Exception as error:
        raise HTTPException(502, str(error) or "Lending data request timed out") from error


@app.post("/api/entry/{symbol}/cohorts/{discovery_id}")
async def freeze_entry_cases(symbol: str, discovery_id: str, policy_version: str = "pilot_v1",
                             reconstruct: bool = False, include_replay: bool = False):
    if policy_version not in entry.POLICIES:
        raise HTTPException(422, "Unknown entry policy")
    symbol = _entry_symbol(symbol)
    if not re.fullmatch("[0-9a-f]{64}", discovery_id):
        raise HTTPException(400, "Invalid discovery ID")
    cases = await app.state.redis.get(f"entry:discovery:{symbol}:{discovery_id}")
    if not cases and not entry.round_path(symbol, discovery_id).exists():
        raise HTTPException(409, "This case selection expired. Load the cases again.")
    from experiments.stage_c_replay import reconstruct_cases, replay_report, DEFAULT_POOL_SOURCE, StreamError
    try:
        rows = json.loads(cases) if cases else entry.saved_inputs(symbol, discovery_id)[2]["cases"]
        items = None
        if reconstruct or policy_version in ("proposed_v1", "risk_v4"):
            from . import entry_hype
            url = entry_hype._url() if symbol == "HYPE" else (config.AAVE_PRESTATE_RPC_URL or DEFAULT_POOL_SOURCE)
            rows, items, provider = await reconstruct_cases(symbol, rows, url)
        pinned = entry.freeze(symbol, rows)
        response = {"cohort": pinned}
        if include_replay and items:
            from .stage_c_evidence import canonical
            report = replay_report(symbol, discovery_id, pinned, rows, items, provider)
            # Keep bytes stable. A browser round trip can change numbers covered by the digest.
            response["replay_json"] = canonical(report) + "\n"
        return response
    except (StreamError, httpx.HTTPError, asyncio.TimeoutError, onchain.ChainError) as error:
        raise HTTPException(502, "Historical replay provider unavailable.") from error
    except (ValueError, KeyError) as error:
        raise HTTPException(400, "Invalid case selection or replay evidence.") from error


@app.get("/api/entry/{symbol}")
async def run_entry(symbol: str, cohort: str | None = None, policy_version: str = "pilot_v1",
                    profile: str = pipeline.DEFAULT_DEBATE_PROFILE):
    if profile not in (pipeline.DEFAULT_DEBATE_PROFILE, pipeline.REVIEW_PROFILE):
        raise HTTPException(422, "Unknown paper debate profile")
    if policy_version not in entry.POLICIES:
        raise HTTPException(422, "Unknown entry policy")
    symbol = _entry_symbol(symbol)
    if cohort:
        try:
            entry.saved_inputs(symbol, cohort)
        except (KeyError, ValueError) as error:
            raise HTTPException(404, "Unknown entry cohort for this asset") from error

    async def stream():
        started = datetime.now(timezone.utc)
        market = {}
        question = f"Assess the daily paper long setup for {symbol}."
        yield _event("progress", {"stage": "B", "message": "Finding lending cases and reading account risk."})
        data = {"cases": []}
        risks = []
        try:
            data = await asyncio.wait_for(entry.get_cases(app.state.http, app.state.redis, symbol,
                                                         started, cohort), timeout=100)
            risks = await entry.wallet_reads(app.state.http, app.state.redis, symbol, data["cases"])
        except Exception as error:
            data["error"] = str(error) or "Lending request timed out"
        risks = observation_cutoff.wallets_at_cutoff(risks, datetime.now(timezone.utc))
        chain = entry.debate_inputs(data["cases"], risks, data.get("cohort"))
        yield _event("progress", {"stage": "A", "message": "Checking market facts and running the paper debate."})
        try:
            async for name, item in _analysis_events(symbol, question, "paper", profile, chain=chain):
                if name == "facts":
                    market["as_of"] = item["as_of"]
                    market["lending"] = chain
                    if "eth_prediction" in item:
                        market["eth_prediction"] = item["eth_prediction"]
                    market["headlines_status"] = item.get("headlines_status", "available")
                    daily = item["technical"]["1d"]
                    market["levels"] = {"reference_entry": daily.get("entry"), "stop_loss": daily.get("stop_loss"),
                                        "take_profit": daily.get("take_profit")}
                elif name == "synthesis":
                    market.update(item)
                    if policy_version == market_grade.VERSION and market.get("market_grade"):
                        market["market_grade"] = market_grade.grade(market.get("trade_decision"), market["market_grade"]["inputs"])
                elif name == "error":
                    market["error"] = item["message"]
                    market["token_usage"] = item.get("token_usage")
                elif name == "debate":
                    yield _event("progress", {"stage": "A", "message": f"Debate round {item['round']} completed."})
                elif name == "review_progress":
                    yield _event("progress", {"stage": "A", "message": item["message"]})
        except Exception as error:
            market["error"] = str(error) or "Market analysis unavailable"
        yield _event("market", market)
        decision_time = datetime.now(timezone.utc)
        original = risks
        risks = observation_cutoff.wallets_at_cutoff(risks, decision_time)
        expired = [r["case_id"] for old, r in zip(original, risks) if old.get("usable") and not r.get("usable")]
        if expired:
            data["freshness_warning"] = {
                "case_ids": expired, "debated_usable": chain["counts"]["usable_wallets"],
                "decision_usable": len(entry.linked_wallets(data["cases"], risks))}
        yield _event("lending", {**data, "wallets": risks})
        yield _event("progress", {"stage": "C", "message": "Checking matching pre-transaction evidence and reviews."})
        try:
            cases = entry.historical_cases(symbol, data)
        except Exception as error:
            cases = [{**c, "review_final": False} for c in data["cases"]]
            data["error"] = str(error) or "Review data unavailable"
        result = entry.decision(market, cases, risks, policy_version)
        yield _event("result", {**result, "freshness_warning": data.get("freshness_warning"), "symbol": symbol, "network": entry.ROUTES[symbol][0],
                                "protocol": entry.ROUTES[symbol][1], "cases": cases, "error": data.get("error"),
                                "started_at": started.isoformat(), "decision_at": decision_time.isoformat()})

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/api/analyze")
async def analyze(q: str, mode: str = "debate", profile: str | None = None):
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of: {', '.join(MODES)}")
    if profile is None:
        profile = "baseline" if mode == "single" else pipeline.DEFAULT_DEBATE_PROFILE
    if profile not in pipeline.DEBATE_PROFILES or (mode == "single" and profile != "baseline"):
        raise HTTPException(400, "Use baseline for single mode. Debate profiles: " + ", ".join(pipeline.DEBATE_PROFILES))
    q = " ".join(q.split())
    symbol = question_scope.single_asset(q)
    if symbol is None:
        raise HTTPException(400, question_scope.REFUSAL)
    return StreamingResponse(_analysis(symbol, q, mode, profile), media_type="text/event-stream")


@app.get("/api/intent-study")
def intent_study_results():
    """The thesis's Aave intent study, read from its saved files. No network requests, no model."""
    from experiments import intent_study  # an experiment's files, so imported only when asked for

    if not intent_study.OBSERVATIONS.exists():
        raise HTTPException(404, "Not collected yet: run python -m experiments.intent_study collect")
    stored = json.loads(intent_study.OBSERVATIONS.read_text(encoding="utf-8-sig"))
    saved = [intent_study.RESULTS / name for name in ("intent_study.json", "intent_study_ai.json", "intent_study_panel.json")]
    evaluation, provisional, panel = (json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None for path in saved)
    inputs = intent_study.annotation_inputs(stored)
    review = annotation.evaluation(*inputs,
                                   path=intent_study.RESULTS / annotation.DB_PATH.name)
    report_round = evaluation.get("annotation", {}) if evaluation else {}
    if evaluation and (review["status"] == "STALE" or (report_round and (
        report_round.get("round_id") != review["round_id"]
        or report_round.get("fingerprint") != review["fingerprint"]
        or (evaluation["status"] == "EVALUATED" and review["status"] != "READY")
    ))):
        evaluation = {"status": "STALE", "macro_f1": None,
                      "blocked_by": ["The saved evaluation uses a different evidence or review version. Run evaluate after the current round is complete."]}
    elif evaluation and evaluation["status"] == "EVALUATED" and not report_round:
        evaluation = {"status": "STALE", "macro_f1": None,
                      "blocked_by": ["The saved evaluation predates independent review and adjudication."]}
    summary = intent_study.summary(stored["observations"], review, evaluation, provisional)
    # `panel` is the run on one human and two AI annotators (`evaluate-panel`), kept apart from the other two.
    markets = {o["id"]: related_markets(e["token"] for e in o["target"]) for o in stored["observations"]
               if o["cohort"] == intent_study.CONFIRMATORY}
    cases = [{**packet, "markets": markets[packet["id"]]} for packet in inputs[0] if packet["id"] in markets]
    return {**summary, "cases": cases, "panel": panel, "annotation": {key: value for key, value in review.items()
                                                      if key not in ("labels", "initial_labels")}}


class Label(BaseModel):
    round_id: int
    label: str
    evidence: str = ""
    evidence_citation: str | None = None


class Submission(BaseModel):
    round_id: int
    reviewer_id: str


class Adjudication(BaseModel):
    round_id: int
    label: str
    reason: str
    adjudicator: str
    evidence_citation: str | None = None


def _annotation_request(operation, *args, asset=None, cohort=None, **kwargs):
    from experiments import intent_study

    try:
        if asset is not None or cohort is not None:
            asset = _entry_symbol(asset or "")
            inputs = entry.saved_inputs(asset, cohort)
            path = entry.round_path(asset, cohort)
        else:
            path = intent_study.RESULTS / annotation.DB_PATH.name
            try:
                inputs = intent_study.annotation_inputs()
            except FileNotFoundError:
                inputs = ([], intent_study.CLASSES, None)
        return operation(*args, *inputs, path=path, **kwargs)
    except annotation.RoundConflict as error:
        raise HTTPException(409, str(error)) from error
    except KeyError as error:
        raise HTTPException(404, "Unknown reviewer or case.") from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/intent-labels/{reviewer}")
def intent_label_cases(reviewer: str, asset: str | None = None, cohort: str | None = None):
    """One reviewer's evidence and their own labels."""
    from experiments import intent_study

    current = _annotation_request(annotation.reviewer_view, reviewer, asset=asset, cohort=cohort)
    if current is not None:
        return current
    return {"classes": intent_study.CLASSES, "cases": intent_study.label_cases(reviewer), "legacy": True}


@app.put("/api/intent-labels/{reviewer}/{case_id}")
def intent_label_save(reviewer: str, case_id: str, body: Label, asset: str | None = None, cohort: str | None = None):
    _annotation_request(annotation.save_label, reviewer, body.round_id, case_id, body.label.strip().upper(),
                        body.evidence.strip(), asset=asset, cohort=cohort, evidence_citation=body.evidence_citation)
    return {"saved": True}


@app.post("/api/intent-labels/{reviewer}/submission")
def intent_label_submit(reviewer: str, body: Submission, asset: str | None = None, cohort: str | None = None):
    return {"submitted_at": _annotation_request(annotation.submit, reviewer, body.round_id,
                                                 asset=asset, cohort=cohort, identity=body.reviewer_id)}


@app.get("/api/intent-adjudication")
def intent_adjudication_cases(asset: str | None = None, cohort: str | None = None):
    return _annotation_request(annotation.adjudicator_view, asset=asset, cohort=cohort)


@app.put("/api/intent-adjudication/{case_id}")
def intent_adjudication_save(case_id: str, body: Adjudication, asset: str | None = None, cohort: str | None = None):
    return _annotation_request(annotation.adjudicate, body.round_id, case_id, body.label.strip().upper(),
                               body.reason, body.adjudicator, asset=asset, cohort=cohort, evidence_citation=body.evidence_citation)


@app.get("/api/history")
async def history():
    rows = await app.state.db.fetch(
        "SELECT id, created_at, symbol, question, mode, model, report->>'verdict' AS verdict,"
        " CASE WHEN jsonb_typeof(report->'ungrounded') = 'array' THEN jsonb_array_length(report->'ungrounded')"
        " ELSE 0 END AS ungrounded, latency_ms,"
        " report->'narrative_masks' AS narrative_masks, (report->>'audit_removed_figures')::int AS audit_removed_figures,"
        " (SELECT sum(value::int) FROM jsonb_each_text(CASE"
        " WHEN jsonb_typeof(report #> '{risk_review,evidence,masked_passages}') = 'object'"
        " THEN report #> '{risk_review,evidence,masked_passages}'"
        " WHEN jsonb_typeof(report->'narrative_masks') = 'object' THEN report->'narrative_masks' ELSE '{}'::jsonb END))"
        " AS masked_passages"
        " FROM analyses ORDER BY id DESC LIMIT 20")
    result = []
    for row in rows:
        item = {**dict(row), "created_at": row["created_at"].isoformat()}
        if isinstance(item.get("narrative_masks"), str):
            item["narrative_masks"] = json.loads(item["narrative_masks"])
        result.append(item)
    return result
