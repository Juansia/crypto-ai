"""API tests against real Postgres and Redis (docker compose up -d). Skipped when they are not running."""
import json
import socket
import uuid

import pytest
from fastapi.testclient import TestClient

from app import config, main
from helpers import fake_http
from test_pipeline import PANEL, REPORT, stub_chat


def _listening(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


@pytest.fixture
def client(monkeypatch):
    if not (_listening(5432) and _listening(6379)):
        pytest.skip("Postgres and Redis are not running")
    monkeypatch.setattr(main, "make_http", fake_http)
    monkeypatch.setattr(config, "REDIS_URL", "redis://127.0.0.1:6379/15")  # keep test keys out of db 0
    with TestClient(main.app) as test_client:
        async def scoped_stub(system, user, required):
            if required == ("allowed",):
                return {"allowed": True}
            from app.stage_a_roles import active_role
            if active_role.get() is not None:
                from test_risk_review import response
                reply = response(active_role.get()[1]["stage"])
                if "trade_decision" in reply:
                    reply.pop("disagreement")
                    reply.pop("reconsider_if")
                    reply["verdict"] = "bearish"
                return reply
            return await stub_chat(system, user, required)
        main.app.state.chat = scoped_stub
        yield test_client


def events(response) -> list[tuple[str, dict]]:
    blocks = [block for block in response.text.split("\n\n") if block]
    return [(block.split("\n")[0].removeprefix("event: "), json.loads(block.split("\n")[1].removeprefix("data: ")))
            for block in blocks]


def test_assets(client):
    assert {"symbol": "HYPE", "name": "Hyperliquid"} in client.get("/api/assets").json()


def test_facts(client):
    response = client.get("/api/facts/eth")
    assert response.status_code == 200
    assert response.json()["market"]["price"] == 2061.15
    assert client.get("/api/facts/doge").status_code == 404


def test_wallet(client):
    try:
        response = client.get("/api/wallet/0x5DaFaAb9D78E78b621f6A8e1c3F8fD93640E1381")
        assert response.status_code == 200
        assert response.json()["borrows"][0]["intent"] == "unclassified"
        assert response.json()["alert"]["level"] == "low"
        assert client.get("/api/wallet/not-an-address").status_code == 400
    finally:
        client.portal.call(main.app.state.redis.flushdb)


def test_analyze_streams_stores_and_caches(client):
    question = f"Should I buy ETH? pytest-{uuid.uuid4()}"
    try:
        response = client.get("/api/analyze", params={"q": question, "mode": "single"})
        assert response.headers["content-type"].startswith("text/event-stream")
        stream = events(response)
        assert [name for name, _ in stream] == ["facts", "specialists", "synthesis"]
        assert stream[2][1]["ungrounded"] == ["$1,500", "$9,999"]
        assert "[unverified]" in stream[2][1]["answer"]

        latest = client.get("/api/history").json()[0]
        assert latest["question"] == question
        assert latest["symbol"] == "ETH"
        assert latest["verdict"] == "neutral"
        assert latest["ungrounded"] == 2

        # A repeat of the same question is served from the cache: no new LLM calls, no new row.
        async def no_llm(*args):
            raise AssertionError("LLM called despite cache")
        main.app.state.chat = no_llm
        assert events(client.get("/api/analyze", params={"q": question, "mode": "single"})) == stream
        assert sum(row["question"] == question for row in client.get("/api/history").json()) == 1
    finally:
        client.portal.call(main.app.state.db.execute, "DELETE FROM analyses WHERE question = $1", question)
        client.portal.call(main.app.state.redis.flushdb)


@pytest.mark.parametrize("mode", ["debate", "paper"])
def test_analyze_debates_by_default_and_stores_the_rounds(client, mode):
    question = f"Is ETH a buy? pytest-{uuid.uuid4()}"
    try:
        params = {"q": question}
        if mode == "paper":
            params["mode"] = mode
        stream = events(client.get("/api/analyze", params=params))
        assert [name for name, _ in stream] == ["facts", "specialists", "debate", "debate", "synthesis"]
        assert stream[4][1]["trade_decision"] == "reduce"
        grade = stream[4][1]["market_grade"]
        # The fixture contains historical daily-spaced candles, so v3 must withhold.
        assert grade["version"] == "zones_v3" and grade["points"] is None
        assert "support and resistance" in grade["missing"]
        assert stream[4][1]["debate_profile"] == "economy"
        assert stream[4][1]["token_usage"]["status"] == "none"  # test model supplies no usage
        latest = client.get("/api/history").json()[0]
        assert (latest["question"], latest["mode"], latest["verdict"]) == (question, mode, "bearish")
        if mode == "paper":
            plan = stream[-1][1]["paper_plan"]
            assert plan["status"] == "active"
            saved = client.portal.call(main.app.state.db.fetchval,
                                       "SELECT report->'paper_plan' FROM analyses WHERE id = $1", latest["id"])
            assert json.loads(saved) == plan
        assert latest["model"] == main.config.LLM_MODEL
        stored = client.portal.call(main.app.state.db.fetchval,
                                    "SELECT debate FROM analyses WHERE question = $1", question)
        assert [turn["round"] for turn in json.loads(stored)] == [1, 2]
    finally:
        client.portal.call(main.app.state.db.execute, "DELETE FROM analyses WHERE question = $1", question)
        client.portal.call(main.app.state.redis.flushdb)


def test_analyze_with_analogues_adds_past_weeks_to_the_facts(client):
    question = f"Is ETH a buy? pytest-{uuid.uuid4()}"
    try:
        client.portal.call(main.app.state.db.execute, main.memory.SCHEMA)
        stream = events(client.get("/api/analyze", params={"q": question, "mode": "analogues"}))
        assert [name for name, _ in stream] == ["facts", "specialists", "debate", "debate", "synthesis"]
        found = stream[0][1]["analogues"]
        assert len(found) <= main.memory.TOP
        assert all(set(week) == {"week", "next_7d_return_pct", "long_signal", "signal_result"} for week in found)
        assert client.get("/api/history").json()[0]["mode"] == "analogues"
    finally:
        client.portal.call(main.app.state.db.execute, "DELETE FROM analyses WHERE question = $1", question)
        client.portal.call(main.app.state.redis.flushdb)


def test_analyze_rejects_an_unknown_mode(client):
    assert client.get("/api/analyze", params={"q": "ETH?", "mode": "council"}).status_code == 400


def test_debate_profiles_use_distinct_cached_records(client):
    question = f"ETH context profile pytest-{uuid.uuid4()}"
    try:
        for profile in ("baseline", "combined", "baseline"):
            stream = events(client.get("/api/analyze", params={"q": question, "profile": profile}))
            assert stream[-1][1]["debate_profile"] == profile
        count = client.portal.call(main.app.state.db.fetchval, "SELECT count(*) FROM analyses WHERE question=$1", question)
        assert count == 2
        assert client.get("/api/analyze", params={"q": question, "mode": "single", "profile": "compact"}).status_code == 400
    finally:
        client.portal.call(main.app.state.db.execute, "DELETE FROM analyses WHERE question=$1", question)
        client.portal.call(main.app.state.redis.flushdb)


def test_analyze_rejects_unknown_asset(client):
    assert client.get("/api/analyze", params={"q": "what about dogecoin"}).status_code == 400


def test_analyze_reports_llm_failure_as_an_event(client):
    async def failing(*args):
        raise main.llm.LLMError("OpenRouter refused the request (429)")
    main.app.state.chat = failing
    try:
        stream = events(client.get("/api/analyze", params={"q": f"ETH pytest-{uuid.uuid4()}"}))
        assert [name for name, _ in stream] == ["error"]
        assert "429" in stream[0][1]["message"]
    finally:
        client.portal.call(main.app.state.redis.flushdb)
