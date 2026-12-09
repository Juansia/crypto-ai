"""Build the facts payload for one asset: live data plus the deterministic engines.

This payload is the single source of numbers for the UI, the LLM and the gate.
"""
import asyncio
import json
from datetime import datetime, timezone
from xml.etree.ElementTree import ParseError

import httpx
import pandas as pd

from . import config, kalshi, sources, stage_a_snapshot
from .assets import ASSETS
from .engines import technical, tokenomics, zones

FAST, SLOW = 60, 600  # cache lifetimes in seconds
CHART_DAYS = 180


async def _cached(redis, key: str, ttl: int, fetch, timing=None):
    hit = await redis.get(key)
    if hit is not None:
        obj = json.loads(hit)
        if isinstance(obj, dict) and obj.get("_cache_schema") == "feed_v2":
            if timing is not None:
                timing.update(obj["timing"])
            return obj["value"]
        return obj
    value = await fetch()
    meta = {"retrieval_time": datetime.now(timezone.utc).isoformat()}
    if isinstance(value, dict) and "_source_timestamp" in value:
        meta["source_timestamp"] = value.pop("_source_timestamp")
    if timing is not None:
        timing.update(meta)
    await redis.set(key, json.dumps({"_cache_schema":"feed_v2","value":value,"timing":meta}), ex=ttl)
    return value


def _round(obj):
    """Round floats to 6 significant figures, so every consumer sees the same values."""
    if isinstance(obj, float):
        return float(f"{obj:.6g}")
    if isinstance(obj, dict):
        return {key: _round(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_round(value) for value in obj]
    return obj


def _chart(daily: pd.DataFrame) -> list[dict]:
    close = daily["close"]
    frame = pd.DataFrame({"t": daily["t"], "close": close, "sma_20": close.rolling(20).mean(),
                          "sma_50": close.rolling(50).mean()}).tail(CHART_DAYS)
    return json.loads(frame.to_json(orient="records"))  # NaN becomes null


async def _news(http, redis, timing=None):
    try:
        news = await asyncio.wait_for(_cached(redis, "headlines", SLOW, lambda: sources.headlines(http), timing), timeout=10)
        return news, "available"
    except (httpx.HTTPError, asyncio.TimeoutError, ParseError):
        return [], "unavailable"


async def _hourly(http, redis, symbol, timing):
    try:
        return await _cached(redis, f"candles:{symbol}:1h", FAST,
                             lambda: sources.candles(http, symbol, "1h", 8), timing)
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError, KeyError):
        return []


async def build(http, redis, symbol: str) -> dict:
    asset = ASSETS[symbol]
    kind, llama_name = asset["llama"]
    timing = {k: {} for k in ("market","technical.1d","technical.4h","perp","defi","sentiment","headlines")}
    market, daily, four_hour, perp, defi, mood, (news, news_status), hourly = await asyncio.gather(
        _cached(redis, f"ticker:{symbol}", FAST, lambda: sources.ticker(http, asset["paprika"]), timing["market"]),
        _cached(redis, f"candles:{symbol}:1d", SLOW, lambda: sources.candles(http, symbol, "1d", 400), timing["technical.1d"]),
        _cached(redis, f"candles:{symbol}:4h", SLOW, lambda: sources.candles(http, symbol, "4h", 60), timing["technical.4h"]),
        _cached(redis, f"perp:{symbol}", FAST, lambda: sources.perp(http, symbol), timing["perp"]),
        _cached(redis, f"defi:{symbol}", SLOW, lambda: sources.defi(http, kind, llama_name, asset["dex"]), timing["defi"]),
        _cached(redis, "fear_greed", SLOW, lambda: sources.fear_greed(http, with_timestamp=True), timing["sentiment"]),
        _news(http, redis, timing["headlines"]),
        _hourly(http, redis, symbol, timing.setdefault("zones", {})),
    )
    cutoff = datetime.now(timezone.utc)
    def closed(rows, frame, milliseconds):
        retained = [r for r in rows if r["t"] + milliseconds <= cutoff.timestamp()*1000]
        if not retained:
            raise ValueError(f"No closed {frame} candles at cutoff")
        end = datetime.fromtimestamp((retained[-1]["t"] + milliseconds)/1000, timezone.utc)
        timing["technical."+frame]["source_timestamp"] = end.isoformat()
        return retained
    daily_rows = closed(daily, "1d", 86400000)
    daily = pd.DataFrame(daily_rows)
    four_hour = closed(four_hour, "4h", 14400000)
    timing["chart"] = timing["technical.1d"]
    timing["chart_rows"] = {str(i): datetime.fromtimestamp((t+86400000)/1000, timezone.utc).isoformat()
                            for i,t in enumerate(daily["t"].tail(CHART_DAYS))}
    # The free CoinPaprika plan omits circulating supply; its market cap is price x circulating.
    circulating = market["market_cap"] / market["price"]
    four_tech = technical.analyze(pd.DataFrame(four_hour))
    levels = zones.build(hourly, four_hour, daily_rows, four_tech["atr_14"], cutoff.timestamp()*1000)
    levels["observed_at"] = timing["zones"].get("retrieval_time", "unknown")
    timing["zones"]["source_timestamp"] = levels["observed_at"]
    snapshot = _round({
        "symbol": symbol,
        "name": asset["name"],
        "as_of": cutoff.isoformat(),
        "market": market,
        "technical": {"1d": technical.analyze(daily), "4h": four_tech},

        "tokenomics": {"circulating_supply": circulating,
                       **tokenomics.analyze(market["price"], circulating, market["max_supply"], defi["tvl"])},
        "defi": defi,
        "perp": perp,
        "sentiment": mood,
        "headlines": news,
        "headlines_status": news_status,
        "chart": _chart(daily),
    })
    # Keep exact zone boundaries so the exported grade replays even at a threshold.
    snapshot["zones"] = levels
    if config.KALSHI_RESEARCH_EXPORT and symbol in kalshi.TICKERS:
        export = await asyncio.to_thread(kalshi.read_export, config.KALSHI_RESEARCH_EXPORT)
        snapshot["kalshi"] = kalshi.block(export, symbol, snapshot["as_of"])
    snapshot["stage_a"] = stage_a_snapshot.freeze(snapshot, timing)
    if "kalshi" in snapshot:
        snapshot["stage_a"]["kalshi_export_sha256"] = export["export_sha256"]
        snapshot["stage_a"]["permission_reference"] = export["permission"]["reference"]
    return snapshot
