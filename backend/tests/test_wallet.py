"""The on-chain client and wallet builder, on responses recorded for one real wallet on 2026-11-11.

The wallet supplied 8 WETH to Aave, borrowed 4,500 USDT four minutes later, and
sent the 4,500 USDT to an unlabelled address three minutes after that.
"""
import fakeredis
import httpx
import pytest

from app import onchain, wallet
from helpers import fake_http

pytestmark = pytest.mark.anyio

WALLET = "0x5DaFaAb9D78E78b621f6A8e1c3F8fD93640E1381"
USDT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"


async def test_pool_events_are_decoded_from_logs():
    async with fake_http() as http:
        events = await onchain.pool_events(http, WALLET, 25_740_931)
    assert [(e["kind"], e["platform"], e["token"], e["raw"]) for e in events] == [
        ("supply", "Aave", WETH, 8 * 10 ** 18), ("borrow", "Aave", USDT, 4_500 * 10 ** 6)]
    assert events[0]["block"] == 26_390_854
    assert events[0]["t"] == 0x6AF4387F
    assert events[0]["tx"].startswith("0x10e952d78a")
    assert events[1]["t"] - events[0]["t"] == 276     # four and a half minutes later


async def test_position_reads_account_data():
    async with fake_http() as http:
        assert await onchain.position(http, WALLET) == pytest.approx({
            "collateral_usd": 16_375.04782388, "debt_usd": 4_494.42434161, "available_borrow_usd": 8_769.36439573,
            "liquidation_threshold_pct": 84.0, "max_ltv_pct": 81.0, "health_factor": 3.0604676208948813})


async def test_position_without_debt_has_no_health_factor():
    words = [10 ** 8, 0, 0, 8400, 8100, onchain.NO_DEBT]
    reply = {"jsonrpc": "2.0", "id": 1, "result": "0x" + "".join(f"{word:064x}" for word in words)}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=reply))) as http:
        position = await onchain.position(http, WALLET)
    assert position["health_factor"] is None
    assert position["collateral_usd"] == 1.0


async def test_rpc_falls_back_to_the_second_endpoint():
    def flaky(request):
        if "tenderly" in str(request.url):
            return httpx.Response(502, text="<html>bad gateway</html>")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x10"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(flaky)) as http:
        assert await onchain.latest_block(http) == 16


async def test_rpc_failure_everywhere_is_reported():
    refuse = httpx.MockTransport(lambda request: httpx.Response(200, json={"error": {"message": "range too large"}}))
    async with httpx.AsyncClient(transport=refuse) as http:
        with pytest.raises(onchain.ChainError, match="range too large"):
            await onchain.latest_block(http)


async def test_sends_drop_zero_value_address_poisoning():
    # The recording holds two transfers: the real 4,500 USDT, and a zero-value one that a scammer
    # sent two minutes later to a lookalike address (0x9829...B7E8).
    async with fake_http() as http:
        sends = await onchain.sends(http, WALLET, USDT)
    assert [(s["raw"], s["to"], s["to_name"]) for s in sends] == [
        (4_500 * 10 ** 6, "0x98299D9B2Ea661F0aB950e68E10c428426DAb7E8", None)]
    assert sends[0]["block"] == 26_390_892


async def test_token_symbol_and_decimals():
    async with fake_http() as http:
        assert await onchain.token(http, USDT) == {"symbol": "USDT", "decimals": 6}


async def test_overview_values_eth_and_real_tokens_only():
    # The recording holds 6 tokens: 8 aWETH, dust of WETH and USD0, HEX with no market cap, and two
    # airdropped tokens without a price (one is a fake "USDT"). Only the aWETH is valued.
    async with fake_http() as http:
        overview = await onchain.overview(http, WALLET)
    assert overview["eth"] == pytest.approx(5.065293804442526)
    assert overview["eth_price"] == 2053.73
    assert overview["eth_usd"] == pytest.approx(5.065293804442526 * 2053.73)
    assert overview["tokens"] == [{"symbol": "AWETH", "amount": pytest.approx(8.0), "usd": pytest.approx(8 * 2047.44),
                                   "contract": "0x4d5F47FA6A74757f35C14fD3a6Ef8E3C9BC514E8"}]
    assert overview["tokens_usd"] == pytest.approx(16_379.52)
    assert overview["tokens_not_valued"] == 5
    assert overview["tokens_truncated"] is False


async def test_overview_lists_transactions_and_drops_zero_value_spam():
    # Three transactions sent by the wallet, then a zero-value one a stranger sent to it.
    async with fake_http() as http:
        transactions = (await onchain.overview(http, WALLET))["transactions"]
    assert [(t["direction"], t["method"], t["eth"], t["counterparty_name"]) for t in transactions] == [
        ("out", "transfer", 0.0, "TetherToken"),
        ("out", "borrow", 0.0, "InitializableImmutableAdminUpgradeabilityProxy"),
        ("out", "depositETH", 8.0, "WrappedTokenGatewayV3")]
    assert transactions[2]["counterparty"] == "0xd01607c3C5eCABa394D8be377a08590149325722"
    assert transactions[0]["t"] - transactions[2]["t"] == 456      # 09:42:23 to 09:49:59


async def test_wallet_payload_labels_the_borrow_and_sets_the_alert():
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    async with fake_http() as http:
        payload = await wallet.build(http, redis, WALLET)
        assert await wallet.build(None, redis, WALLET) == payload      # the second lookup needs no network

    assert payload["address"] == WALLET
    assert payload["markets"] == ["ETH"]
    assert payload["window_days"] == 90
    assert payload["overview"]["eth"] == 5.06529
    assert payload["overview"]["tokens"][0]["symbol"] == "AWETH"
    assert payload["position"]["health_factor"] == 3.06047
    assert payload["position"]["debt_usd"] == 4494.42
    assert [(a["kind"], a["platform"], a["asset"], a["amount"]) for a in payload["actions"]] == [
        ("supply", "Aave", "WETH", 8.0), ("borrow", "Aave", "USDT", 4500.0), ("send", None, "USDT", 4500.0)]
    assert payload["actions"][2]["lender"] is None
    (borrow,) = payload["borrows"]
    assert (borrow["asset"], borrow["amount"], borrow["intent"], borrow["verified"]) == ("USDT", 4500.0, "unclassified", False)
    assert borrow["reason"] == ("Sent 4,500 USDT to 0x98299D9B2Ea661F0aB950e68E10c428426DAb7E8; "
                                "no purpose can be read from that")
    assert payload["alert"] == {"level": "low", "health_factor_only": "low", "reasons": []}
