import json

import fakeredis
import pytest

from app import facts, pipeline
from helpers import fake_http

pytestmark = pytest.mark.anyio

PANEL = {
    "macro": {"stance": "Bearish", "analysis": "The fear and greed index reads 29, which is fear."},
    "technical": {"stance": "bullish", "analysis": "Price is $349 with RSI(14) at 100 and a stop-loss at $345."},
    "onchain": {"stance": "sideways", "analysis": "TVL is $40.9B against a market cap of $251.9B."},
    "sentiment": "not an object",
    "headlines": [{"index": 0, "score": 3, "label": "neutral"},
                  {"index": 1, "score": 14, "label": "BULLISH"},
                  {"index": 9, "score": 5, "label": "bullish"},     # no such headline
                  "junk"],
}
REPORT = {
    "bull_case": "Banks are committing $270 million to a stablecoin venture.",
    "bear_case": "Price is down 2.81% in 24h and could fall to $1,500.",   # $1,500 is invented
    "verdict": "neutral", "confidence": "Medium",
    "answer": "ETH trades at $2,061. A move to $9,999 is likely.",          # $9,999 is invented
}


ARGUMENTS = {
    ("bull", 1): "TVL is $40.9B and price is $349.",
    ("bear", 1): "The fear and greed index reads 29, and a fall to $1,234 is possible.",   # $1,234 is invented
    ("bull", 2): "The bear names no level that the data supports.",
    ("bear", 2): "Price is down 2.81% in 24h.",
}
RISK_REPORT = {
    "bull_case": "TVL is $40.9B.", "bear_case": "Fear and greed reads 29.", "verdict": "Bearish",
    "confidence": "Low", "answer": "ETH trades at $2,061.", "trade_decision": "REDUCE",
    "risk_notes": "The stop-loss at $345 is close; a target of $8,888 is not in the data.",   # $8,888 is invented
}


async def stub_chat(system, user, required):
    if "headlines" in required:
        return PANEL
    if required == ("argument",):
        side = "bull" if "Bullish Researcher" in system else "bear"
        return {"argument": ARGUMENTS[side, 2 if "OPPONENT ROUND 1" in user else 1]}
    return RISK_REPORT if "trade_decision" in required else REPORT


async def run():
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with fake_http() as http:
        payload = await facts.build(http, redis, "ETH")
    return payload, [stage async for stage in pipeline.run(stub_chat, payload, "Should I buy ETH?")]


def test_llm_view_hides_chart_and_links():
    view = pipeline.llm_view({"as_of": "2026-11-11T04:00:15+00:00", "chart": [1],
                              "headlines": [{"title": "A", "link": "https://x/2026/11/10/a"}]})
    assert view == {"as_of": "2026-11-11", "headlines": ["A"]}


async def test_specialists_are_cleaned_and_pass_the_gate():
    _, stages = await run()
    name, panel = stages[0]
    assert name == "specialists"
    assert panel["macro"]["stance"] == "bearish"
    assert panel["onchain"]["stance"] == "neutral"                 # unknown stance falls back
    assert panel["sentiment"] == {"stance": "neutral", "analysis": ""}
    assert panel["technical"]["analysis"] == PANEL["technical"]["analysis"]   # every figure is a fact
    assert panel["headlines"] == [{"index": 0, "score": 3, "label": "neutral"},
                                  {"index": 1, "score": 10, "label": "bullish"}]


async def test_invented_figures_are_redacted_from_the_report():
    _, stages = await run()
    name, report = stages[1]
    assert name == "synthesis"
    assert report["ungrounded"] == ["$1,500", "$9,999"]
    assert report["bull_case"] == REPORT["bull_case"]              # headline figure is allowed
    assert report["bear_case"] == "Price is down 2.81% in 24h and could fall to [unverified]."
    assert report["answer"] == "ETH trades at $2,061. A move to [unverified] is likely."
    assert report["confidence"] == "medium"


async def debate(chat=stub_chat):
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with fake_http() as http:
        payload = await facts.build(http, redis, "ETH")
    return [stage async for stage in pipeline.run_debate(chat, payload, "Should I buy ETH?", legacy_replay=True)]


async def test_debate_runs_two_rounds_then_the_risk_manager():
    calls = []

    async def recording(system, user, required):
        calls.append((system, user, required))
        return await stub_chat(system, user, required)

    stages = await debate(recording)
    assert [name for name, _ in stages] == ["specialists", "debate", "debate", "synthesis"]
    assert len(calls) == 6                                         # panel, 2 x (bull, bear), risk manager
    first, second = stages[1][1], stages[2][1]
    assert first == {"round": 1, "bull": ARGUMENTS["bull", 1],
                     "bear": "The fear and greed index reads 29, and a fall to [unverified] is possible."}
    assert second == {"round": 2, "bull": ARGUMENTS["bull", 2], "bear": ARGUMENTS["bear", 2]}

    # Round 2 answers the opponent's gated round 1, so the invented figure never reaches the next agent.
    bull_round_2 = next(user for system, user, _ in calls if "Bullish" in system and "OPPONENT ROUND 1" in user)
    assert "OPPONENT ROUND 1:\n" + first["bear"] in bull_round_2 and "$1,234" not in bull_round_2
    risk = calls[-1][1]
    assert '"round": 2' in risk and "TRADE PLAN" in risk and '"stop_loss"' in risk

    report = stages[3][1]
    assert (report["verdict"], report["confidence"], report["trade_decision"]) == ("bearish", "low", "reduce")
    assert report["risk_notes"] == "The stop-loss at $345 is close; a target of [unverified] is not in the data."
    assert report["ungrounded"] == ["$1,234", "$8,888"]           # debate first, then the risk manager


