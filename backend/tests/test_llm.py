import asyncio

import httpx
import pytest

from app import llm

pytestmark = pytest.mark.anyio


def reply(content, **metadata):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}], **metadata})


async def ask(responses):
    """Run chat_json against a scripted list of responses; return (result or error, request count)."""
    sent = []

    def handler(request):
        sent.append(request)
        return responses[len(sent) - 1]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        try:
            result = await llm.chat_json(http, "system", "user", ("verdict",))
        except llm.LLMError as error:
            result = error
    return result, sent


async def test_parses_json_wrapped_in_prose_and_code_fences():
    result, sent = await ask([reply('Here you go:\n```json\n{"verdict": "bullish"}\n```')])
    assert result == {"verdict": "bullish"}
    assert len(sent) == 1
    assert sent[0].headers["authorization"].startswith("Bearer ")


async def test_retries_once_after_an_unusable_reply():
    result, sent = await ask([reply("I cannot answer that."), reply('{"verdict": "neutral"}')])
    assert result == {"verdict": "neutral"}
    assert len(sent) == 2


async def test_retries_after_empty_content_and_server_error():
    result, sent = await ask([reply(None), reply('{"verdict": "bearish"}')])
    assert result == {"verdict": "bearish"}
    result, sent = await ask([httpx.Response(503), reply('{"verdict": "bearish"}')])
    assert result == {"verdict": "bearish"}


async def test_gives_up_when_required_keys_are_missing():
    result, sent = await ask([reply('{"other": 1}'), reply('{"other": 1}')])
    assert isinstance(result, llm.LLMError)
    assert "verdict" in str(result)
    assert len(sent) == 2


async def test_rate_limit_is_not_retried():
    result, sent = await ask([httpx.Response(429, json={"error": {"message": "Rate limit exceeded: free-models-per-day"}})])
    assert isinstance(result, llm.LLMError)
    assert "429" in str(result) and "Quota or rate limit" in str(result)
    assert len(sent) == 1


async def test_takes_the_first_json_object_and_logs_text_after_it(caplog):
    result, sent = await ask([reply('{"verdict": "bullish"}\n\nNote: figures from {FACTS}. {"verdict": "x"}')])
    assert result == {"verdict": "bullish"}
    assert len(sent) == 1
    assert "Ignored trailing content" in caplog.text and "Note: figures" not in caplog.text


async def test_other_providers_use_their_own_address_key_and_model(monkeypatch):
    monkeypatch.setitem(llm.config.PROVIDERS, "deepseek", {"base_url": "https://api.deepseek.com/", "key": "sk-test",
                                                          "model": "deepseek-chat", "extra": {}})
    sent = []

    def handler(request):
        sent.append(request)
        return reply('{"verdict": "neutral"}')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert await llm.chat_json(http, "s", "u", ("verdict",), provider="deepseek") == {"verdict": "neutral"}
    body = sent[0].read().decode()
    assert str(sent[0].url) == "https://api.deepseek.com/chat/completions"
    assert sent[0].headers["authorization"] == "Bearer sk-test"
    assert '"model": "deepseek-chat"' in body.replace('":"', '": "') and "reasoning" not in body


async def test_a_missing_key_fails_before_any_request(monkeypatch):
    monkeypatch.setitem(llm.config.PROVIDERS, "kimi", {**llm.config.PROVIDERS["kimi"], "key": ""})
    with pytest.raises(llm.LLMError, match="MOONSHOT_API_KEY"):
        await llm.chat_json(None, "s", "u", ("verdict",), provider="kimi")


async def test_an_unknown_model_is_not_retried():
    result, sent = await ask([httpx.Response(404, json={"error": {"message": "Model Not Exist"}})])
    assert isinstance(result, llm.LLMError) and "404" in str(result) and "Model Not Exist" in str(result)
    assert len(sent) == 1


async def test_a_short_per_minute_limit_is_waited_out(monkeypatch):
    waited = []

    async def no_sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(llm.asyncio, "sleep", no_sleep)
    busy = httpx.Response(429, headers={"retry-after": "7"}, json={"error": {"message": "tokens per minute"}})
    result, sent = await ask([busy, busy, reply('{"verdict": "bullish"}')])
    assert result == {"verdict": "bullish"} and waited == [7.0, 7.0] and len(sent) == 3


async def test_a_daily_limit_is_not_waited_out(monkeypatch):
    monkeypatch.setattr(llm.asyncio, "sleep", lambda seconds: (_ for _ in ()).throw(AssertionError("waited")))
    result, sent = await ask([httpx.Response(429, headers={"retry-after": "30000"}, json={"error": "per day"})])
    assert isinstance(result, llm.LLMError) and len(sent) == 1


async def test_usage_counts_unusable_generations_and_preserves_provider_totals(monkeypatch):
    monkeypatch.setitem(llm.config.PROVIDERS["openrouter"], "key", "test")
    with llm.track_usage() as usage:
        await ask([
            reply("unusable", usage={"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
                                      "prompt_tokens_details": {"cached_tokens": 8}}),
            reply('{"verdict":"neutral"}', usage={"prompt_tokens": 15, "completion_tokens": 6,
                                                  "completion_tokens_details": {"reasoning_tokens": 5}}),
        ])
    assert usage.summary() == {"status": "complete", "calls": 1, "completed_calls": 1,
                               "attempts": 2, "reported_attempts": 2, "input_tokens": 25,
                               "output_tokens": 8, "total_tokens": 33}


async def test_usage_partial_totals_and_unreported_attempts(monkeypatch):
    monkeypatch.setitem(llm.config.PROVIDERS["openrouter"], "key", "test")
    with llm.track_usage() as usage:
        await ask([httpx.Response(503, content=b"busy"), reply('{"verdict":"ok"}', usage={"total_tokens": 37})])
    assert usage.summary() == {"status": "partial", "calls": 1, "completed_calls": 1, "attempts": 2,
                               "reported_attempts": 1, "input_tokens": None, "output_tokens": None, "total_tokens": 37}
    with llm.track_usage() as usage:
        await ask([httpx.Response(400, json={"error": "bad request"})])
    assert usage.summary() == {"status": "none", "calls": 1, "completed_calls": 0, "attempts": 1,
                               "reported_attempts": 0, "input_tokens": None, "output_tokens": None, "total_tokens": None}


async def test_concurrent_note_usage_is_isolated_and_child_calls_share_counts(monkeypatch):
    monkeypatch.setitem(llm.config.PROVIDERS["openrouter"], "key", "test")

    async def note(count):
        with llm.track_usage() as usage:
            result = reply('{"verdict":"neutral"}', usage={"prompt_tokens": count, "completion_tokens": 0})
            await asyncio.gather(ask([result]), ask([result]))
            return usage.summary()

    with llm.track_usage() as outer:
        one, two = await asyncio.gather(note(3), note(5))
        await ask([reply('{"verdict":"ok"}')])
    assert (one["input_tokens"], two["input_tokens"], outer.summary()["input_tokens"]) == (6, 10, None)
    assert one["completed_calls"] == two["completed_calls"] == 2
    assert one["output_tokens"] == 0
    assert outer.summary()["calls"] == 1
