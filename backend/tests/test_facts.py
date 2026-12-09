import fakeredis
import httpx
import pytest

from app import facts
from helpers import fake_api

pytestmark = pytest.mark.anyio


async def test_news_provider_failure_is_visible_without_losing_market_levels():
    def no_news(request):
        if "coindesk" in str(request.url):
            raise httpx.ConnectError("news offline")
        return fake_api(request)
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(no_news)) as http:
        result = await facts.build(http, redis, "ETH")
    assert result["headlines_status"] == "unavailable" and result["headlines"] == []
    assert result["technical"]["1d"]["entry"] > 0


async def test_build_merges_sources_and_engines():
    calls = []

    def counting(request):
        calls.append(str(request.url))
        return fake_api(request)

    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(counting)) as http:
        result = await facts.build(http, redis, "ETH")
        first_run = len(calls)
        again = await facts.build(http, redis, "ETH")

    assert result["symbol"] == "ETH"
    assert result["market"]["price"] == 2061.15               # rounded to 6 significant figures
    assert result["market"]["change_24h_pct"] == -2.81
    # Synthetic candles climb by 1 a day from 100 to 349.
    daily = result["technical"]["1d"]
    assert daily["close"] == 349
    assert daily["sma_20"] == 339.5
    assert daily["rsi_14"] == 100
    assert daily["trend"] == "up"
    assert daily["stop_loss"] == 345                           # ATR is 2, stop is 2 ATR below
    # Circulating supply is derived: market cap / price.
    assert result["tokenomics"]["circulating_supply"] == pytest.approx(251892567386 / 2061.1493837, rel=1e-5)
    assert result["tokenomics"]["fdv"] is None                 # ETH has no max supply
    assert result["tokenomics"]["mcap_to_tvl"] == pytest.approx(251892567386 / 40874994460.78, rel=1e-5)
    assert result["defi"]["tvl"] == 40875000000.0
    assert result["perp"]["funding_1h_pct"] == pytest.approx(0.00097772)
    assert result["sentiment"] == {"fear_greed": 29, "fear_greed_label": "Fear"}
    assert len(result["headlines"]) == 2
    assert len(result["chart"]) == 180
    assert result["chart"][-1] == {"t": 1_700_000_000_000 + 249 * 86_400_000, "close": 349.0,
                                   "sma_20": 339.5, "sma_50": 324.5}

    # The second build is served entirely from the cache.
    assert first_run == 9
    assert len(calls) == first_run
    assert again["market"] == result["market"]
