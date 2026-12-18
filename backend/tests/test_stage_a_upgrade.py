"""Stage A contracts with scripted feeds, role replies, and OpenRouter transport."""
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from app import config, kalshi, llm, pipeline
from app.stage_a_artifacts import digest, stamp
from app.stage_a_roles import active_role
from app.stage_a_snapshot import freeze
from experiments import kalshi_rq1 as legacy
from experiments import stage_a_ablation as ablation, stage_a_claims as claims, stage_a_series as series
from experiments import stage_a_metrics


requires_pilot = pytest.mark.skipif(
    not (legacy.PILOT / "observations/ETH/snapshot.json").is_file(), reason="Requires the private five-coin pilot"
)


@pytest.mark.parametrize("field", list(kalshi.FIELDS))
def test_time_boundaries_missing_and_zero(field):
    example = next(dict(r) for r in legacy.load(legacy.FIXTURE)["rows"] if r["field"] == field)
    t = kalshi.instant(example.get("window_end", example["observed_at"]))
    example.update(observed_at=t.isoformat(), available_at=t.isoformat(),value=0)
    def at(cut):
        return kalshi.field_at([example],example["ticker"],field,cut)
    assert at(t)["measurement_status"] == "missing_row"
    limit = t + timedelta(minutes=kalshi.FIELDS[field][1])
    assert at(limit)["measurement_status"] == "measured_zero"
    assert at(limit)["value"] == 0
    assert at(limit + timedelta(microseconds=1))["measurement_status"] == "stale_quote"
    assert at(limit + timedelta(microseconds=1))["value"] is None


@pytest.mark.anyio
@requires_pilot
async def test_provider_retry_mask_and_judge_failure(tmp_path,monkeypatch):
    snap=legacy.load(legacy.PILOT/"observations/ETH/snapshot.json")["data"]
    snap["stage_a"]=freeze(snap)
    secret="stage-a-secret-for-test"
    monkeypatch.setitem(config.PROVIDERS,"openrouter",{**config.PROVIDERS["openrouter"],"key":secret})
    async def handler(req):
        assert req.headers["authorization"]=="Bearer "+secret
        schema,role,_=active_role.get()
        required=tuple(schema.model_fields)
        if role["stage"]=="risk_manager":
            return httpx.Response(401,json={"error":{"message":secret}})
        output=await series.scripted(role["system"],role["user"],required if schema.__name__!="Panel" else
                                     ("macro","technical","onchain","sentiment","headlines"))
        if role["stage"]=="r1_bull":
            output["argument"]="Price is $98765432."
            if len(role["attempts"])==1:
                output.pop("claims")
        return httpx.Response(200,json={"id":"fake","object":"chat.completion","created":1,"model":"test",
             "choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":json.dumps(output)}}],
             "usage":{"prompt_tokens":11,"completion_tokens":5,"total_tokens":16}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        async def chat(s,u,k):
            return await llm.chat_json(http,s,u,k)
        roles=await series.execute(tmp_path,{**stamp(snap["as_of"]),"question":"Assess ETH","profile":"economy"},snap,chat)
    run=series.read(tmp_path/"run.json")
    assert run["status"]=="failed" and run["implementation_commit"]
    assert "Authentication failed" in run["failure"]
    assert run["completed_stages"]==["panel","r1_bear","r1_bull","r2_bear","r2_bull"]
    assert roles["r1_bull"]["raw_note"]["argument"]!=roles["r1_bull"]["checked_note"]["argument"]
    assert roles["r1_bull"]["masking_diff"] and "98765432" not in roles["r2_bear"]["user"]
    assert run["usage"]["attempts"]==7 and run["usage"]["input_tokens"] is None
    assert run["usage"]["reported_input_tokens"]==66 and run["usage"]["reported_output_tokens"]==30
    assert all(secret not in f.read_text(encoding="utf8") for f in tmp_path.glob("*.json"))


