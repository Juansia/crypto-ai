"""Run once per observation window. Save original inputs before evaluating either debate."""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import secrets
import shutil

import redis.asyncio as redis

from app import config, entry, facts, llm, net, pipeline
from experiments import cryo_discovery


COINS = ("ETH", "SOL", "HYPE", "AAVE", "UNI")


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


async def collect(root, symbol, client, cache, cutoff, cryo_window=None):
    folder = root / "observations" / symbol
    async def snapshot():
        return await facts.build(client, cache, symbol)

    async def lending():
        return await entry.get_cases(client, cache, symbol, cutoff)

    async def capture(name, operation, seconds):
        started = now()
        try:
            value = await asyncio.wait_for(operation(), seconds)
            record = {"status": "ok", "data": value}
        except Exception as error:
            record = {"status": "failed", "error": type(error).__name__}
        save(folder / (name + ".json"), {"started": started, "ended": now(), **record})
        return record.get("data")

    _, selected = await asyncio.gather(capture("snapshot", snapshot, 100),
                                       capture("lending", lending, 100))
    if cryo_window:
        if selected is None:
            save(folder / "cryo_discovery.json", {"status": "unavailable", "reason": "Lending discovery failed"})
        else:
            csv_path, first, last = cryo_window
            report = await asyncio.to_thread(cryo_discovery.audit, symbol, csv_path, first, last, selected["cases"])
            save(folder / "cryo_discovery.json", report)
    if selected and selected["cases"]:
        await capture("wallets", lambda: entry.wallet_reads(client, cache, symbol, selected["cases"]), 105)
    print(symbol, "collection recorded", flush=True)


async def generate(root, symbol, profile, client):
    folder = root / "observations" / symbol
    snap = json.loads((folder / "snapshot.json").read_text(encoding="utf-8"))["data"]
    usage = llm.TokenUsage()
    question = f"Assess the daily paper long setup for {symbol}."
    record = {"started": now(), "profile": profile, "question": question,
              "model": config.LLM_MODEL, "provider": config.LLM_PROVIDER,
              "snapshot_sha256": hashlib.sha256((folder / "snapshot.json").read_bytes()).hexdigest()}
    async def chat(*args):
        return await llm.chat_json(client, *args, provider=config.LLM_PROVIDER)

    try:
        with llm.track_usage(usage):
            events = [event async for event in pipeline.run_debate(chat, snap, question,
                      paper_mode=True, profile=profile)]
        record.update(status="ok", events=events)
    except Exception as error:
        # Do not persist provider bodies or keys. Retain the HTTP refusal class.
        message = str(error)
        refusal = next((code for code in (401, 402, 403, 429) if f"({code})" in message), None)
        record.update(status="failed", error=type(error).__name__, http_status=refusal)
    record.update(ended=now(), usage=usage.summary())
    save(folder / (profile + ".json"), record)
    return record


async def run(root, frozen=None, cryo_windows=None):
    original = None
    if frozen:
        original = json.loads((frozen / "protocol.json").read_text(encoding="utf-8"))
        if (original["provider"], original["model"]) != (config.LLM_PROVIDER, config.LLM_MODEL):
            raise ValueError("Frozen retry requires the original provider and model.")
    root.mkdir(parents=True, exist_ok=False)
    cutoff = datetime.fromisoformat(original["cutoff"]) if original else datetime.now(timezone.utc)
    seed = original["order_seed"] if original else secrets.randbits(32)
    rng = random.Random(seed)
    plan = [(s, p) for s in COINS for p in rng.sample(["combined", "economy"], 2)]
    save(root / "protocol.json", {"design": "Exploratory feasibility pilot; one observation per coin",
         "cutoff": cutoff.isoformat(), "coins": COINS, "order_seed": seed, "plan": plan,
         "frozen_retry_of": frozen.name if frozen else None, "generation_batch_started": now(),
         "provider": config.LLM_PROVIDER, "model": config.LLM_MODEL,
         "optional_model_compression": False,
         "note_endpoint": "Final risk-manager synthesis; same frozen snapshot and question within coin",
         "planned_denominators": {"observations": len(COINS), "notes": len(plan)}})
    cache = redis.from_url(config.REDIS_URL, decode_responses=True)
    try:
        async with net.client() as client:
            if frozen:
                for symbol in COINS:
                    folder = root / "observations" / symbol
                    folder.mkdir(parents=True)
                    for name in ("snapshot.json", "lending.json", "wallets.json", "cryo_discovery.json"):
                        src = frozen / "observations" / symbol / name
                        if src.exists():
                            shutil.copyfile(src, folder / name)
            else:
                await asyncio.gather(*(collect(root, s, client, cache, cutoff, (cryo_windows or {}).get(s)) for s in COINS))
            blocked = None
            for symbol, profile in plan:
                folder = root / "observations" / symbol
                snap = json.loads((folder / "snapshot.json").read_text(encoding="utf-8"))
                reason = "Missing snapshot" if snap["status"] != "ok" else blocked
                if reason:
                    save(folder / (profile + ".json"), {"status": "not attempted", "reason": reason})
                    continue
                record = await generate(root, symbol, profile, client)
                print(symbol, profile, record["status"], record.get("http_status"), flush=True)
                if record.get("http_status") in (401, 402, 403, 429):
                    blocked = f"Provider returned HTTP {record['http_status']} earlier in this batch"
    finally:
        await cache.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new directory for this run")
    parser.add_argument("--frozen-from", type=Path, help="Generate notes on a previous batch's identical inputs")
    parser.add_argument("--cryo-window", nargs=4, action="append", metavar=("SYMBOL", "CSV", "FIRST", "LAST"),
                        help="Audit an inclusive EVM block window before wallet reads; repeat per reserve")
    args = parser.parse_args()
    windows = {}
    for symbol, path, first, last in args.cryo_window or []:
        symbol = symbol.upper()
        if args.frozen_from or symbol not in COINS or symbol == "SOL" or symbol in windows:
            parser.error("Specify each EVM reserve once on a new collection")
        windows[symbol] = (Path(path), int(first), int(last))
    asyncio.run(run(args.output, args.frozen_from, windows))