async def test_analogues_reach_the_debate_and_risk_manager_but_not_the_specialists():
    calls = []

    async def recording(system, user, required):
        calls.append((system, user))
        return await stub_chat(system, user, required)

    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with fake_http() as http:
        payload = await facts.build(http, redis, "ETH")
    [stage async for stage in pipeline.run_debate(recording, payload, "Should I buy ETH?", legacy_replay=True)]
    from app.stage_a_roles import CITATIONS
    assert [system.removesuffix(CITATIONS) for system, _ in calls] == [pipeline.SPECIALISTS, pipeline.BULL, pipeline.BEAR,
                                               pipeline.BULL, pipeline.BEAR, pipeline.RISK]   # plain debate: unchanged
    plain_panel = calls[0][1]

    calls.clear()
    payload["analogues"] = [{"week": "2025-W10", "next_7d_return_pct": -6.31, "long_signal": True,
                             "signal_result": "stop"}]
    [stage async for stage in pipeline.run_debate(recording, payload, "Should I buy ETH?", legacy_replay=True)]
    (panel_system, panel_user), *later = calls
    assert (panel_system, panel_user) == (pipeline.SPECIALISTS + CITATIONS, plain_panel)
    assert len(later) == 5
    assert all(system.removesuffix(CITATIONS).endswith(pipeline.ANALOGUES) and '"week": "2025-W10"' in user for system, user in later)


async def test_an_unreadable_trade_decision_is_a_rejection():
    async def unsure(system, user, required):
        reply = await stub_chat(system, user, required)
        return {**reply, "trade_decision": "maybe later"} if "trade_decision" in required else reply

    assert (await debate(unsure))[-1][1]["trade_decision"] == "reject"


async def test_paper_mode_scopes_risk_decision_to_daily_levels_and_sizes_it():
    async def chat(system, user, required):
        if "trade_decision" in required:
            assert "daily long setup" in system
            assert '"4h"' not in user.split("TRADE PLAN:")[-1]
        return await stub_chat(system, user, required)

    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with fake_http() as http:
        payload = await facts.build(http, redis, "ETH")
    stages = [s async for s in pipeline.run_debate(chat, payload, "ETH outlook?", paper_mode=True, legacy_replay=True)]
    report = stages[-1][1]
    plan = report["paper_plan"]
    assert plan["status"] == "active" and plan["reference_entry"] == payload["technical"]["1d"]["entry"]
    assert 0 < plan["allocation_pct"] <= 10 and 0 < plan["stop_risk_pct"] <= 0.5


@pytest.mark.parametrize("profile", pipeline.SIX_CALL_PROFILES)
async def test_debate_profiles_preserve_facts_and_gate_claims_before_reuse(profile):
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with fake_http() as http:
        payload = await facts.build(http, redis, "ETH")
    payload["technical"]["1d"]["rsi_14"] = 47
    payload["sentiment"]["fear_greed"] = 29
    false_claim = "Daily RSI is 29."
    calls = []

    async def chat(system, user, required):
        calls.append(user)
        reply = await stub_chat(system, user, required)
        if "headlines" in required:
            return {**reply, "technical": {"stance": "neutral", "analysis": false_claim}}
        if "argument" in required:
            return {"argument": false_claim}
        return {**reply, "answer": false_claim}

    stages = [s async for s in pipeline.run_debate(chat, payload, "ETH?", profile=profile, legacy_replay=True)]
    grounded = profile in ("grounded", "combined", "economy")
    assert len(calls) == 6
    assert all((false_claim not in prompt) == grounded for prompt in calls[1:])
    assert ("[unverified]" in stages[-1][1]["answer"]) == grounded
    assert stages[-1][1]["debate_profile"] == profile
    for index, prompt in enumerate(calls):
        facts_json = prompt.split("FACTS:\n", 1)[1].split("\n\n", 1)[0]
        seen = json.loads(facts_json)
        if profile == "economy" and 0 < index < 5:
            assert "headlines" not in seen
            assert ("SPECIALISTS:" in prompt) == (index < 3)
            for frame in ("1d", "4h"):
                for field in ("entry", "stop_loss", "take_profit", "rsi_14"):
                    assert seen["technical"][frame][field] == payload["technical"][frame][field]
            if index >= 3:
                assert "OPPONENT ROUND 1" in prompt
        else:
            assert seen == pipeline.llm_view(payload)
