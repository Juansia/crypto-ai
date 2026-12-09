"""Clients parsed against responses recorded from the live APIs on 2026-11-11."""
import httpx
import pytest

from app import sources
from app.assets import find_symbol
from helpers import fake_http, fixture

pytestmark = pytest.mark.anyio


async def test_ticker():
    async with fake_http() as http:
        result = await sources.ticker(http, "eth-ethereum")
    assert result["price"] == pytest.approx(2061.1493837243897)
    assert result["market_cap"] == 251892567386
    assert result["change_24h_pct"] == pytest.approx(-2.81)
    assert result["from_ath_pct"] == -58.34
    assert result["max_supply"] is None  # API sends 0 for ETH


async def test_candles_parse_real_response():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=fixture("hl_candles_eth_1d.json")))
    async with httpx.AsyncClient(transport=transport) as http:
        result = await sources.candles(http, "ETH", "1d", 400)
    assert len(result) == 3
    assert result[-1] == {"t": 1794355200000, "open": 2052.2, "high": 2068.7, "low": 2042.8,
                          "close": 2064.8, "volume": 47313.6552}


async def test_perp():
    async with fake_http() as http:
        result = await sources.perp(http, "HYPE")
    assert result["funding_1h_pct"] == pytest.approx(0.00125)
    assert result["funding_apr_pct"] == pytest.approx(10.95)       # 0.0000125 * 24 * 365 * 100
    assert result["open_interest_usd"] == pytest.approx(21344205.18 * 71.955)
    assert result["perp_volume_24h_usd"] == pytest.approx(458638443.47)


async def test_defi_chain():
    async with fake_http() as http:
        result = await sources.defi(http, "chain", "Ethereum", dex=False)
    assert result == {"tvl": 40874994460.78059, "fees_24h": 9911532.939999996,
                      "fees_30d": 405379748.1499979, "fees_1y": 4290540181.5401764}


async def test_defi_protocol_with_dex():
    async with fake_http() as http:
        result = await sources.defi(http, "protocol", "hyperliquid", dex=True)
    assert result["tvl"] == 7730591380.54221
    assert result["fees_30d"] == 89570742
    assert result["dex_volume_24h"] == 164958066
    assert result["dex_volume_30d"] == 4459437773


async def test_fear_greed():
    async with fake_http() as http:
        assert await sources.fear_greed(http) == {"fear_greed": 29, "fear_greed_label": "Fear"}


async def test_headlines():
    async with fake_http() as http:
        result = await sources.headlines(http)
    assert len(result) == 2
    assert result[0]["title"].startswith("Warren: What is White House doing")
    assert result[0]["published"] == "Tue, 10 Nov 2026 20:36:33 +0000"
    assert result[0]["link"].startswith("https://www.coindesk.com/policy/")
    assert "$270 million" in result[1]["title"]


async def test_http_error_is_raised():
    transport = httpx.MockTransport(lambda r: httpx.Response(429))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(httpx.HTTPStatusError):
            await sources.fear_greed(http)


@pytest.mark.parametrize("text, symbol", [
    ("Should I buy ETH now?", "ETH"),
    ("is hyperliquid overvalued", "HYPE"),
    ("What about Aave?", "AAVE"),
    ("something about ethics", None),   # no partial-word matches
    ("tell me about dogecoin", None),
])
def test_find_symbol(text, symbol):
    assert find_symbol(text) == symbol
