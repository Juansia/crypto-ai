import json
from collections import Counter

import pandas as pd
import pytest

from app.assets import find_symbol
from experiments import audit, backtest, hallucination, sentiment
from test_pipeline import debate as run_debate, run as run_pipeline

pytestmark = pytest.mark.anyio


async def test_hallucination_score_counts_figures_and_errors():
    facts, stages = await run_pipeline()
    # The stub pipeline wrote 11 figures; the gate removed $1,500 and $9,999.
    # The baseline wrote 2 figures: $2,061 is the price, $1,234 is invented.
    result = hallucination.score(facts, stages[0][1], stages[1][1], "ETH trades at $2,061 with support at $1,234.")
    assert result == {"pipeline_figures": 11, "pipeline_ungrounded": 2,
                      "baseline_figures": 2, "baseline_ungrounded": 1}


def test_hallucination_summary_rates():
    scores = [{"pipeline_figures": 11, "pipeline_ungrounded": 2, "baseline_figures": 2, "baseline_ungrounded": 1},
              {"pipeline_figures": 9, "pipeline_ungrounded": 0, "baseline_figures": 0, "baseline_ungrounded": 0}]
    summary = hallucination.summarise(scores)
    assert summary["queries"] == 2
    assert summary["pipeline"] == {"queries": 2, "figures": 20, "ungrounded": 2, "figure_error_rate_pct": 10.0,
                                   "answers_with_error_pct": 50.0}
    assert summary["baseline"] == {"queries": 2, "figures": 2, "ungrounded": 1, "figure_error_rate_pct": 50.0,
                                   "answers_with_error_pct": 50.0}
    assert "debate" not in summary                       # no debate note yet


def test_hallucination_debate_arm_is_scored_over_the_queries_it_has_answered():
    scores = [{"pipeline_figures": 10, "pipeline_ungrounded": 0, "baseline_figures": 1, "baseline_ungrounded": 1,
               "debate_figures": 30, "debate_ungrounded": 3},
              {"pipeline_figures": 10, "pipeline_ungrounded": 0, "baseline_figures": 0, "baseline_ungrounded": 0}]
    assert hallucination.summarise(scores)["debate"] == {"queries": 1, "figures": 30, "ungrounded": 3,
                                                         "figure_error_rate_pct": 10.0, "answers_with_error_pct": 100.0}


async def test_hallucination_score_note_counts_debate_rounds_and_risk_notes():
    stages = await run_debate()
    # Kept: panel 6, debate 2 + 1 + 0 + 1, report 1 + 1 + 1 + 1 (bull, bear, answer, risk notes). Removed: 2.
    figures, removed = hallucination.score_note(stages[0][1], stages[3][1], [stages[1][1], stages[2][1]])
    assert (figures, removed) == (16, 2)


def test_hallucination_has_10_queries_per_asset_that_the_api_will_route():
    assert len(set(hallucination.QUERIES)) == 50
    routed = [find_symbol(query) for query in hallucination.QUERIES]
    assert all(routed.count(symbol) == 10 for symbol in hallucination.ASSETS)


def test_sentiment_metrics_match_hand_calculation():
    pairs = [("bullish", "bullish"), ("bullish", "bullish"), ("bullish", "neutral"),
             ("bearish", "bearish"), ("bearish", "bullish"), ("neutral", "neutral")]
    rows = [{"label": label, "predicted": predicted, "latency_ms": 100 * (i + 1)}
            for i, (label, predicted) in enumerate(pairs)]
    result = sentiment.evaluate(rows)
    assert result["headlines"] == 6
    assert result["accuracy"] == pytest.approx(4 / 6)
    assert result["confusion_matrix"] == {"bullish": {"bullish": 2, "bearish": 0, "neutral": 1},
                                          "bearish": {"bullish": 1, "bearish": 1, "neutral": 0},
                                          "neutral": {"bullish": 0, "bearish": 0, "neutral": 1}}
    assert result["per_class"]["bullish"] == pytest.approx({"precision": 2 / 3, "recall": 2 / 3, "f1": 2 / 3, "support": 3})
    assert result["per_class"]["bearish"] == pytest.approx({"precision": 1.0, "recall": 0.5, "f1": 2 / 3, "support": 2})
    assert result["per_class"]["neutral"] == pytest.approx({"precision": 0.5, "recall": 1.0, "f1": 2 / 3, "support": 1})
    assert result["macro_f1"] == pytest.approx(2 / 3)
    # Linear interpolation over 100..600: the median sits between 300 and 400.
    assert result["latency_ms"] == pytest.approx({"p50": 350, "p95": 575, "p99": 595})


