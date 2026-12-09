"""A fake network that serves the recorded API responses."""
import json
from pathlib import Path

import httpx

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def synthetic_candles(count: int = 250) -> list[dict]:
    """A steady uptrend in Hyperliquid's wire format (strings), enough history for SMA200."""
    return [{"t": 1_700_000_000_000 + i * 86_400_000, "T": 0, "s": "ETH", "i": "1d", "n": 1,
             "o": str(100 + i), "h": str(101 + i), "l": str(99 + i), "c": str(100 + i), "v": "10"}
            for i in range(count)]


def fake_api(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "coinpaprika" in url:
        return httpx.Response(200, content=fixture("paprika_ticker_eth.json"))
    if "api.hyperliquid.xyz" in url:
        if json.loads(request.content)["type"] == "candleSnapshot":
            return httpx.Response(200, json=synthetic_candles())
        return httpx.Response(200, content=fixture("hl_meta_and_ctxs.json"))
    if "/v2/chains" in url:
        return httpx.Response(200, content=fixture("llama_chains.json"))
    if "/overview/fees/" in url:
        return httpx.Response(200, content=fixture("llama_chain_fees_ethereum.json"))
    if "/summary/fees/" in url:
        return httpx.Response(200, content=fixture("llama_protocol_fees_hyperliquid.json"))
    if "/summary/dexs/" in url:
        return httpx.Response(200, content=fixture("llama_dexs_hyperliquid.json"))
    if "/tvl/" in url:
        return httpx.Response(200, json=7730591380.54221)
    if "alternative.me" in url:
        return httpx.Response(200, content=fixture("fear_greed.json"))
    if "coindesk" in url:
        return httpx.Response(200, content=fixture("coindesk_rss.xml"))
    if "tenderly" in url:
        method = json.loads(request.content)["method"]
        name = {"eth_blockNumber": "rpc_block_number", "eth_getLogs": "rpc_logs_wallet",
                "eth_call": "rpc_account_data_wallet"}[method]
        return httpx.Response(200, content=fixture(f"{name}.json"))
    if "blockscout" in url and "/token-transfers" in url:
        return httpx.Response(200, content=fixture("blockscout_sends_usdt.json"))
    if "blockscout" in url and "/addresses/" in url:
        last = request.url.path.rsplit("/", 1)[1]
        name = {"tokens": "holdings", "transactions": "transactions", "internal-transactions": "internal"}.get(last, "address")
        return httpx.Response(200, content=fixture(f"blockscout_{name}.json"))
    if "blockscout" in url and "/tokens/" in url:
        symbol = "usdt" if "0xdac17f" in url else "weth"
        return httpx.Response(200, content=fixture(f"blockscout_token_{symbol}.json"))
    return httpx.Response(404)


def fake_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(fake_api))
