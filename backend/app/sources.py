"""Clients for the five free data sources. Each returns plain JSON-serialisable data.

Response shapes were captured from the live APIs on 2026-11-11; trimmed copies
are in tests/fixtures.
"""
import time
from datetime import datetime, timezone
from hyperliquid.info import Info
import xml.etree.ElementTree as ET

import httpx

PAPRIKA = "https://api.coinpaprika.com/v1"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"
LLAMA = "https://api.llama.fi"
FEAR_GREED = "https://api.alternative.me/fng/"
COINDESK_RSS = "https://www.coindesk.com/arc/outboundfeeds/rss"  # a trailing slash gets a 308 redirect


async def _get(http: httpx.AsyncClient, url: str, **params):
    response = await http.get(url, params=params or None)
    response.raise_for_status()
    return response


async def _hyperliquid(http: httpx.AsyncClient, body: dict):
    response = await http.post(HYPERLIQUID, json=body)
    response.raise_for_status()
    return response.json()


class MarketInfo(Info):
    """Use the SDK's public market methods over our injectable async HTTP transport."""
    def __init__(self, http, coin):
        self.http = http
        self.name_to_coin = {coin: coin}

    async def post(self, url_path, payload=None):
        return await _hyperliquid(self.http, payload)


async def ticker(http: httpx.AsyncClient, paprika_id: str) -> dict:
    data = (await _get(http, f"{PAPRIKA}/tickers/{paprika_id}")).json()
    usd = data["quotes"]["USD"]
    return {
        **({"_source_timestamp": data["last_updated"]} if data.get("last_updated") else {}),
        "price": usd["price"],
        "market_cap": usd["market_cap"],
        "volume_24h": usd["volume_24h"],
        "change_1h_pct": usd["percent_change_1h"],
        "change_24h_pct": usd["percent_change_24h"],
        "change_7d_pct": usd["percent_change_7d"],
        "change_30d_pct": usd["percent_change_30d"],
        "ath_price": usd["ath_price"],
        "from_ath_pct": usd["percent_from_price_ath"],
        "max_supply": data["max_supply"] or None,  # the API sends 0 for uncapped tokens
        "rank": data["rank"],
    }


async def candles(http: httpx.AsyncClient, coin: str, interval: str, days: int) -> list[dict]:
    """OHLCV candles, oldest first. The last candle is the one still forming."""
    now = int(time.time() * 1000)
    raw = await MarketInfo(http, coin).candles_snapshot(coin, interval, now - days * 86_400_000, now)
    return [{"t": c["t"], "open": float(c["o"]), "high": float(c["h"]), "low": float(c["l"]),
             "close": float(c["c"]), "volume": float(c["v"])} for c in raw]


async def perp(http: httpx.AsyncClient, coin: str) -> dict:
    """Perpetual-futures context. Hyperliquid funding is paid hourly."""
    meta, contexts = await MarketInfo(http, coin).meta_and_asset_ctxs()
    index = next(i for i, asset in enumerate(meta["universe"]) if asset["name"] == coin)
    ctx = contexts[index]
    funding = float(ctx["funding"])
    return {
        "funding_1h_pct": funding * 100,
        "funding_apr_pct": funding * 24 * 365 * 100,
        "open_interest_usd": float(ctx["openInterest"]) * float(ctx["markPx"]),
        "perp_volume_24h_usd": float(ctx["dayNtlVlm"]),
    }


async def defi(http: httpx.AsyncClient, kind: str, name: str, dex: bool) -> dict:
    """TVL and fees for a chain or protocol; DEX volume when the protocol has one."""
    if kind == "chain":
        chains = (await _get(http, f"{LLAMA}/v2/chains")).json()
        tvl = next(c["tvl"] for c in chains if c["name"] == name)
        fees = (await _get(http, f"{LLAMA}/overview/fees/{name}", excludeTotalDataChart="true",
                           excludeTotalDataChartBreakdown="true")).json()
    else:
        tvl = (await _get(http, f"{LLAMA}/tvl/{name}")).json()
        fees = (await _get(http, f"{LLAMA}/summary/fees/{name}")).json()
    result = {"tvl": tvl, "fees_24h": fees["total24h"], "fees_30d": fees["total30d"],
              "fees_1y": fees["total1y"]}
    if dex:
        volume = (await _get(http, f"{LLAMA}/summary/dexs/{name}")).json()
        result |= {"dex_volume_24h": volume["total24h"], "dex_volume_30d": volume["total30d"]}
    return result


async def fear_greed(http: httpx.AsyncClient, *, with_timestamp=False) -> dict:
    latest = (await _get(http, FEAR_GREED)).json()["data"][0]
    result = {"fear_greed": int(latest["value"]), "fear_greed_label": latest["value_classification"]}
    if with_timestamp and latest.get("timestamp"):
        result["_source_timestamp"] = datetime.fromtimestamp(int(latest["timestamp"]), timezone.utc).isoformat()
    return result


async def headlines(http: httpx.AsyncClient, limit: int = 12) -> list[dict]:
    root = ET.fromstring((await _get(http, COINDESK_RSS)).content)
    return [{"title": item.findtext("title"), "link": item.findtext("link"),
             "published": item.findtext("pubDate")} for item in root.iter("item")][:limit]
