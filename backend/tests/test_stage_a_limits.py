import asyncio
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app import config, llm, stage_a_limits as limits
from app.stage_a_roles import active_role
from app.stage_a_schemas import Argument
from app.stage_a_transport import structured_chat
from experiments import kalshi_rq1 as legacy, stage_a_base_pair as pilot, stage_a_series as series


requires_pilot = pytest.mark.skipif(
    not (legacy.PILOT / "observations/ETH/snapshot.json").is_file(), reason="Requires the private five-coin pilot"
)


def test_retry_after():
    date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60))
    assert 55 < limits.retry_after(date) <= 60
    assert limits.retry_after("0") == 0
    for value in (None, "-1", "nan", "inf", "not a date"):
        assert limits.retry_after(value) is None


@pytest.fixture
def glm(monkeypatch):
    monkeypatch.setitem(config.PROVIDERS,"glm",dict(key="fake-test-key",base_url="https://mock.invalid",model="test",extra={}))
    monkeypatch.setenv("STAGE_A_GLM_INTERVAL_SECONDS","10")
    waits = []
    async def sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(limits,"sleep",sleep)
    return waits


async def ask(http,record):
    return await structured_chat(http,"test","test","glm",Argument,record,lambda:None)


@pytest.mark.anyio
async def test_shared_client_serializes_and_spaces_concurrent_roles(glm):
    events=[]
    async def handler(request):
        events.append("start")
        await asyncio.sleep(0)
        events.append("end")
        return httpx.Response(401,json={})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        errors=await asyncio.gather(*(ask(http,dict(temperature=.2,attempts=[])) for _ in range(2)),
                                    return_exceptions=True)
    assert all(isinstance(e,llm.LLMError) for e in errors)
    assert events==["start","end","start","end"] and len(glm)==1 and 8 < glm[0] <= 10


@pytest.mark.anyio
async def test_transient_then_success(glm):
    record = dict(temperature=.2,attempts=[])
    bodies = []
    async def handler(request):
        bodies.append(request.content)
        if len(bodies)==1:
            return httpx.Response(429,headers={"Retry-After":"45"},json={"error":{"code":1302,"message":"private"}})
        reply = dict(argument="ok",claims=[dict(claim_text="ok",cited_values=[],snapshot_field_paths=[],unit_or_window="none")])
        return httpx.Response(200,json=dict(id="test",object="chat.completion",created=1,model="test",
            choices=[dict(index=0,finish_reason="stop",message=dict(role="assistant",content=json.dumps(reply)))],
            usage=dict(prompt_tokens=11,completion_tokens=3)))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with llm.track_usage() as usage:
            assert (await ask(http,record))["argument"]=="ok"
    assert bodies[0]==bodies[1] and 44 < glm[0] <= 45
    assert record["attempts"][0]["provider_code"]=="1302" and "private" not in str(record)
    assert usage.summary()["status"]=="partial"
    totals=series.telemetry({"role":record})
    assert totals["input_tokens"] is None and totals["reported_input_tokens"]==11


@pytest.mark.anyio
@pytest.mark.parametrize("code,delay,reason,n",[
    (1113,"1","balance_or_package",1), ("1310","1","usage_limit",1),
    (1305,"121","retry_after_exceeds_budget",1), ("private","bad","retry_budget_exhausted",3)])
async def test_stop_also_blocks_queued_requests(glm,code,delay,reason,n):
    records=[dict(temperature=.2,attempts=[]) for _ in range(2)]
    async def handler(request):
        return httpx.Response(429,headers={"Retry-After":delay},json={"error":{"code":code,"message":"private"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        errors=await asyncio.gather(*(ask(http,r) for r in records),return_exceptions=True)
    assert all(isinstance(e,llm.LLMError) and reason in str(e) for e in errors)
    assert sorted(len(r["attempts"]) for r in records)==[0,n]
    assert "private" not in str(records)
    if n==3:
        assert 14 < glm[0] < 16 and 29 < glm[1] < 31


@pytest.mark.anyio
@requires_pilot
async def test_recovery_keeps_parent_and_counts_all_attempts(tmp_path,monkeypatch):
    calls=[]
    async def fake(http,system,user,required,provider):
        _,role,flush=active_role.get()
        calls.append(role["stage"])
        fail=len(calls)==2
        role["attempts"].append(dict(http_status=429 if fail else 200,input_tokens=None if fail else 1,output_tokens=1))
        flush()
        if fail:
            raise llm.LLMError("interrupted")
        return await series.scripted(system,user,required)
    monkeypatch.setattr(llm,"chat_json",fake)
    src=legacy.PILOT/"observations/ETH/snapshot.json"
    batch=(await pilot.run(src,tmp_path,42,True)).parent
    original={p:p.read_bytes() for p in batch.rglob("*.json")}
    assert series.read(batch/"summary.json")["successful"]==1
    report=await pilot.run(batch,None,None,resume=True)
    summary=series.read(report)
    assert report.parent!=batch and summary["parent_batch_id"]==batch.name
    assert summary["successful"]==2 and calls.count("panel")==2 and len(calls)==13
    assert sum(r["usage"]["attempts"] for r in summary["outcomes"].values())==13
    assert summary["economy_minus_combined"]["input_tokens"] is None
    assert all(p.read_bytes()==b for p,b in original.items())
    next(batch.glob("runs/*/panel.json")).write_text("{}")
    with pytest.raises(ValueError,match="integrity"):
        pilot.recovery_inputs(batch)
