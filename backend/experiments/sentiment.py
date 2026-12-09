"""Experiment 2: sentiment accuracy on hand-labelled headlines.

Run from the backend folder:
    python -m experiments.sentiment collect   # append the current CoinDesk headlines, unlabelled
    python -m experiments.sentiment run       # one model request per labelled headline; rerun to resume
    python -m experiments.sentiment report    # confusion matrix, precision, recall, F1, latency

Label by hand in experiments/headlines.csv: write bullish, bearish or neutral in the
`label` column. Rows without a valid label are skipped. No database is needed.
"""
import asyncio
import csv
import json
import sys
import time
from pathlib import Path

import httpx
import pandas as pd

from app import llm, sources
from app.pipeline import STANCES, _stance

HEADLINES = Path(__file__).parent / "headlines.csv"
RESULTS = Path(__file__).parent / "results"
PREDICTIONS = RESULTS / "sentiment_predictions.jsonl"

PROMPT = """Classify the market impact of this crypto news headline as bullish, bearish or neutral.
Reply with one JSON object and nothing else: {"label": "bullish|bearish|neutral"}"""


def _rows() -> list[dict]:
    if not HEADLINES.exists():
        return []
    with HEADLINES.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def _predictions() -> list[dict]:
    if not PREDICTIONS.exists():
        return []
    return [json.loads(line) for line in PREDICTIONS.read_text(encoding="utf-8").splitlines()]


def evaluate(rows: list[dict]) -> dict:
    """Metrics from rows of {label, predicted, latency_ms}. Matrix rows are the hand labels."""
    frame = pd.DataFrame(rows)
    matrix = pd.crosstab(frame["label"], frame["predicted"]).reindex(index=STANCES, columns=STANCES, fill_value=0)
    per_class = {}
    for label in STANCES:
        hits, predicted, actual = int(matrix.loc[label, label]), int(matrix[label].sum()), int(matrix.loc[label].sum())
        precision = hits / predicted if predicted else 0.0
        recall = hits / actual if actual else 0.0
        f1 = 2 * precision * recall / (precision + recall) if hits else 0.0
        per_class[label] = {"precision": precision, "recall": recall, "f1": f1, "support": actual}
    latency = frame["latency_ms"].quantile([0.5, 0.95, 0.99])
    return {
        "headlines": len(frame),
        "accuracy": float((frame["label"] == frame["predicted"]).mean()),
        "macro_f1": sum(c["f1"] for c in per_class.values()) / len(STANCES),
        "per_class": per_class,
        "confusion_matrix": {label: {k: int(v) for k, v in matrix.loc[label].items()} for label in STANCES},
        "latency_ms": {"p50": float(latency[0.5]), "p95": float(latency[0.95]), "p99": float(latency[0.99])},
    }


async def collect():
    async with httpx.AsyncClient(timeout=30) as http:
        fresh = await sources.headlines(http, 1000)
    rows = _rows()
    known = {row["title"] for row in rows}
    new = [item["title"] for item in fresh if item["title"] not in known]
    with HEADLINES.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["title", "label"])
        writer.writeheader()
        writer.writerows(rows + [{"title": title, "label": ""} for title in dict.fromkeys(new)])
    print(f"Added {len(set(new))} headlines; {HEADLINES.name} now has {len(rows) + len(set(new))}.")


async def run():
    done = {row["title"] for row in _predictions()}
    todo = [row for row in _rows() if row["label"].strip().lower() in STANCES and row["title"] not in done]
    RESULTS.mkdir(exist_ok=True)
    async with httpx.AsyncClient(timeout=30) as http:
        for number, row in enumerate(todo, 1):
            started = time.monotonic()
            try:
                reply = await llm.chat_json(http, PROMPT, row["title"], ("label",))
            except llm.LLMError as error:
                print(f"Stopped with {len(todo) - number + 1} headlines left: {error}")
                return
            result = {"title": row["title"], "label": row["label"].strip().lower(),
                      "predicted": _stance(reply["label"]), "latency_ms": round((time.monotonic() - started) * 1000)}
            with PREDICTIONS.open("a", encoding="utf-8") as file:
                file.write(json.dumps(result) + "\n")
            print(f"{number}/{len(todo)}  {result['label']:8} -> {result['predicted']:8}  {row['title'][:60]}")


async def report():
    rows = _predictions()
    if not rows:
        sys.exit("No predictions yet. Label headlines.csv, then run: python -m experiments.sentiment run")
    result = evaluate(rows)
    (RESULTS / "sentiment.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    print(f"\nSaved to {RESULTS / 'sentiment.json'}")


if __name__ == "__main__":
    asyncio.run({"collect": collect, "run": run, "report": report}[sys.argv[1]]())
