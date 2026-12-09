"""Live check of every external service the app depends on.

Run from the backend folder:  python smoke_test.py
It uses one model request from the daily OpenRouter allowance.
"""
import asyncio

import httpx

from app import llm, sources
from app.assets import ASSETS


async def main():
    async with httpx.AsyncClient(timeout=30) as http:
        checks = {
            "Hyperliquid candles (ETH daily)": lambda: sources.candles(http, "ETH", "1d", 30),
            "Fear and greed index": lambda: sources.fear_greed(http),
            "CoinDesk headlines": lambda: sources.headlines(http, 3),
        }
        for symbol, asset in ASSETS.items():
            kind, name = asset["llama"]
            checks[f"CoinPaprika ticker ({symbol})"] = lambda a=asset: sources.ticker(http, a["paprika"])
            checks[f"Hyperliquid perp ({symbol})"] = lambda s=symbol: sources.perp(http, s)
            checks[f"DeFiLlama ({symbol})"] = lambda k=kind, n=name, a=asset: sources.defi(http, k, n, a["dex"])
        checks["OpenRouter model"] = lambda: llm.chat_json(
            http, "Reply with one JSON object and nothing else.", 'Return {"ok": true}', ("ok",))

        failed = 0
        for label, check in checks.items():
            try:
                print(f"PASS  {label}: {str(await check())[:80]}")
            except Exception as error:  # report every failure, whatever its type
                failed += 1
                print(f"FAIL  {label}: {error!r}")
        print(f"\n{len(checks) - failed} of {len(checks)} checks passed")


asyncio.run(main())
