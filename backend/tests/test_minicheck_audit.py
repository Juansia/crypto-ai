from experiments import minicheck_audit as audit


def test_export_preserves_visible_prose_and_original_market_values():
    packet = audit.prepare({
        "id": 2, "symbol": "ETH", "mode": "paper", "model": "example", "created_at": "2026-10-01",
        "facts": {"as_of": "2026-10-01T03:00:00Z", "chart": [1], "sentiment": {"fear_greed": 29},
                  "headlines": [{"title": "Market news", "link": "https://example.org"}]},
        "specialists": {"sentiment": {"analysis": "Fear & Greed is 29."}},
        "debate": [{"round": 1, "bull": "Mood could improve.", "bear": "Fear persists."}],
        "report": {"bull_case": "Demand could rise.", "answer": "Risk is high.", "confidence": "low"},
    })
    assert packet["facts"]["sentiment"] == {"fear_greed": 29}
    assert "chart" not in packet["facts"] and packet["facts"]["headlines"] == ["Market news"]
    assert packet["snapshot_time"] == "2026-10-01T03:00:00Z"
    assert set(packet["passages"]) == {"specialists.sentiment", "round.1.bull", "round.1.bear",
                                      "synthesis.bull_case", "synthesis.answer"}


def test_checker_reads_original_evidence_per_sentence_and_preserves_redactions():
    packet = {"schema": 1, "facts": {"technical": {"1d": {"rsi_14": 45.3}}, "analogues": ["historical setup"]},
              "passages": {"specialists.technical": "Daily RSI is 45.3. It might climb.",
                           "synthesis.answer": "Risk is [unverified]. Wait."}}

    class Checker:
        def score(self, docs, claims):
            assert claims == ["Daily RSI is 45.3.", "It might climb.", "Wait."]
            assert "45.3" in docs[0] and "historical setup" not in docs[0]
            assert "historical setup" in docs[-1]
            return [1, 0, 0], [0.9, 0.3, 0.2], [["a", "b"]] * 3, [[0.2, 0.9], [0.3, 0.1], [0.2, 0.1]]

    result = audit.score(packet, Checker())
    assert result["sentences"][0]["strongest_chunk"] == "b"
    assert [r["status"] for r in result["sentences"]] == ["supported", "review", "already_redacted", "review"]
