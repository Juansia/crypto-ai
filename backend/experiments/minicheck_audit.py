"""Offline review of saved debate prose with MiniCheck (EMNLP 2024).

From backend:
  python -m experiments.minicheck_audit export 39 note.json
  python -m experiments.minicheck_audit score note.json review.json

Export needs the project database. Score needs MiniCheck from
https://github.com/Liyan06/MiniCheck, accelerate, the Flan-T5-Large checkpoint
and NLTK punkt_tab data. Once provisioned, scoring can run without network or DB.
"""
import argparse
import asyncio
import json
import re
from pathlib import Path

MODEL = "lytang/MiniCheck-Flan-T5-Large"
QUERY = """
    SELECT id, symbol, mode, model, created_at, facts, specialists, debate, report
    FROM analyses WHERE id = $1
"""


async def load_note(note_id):
    import asyncpg
    from app import config

    conn = await asyncpg.connect(config.DATABASE_URL, timeout=10)
    try:
        row = await conn.fetchrow(QUERY, note_id)
        if row is None:
            raise ValueError(f"No saved analysis with id {note_id}")
        note = dict(row)
        note["created_at"] = note["created_at"].isoformat()
        for field in ("facts", "specialists", "debate", "report"):
            if isinstance(note[field], str):
                note[field] = json.loads(note[field])
        return note
    finally:
        await conn.close()


def prepare(note):
    from app.pipeline import llm_view

    prose = {}
    for key in ("macro", "technical", "onchain", "sentiment"):
        prose[f"specialists.{key}"] = note["specialists"].get(key, {}).get("analysis")
    for turn in note["debate"] or []:
        for side in ("bull", "bear"):
            prose[f"round.{turn['round']}.{side}"] = turn.get(side)
    for key in ("bull_case", "bear_case", "risk_notes", "answer"):
        prose[f"synthesis.{key}"] = note["report"].get(key)
    review = note["report"].get("risk_review") or {}
    for key in ("disagreement", "reconsider_if"):
        prose[f"manager.{key}"] = review.get(key)
    for key, value in review.get("research", {}).items():
        prose[f"research.{key}"] = value
    for role, opinion in review.get("reviewers", {}).items():
        for key in ("rationale", "warning"):
            prose[f"review.{role}.{key}"] = opinion.get(key)
    for role, rows in review.get("evidence", {}).get("roles", {}).items():
        for i, row in enumerate(rows):
            prefix = "specialists." if role in ("macro", "technical", "onchain", "sentiment") else ""
            prose[f"{prefix}citation.{role}.{i}"] = row["claim"]
    # The saved prose has already passed the production numeric gate.
    return {"schema": 1, "note": {k: note[k] for k in ("id", "symbol", "mode", "model", "created_at")},
            "snapshot_time": note["facts"]["as_of"], "facts": llm_view(note["facts"]),
            "passages": {k: v for k, v in prose.items() if isinstance(v, str) and v.strip()}}


def evidence_lines(value, path=()):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from evidence_lines(child, (*path, key))
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from evidence_lines(child, (*path, str(i + 1)))
    else:
        label = " ".join(path).replace("_", " ")
        yield f"{label}: {value if value is not None else 'unavailable'}."


def score(packet, checker):
    if packet.get("schema") != 1 or not packet.get("facts"):
        raise ValueError("Expected an exported MiniCheck note containing its source facts")
    facts = packet["facts"]
    evidence = "\n".join(evidence_lines(facts))
    panel_evidence = "\n".join(evidence_lines({k: v for k, v in facts.items() if k != "analogues"}))
    sentences, docs, claims = [], [], []
    for stage, passage in packet["passages"].items():
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", passage.strip()):
            row = {"stage": stage, "sentence": sentence}
            sentences.append(row)
            if "[unverified]" in sentence:
                row["status"] = "already_redacted"
                continue
            docs.append(panel_evidence if stage.startswith("specialists.") else evidence)
            claims.append(sentence)
    if claims:
        labels, probabilities, chunks, chunk_scores = checker.score(docs=docs, claims=claims)
        scored = (row for row in sentences if "status" not in row)
        for row, label, prob, pieces, scores in zip(scored, labels, probabilities, chunks, chunk_scores, strict=True):
            row.update(status="supported" if label else "review", support_score=float(prob),
                       strongest_chunk=pieces[max(range(len(scores)), key=scores.__getitem__)])
    return {**packet, "checker": MODEL, "sentences": sentences,
            "interpretation": "Review flags against the source and distinguish factual assertions from forecasts."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("note_id", type=int)
    export.add_argument("output", type=Path)
    audit = commands.add_parser("score")
    audit.add_argument("input", type=Path)
    audit.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Output already exists: {args.output}")
    if args.command == "export":
        result = prepare(asyncio.run(load_note(args.note_id)))
    else:
        packet = json.loads(args.input.read_text(encoding="utf-8"))
        try:
            from minicheck.minicheck import MiniCheck
        except ImportError as error:
            parser.error(f"Scoring requires the optional MiniCheck package and its dependencies: {error}")
        result = score(packet, MiniCheck(model_name="flan-t5-large"))
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
