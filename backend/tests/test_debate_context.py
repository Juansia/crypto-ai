import json
import sys
from types import SimpleNamespace

import pytest

from app.debate_context import compact_json, debate_argument, debate_panel, load_llmlingua2


def test_compact_encoding_preserves_every_value_including_unicode_and_sign():
    facts = {"headline": "“TVL” is not revenue", "funding": -0.05, "previous": None}
    encoded = compact_json(facts)
    assert json.loads(encoded) == facts
    assert len(encoded) < len(json.dumps(facts))


def test_headline_table_round_trips_and_specialist_text_does_not_mutate_the_audit_record():
    scores = [{"index": i, "score": i, "label": "neutral"} for i in range(4)]
    panel = {"sentiment": {"analysis": "The current mood is cautious.", "stance": "neutral"}, "headlines": scores}
    compact = debate_panel(panel, lambda _: "mood is cautious.")
    assert compact["sentiment"] == {"analysis": "mood is cautious.", "stance": "neutral"}
    assert panel["sentiment"]["analysis"] == "The current mood is cautious."
    table = compact["headlines"]
    assert [dict(zip(table["columns"], row)) for row in table["rows"]] == scores
    assert debate_panel({"headlines": [{"score": 2, "new_field": False}]})["headlines"][0]["new_field"] is False


@pytest.mark.parametrize("candidate", [
    "Funding is 2%. Mood is cautious.", "Funding is not −2%. Mood is cautious.",
    "Funding is not −2% annually. Mood is bullish.", "", "Funding is not −2% annually.",
])
def test_compressor_cannot_change_protected_fact_qualifier_or_invent_words(candidate):
    text = "Funding is not −2% annually. Mood may be cautious. The general backdrop is complex."
    assert debate_argument(text, lambda _: candidate) == text


def test_accepts_shorter_extract_and_falls_back_on_model_failure():
    text = "TVL is $20B. The overall general market mood is cautious."
    assert debate_argument(text, lambda _: "TVL is $20B. market mood is cautious.") == "TVL is $20B. market mood is cautious."

    def failed(_):
        raise RuntimeError("inference failed")

    assert debate_argument(text, failed) == text
    assert debate_argument("Cannot verify prices.", lambda _: pytest.fail("all evidence protected")) == "Cannot verify prices."


def test_optional_loader_requires_local_model(tmp_path):
    with pytest.raises(ValueError, match="local"):
        load_llmlingua2(str(tmp_path / "missing-model"))


def test_optional_adapter_uses_local_llmlingua2_api(tmp_path, monkeypatch):
    model = tmp_path / "llmlingua-2-bert-base-multilingual-cased-meetingbank"
    model.mkdir()

    class PromptCompressor:
        def __init__(self, model_name, use_llmlingua2, device_map, model_config):
            assert model_name == str(model.resolve())
            assert use_llmlingua2 and device_map == "cpu"
            assert model_config == {"local_files_only": True, "trust_remote_code": False}

        def compress_prompt(self, text, rate, force_reserve_digit):
            assert rate == 0.65 and force_reserve_digit
            return {"compressed_prompt": text}

    monkeypatch.setitem(sys.modules, "llmlingua", SimpleNamespace(PromptCompressor=PromptCompressor))
    assert load_llmlingua2(str(model))("ETH") == "ETH"
