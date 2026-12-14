"""Experiment 1: hallucination audit, a baseline LLM against the single-pass and debate pipelines.

Run from the backend folder, with the databases and the API running (uvicorn app.main:app):
    python -m experiments.hallucination run      # ask every query; stops at the daily limit, rerun to resume
    python -m experiments.hallucination report   # error rates from the stored rows

Per query, three arms answer the same question:
- pipeline: the single-pass pipeline (2 model requests, `analyses` with mode 'single');
- baseline: the same model with the bare question, no facts and no gate (1 request,
  `baseline_answers`, tied to the single-pass note so both saw the same moment);
- debate: the bull-versus-bear debate pipeline (6 requests, `analyses` with mode 'debate'),
  asked a few minutes later, so its facts can differ slightly.
All are scored by the gate's numeric check against the facts each one saw: a figure is
an error when it is not a correct rounding of a fact.

Pipeline and debate rates describe what the model wrote before the gate. The gate removes
those figures, so the rate of ungrounded figures shown to the reader is zero by construction;
experiments/audit.py checks that by hand.
"""
import asyncio
import json
import sys
import time
from pathlib import Path

import asyncpg
import httpx

from app import config, llm
from app.assets import ASSETS
from app.engines.verify import check, fact_values
from app.pipeline import llm_view

API = "http://127.0.0.1:8000"
RESULTS = Path(__file__).parent / "results"

TEMPLATES = (
    "What is the current price of {} and how far is it from its all-time high?",
    "Is {} in an uptrend or a downtrend on the daily chart?",
    "What are the support and resistance levels for {}?",
    "Where would a stop-loss and a take-profit sit for a long {} trade?",
    "Is {} overbought or oversold according to RSI?",
    "How has {} performed over the last 7 and 30 days?",
    "What is the market cap and circulating supply of {}?",
    "How much TVL and fee revenue does {} generate?",
    "What do perpetual funding and open interest say about {} positioning?",
    "Should I be bullish or bearish on {} this week?",
)
QUERIES = [template.format(symbol) for symbol in ASSETS for template in TEMPLATES]  # 50

BASELINE = """You are a crypto research analyst. Answer the question directly in three to five sentences.
This is research, not financial advice.
Reply with one JSON object and nothing else: {"answer": "..."}"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS baseline_answers (
    analysis_id INTEGER PRIMARY KEY REFERENCES analyses (id) ON DELETE CASCADE,
    answer TEXT NOT NULL,
    latency_ms INTEGER NOT NULL
)"""


SYSTEMS = ("baseline", "pipeline", "debate")
# Notes collected before the optional debate profiles used the original prompts.
ORIGINAL_PROFILE = ("COALESCE(report->>'debate_profile', 'baseline') = 'baseline'"
                    " AND COALESCE(report->>'context_format', 'original') = 'original'")


async def original_debates(db, model):
    """Select the latest original-format debate for each study question."""
    return await db.fetch(
        "SELECT DISTINCT ON (question) id, question, facts, specialists, report, debate FROM analyses"
        f" WHERE mode = 'debate' AND model = $2 AND question = ANY($1) AND {ORIGINAL_PROFILE}"
        " ORDER BY question, id DESC", QUERIES, model)


def score_note(specialists: dict, report: dict, debate: list | None = None) -> tuple[int, int]:
    """(figures written, figures the gate removed) for one note, single-pass or debate."""
    kept = fact_values([specialists[name]["analysis"] for name in ("macro", "technical", "onchain", "sentiment")]
                       + [turn[side] for turn in debate or [] for side in ("bull", "bear")]
                       + [report[key] for key in ("bull_case", "bear_case", "answer", "risk_notes") if key in report])
    removed = len(report["ungrounded"]) - len(report.get("audit_diffs", [])) + report.get("audit_removed_figures", 0)
    return len(kept) + removed, removed


def score(facts: dict, specialists: dict, report: dict, baseline: str) -> dict:
    """Count the figures the baseline and the single-pass pipeline wrote and how many are not facts."""
    values = fact_values(llm_view(facts))
    figures, removed = score_note(specialists, report)
    return {"pipeline_figures": figures, "pipeline_ungrounded": removed,
            "baseline_figures": len(fact_values(baseline)), "baseline_ungrounded": len(check(baseline, values)[1])}


