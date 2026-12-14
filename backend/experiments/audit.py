"""Experiment 1, independent check: a hand-marked audit of a sample of answers.

The automatic score in experiments/hallucination.py uses the gate's own numeric check, so it
cannot see the gate's mistakes, and the pipeline's shown error rate is zero by construction.
This audit asks a person instead. Run it after `hallucination run` has covered all 50 queries
(the sample is drawn from the audited queries that exist at that moment):

    python -m experiments.audit sheet      # 4 random queries per asset (fixed seed): two sheets
    (mark both sheets by hand, then save them as "CSV UTF-8")
    python -m experiments.audit report     # true error rates and gate accuracy from the marks

audit_figures.csv lists every figure either system wrote; pipeline figures appear as the model
wrote them, before the gate. Mark `verdict` as:
    correct      FACTS support the figure for what the sentence claims
    wrong        FACTS contradict it (including a real fact used for the wrong thing)
    unsupported  not in FACTS at all (invented, or outside knowledge that cannot be checked)
Leave it blank to skip a figure. `nearest_fact` is only a reading aid. The sheet hides which
system wrote each figure and what the gate decided; audit_key.json keeps both, joined by row_id.

audit_answers.csv: does each final answer, as the reader sees it, answer the question?
Mark yes, partly or no in both columns.
"""
import asyncio
import csv
import json
import math
import random
import sys
from collections import Counter

import asyncpg

from app import config
from app.engines.verify import REDACTED, _figures, _grounded, fact_values
from app.pipeline import llm_view
from experiments.hallucination import RESULTS, original_debates

SEED = 7
FIGURES = RESULTS / "audit_figures.csv"
ANSWERS = RESULTS / "audit_answers.csv"
KEY = RESULTS / "audit_key.json"
VERDICTS = ("correct", "wrong", "unsupported")
RATINGS = ("yes", "partly", "no")
# Every pipeline string that can hold a figure, in the order the gate visits them, which is the
# order of `ungrounded`. Stances and the verdict are forced to fixed words, so they hold none.
PANEL = ("macro", "technical", "onchain", "sentiment")
REPORT = ("bull_case", "bear_case", "confidence", "answer", "risk_notes")  # risk_notes: debate notes only
SYSTEMS = ("baseline", "pipeline", "debate")


def restore(specialists: dict, report: dict, debate: list | None = None) -> dict[str, str]:
    """A note's texts as the model wrote them: each REDACTED gets its removed figure back.

    The gate saw the panel, then each debate round (bull, then bear), then the report.
    """
    texts = {f"{name}.analysis": specialists[name]["analysis"] for name in PANEL}
    for turn in debate or []:
        texts |= {f"round{turn['round']}.{side}": turn[side] for side in ("bull", "bear")}
    texts |= {key: report[key] for key in REPORT if key in report}
    removed = list(report["ungrounded"])
    if report.get("audit_diffs"):
        removed = removed[:-len(report["audit_diffs"])]
        # Published notes withhold rejected passages. Keep those holes explicit
        # so they cannot consume another field's final-gate value.
        for field, count in report.get("narrative_masks", {}).items():
            if field in texts:
                texts[field] = texts[field].replace(REDACTED, "[masked in role audit]", count)
    if sum(text.count(REDACTED) for text in texts.values()) != len(removed):
        raise ValueError(f"{REDACTED} markers do not match the {len(removed)} removed figures")
    restored = {}
    for field, text in texts.items():
        parts = text.split(REDACTED)
        restored[field] = parts[0] + "".join(removed.pop(0) + part for part in parts[1:])
    return restored


def _context(text: str, start: int, end: int, width: int = 80) -> str:
    """The figure in [[ ]] with up to `width` characters either side."""
    before = ("..." if start > width else "") + text[max(0, start - width):start]
    after = text[end:end + width] + ("..." if end + width < len(text) else "")
    return f"{before}[[{text[start:end]}]]{after}"


