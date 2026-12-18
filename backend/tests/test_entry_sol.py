from datetime import datetime, timezone
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from app import entry_sol as sol


def b58(raw):
    number = int.from_bytes(raw, "big")
    digits = ""
    while number:
        number, digit = divmod(number, 58)
        digits = sol.BASE58[digit] + digits
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + digits


OWNER = b58(bytes(range(32)))
OBLIGATION = b58(bytes(range(1, 33)))
SIGNATURE = b58(bytes(range(64)))
CASE = {"account": OWNER, "asset_contract": sol.ASSET_CONTRACT, "market": sol.MARKET,
        "network": "solana", "protocol": "kamino"}


def test_case_requires_matching_program_reserve_owner_and_mint():
    # Kamino's borrow instruction discriminator from the SDK; executed as an inner instruction.
    raw = bytes([121, 127, 18, 204, 73, 245, 225, 65]) + (1000).to_bytes(8, "little")
    ix = {"data": b58(raw), "programId": sol.PROGRAM,
          "accounts": [OWNER, OBLIGATION, sol.MARKET, OBLIGATION, sol.RESERVE, sol.ASSET_CONTRACT]}
    tx = {"blockTime": 10, "slot": 3, "meta": {"err": None, "innerInstructions": [{"instructions": [ix]}]},
          "transaction": {"signatures": [SIGNATURE], "message": {"instructions": []}}}
    cutoff = datetime.fromtimestamp(20, timezone.utc)
    case, = sol._cases_in_transaction(tx, SIGNATURE, cutoff)
    assert (case["account"], case["pre_state_exact"]) == (OWNER, False)
    assert case["target_events"][0]["obligation"] == OBLIGATION
    assert not sol._cases_in_transaction(tx, SIGNATURE, datetime.fromtimestamp(8, timezone.utc))
    ix["accounts"][5] = OBLIGATION
    assert not sol._cases_in_transaction(tx, SIGNATURE, cutoff)


@pytest.mark.anyio
async def test_rpc_serves_validated_fallback(monkeypatch):
    monkeypatch.delenv("SOLANA_RPC_URL", raising=False)
    seen = []
    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(200, json={"error": {"code": -32005}})
        return httpx.Response(200, json={"result": []})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert await sol._rpc(http, "getSignaturesForAddress", []) == []
    assert seen == [sol.DEFAULT_RPC, sol.PUBLIC_RPC_FALLBACK]


@pytest.mark.anyio
async def test_worst_position_and_unpriced_debt():
    import base64
    from app import stage_b_sol as check

    rows, accounts = [], []
    def add(limit, debt):
        key = b58(bytes([len(rows)+5])*32)
        data = bytearray(3344)
        data[:8] = check.DISC
        data[32:64] = sol._base58(sol.MARKET)
        data[64:96] = sol._base58(OWNER)
        for offset in (1296,1312,1328,2208,2224):
            data[offset] = 1
        data[2287] = 1
        data[2256] = 2
        accounts.append(dict(pubkey=key,account=dict(owner=sol.PROGRAM,data=[base64.b64encode(data).decode(),"base64"])))
        rows.append(dict(obligationAddress=key,refreshedStats=dict(userTotalBorrow=debt,
            userTotalBorrowBorrowFactorAdjusted=debt,borrowLiquidationLimit=limit),
            borrows=[{}],state=dict(owner=OWNER,lendingMarket=sol.MARKET)))
    add(10,2)
    add(2,1.5)
    def handler(request):
        if request.method=="GET":
            return httpx.Response(200,json=rows)
        payload=json.loads(request.content)
        if payload["method"]=="getGenesisHash":
            return httpx.Response(200,json={"result":"5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"})
        assert payload["method"]=="getProgramAccounts"
        assert payload["params"][1]["commitment"]=="finalized"
        assert payload["params"][1]["filters"][-1]["memcmp"]==dict(offset=64,bytes=OWNER)
        return httpx.Response(200,json=dict(result=dict(context=dict(slot=99),value=accounts)))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result=await sol.wallet_risk(http,CASE)
        assert result["level"]=="elevated" and result["worst_obligation"]==rows[1]["obligationAddress"]
        assert result["obligations"][1]["api_debt_usd"] == "1.5"
        rows[0]["borrows"] = []
        assert not (await sol.wallet_risk(http,CASE))["usable"]
        rows[0]["borrows"]=[{"oraclePrice":0}]
        assert not (await sol.wallet_risk(http,CASE))["usable"]
        rows[0]["borrows"]=[{}]
        add(0,0)
        assert not (await sol.wallet_risk(http,CASE))["usable"]
        rows.clear()
        assert not (await sol.wallet_risk(http,CASE))["usable"]
        accounts.clear()
        assert (await sol.wallet_risk(http,CASE))["debt_free"]
        assert not (await sol.wallet_risk(http,{**CASE,"network":"ethereum"}))["usable"]
    assert not check.evaluate(OWNER,[],None)["usable"]


@pytest.mark.anyio
@pytest.mark.skipif(not sol.ARCHIVED_CASES.is_file(), reason="Requires the private Solana cohort")
async def test_dated_archive_supplements_only_a_matching_real_cohort(monkeypatch):
    archive = json.loads(sol.ARCHIVED_CASES.read_text(encoding="utf-8"))
    cutoff = datetime.fromisoformat(archive["collected_at"])
    assert not sol._archived(datetime.fromtimestamp(1, timezone.utc))
    rows = sol._archived(cutoff)
    assert len(rows) == len({c["account"] for c in rows}) == 5
    assert all(not c["pre_state_exact"] and c["target_events"] for c in rows)
    monkeypatch.setattr(sol, "_live_cases", AsyncMock(return_value={"cases": rows[:2], "reason": "rate limited"}))
    result = await sol.loan_cases(None, cutoff)
    assert len(result["cases"]) == len({c["account"] for c in result["cases"]}) == 5
    assert "archived Kamino" in result["source"]