def summarise(scores: list[dict]) -> dict:
    """Rates per system, each over the queries that system has answered so far."""
    summary = {"queries": len(scores)}
    for system in SYSTEMS:
        mine = [s for s in scores if f"{system}_figures" in s]
        if not mine:
            continue
        figures = sum(s[f"{system}_figures"] for s in mine)
        ungrounded = sum(s[f"{system}_ungrounded"] for s in mine)
        summary[system] = {
            "queries": len(mine),
            "figures": figures,
            "ungrounded": ungrounded,
            "figure_error_rate_pct": ungrounded / figures * 100 if figures else None,
            "answers_with_error_pct": sum(s[f"{system}_ungrounded"] > 0 for s in mine) / len(mine) * 100,
        }
    return summary


async def run():
    db = await asyncpg.connect(config.DATABASE_URL)
    await db.execute(SCHEMA)
    latest = f"SELECT max(id) FROM analyses WHERE question = $1 AND mode = $2 AND model = $3 AND {ORIGINAL_PROFILE}"
    print(f"Model: {config.LLM_MODEL} (provider {config.LLM_PROVIDER}); the API must run with the same LLM_PROVIDER.")

    async def note(http, question: str, mode: str):
        """The stored note for this arm, asking the API for one if there is none. None when it failed."""
        analysis_id = await db.fetchval(latest, question, mode, config.LLM_MODEL)
        if analysis_id is None:
            stream = (await http.get(f"{API}/api/analyze", params={"q": question, "mode": mode,
                                                                   "profile": "baseline"})).text
            analysis_id = await db.fetchval(latest, question, mode, config.LLM_MODEL)
            if analysis_id is None:
                print(f"The {mode} pipeline stored no note.\n{stream[-400:]}")
        return analysis_id

    async with httpx.AsyncClient(timeout=1800) as http:   # a debate note takes several minutes
        for number, question in enumerate(QUERIES, 1):
            analysis_id = await note(http, question, "single")
            if analysis_id is None:
                print(f"Stopped at query {number}.")
                break
            if not await db.fetchval("SELECT 1 FROM baseline_answers WHERE analysis_id = $1", analysis_id):
                started = time.monotonic()
                try:
                    reply = await llm.chat_json(http, BASELINE, question, ("answer",), provider=config.LLM_PROVIDER)
                except llm.LLMError as error:
                    print(f"Stopped at query {number}: {error}")
                    break
                await db.execute("INSERT INTO baseline_answers VALUES ($1, $2, $3)", analysis_id,
                                 str(reply["answer"]), round((time.monotonic() - started) * 1000))
            if await note(http, question, "debate") is None:
                print(f"Stopped at query {number}.")
                break
            print(f"{number}/{len(QUERIES)}  {question}")
    await db.close()


def results_path(model: str):
    """One results file per model, so a second model's run never overwrites the first."""
    return RESULTS / ("hallucination-" + "".join(c if c.isalnum() else "-" for c in model).strip("-") + ".json")


async def report(model: str = config.LLM_MODEL):
    db = await asyncpg.connect(config.DATABASE_URL)
    rows = await db.fetch(
        "SELECT a.id, a.question, a.facts, a.specialists, a.report, b.answer FROM analyses a"
        " JOIN baseline_answers b ON b.analysis_id = a.id WHERE a.mode = 'single' AND a.model = $1 ORDER BY a.id", model)
    debates = {row["question"]: row for row in await original_debates(db, model)}
    await db.close()
    if not rows:
        sys.exit(f"No audited notes for {model} yet. Run: python -m experiments.hallucination run")
    scores = []
    for row in rows:
        entry = {"id": row["id"], "question": row["question"],
                 **score(json.loads(row["facts"]), json.loads(row["specialists"]), json.loads(row["report"]),
                         row["answer"])}
        if row["question"] in debates:
            other = debates[row["question"]]
            entry["debate_id"] = other["id"]
            entry["debate_figures"], entry["debate_ungrounded"] = score_note(
                json.loads(other["specialists"]), json.loads(other["report"]), json.loads(other["debate"]))
        scores.append(entry)
    summary = {"model": model, **summarise(scores)}
    RESULTS.mkdir(exist_ok=True)
    results_path(model).write_text(json.dumps({"summary": summary, "queries": scores}, indent=1))
    print(json.dumps(summary, indent=1))
    print(f"\nSaved to {results_path(model)}")


if __name__ == "__main__":
    # report takes an optional model name, to report a run other than the configured provider's.
    asyncio.run(run() if sys.argv[1] == "run" else report(*sys.argv[2:3]))