def _facts_with_paths(obj, path: str = "") -> list[tuple[str, float]]:
    """Like `fact_values`, but each value keeps where it came from: ("technical.daily.rsi_14", 45.3)."""
    if isinstance(obj, bool) or obj is None:
        return []
    if isinstance(obj, (int, float)):
        return [(path, float(obj))]
    if isinstance(obj, str):
        return [(path, value) for value in fact_values(obj)]
    items = obj.items() if isinstance(obj, dict) else enumerate(obj)
    return [pair for key, child in items for pair in _facts_with_paths(child, f"{path}.{key}" if path else str(key))]


def _nearest(stated: float, facts: list[tuple[str, float]]) -> str:
    if not facts:
        return ""
    path, value = min(facts, key=lambda fact: abs(abs(float(fact[1])) - float(stated)) / max(abs(float(fact[1])), float(stated), 1e-9))
    return f"{path} = {value:,.12g}"


def build(rows: list[dict], per_asset: int = 4, seed: int = SEED):
    """Sample `per_asset` queries per asset; return (figure rows, hidden key, answer rows)."""
    rng = random.Random(seed)
    by_asset = {}
    for row in rows:
        by_asset.setdefault(row["symbol"], []).append(row)
    sample = sorted((row for symbol in sorted(by_asset)
                     for row in rng.sample(by_asset[symbol], min(per_asset, len(by_asset[symbol])))),
                    key=lambda row: row["id"])
    figures, key, answers = [], [], []
    for row in sample:
        debate = row.get("debate_note")
        # Each note is checked against the facts it saw; the debate note was asked minutes later.
        sources = [({"baseline": row["baseline"]}, row["facts"]),
                   ({f"pipeline.{f}": t for f, t in restore(row["specialists"], row["report"]).items()}, row["facts"])]
        if debate:
            sources.append(({f"debate.{f}": t for f, t in restore(debate["specialists"], debate["report"],
                                                                   debate["debate"]).items()}, debate["facts"]))
        found = []
        for texts, facts in sources:
            view = llm_view(facts)
            values, paths = fact_values(view), _facts_with_paths(view)
            for field, text in texts.items():
                for start, end, stated, tolerance, negative in _figures(text):
                    found.append((
                        {"query_id": row["id"], "symbol": row["symbol"], "question": row["question"],
                         "figure": text[start:end], "context": _context(text, start, end),
                         "nearest_fact": _nearest(stated, paths), "verdict": "", "note": ""},
                        {"system": field.split(".")[0], "field": field,
                         "gate": "kept" if _grounded(stated, tolerance, negative, values) else "removed"},
                    ))
        rng.shuffle(found)  # so the order does not reveal which system wrote a figure
        for shown, hidden in found:
            row_id = len(key) + 1
            figures.append({"row_id": row_id, **shown})
            key.append({"row_id": row_id, **hidden})
        answers.append({"query_id": row["id"], "symbol": row["symbol"], "question": row["question"],
                        "baseline_answer": row["baseline"], "pipeline_answer": row["report"]["answer"],
                        "debate_answer": debate["report"]["answer"] if debate else "",
                        "baseline_answers_question": "", "pipeline_answers_question": "",
                        "debate_answers_question": "", "note": ""})
    return figures, key, answers


