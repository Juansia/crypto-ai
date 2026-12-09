"""Read-only whole-pool account observations shared by the dashboard and audit."""
import asyncio
import re
from datetime import datetime, timezone

import httpx
from eth_abi import encode, decode
from eth_abi.exceptions import DecodingError
from eth_utils import keccak
from web3 import Web3

from . import onchain

MULTICALL = "0xca11bde05977b3631167028862be2a173976ca11"
IMPLEMENTATION_SLOT = hex(int.from_bytes(keccak(text="eip1967.proxy.implementation"), "big") - 1)
OUTPUTS = ("totalCollateralBase", "totalDebtBase", "availableBorrowsBase",
           "currentLiquidationThreshold", "ltv", "healthFactor")
# Use web3.py locally for the pool ABI. The existing async RPC client pins the
# block and checks its hash again after the cohort and leverage history reads.
WEB3 = Web3()
POOL_ABI = WEB3.eth.contract(abi=[{
    "type": "function", "name": "getUserAccountData", "stateMutability": "view",
    "inputs": [{"name": "user", "type": "address"}],
    "outputs": [{"name": name, "type": "uint256"} for name in OUTPUTS],
}])
ERRORS = (ValueError, TypeError, KeyError, IndexError, AttributeError, DecodingError,
          httpx.HTTPError, onchain.ChainError, asyncio.TimeoutError)


def unknown(reason):
    return dict(usable=False, debt_free=False, level="unknown", details=reason)


def call(pool, account):
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", account):
        raise ValueError("Invalid account")
    return {"to": pool, "data": POOL_ABI.encode_abi("getUserAccountData", args=[Web3.to_checksum_address(account)])}


def parse(raw):
    position = onchain.decode_position(raw, exact_scale=True)
    words = WEB3.codec.decode(["uint256"] * len(OUTPUTS), bytes.fromhex(raw[2:]))
    if words[3] > 10000 or words[4] > 10000:
        raise ValueError("Invalid liquidation threshold or LTV in basis points")
    if (words[1] == 0) != (words[5] == onchain.NO_DEBT):
        raise ValueError("Debt and no-debt sentinel disagree")
    # Keep all 256 bits across browsers and JSON readers.
    return dict(raw=raw, words=[str(x) for x in words], position=position,
                liquidation_status="no_debt" if not words[1] else
                "below_threshold" if words[5] < 10**18 else "at_threshold" if words[5] == 10**18 else "above_threshold")


async def positions(rpc, pool, accounts, tag, *, fallback=True):
    if not accounts:
        return []
    calls = [call(pool, account) for account in accounts]
    data = keccak(text="aggregate3((address,bool,bytes)[])")[:4] + encode(
        ["(address,bool,bytes)[]"], [[(pool, True, bytes.fromhex(c["data"][2:])) for c in calls]])
    try:
        result = await rpc("eth_call", [{"to": MULTICALL, "data": "0x"+data.hex()}, tag])
        if not result.startswith("0x"):
            raise ValueError("Invalid aggregate")
        rows, = decode(["(bool,bytes)[]"], bytes.fromhex(result[2:]))
        if len(rows) != len(calls):
            raise ValueError("Incomplete aggregate")
        raw = ["0x"+v.hex() if ok else None for ok,v in rows]
        method = "aggregate3"
    except ERRORS:
        if not fallback:
            raise
        async def single(request):
            try:
                return await rpc("eth_call", [request, tag])
            except ERRORS:
                return None
        raw = await asyncio.gather(*(single(c) for c in calls))
        method = "direct_at_same_block"
    output = []
    for value in raw:
        try:
            item = parse(value)
        except ERRORS:
            item = dict(raw=value, error="missing_or_invalid_account_data")
        output.append(dict(method=method, **item))
    return output


async def anchor(rpc, chain, pool, tag):
    if int(await rpc("eth_chainId", []),16) != chain:
        raise ValueError("Wrong network")
    block = await rpc("eth_getBlockByNumber", [tag, False])
    height, stamp = int(block["number"],16), int(block["timestamp"],16)
    if tag.startswith("0x") and int(tag,16) != height:
        raise ValueError("Wrong height")
    if not re.fullmatch(r"0x[0-9a-fA-F]{64}", block["hash"]):
        raise ValueError("Invalid block hash")
    return dict(chain_id=chain, pool=pool, block=height, block_hash=block["hash"], timestamp=stamp,
                as_of=datetime.fromtimestamp(stamp,timezone.utc).isoformat(), scope="whole_pool")


async def confirm(rpc, observation):
    b = await rpc("eth_getBlockByNumber", [hex(observation["block"]), False])
    if b["hash"] != observation["block_hash"] or int(b["number"],16) != observation["block"]:
        raise ValueError("Observation block changed")


async def implementation(rpc, observation):
    pool, tag = observation["pool"], hex(observation["block"])
    try:
        word = await rpc("eth_getStorageAt", [pool, IMPLEMENTATION_SLOT, tag])
        if not re.fullmatch(r"0x0{24}[0-9a-fA-F]{40}", word) or not int(word,16):
            raise ValueError("Missing proxy slot")
        address = "0x"+word[-40:].lower()
        code = await rpc("eth_getCode", [address,tag])
        if not re.fullmatch(r"0x(?:[0-9a-fA-F]{2})+", code):
            raise ValueError("No implementation code")
        return dict(status="observed", slot=IMPLEMENTATION_SLOT, address=address,
                    runtime_keccak256="0x"+keccak(hexstr=code).hex())
    except ERRORS:
        return dict(status="unavailable", slot=IMPLEMENTATION_SLOT, address=None)
