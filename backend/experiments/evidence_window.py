"""Save a new public observation window without model calls or an external cache."""
import argparse
import asyncio
import os
import json
from datetime import datetime, timezone
from pathlib import Path

from app import config, net, entry, facts
from app.observation_cutoff import instant, scheduled_cutoff
from .five_coin_pilot import COINS, collect, now, save


class WindowCache:
    """Avoid stale cross-window data. Each asset gets its own short-lived cache."""
    async def get(self, key):
        return None

    async def set(self, key, value, ex=None):
        pass


async def recover(root, symbol, client, cutoff):
    """Run a new observation after a timeout. Sample the market after slow discovery."""
    folder = root / "observations" / symbol
    async def record(name, call, timeout):
        started = now()
        try:
            row = {"status": "ok", "data": await asyncio.wait_for(call, timeout)}
        except Exception as error:
            row = {"status": "failed", "error": type(error).__name__}
        save(folder / (name + ".json"), dict(row, started=started, ended=now()))
        return row.get("data")
    cache = WindowCache()
    selected = await record("lending", entry.get_cases(client, cache, symbol, cutoff), 460)
    if selected and selected["cases"]:
        await asyncio.gather(record("snapshot", facts.build(client, cache, symbol), 100),
                             record("wallets", entry.wallet_reads(client, cache, symbol, selected["cases"]), 150))


async def capture(root, retry=None, *, cutoff, scheduled=True):
    cutoff = scheduled_cutoff(cutoff) if scheduled else instant(cutoff, "cutoff")
    if retry:
        original = json.loads((retry / "protocol.json").read_bytes())
        if instant(original["cutoff"], "retry cutoff") != cutoff:
            raise ValueError("A retry cannot move the original observation cutoff")
        if original.get("scheduled") is not scheduled:
            raise ValueError("A retry cannot change the scheduled status of the original capture")
    if cutoff <= datetime.now(timezone.utc):
        raise ValueError("Start collecting before the declared cutoff. Past windows cannot be backfilled.")
    root.mkdir(parents=True, exist_ok=False)
    # CLI process only. Use the project's public endpoints, without private exports.
    config.KALSHI_RESEARCH_EXPORT = None
    config.AAVE_PRESTATE_RPC_URL = None
    for key in ("SOLANA_RPC_URL", "HYPERLEND_ARCHIVE_RPC_URL", "HYPERLEND_PRESTATE_RPC_URL"):
        os.environ.pop(key, None)
    coins = COINS
    if retry:
        coins = [s for s in COINS if s in original["coins"] and
                 json.loads((retry/"observations"/s/"lending.json").read_bytes()).get("error") == "TimeoutError"]
    save(root / "protocol.json", dict(coins=coins, cutoff=cutoff.isoformat(), scheduled=scheduled,
         started=now(),
         retry_of=retry.name if retry else None, discovery_timeout=460 if retry else 100,
         design="Public observation. One fixed deadline for every asset and every receipt. "
                "Retain failed and late reads for audit only. No model calls."))
    async with net.client() as client:
        if retry:
            await asyncio.gather(*(recover(root, symbol, client, cutoff) for symbol in coins))
        else:
            for symbol in coins:
                await collect(root, symbol, client, WindowCache(), cutoff)
    save(root / "finished.json", {"ended": now()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cutoff", required=True, help="Future ISO-8601 decision time with UTC offset")
    parser.add_argument("--exploratory", action="store_true", help="Use an off-schedule deadline")
    parser.add_argument("--retry", type=Path)
    args = parser.parse_args()
    asyncio.run(capture(args.output, args.retry, cutoff=args.cutoff, scheduled=not args.exploratory))
