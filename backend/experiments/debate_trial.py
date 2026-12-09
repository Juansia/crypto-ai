"""Trial: the bull-versus-bear debate on other model providers, one full debate per model.

Run from the backend folder with Redis running and the providers' keys in D:\\Thesis\\.env:
    python -m experiments.debate_trial deepseek qwen kimi

Builds the facts once, so every model argues from the same data, then runs
pipeline.run_debate with each provider (6 requests each, up to 12 with retries).
Saves every stage, the time taken, the figures the gate removed and the risk manager's
decision to results/debate_trial.json. Nothing is written to the `analyses` table,
so Experiment 1 is untouched.
"""
import asyncio
import json
import sys
import time
from functools import partial

import httpx
import redis.asyncio

from app import config, facts, llm, pipeline
from app.assets import find_symbol
from experiments.hallucination import RESULTS

QUESTION = "Is ETH a good long here?"


async def trial(providers: list[str], question: str = QUESTION) -> dict:
    missing = [p for p in providers if not config.PROVIDERS[p]["key"]]
    if missing:
        sys.exit("Missing keys in D:\\Thesis\\.env: " + ", ".join(config.KEY_NAMES[p] for p in missing))
    cache = redis.asyncio.from_url(config.REDIS_URL, decode_responses=True)
    results = {}
    async with httpx.AsyncClient(timeout=30) as http:
        payload = await facts.build(http, cache, find_symbol(question))
        for provider in providers:
            chat = partial(llm.chat_json, http, provider=provider)
            started, stages, error = time.monotonic(), [], None
            print(f"\n{provider} ({config.PROVIDERS[provider]['model']})", flush=True)
            try:
                async for name, data in pipeline.run_debate(chat, payload, question):
                    stages.append([name, data])
                    print(f"  {name} after {time.monotonic() - started:.0f} s", flush=True)
            except (httpx.HTTPError, llm.LLMError) as problem:
                error = str(problem) or repr(problem)
                print(f"  failed: {error[:300]}", flush=True)
            report = stages[-1][1] if stages and stages[-1][0] == "synthesis" else None
            results[provider] = {"model": config.PROVIDERS[provider]["model"],
                                 "seconds": round(time.monotonic() - started), "error": error,
                                 "trade_decision": report and report["trade_decision"],
                                 "ungrounded": report and report["ungrounded"], "stages": stages}
    await cache.aclose()
    return {"question": question, "facts_as_of": payload["as_of"], "results": results}


if __name__ == "__main__":
    chosen = sys.argv[1:] or ["deepseek", "qwen", "kimi"]
    unknown = [p for p in chosen if p not in config.PROVIDERS]
    if unknown:
        sys.exit(f"Unknown provider {unknown}. Choose from: {', '.join(config.PROVIDERS)}")
    outcome = asyncio.run(trial(chosen))
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "debate_trial.json").write_text(json.dumps(outcome, indent=1))
    for provider, result in outcome["results"].items():
        state = f"failed: {result['error'][:120]}" if result["error"] else (
            f"{result['trade_decision']}, {len(result['ungrounded'])} figures removed")
        print(f"{provider:10} {result['seconds']:>4} s  {state}")
    print(f"\nSaved to {RESULTS / 'debate_trial.json'}")