@pytest.mark.anyio
@requires_pilot
async def test_three_replicates_and_followups(tmp_path):
    batches=await series.run(tmp_path,[("2026-11-25",legacy.PILOT)],legacy.FIXTURE,"fixture",3,smoke=True)
    assert len(set(batches))==3
    batch=Path(batches[0])
    for path in batch.glob("runs/*/run.json"):
        record = series.read(path)
        if record["arm"] == "plus":
            assert record["cutoff_audit"]["cutoff"] == record["cutoff"]
        else:
            assert "cutoff_audit" not in record
    summary=series.summarize(batch)
    assert all(v=={"planned":5,"attempted":5,"successful":5,"failed":0} for v in summary["counts"].values())
    assert all(p["input_tokens"] is None for p in summary["pairs"])
    assert summary["pair_denominators"]["combined"] == {
        "planned":5, "verdict":5, "provider_tokens":0, "human_claim_support":0}
    run=next((batch/"runs").iterdir())
    r=series.read(run/"run.json")
    p=series.read(batch/"review"/(run.name+".json"))
    assert not {"profile","token_counts","order_seed","arm"}.intersection(p)
    assert series.read(batch/"labels"/(run.name+".json"))["packet_hash"] == digest(p)
    assert claims.atomic("Funding was positive and open interest rose.")==["Funding was positive","open interest rose."]
    for mode,threshold,expected in [("r1-only",.15,True),("novelty-stop",.15,True),("novelty-stop",0,False)]:
        out=tmp_path/(mode+str(threshold))
        result=await ablation.ablate(run,out,mode,threshold)
        assert result["skip_r2"] is expected
        assert sum(sum(row.values()) for row in result["transitions"].values())==1
        assert result["supported_rate_delta"] is None
        assert (out / "labels.json").exists() is expected
    with pytest.raises(ValueError):
        series.register(tmp_path,"fixture","another","model")

    # A second launch must keep the first outcomes and must retain input failures.
    first_bytes=(run/"run.json").read_bytes()
    repeated=await series.run(tmp_path,[("2026-11-25",tmp_path/"absent")],legacy.FIXTURE,"fixture",3,smoke=True)
    assert set(batches).isdisjoint(repeated) and (run/"run.json").read_bytes()==first_bytes
    assert all(v["failed"]==v["planned"]==5 for v in series.read(Path(repeated[0])/"summary.json")["counts"].values())
    assert all(v["attempted"]==0 for v in series.read(Path(repeated[0])/"summary.json")["counts"].values())


def test_pair_filters_and_structural_proxies(tmp_path):
    left={"status":"successful","review_id":"a","usage":{"input_tokens":20,"output_tokens":8}}
    right={"status":"successful","review_id":"b","usage":{"input_tokens":11,"output_tokens":7}}
    assert series.difference(tmp_path,left,right)["input_tokens"]==-9
    for incomplete in ({**right,"status":"failed"},{**right,"usage":{**right["usage"],"input_tokens":None}}):
        delta=series.difference(tmp_path,left,incomplete)
        assert delta["input_tokens"] is None and delta["output_tokens"] is None
    bull,bear="price 10 rises","debt can grow"
    roles={f"{r}_{s}":{"checked_note":{"argument":v}}
           for r in ("r1","r2") for s,v in (("bull",bull),("bear",bear))}
    roles["risk_manager"]={"checked_note":{"answer":bull}}
    measured=stage_a_metrics.metrics(roles,{"price":10,"fees":3})
    assert measured==stage_a_metrics.metrics(roles,{"fees":3,"price":10})
    assert measured["snapshot_utilization"]==.5 and measured["round_novelty"]==0
    assert measured["opposing_r1_novelty"]==1 and measured["bull_bear_balance"]==0
    roles["risk_manager"]["checked_note"]["answer"]+=" "+bear
    assert stage_a_metrics.metrics(roles,{"price":10})["bull_bear_balance"]==1


