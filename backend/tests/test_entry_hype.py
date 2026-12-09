from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from app import entry_hype as hype


ACCOUNT = "0x" + "10" * 20
TX = "0x" + "11" * 32
BLOCK_HASH = "0x" + "12" * 32
CASE = {"account": ACCOUNT, "asset_contract": hype.ASSET_CONTRACT, "protocol": "hyperlend", "network": "hyperevm"}


def position(debt, hf):
    return "0x" + "".join(f"{word:064x}" for word in (20 * 10**8, debt * 10**8, 1, 5000, 4000, hf))


@pytest.mark.anyio
async def test_cursor_must_produce_a_change_at_the_target(monkeypatch):
    event = {"account": ACCOUNT, "tx": TX, "block": 42}
    receipt = {"transactionHash": TX, "blockNumber": "0x2a", "blockHash": BLOCK_HASH,
               "transactionIndex": "0x3", "status": "0x1"}
    after_debt = 1
    async def rpc(http, method, params):
        if method == "eth_getTransactionReceipt":
            return receipt
        assert params[1]["blockNumber"] == {"blockHash": BLOCK_HASH, "requireCanonical": True}
        idx = params[1]["transactionIndex"]
        assert idx in (3, 4)
        return [[{"value": position(1 if idx == 3 else after_debt, 2 * 10**18)}]]
    monkeypatch.setattr(hype, "_rpc", rpc)
    assert (await hype._boundary_position(None, event))["pre_state_status"] != "exact"
    after_debt = 3
    verified = await hype._boundary_position(None, event)
    assert verified["pre_state_status"] == "exact"
    assert verified["pre_state"]["debt_usd"] == 1
    receipt["transactionHash"] = BLOCK_HASH
    assert (await hype._boundary_position(None, event))["pre_state_status"] != "exact"


@pytest.mark.anyio
async def test_adjusted_risk_requires_complete_account_history(monkeypatch):
    before = datetime.fromtimestamp(100, timezone.utc)
    monkeypatch.setattr(hype, "_anchor", AsyncMock(return_value=(10, 99)))
    reply = position(3, 2 * 10**18)
    async def rpc(http, method, params):
        if method == "eth_chainId":
            return hex(hype.CHAIN_ID)
        if method == "eth_getBlockByNumber":
            return dict(number=hex(10),timestamp=hex(99),hash=BLOCK_HASH)
        if method == "eth_call" and params[0]["to"] == hype.POOL:
            return reply
        raise ValueError("Optional deployment or aggregate unavailable")
    monkeypatch.setattr(hype, "_rpc", rpc)
    history = AsyncMock(side_effect=ValueError("Incomplete archive window"))
    monkeypatch.setattr(hype, "_account_history", history)
    result, = await hype.wallet_risks(None, [CASE], before)
    assert not result["usable"]
    history.side_effect = None
    history.return_value = [
        {"account": ACCOUNT, "kind": "borrow", "token": "coin-a", "t": 66},
        {"account": ACCOUNT, "kind": "supply", "token": "coin-b", "t": 80},
    ]
    result, = await hype.wallet_risks(None, [CASE], before)
    assert result["usable"] and result["level"] == "elevated"
    reply = position(0, 2**256 - 1)
    assert (await hype.wallet_risks(None, [CASE], before))[0]["debt_free"]