def test_sentiment_class_never_predicted_scores_zero():
    result = sentiment.evaluate([{"label": "bearish", "predicted": "neutral", "latency_ms": 1}])
    assert result["per_class"]["bearish"] == {"precision": 0.0, "recall": 0.0, "f1": 0.0, "support": 1}


async def test_sentiment_run_skips_unlabelled_rows_and_resumes(tmp_path, monkeypatch):
    monkeypatch.setattr(sentiment, "HEADLINES", tmp_path / "headlines.csv")
    monkeypatch.setattr(sentiment, "RESULTS", tmp_path)
    monkeypatch.setattr(sentiment, "PREDICTIONS", tmp_path / "predictions.jsonl")
    sentiment.HEADLINES.write_text('title,label\n"ETF inflows hit a record, again",Bullish\nExchange hacked,bearish\n'
                                   'Not labelled yet,\n', encoding="utf-8")
    asked = []

    async def chat(http, system, user, required):
        asked.append(user)
        if len(asked) == 2:
            raise sentiment.llm.LLMError("daily limit")
        return {"label": "BULLISH"}

    monkeypatch.setattr(sentiment.llm, "chat_json", chat)
    await sentiment.run()                      # the second request fails: one prediction is saved
    assert asked == ["ETF inflows hit a record, again", "Exchange hacked"]
    await sentiment.run()                      # resumes with the headline that failed
    assert asked[2:] == ["Exchange hacked"]
    saved = [json.loads(line) for line in sentiment.PREDICTIONS.read_text(encoding="utf-8").splitlines()]
    assert [(row["title"], row["label"], row["predicted"]) for row in saved] == [
        ("ETF inflows hit a record, again", "bullish", "bullish"), ("Exchange hacked", "bearish", "bullish")]


