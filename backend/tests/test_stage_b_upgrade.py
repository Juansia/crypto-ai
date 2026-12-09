import json
from unittest.mock import AsyncMock

import pytest
from eth_abi import encode, decode
from app import onchain, stage_b_evm as evm, entry_ethereum as eth
from app.engines import intent
from experiments import stage_b_audit as audit

ACCOUNTS = ["0x"+f"{i:040x}" for i in range(1,6)]
POOL = onchain.AAVE_POOL


def raw(debt,hf):
    return encode(["uint256"]*6,[200000000,debt,0,8050,7500,hf])


@pytest.mark.anyio
async def test_single_aggregate_isolates_failed_and_malformed_siblings():
    async def rpc(method,params):
        assert method=="eth_call" and params[1]=="0xab"
        assert params[0]["to"]==evm.MULTICALL and params[0]["data"].startswith("0x82ad56cb")
        calls,=decode(["(address,bool,bytes)[]"],bytes.fromhex(params[0]["data"][10:]))
        assert [(a,ok,"0x"+b.hex()) for a,ok,b in calls]==[
            (POOL,True,onchain.position_call(account)["data"]) for account in ACCOUNTS]
        rows=[(True,raw(0,onchain.NO_DEBT)),(False,b""),(True,b"bad"),
              (True,raw(0,0)),(True,raw(1,10**18))]
        return "0x"+encode(["(bool,bytes)[]"],[rows]).hex()
    rows=await evm.positions(rpc,POOL,ACCOUNTS,"0xab")
    assert rows[0]["position"]["health_factor"] is None
    assert all("position" not in r and "error" in r for r in rows[1:4])
    assert rows[4]["position"]["debt_usd"]==1e-8


@pytest.mark.anyio
async def test_direct_fallback_never_moves_to_latest():
    async def rpc(method,params):
        assert params[1]=="0x20"
        if params[0]["to"]==evm.MULTICALL:
            raise ValueError("unsupported")
        return "0x"+raw(0,onchain.NO_DEBT).hex()
    rows=await evm.positions(rpc,POOL,ACCOUNTS,"0x20")
    assert all(r["method"]=="direct_at_same_block" and r["words"][1]=="0" for r in rows)


@pytest.mark.anyio
async def test_changed_block_invalidates_whole_cohort(monkeypatch):
    hashes=iter(["0x"+"01"*32,"0x"+"02"*32])
    async def rpc(http,method,params):
        if method=="eth_chainId":
            return "0x1"
        if method=="eth_getBlockByNumber":
            return dict(number="0x20",timestamp="0x40",hash=next(hashes))
        if method=="eth_call" and params[0]["to"]==POOL:
            return "0x"+raw(0,onchain.NO_DEBT).hex()
        raise ValueError("unsupported")
    monkeypatch.setattr(onchain,"_rpc",rpc)
    cases=[dict(account=a,network="ethereum",protocol="aave-v3",asset_contract=eth.CONTRACTS["ETH"]) for a in ACCOUNTS]
    rows=await eth.wallet_risks(None,cases)
    assert len(rows)==5 and all(not r["usable"] and not r["debt_free"] for r in rows)


@pytest.mark.anyio
async def test_proxy_implementation_uses_observation_height():
    address=ACCOUNTS[0]
    rpc=AsyncMock(side_effect=["0x"+"00"*12+address[2:],"0x6000"])
    result=await evm.implementation(rpc,dict(pool=POOL,block=32))
    assert result["address"]==address and result["runtime_keccak256"].startswith("0x")
    assert [c.args[1][-1] for c in rpc.await_args_list]==["0x20","0x20"]


def test_integer_scaling_and_threshold_edges():
    hf=1115695192509248743
    assert evm.parse("0x"+raw(1,hf).hex())["position"]["health_factor"]==hf/10**18
    for boundary,below,at in [(11*10**17,"high","elevated"),(15*10**17,"elevated","low")]:
        assert intent.alert(boundary/10**18,[],0,raw_wad=boundary-1)["level"]==below
        assert intent.alert(boundary/10**18,[],0,raw_wad=boundary)["level"]==at


def test_receipt_requires_matching_reserve_owner_and_later_block():
    c=dict(tx_hash="0xabc",account=ACCOUNTS[0],asset_contract=eth.CONTRACTS["ETH"])
    identity=dict(transactionHash=c["tx_hash"],blockNumber="0x20",blockHash="0xabc")
    log=dict(**identity,address=POOL,topics=[next(iter(onchain.EVENTS)),onchain._topic(c["asset_contract"]),
                                           onchain._topic(c["account"])])
    receipt=dict(**identity,status="0x1",logs=[log])
    assert audit.matching_logs(c,receipt,dict(pool=POOL,block=33))==[log]
    assert not audit.matching_logs(c,receipt,dict(pool=POOL,block=32))
    assert not audit.matching_logs(dict(c,account=ACCOUNTS[1]),receipt,dict(pool=POOL,block=33))


def test_modified_packet_rejected(tmp_path):
    path=tmp_path/"changed.json"
    path.write_text(json.dumps(dict(packet={},sha256="wrong")))
    with pytest.raises(ValueError,match="checksum"):
        audit.replay(path)