def test_human_and_automated_denominators_are_independent():
    p={"claims":[{"claim_id":k,"text":k} for k in ("a","b","c","d")],"evidence":{"fees":5}}
    labels={"a":"supported","b":"contradicted","c":"insufficiently_evidenced"}
    h=claims.audit(p,labels)
    assert (h["supported_rate"],h["annotation_coverage"],h["decidable_fraction"])==(1/3,3/4,2/3)
    assert h["contradicted_rate"] == 1/3
    class FakeChecker:
        def score(self,docs,claims):
            assert docs==['{"fees": 5}']*4
            return [1,0,1,1],[.9,.1,.7,.8],[],[]
    auto=claims.minicheck(p,FakeChecker(),labels)
    assert auto["agreement"]==1 and auto["paired_decidable"]==2
    assert auto["cohens_kappa"] == auto["support_f1"] == 1
    assert claims.audit(p,labels)==h


@pytest.mark.anyio
@requires_pilot
async def test_base_pair_exports_and_refreshes_without_provider(tmp_path, monkeypatch):
    from experiments import stage_a_base_pair as pilot
    async def fake_chat(http,system,user,required,provider):
        return await series.scripted(system,user,required)
    monkeypatch.setattr(llm,"chat_json",fake_chat)
    source=legacy.PILOT/"observations/ETH/snapshot.json"
    report=await pilot.run(source,tmp_path,42,sequential=True)
    first=series.read(report)
    assert first["successful"]==2 and first["provider_concurrency"]==1
    assert first["verdict_changed"] is False and first["economy_minus_combined"]["input_tokens"] is None
    for profile,row in first["outcomes"].items():
        name=row["review_id"]+".json"
        packet=series.read(report.parent/"review"/name)
        labels={c["claim_id"]:("supported" if profile=="economy" else "contradicted") for c in packet["claims"]}
        from app.stage_a_artifacts import write
        write(report.parent/"human"/name, {**claims.audit(packet,labels),"kind":"import","packet_hash":digest(packet)})
    assert series.read(pilot.report_pair(report.parent))["economy_minus_combined"]["supported_rate_delta"]==1


@pytest.mark.anyio
@requires_pilot
async def test_live_path_keeps_first_failed_checkpoint_without_credentials(tmp_path,monkeypatch):
    from app import stage_a_roles
    monkeypatch.setattr(stage_a_roles,"LIVE_ROOT",tmp_path)
    monkeypatch.setitem(config.PROVIDERS,"openrouter",{**config.PROVIDERS["openrouter"],"key":""})
    snap=legacy.load(legacy.PILOT/"observations/ETH/snapshot.json")["data"]
    def no_http(request):
        raise AssertionError("missing key must be diagnosed before network access")
    async with httpx.AsyncClient(transport=httpx.MockTransport(no_http)) as http:
        async def chat(s,u,k):
            return await llm.chat_json(http,s,u,k)
        with pytest.raises(llm.LLMError,match="OPENROUTER_API_KEY"):
            async for _ in pipeline.run_debate(chat,snap,"Assess ETH"):
                pass
    folder,=tmp_path.iterdir()
    assert series.read(folder/"snapshot.json")["stage_a"]["field_manifest"]
    panel=series.read(folder/"panel.json")
    assert panel["status"]=="failed" and panel["attempts"]==[] and panel["schema_version"]


def test_claim_masks_remain_distinct_and_punctuation_preserves_links():
    note = {"answer": "Price rose. [unverified] [unverified]",
            "claims": [{"claim_text": "Price rose", "snapshot_field_paths": ["price"], "unit_or_window": "USD"}]}
    packet = claims.packet(note, {"price": 10}, "case", {}, "now")
    assert len({row["claim_id"] for row in packet["claims"]}) == 3
    assert packet["claims"][0]["field_path"] == ["price"]


def test_rounded_snapshot_and_masked_lexical_proxies():
    assert stage_a_metrics.words("SMA20 [unverified] $3,412.50") == ["sma20", "3412.50"]
    assert stage_a_metrics.utilization("SMA20 was $3,412.", {"sma_20": 3412.4}) == 1
    assert stage_a_metrics.utilization("SMA20 was $3,412.", {"sma_20": 3412.6}) == 0
    assert stage_a_metrics.novelty("[unverified]", "real evidence") is None