def test_backtest_compares_strategy_with_buy_and_hold():
    close = pd.Series([100.0 + i for i in range(80)])    # a steady rise: RSI is overbought, so no entries
    candles = pd.DataFrame({"open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1.0})
    result = backtest.run(candles)
    assert result["window"] == [49, 79]
    assert result["trades"] == []
    assert result["strategy"]["return_pct"] == 0
    assert result["buy_and_hold"]["return_pct"] == pytest.approx((179 / 149 - 1) * 100)
    assert result["buy_and_hold"]["beta"] == pytest.approx(1.0)


async def audit_row():
    facts, stages = await run_pipeline()
    return {"id": 1, "symbol": "ETH", "question": "Should I buy ETH?", "facts": facts,
            "specialists": stages[0][1], "report": stages[1][1],
            "baseline": "ETH trades at $2,061 with support at $1,234."}


async def test_audit_restores_the_figures_the_gate_removed():
    row = await audit_row()
    texts = audit.restore(row["specialists"], row["report"])
    assert texts["bear_case"] == "Price is down 2.81% in 24h and could fall to $1,500."
    assert texts["answer"] == "ETH trades at $2,061. A move to $9,999 is likely."
    assert not any(audit.REDACTED in text for text in texts.values())
    with pytest.raises(ValueError):
        audit.restore(row["specialists"], {**row["report"], "ungrounded": ["$1,500"]})


async def test_audit_sheet_lists_every_figure_and_hides_system_and_gate():
    figures, key, answers = audit.build([await audit_row()])
    # Same counts as the automatic score: 11 pipeline figures (2 removed), 2 baseline (1 not a fact).
    assert len(figures) == len(key) == 13
    assert Counter(item["system"] for item in key) == {"pipeline": 11, "baseline": 2}
    removed = {(item["system"], figures[item["row_id"] - 1]["figure"]) for item in key if item["gate"] == "removed"}
    assert removed == {("pipeline", "$1,500"), ("pipeline", "$9,999"), ("baseline", "$1,234")}
    assert not {"system", "field", "gate"} & set(figures[0])
    price = next(row for row in figures if row["figure"] == "$2,061")
    assert "[[$2,061]]" in price["context"] and "2,061" in price["nearest_fact"]
    assert answers == [{"query_id": 1, "symbol": "ETH", "question": "Should I buy ETH?",
                        "baseline_answer": "ETH trades at $2,061 with support at $1,234.",
                        "pipeline_answer": "ETH trades at $2,061. A move to [unverified] is likely.",
                        "debate_answer": "", "baseline_answers_question": "", "pipeline_answers_question": "",
                        "debate_answers_question": "", "note": ""}]


async def test_audit_restores_a_debate_note_and_checks_it_against_its_own_facts():
    row = await audit_row()
    stages = await run_debate()
    note = {"facts": row["facts"], "specialists": stages[0][1], "report": stages[3][1],
            "debate": [stages[1][1], stages[2][1]]}
    texts = audit.restore(note["specialists"], note["report"], note["debate"])
    assert texts["round1.bear"] == "The fear and greed index reads 29, and a fall to $1,234 is possible."
    assert texts["risk_notes"] == "The stop-loss at $345 is close; a target of $8,888 is not in the data."
    figures, key, answers = audit.build([{**row, "debate_note": note}])
    removed = {figures[item["row_id"] - 1]["figure"] for item in key if item["system"] == "debate" and item["gate"] == "removed"}
    assert removed == {"$1,234", "$8,888"}
    assert answers[0]["debate_answer"] == "ETH trades at $2,061."


async def test_audit_sample_takes_per_asset_queries_with_a_fixed_seed():
    row = await audit_row()
    rows = [{**row, "id": i, "symbol": "ETH" if i < 6 else "SOL"} for i in range(8)]
    picked = [answer["query_id"] for answer in audit.build(rows, per_asset=4)[2]]
    assert picked == [answer["query_id"] for answer in audit.build(rows, per_asset=4)[2]]
    assert sum(i < 6 for i in picked) == 4 and {6, 7} <= set(picked)    # 4 of 6 ETH, both SOL


def test_audit_evaluate_scores_marks_against_the_hidden_key():
    key = [{"row_id": 1, "system": "pipeline", "gate": "kept"},     # correct, kept
           {"row_id": 2, "system": "pipeline", "gate": "kept"},     # wrong but kept: shown to the reader
           {"row_id": 3, "system": "pipeline", "gate": "removed"},  # invented, removed
           {"row_id": 4, "system": "pipeline", "gate": "removed"},  # correct but removed
           {"row_id": 5, "system": "baseline", "gate": "removed"},  # wrong, would be removed
           {"row_id": 6, "system": "baseline", "gate": "kept"}]     # left blank: not judged
    marks = ["correct", " Wrong ", "unsupported", "correct", "wrong", ""]
    figures = [{"row_id": str(i + 1), "query_id": "1", "verdict": mark} for i, mark in enumerate(marks)]
    answers = [{"query_id": "1", "baseline_answers_question": "yes", "pipeline_answers_question": "Partly"},
               {"query_id": "2", "baseline_answers_question": "no", "pipeline_answers_question": ""}]
    result = audit.evaluate(figures, key, answers)
    assert (result["figures"], result["judged"]) == (6, 5)
    assert result["pipeline"]["human_error_rate"]["pct"] == 50.0
    assert result["pipeline"]["gate_error_rate"]["pct"] == 50.0
    assert result["pipeline"]["errors_shown_to_reader"] == audit._rate(1, 2)
    assert audit._rate(1, 2)["ci95"] == pytest.approx([9.45, 90.55], abs=0.01)   # Wilson interval for 1 of 2
    assert result["baseline"]["human_error_rate"]["pct"] == 100.0
    gate = result["gate"]
    assert (gate["removed_and_wrong"], gate["removed_but_correct"], gate["kept_but_wrong"], gate["kept_and_correct"]) == (2, 1, 1, 1)
    assert gate["precision"]["pct"] == pytest.approx(200 / 3) and gate["recall"]["pct"] == pytest.approx(200 / 3)
    assert result["answers_question"] == {"baseline": {"yes": 1, "partly": 0, "no": 1},
                                          "pipeline": {"yes": 0, "partly": 1, "no": 0},
                                          "debate": {"yes": 0, "partly": 0, "no": 0}}
    with pytest.raises(ValueError):
        audit.evaluate([{"row_id": "1", "query_id": "1", "verdict": "maybe"}], key, [])


async def test_audit_report_reads_the_marked_sheets_and_never_overwrites_them(tmp_path, monkeypatch):
    for name in ("FIGURES", "ANSWERS", "KEY"):
        monkeypatch.setattr(audit, name, tmp_path / getattr(audit, name).name)
    monkeypatch.setattr(audit, "RESULTS", tmp_path)
    figures, key, answers = audit.build([await audit_row()])
    for row in figures:
        row["verdict"] = "wrong" if row["figure"] in ("$1,500", "$9,999", "$1,234") else "correct"
    audit._write(audit.FIGURES, figures)
    audit._write(audit.ANSWERS, answers)
    audit.KEY.write_text(json.dumps(key))
    audit.report()
    result = json.loads((tmp_path / "audit.json").read_text())
    assert result["judged"] == 13
    assert result["gate"]["kept_but_wrong"] == result["gate"]["removed_but_correct"] == 0
    with pytest.raises(SystemExit):
        await audit.sheet()
