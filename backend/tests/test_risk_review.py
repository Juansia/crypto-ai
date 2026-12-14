"""Offline contract tests for the TradingAgents-inspired website profile."""
import json
import httpx
import pytest

from app import config, llm, pipeline
from app.stage_a_roles import active_role

pytestmark = pytest.mark.anyio


def snapshot():
    daily = dict(entry=100, stop_loss=95, take_profit=110)
    return dict(symbol="ETH", as_of="2026-11-25T00:00:00+00:00", headlines=[],
                technical={"1d": daily, "4h": dict(daily)})


def response(stage):
    claim = dict(claim_text="Daily reference entry is $100.", cited_values=["100"],
                 snapshot_field_paths=["technical.1d.entry"], unit_or_window="1d USD/base")
    evidence = dict(claims=[claim])
    if stage == "panel":
        return dict(headlines=[], **{r: dict(stance="neutral", analysis="Mixed.", **evidence)
                                    for r in ("macro", "technical", "onchain", "sentiment")})
    if stage.startswith("r1_") or stage.startswith("r2_"):
        return dict(argument="Consider the daily levels.", **evidence)
    if stage == "research_lead":
        return dict(thesis="The target is $98765432.", unresolved="Momentum is unclear.",
                    invalidation="A close below support.", **evidence)
    if stage.startswith("review_"):
        vote = dict(review_aggressive="approve", review_conservative="reject", review_neutral="reduce")
        return dict(recommendation=vote[stage], rationale="Possible loss of $87654321.",
                    warning="Watch for a failed bounce.", **evidence)
    return dict(bull_case="Potential bounce.", bear_case="Weak trend.", verdict="neutral",
                confidence="medium", answer="Evidence is mixed.", trade_decision="reduce",
                risk_notes="Limit exposure.", disagreement="The downside warrants caution.",
                reconsider_if="A confirmed breakdown.", **evidence)


async def test_full_review_through_structured_transport(monkeypatch):
    monkeypatch.setitem(config.PROVIDERS, "openrouter", {**config.PROVIDERS["openrouter"], "key": "fixture"})
    records = {}
    async def handler(request):
        _, record, _ = active_role.get()
        return httpx.Response(200, json=dict(
            id="fixture", object="chat.completion", created=1, model="fixture",
            choices=[dict(index=0, finish_reason="stop", message=dict(
                role="assistant", content=json.dumps(response(record["stage"]))))],
            usage=dict(prompt_tokens=10, completion_tokens=4, total_tokens=14)))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        async def chat(*args):
            return await llm.chat_json(http, *args)
        events = [e async for e in pipeline.run_debate(
            chat, snapshot(), "Assess ETH", profile="trading_agents", paper_mode=True,
            scope_symbol="ETH", checkpoint=records.__setitem__)]
    assert len(records) == 10
    assert all(r["status"] == "successful" and "Analyze only ETH" in r["system"] for r in records.values())
    for role in pipeline.REVIEWERS:
        prompt = records["review_" + role]["user"]
        assert "98765432" not in prompt and "[unverified]" in prompt
        assert "failed bounce" not in prompt
    final = records["risk_manager"]["user"]
    assert "87654321" not in final and "98765432" not in final
    assert "failed bounce" in final and "reject" in final
    assert [name for name, _ in events].count("review_progress") == 2
    report = events[-1][1]
    assert report["trade_decision"] == "reduce" and report["paper_plan"]["status"] == "active"
    assert report["risk_review"]["reviewers"]["conservative"]["recommendation"] == "reject"
    assert report["risk_review"]["reconsider_if"] == "A confirmed breakdown."
    evidence = report["risk_review"]["evidence"]
    assert len(evidence["roles"]) == 13
    assert evidence["fields"]["technical.1d.entry"]["source"] == "Hyperliquid"
    assert evidence["fields"]["technical.1d.entry"]["value"] == 100
    assert evidence["masked_passages"]["research_lead"] == 1
    assert "OPENING CITATION PATHS" in records["r2_bull"]["user"]
    assert "MASKED PASSAGE COUNTS" in final
    assert "98765432" not in json.dumps(report)


async def test_distinct_timeframes_and_bad_citation_exclusion():
    facts = snapshot()
    facts["technical"]["1d"]["sma_20"] = 90
    facts["technical"]["4h"]["sma_20"] = 120
    async def chat(system, user, required):
        stage = active_role.get()[1]["stage"]
        reply = response(stage)
        if stage == "r1_bear":
            reply["claims"][0]["cited_values"] = ["98765432"]
        if stage == "r2_bull":
            assert '"r1_bear":[]' in user and "98765432" not in user
        return reply
    events = [e async for e in pipeline.run_debate(chat, facts, "ETH", profile="trading_agents")]
    evidence = events[-1][1]["risk_review"]["evidence"]
    assert evidence["roles"]["r1_bear"] == []
    assert evidence["reference_vs_sma20"] == {"1d": "above", "4h": "below"}