def _rate(count: int, total: int) -> dict:
    """count of total as a percentage, with a 95% Wilson interval (sound for small samples)."""
    if not total:
        return {"count": 0, "of": 0, "pct": None, "ci95": None}
    z, p = 1.96, count / total
    centre = (p + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return {"count": count, "of": total, "pct": p * 100, "ci95": [(centre - half) * 100, (centre + half) * 100]}


def _marks(rows: list[dict], column: str, allowed: tuple[str, ...]) -> list[tuple[dict, str]]:
    """(row, mark) for every marked row; blank marks are skipped, anything else not allowed is an error."""
    marked = []
    for row in rows:
        mark = (row.get(column) or "").strip().lower()
        if mark and mark not in allowed:
            raise ValueError(f"{column} must be one of {allowed}, not {row[column]!r} (row {row.get('row_id', row['query_id'])})")
        if mark:
            marked.append((row, mark))
    return marked


def evaluate(figures: list[dict], key: list[dict], answers: list[dict]) -> dict:
    hidden = {int(item["row_id"]): item for item in key}
    judged = [{**hidden[int(row["row_id"])], "error": verdict != "correct"}
              for row, verdict in _marks(figures, "verdict", VERDICTS)]
    result = {"figures": len(figures), "judged": len(judged)}
    for system in SYSTEMS:
        mine = [item for item in judged if item["system"] == system]
        result[system] = {"human_error_rate": _rate(sum(item["error"] for item in mine), len(mine)),
                          "gate_error_rate": _rate(sum(item["gate"] == "removed" for item in mine), len(mine))}
        if system != "baseline":
            shown = [item for item in mine if item["gate"] == "kept"]
            result[system]["errors_shown_to_reader"] = _rate(sum(item["error"] for item in shown), len(shown))
    cells = Counter((item["gate"] == "removed", item["error"]) for item in judged)
    caught, false_alarm, missed, passed = cells[True, True], cells[True, False], cells[False, True], cells[False, False]
    result["gate"] = {"removed_and_wrong": caught, "removed_but_correct": false_alarm,
                      "kept_but_wrong": missed, "kept_and_correct": passed,
                      "precision": _rate(caught, caught + false_alarm), "recall": _rate(caught, caught + missed)}
    result["answers_question"] = {}
    for system in SYSTEMS:
        marks = [mark for _, mark in _marks(answers, f"{system}_answers_question", RATINGS)]
        result["answers_question"][system] = {rating: marks.count(rating) for rating in RATINGS}
    return result


def _write(path, rows: list[dict]):
    with path.open("w", newline="", encoding="utf-8-sig") as file:  # the BOM lets Excel read UTF-8
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _read(path) -> list[dict]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            return list(csv.DictReader(file))
    except UnicodeDecodeError:
        sys.exit(f"{path.name} is not UTF-8. In Excel use Save As, then 'CSV UTF-8 (Comma delimited)'.")


async def sheet(per_asset: int = 4):
    if FIGURES.exists() or ANSWERS.exists():
        sys.exit(f"{FIGURES.name} or {ANSWERS.name} already exists and may hold your marks. Rename it first.")
    db = await asyncpg.connect(config.DATABASE_URL)
    rows = await db.fetch(
        "SELECT a.id, a.symbol, a.question, a.facts, a.specialists, a.report, b.answer"
        " FROM analyses a JOIN baseline_answers b ON b.analysis_id = a.id"
        " WHERE a.mode = 'single' AND a.model = $1 ORDER BY a.id", config.LLM_MODEL)
    debates = {row["question"]: {"facts": json.loads(row["facts"]), "specialists": json.loads(row["specialists"]),
                                 "report": json.loads(row["report"]), "debate": json.loads(row["debate"])}
               for row in await original_debates(db, config.LLM_MODEL)}
    await db.close()
    if not rows:
        sys.exit("No audited notes yet. Run: python -m experiments.hallucination run")
    figures, key, answers = build([{"id": row["id"], "symbol": row["symbol"], "question": row["question"],
                                    "facts": json.loads(row["facts"]), "specialists": json.loads(row["specialists"]),
                                    "report": json.loads(row["report"]), "baseline": row["answer"],
                                    "debate_note": debates.get(row["question"])} for row in rows],
                                  per_asset)
    if not figures:
        sys.exit("The sampled answers contain no figures; nothing to mark.")
    RESULTS.mkdir(exist_ok=True)
    _write(FIGURES, figures)
    _write(ANSWERS, answers)
    KEY.write_text(json.dumps(key, indent=1))
    print(f"{len(answers)} queries sampled from {len(rows)}: {len(figures)} figures to mark.\n"
          f"Mark {FIGURES}\nand  {ANSWERS}\nthen run: python -m experiments.audit report")


def report():
    if not FIGURES.exists():
        sys.exit("No audit sheet yet. Run: python -m experiments.audit sheet")
    result = evaluate(_read(FIGURES), json.loads(KEY.read_text()), _read(ANSWERS))
    (RESULTS / "audit.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    print(f"\nSaved to {RESULTS / 'audit.json'}")


if __name__ == "__main__":
    if sys.argv[1] == "sheet":
        asyncio.run(sheet(*map(int, sys.argv[2:3])))
    else:
        {"report": report}[sys.argv[1]]()
