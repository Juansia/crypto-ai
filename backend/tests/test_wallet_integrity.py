from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from eth_abi import encode
from app import entry, entry_sol, onchain, stage_b_evm


@pytest.mark.parametrize("age,usable", [(900, True), (901, False), (-30, True), (-31, False), (None, False)])
def test_live_freshness_boundary(age, usable):
    now = datetime.now(timezone.utc)
    risk = dict(usable=True, debt_free=True, level="none")
    result = entry.current_read(risk, None if age is None else int(now.timestamp()) - age, now)
    assert result["usable"] is usable and result["debt_free"] is usable
    assert result["chain_age_seconds"] == age


def test_pool_abi_and_invalid_threshold():
    address = "0x" + "ab" * 20
    assert stage_b_evm.call(onchain.AAVE_POOL, address)["data"] == onchain.position_call(address)["data"]
    with pytest.raises(ValueError, match="basis points"):
        stage_b_evm.parse("0x" + encode(["uint256"] * 6, [1, 0, 0, 10001, 0, onchain.NO_DEBT]).hex())


def test_duplicates_cannot_earn_points_and_solana_is_case_sensitive():
    cases = [dict(case_id=str(i), account="0xabc" + str(i)) for i in range(5)]
    def score():
        return entry.decision({}, cases, [dict(c, usable=True, level="low") for c in cases])
    assert score()["wallet_points"] == 30
    cases[1]["account"] = cases[0]["account"].upper()
    assert score()["wallet_points"] is None and score()["usable_wallets"] == 3
    cases[0]["account"], cases[1]["account"] = "Abc", "abc"
    assert score()["wallet_points"] == 30
    cases[1]["case_id"] = cases[0]["case_id"]
    assert score()["wallet_points"] is None


@pytest.mark.anyio
async def test_kamino_time_lookup_once_per_slot_and_missing_time_withholds(monkeypatch):
    async def read(http, case):
        return dict(usable=True, level="low", slot=case["slot"])
    async def time(http, method, params):
        assert method == "getBlockTime"
        if params == [11]:
            raise ValueError("missing")
        return int(datetime.now(timezone.utc).timestamp())
    rpc = AsyncMock(side_effect=time)
    monkeypatch.setattr(entry_sol, "wallet_risk", read)
    monkeypatch.setattr(entry_sol, "_rpc", rpc)
    cases = [dict(case_id=str(i), account=str(i), slot=slot) for i, slot in enumerate([10, 10, 11])]
    rows = await entry.wallet_reads(None, None, "SOL", cases)
    assert rpc.await_count == 2
    assert [r["usable"] for r in rows] == [True, True, False]