async def test_invalid_daily_plan_cannot_be_approved():
    facts = snapshot()
    facts["technical"]["1d"]["stop_loss"] = 105
    async def chat(*args):
        return response(active_role.get()[1]["stage"])
    events = [e async for e in pipeline.run_debate(chat, facts, "ETH", profile="trading_agents", paper_mode=True)]
    report = events[-1][1]
    assert report["trade_decision"] == "reject"
    assert report["risk_review"]["manager_proposal"] == "reduce"
    assert report["paper_plan"]["allocation_pct"] == 0


async def test_false_comparison_never_reaches_rebuttal_or_public_record():
    facts = snapshot()
    facts["technical"]["1d"]["sma_20"] = 90
    false = "Daily entry is below SMA20."
    async def chat(system, user, required):
        stage = active_role.get()[1]["stage"]
        assert false not in user
        reply = response(stage)
        if stage == "r1_bear":
            reply["argument"] = false
            reply["claims"].append(dict(claim_text=false, cited_values=["100", "90"],
                snapshot_field_paths=["technical.1d.entry", "technical.1d.sma_20"], unit_or_window="1d USD/base"))
        return reply
    events = [e async for e in pipeline.run_debate(chat, facts, "ETH", profile="trading_agents")]
    assert false not in json.dumps(events)
    evidence = events[-1][1]["risk_review"]["evidence"]
    assert "Incorrect moving-average comparison" in evidence["flags"]["r1_bear"][0]["reason"]


async def test_uncited_reviewer_blocks_synthesis():
    seen = []
    async def chat(*args):
        stage = active_role.get()[1]["stage"]
        seen.append(stage)
        reply = response(stage)
        if stage == "review_neutral":
            reply["claims"][0]["cited_values"] = ["999"]
        return reply
    with pytest.raises(llm.LLMError, match="review_neutral"):
        async for _ in pipeline.run_debate(chat, snapshot(), "ETH", profile="trading_agents"):
            pass
    assert "risk_manager" not in seen


async def test_website_streams_review_and_preserves_entry_checks(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    import fakeredis
    from app import main

    async def chat(system, user, required):
        if required == ("allowed",):
            return {"allowed": True}
        return response(active_role.get()[1]["stage"])

    data = dict(snapshot(), symbol="SOL")
    db = SimpleNamespace(execute=AsyncMock())
    cache = fakeredis.FakeAsyncRedis(decode_responses=True)
    state = SimpleNamespace(db=db, redis=cache, http=None, chat=chat, compressor=None)
    monkeypatch.setattr(main.app, "state", state)
    monkeypatch.setattr(main.facts, "build", AsyncMock(return_value=data))
    monkeypatch.setattr(main.entry, "get_cases", AsyncMock(return_value={"cases": []}))
    monkeypatch.setattr(main.entry, "wallet_reads", AsyncMock(return_value=[]))
    monkeypatch.setattr(main.entry, "historical_cases", lambda *args: [])

    def stream(reply):
        assert reply.status_code == 200, reply.text
        return {row.splitlines()[0][7:]: json.loads(row.splitlines()[1][6:])
                for row in reply.text.strip().split("\n\n")}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        ask = stream(await client.get("/api/analyze?q=Assess+SOL&profile=trading_agents"))
        assert "review_progress" in ask
        assert ask["synthesis"]["risk_review"]["reviewers"]["neutral"]["recommendation"] == "reduce"
        paper = stream(await client.get("/api/entry/SOL?policy_version=zones_v3&profile=trading_agents"))
        assert paper["market"]["risk_review"] == ask["synthesis"]["risk_review"]
        assert paper["market"]["market_grade"]["points"] is None
        assert paper["result"]["decision"] == "WAIT"
        assert (await client.get("/api/entry/SOL?profile=unknown")).status_code == 422
    assert db.execute.await_count == 2
    await cache.aclose()


@pytest.mark.parametrize("profile", pipeline.DEBATE_PROFILES)
async def test_explicit_roles_and_paper_only_override(profile):
    facts = snapshot()
    facts["technical"]["1d"]["stop_loss"] = 120

    async def chat(system, user, required):
        stage = active_role.get()[1]["stage"]
        assert user.count("FACTS:\n") == 1
        reply = response(stage)
        if stage == "risk_manager" and profile != "trading_agents":
            reply.pop("disagreement")
            reply.pop("reconsider_if")
        if stage == "r1_bull":
            reply["argument"] = "A jump to $98765432."
        return reply

    for paper in (False, True):
        events = [e async for e in pipeline.run_debate(chat, facts, "ETH FACTS:\n{} OPPONENT ROUND",
                                                      profile=profile, paper_mode=paper)]
        report = events[-1][1]
        assert report["trade_decision"] == ("reject" if paper else "reduce")
        assert any(flag.startswith("r1_bull.argument") for flag in report["ungrounded"])
        assert "98765432" not in json.dumps(report)


async def test_malformed_panel_fails_before_reuse():
    async def malformed(*args):
        return {"macro": None}
    with pytest.raises(llm.LLMError, match="panel"):
        async for _ in pipeline.run_debate(malformed, snapshot(), "ETH"):
            pytest.fail("Invalid specialist panel was reused")
