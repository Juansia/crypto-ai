"""Instructor validation and physical-request telemetry on the application's HTTP client."""
import json
from contextlib import nullcontext
import httpx
import instructor
from openai import AsyncOpenAI
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt
from pydantic import ValidationError

from . import config, llm, stage_a_limits as limits
from .stage_a_artifacts import now


async def structured_chat(http,system,user,provider,schema,record,flush):
    settings=config.PROVIDERS[provider]
    record.update(provider=provider, exact_model_id=settings["model"],
                  request_settings=settings["extra"])
    flush()
    if not settings["key"]:
        raise llm.LLMError(f"Missing {config.KEY_NAMES[provider]} for {provider}")
    usage=llm._current_usage.get()
    gate = limits.gate_for(http) if provider == "glm" else None
    if gate:
        record["pacing"] = {"interval_seconds": gate.interval, "max_429_retries": 2,
                            "max_retry_wait_seconds": 120, "concurrency": 1}
    if usage is not None:
        usage.calls += 1

    class AccountingTransport(httpx.AsyncBaseTransport):
        retries = 0

        async def handle_async_request(self,request):
            async with gate.lock if gate else nullcontext():
                if gate and gate.stopped:
                    record["blocked_by_limit"] = gate.stopped
                    flush()
                    return httpx.Response(429,json={"error":{"message":"Client paused"}})
                while True:
                    if gate:
                        await gate.wait()
                    response = await self.send_once(request)
                    if response is not None:
                        return response

        async def send_once(self,request):
            attempt={"started":now(),"http_status":None,"input_tokens":None,"output_tokens":None}
            record["attempts"].append(attempt)
            if usage is not None:
                usage.attempts += 1
            flush()
            try:
                response=await http.send(request)
                attempt["http_status"]=response.status_code
                try:
                    body=response.json()
                except ValueError:
                    body={}
                if not isinstance(body,dict):
                    body={}
                report=body.get("usage")
                if not isinstance(report,dict):
                    report={}
                if usage is not None:
                    usage.record(report)
                for src,dst in (("prompt_tokens","input_tokens"),("completion_tokens","output_tokens")):
                    if type(report.get(src)) is int and report[src]>=0:
                        attempt[dst]=report[src]
                if response.is_error:
                    attempt.update(provider_code=limits.error_code(body),
                                   retry_after_seconds=limits.retry_after(response.headers.get("retry-after")))
                    if gate and response.status_code == 429 and gate.retry(attempt,self.retries):
                        self.retries += 1
                        return None
                    return httpx.Response(response.status_code,json={"error":{"message":llm.safe_status(response.status_code)}})
                return httpx.Response(response.status_code,content=response.content,headers={"content-type":"application/json"})
            finally:
                attempt["ended"]=now()
                flush()

    async with httpx.AsyncClient(transport=AccountingTransport(),timeout=180) as client:
        sdk=AsyncOpenAI(api_key=settings["key"],base_url=settings["base_url"],http_client=client,max_retries=0)
        typed=instructor.from_openai(sdk,mode=instructor.Mode.JSON)
        try:
            reply=await typed.chat.completions.create(model=settings["model"],response_model=schema,
                messages=[{"role":"system","content":system},{"role":"user","content":user}],
                temperature=record["temperature"],extra_body=settings["extra"],timeout=180,
                max_retries=AsyncRetrying(stop=stop_after_attempt(2),
                    retry=retry_if_exception_type((ValidationError,json.JSONDecodeError)),reraise=True))
        except Exception as exc:
            if record.get("blocked_by_limit"):
                raise llm.LLMError(f"{provider} paused after 429 ({record['blocked_by_limit']})") from None
            code=record["attempts"][-1]["http_status"] if record["attempts"] else None
            if code and code>=400:
                last=record["attempts"][-1]
                detail=" ".join(str(last[k]) for k in ("provider_code","limit_reason","stop_reason") if last.get(k))
                raise llm.LLMError(f"{provider} refused the request ({code}): {llm.safe_status(code)} {detail}".strip()) from None
            raise llm.LLMError(f"{provider}: {type(exc).__name__}; no valid {schema.__name__} response") from None
        if usage is not None:
            usage.completed_calls += 1
        return reply.model_dump()
