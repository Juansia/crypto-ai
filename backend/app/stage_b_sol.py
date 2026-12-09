"""Cross-check refreshed API headroom against finalized Kamino Main Market accounts.

Layout reference: klend-sdk 6a26d6f1, generated Obligation, ObligationLiquidity
and ObligationCollateral. Stored fixed-point values share a scale that cancels
in ratios. They can predate interest accrual and current oracle prices.
"""
import base64
from fractions import Fraction
import hashlib
import math
import httpx

from . import entry_sol as sol

DISC = hashlib.sha256(b"account:Obligation").digest()[:8]
ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError, ZeroDivisionError)


def b58(data):
    n = int.from_bytes(data,"big")
    result = ""
    while n:
        n, i = divmod(n,58)
        result = sol.BASE58[i]+result
    return "1"*(len(data)-len(data.lstrip(b"\0"))) + result


def decode(item, owner, slot):
    account = item["account"]
    encoded, fmt = account["data"]
    data = base64.b64decode(encoded,validate=True)
    if (account["owner"]!=sol.PROGRAM or fmt!="base64" or len(data)!=3344 or data[:8]!=DISC or
            data[32:64]!=sol._base58(sol.MARKET) or data[64:96]!=sol._base58(owner)):
        raise ValueError("Unexpected obligation identity or layout")
    def u(i,n=16):
        return int.from_bytes(data[i:i+n],"little")
    updated = u(16,8)
    if updated>slot or data[24] not in (0,1):
        raise ValueError("Invalid update slot or flag")
    # 8 collateral records of 136 bytes, then 5 liquidity records of 200 bytes.
    debt, limit = u(2208), u(2256)
    active = [i for i in range(1208,2208,200) if u(i+88)]
    unpriced = (any(not u(i+104) or not u(i+120) for i in active) or
                any(u(i+32,8) and not u(i+40) for i in range(96,1184,136)))
    if data[2287] not in (0,1) or bool(active)!=bool(data[2287]) or (not active and (debt or u(2224))):
        raise ValueError("Inconsistent stored debt")
    return dict(address=item["pubkey"],last_update_slot=updated,stale=bool(data[24]) or updated!=slot,
                price_status=data[25],active_debt=bool(active),unpriced=unpriced,
                adjusted_sf=str(debt),limit_sf=str(limit),
                stored_ratio=float(Fraction(limit,debt)) if active and debt and not unpriced else None)


def evaluate(owner, api, rpc):
    unknown = dict(usable=False,level="unknown",debt_free=False)
    if api is None or rpc is None:
        return dict(unknown,details="Incomplete Kamino API or finalized owner enumeration.")
    slot = rpc["context"]["slot"]
    if type(slot)!=int or slot<=0 or not isinstance(rpc["value"],list) or not isinstance(api,list):
        raise ValueError("Invalid owner enumeration")
    accounts = [decode(x,owner,slot) for x in rpc["value"]]
    by_id = {a["address"]:a for a in accounts}
    meta = dict(market=sol.MARKET,slot=slot,obligations=accounts,obligation_count=len(accounts))
    ids = [r["obligationAddress"] for r in api]
    if (len(by_id)!=len(accounts) or len(ids)!=len(set(ids)) or set(ids)!=set(by_id)
            or any(len(sol._base58(i))!=32 for i in ids)):
        return dict(unknown,**meta,details="API and chain obligation sets disagree.")
    ratios = []
    for row in api:
        state = row["state"]
        if state["owner"]!=owner or state["lendingMarket"]!=sol.MARKET:
            raise ValueError("Foreign obligation")
        account = by_id[row["obligationAddress"]]
        stats = row["refreshedStats"]
        if not isinstance(row.get("borrows"), (list, dict)) or bool(row["borrows"]) != account["active_debt"]:
            return dict(unknown,**meta,details="Borrow records disagree with finalized obligation debt.")
        def amount(k):
            value = Fraction(str(stats[k]))
            if value<0:
                raise ValueError("Negative valuation")
            return value
        debt, adjusted = amount("userTotalBorrow"),amount("userTotalBorrowBorrowFactorAdjusted")
        if not account["active_debt"]:
            if debt or adjusted or row["borrows"]:
                return dict(unknown,**meta,details="Debt status disagrees across sources.")
            continue
        limit = amount("borrowLiquidationLimit")
        if not debt or not adjusted or account["unpriced"] or account["stored_ratio"] is None:
            return dict(unknown,**meta,details="Active borrowing lacks complete valuations.")
        for side in ("deposits","borrows"):
            positions = row.get(side,{})
            for position in positions.values() if isinstance(positions,dict) else positions:
                for field in ("oraclePrice","marketPrice","price"):
                    if field in position and Fraction(str(position[field]))<=0:
                        return dict(unknown,**meta,details="Missing or nonpositive price.")
        ratio = limit/adjusted
        if not math.isfinite(float(ratio)):
            raise ValueError("Invalid headroom")
        account.update(api_ratio=float(ratio),api_adjusted_usd=str(stats["userTotalBorrowBorrowFactorAdjusted"]),
                       api_limit_usd=str(stats["borrowLiquidationLimit"]),
                       api_debt_usd=str(stats["userTotalBorrow"]),
                       liquidation_status="below_threshold" if ratio<1 else "at_threshold" if ratio==1 else "above_threshold")
        ratios.append((ratio,account["address"]))
    if not ratios:
        return dict(usable=True,level="none",debt_free=True,**meta,
                    details="API and finalized Main Market enumeration show no outstanding borrowing.")
    ratio, worst = min(ratios)
    stored = min(a["stored_ratio"] for a in accounts if a["active_debt"])
    level = "high" if ratio<Fraction(11,10) else "elevated" if ratio<Fraction(3,2) else "low"
    return dict(usable=True,level=level,debt_free=False,health_factor=float(ratio),worst_obligation=worst,
                stored_minimum=stored,**meta,
                details=f"Minimum refreshed Kamino headroom {float(ratio):.3f}. Stored ratios may predate refresh.")


async def observe(http, case):
    owner = case.get("account")
    if (len(sol._base58(owner))!=32 or case.get("asset_contract")!=sol.ASSET_CONTRACT or
            case.get("network")!=sol.NETWORK or case.get("protocol")!=sol.PROTOCOL or case.get("market")!=sol.MARKET):
        raise ValueError("Invalid Main Market case")
    filters = [dict(memcmp=dict(offset=i,bytes=v)) for i,v in
               ((0,b58(DISC)),(32,sol.MARKET),(64,owner))]
    # Omit dataSize so an unexpected new layout fails validation instead of disappearing.
    query = [sol.PROGRAM,dict(encoding="base64",commitment="finalized",withContext=True,filters=filters)]
    packet = dict(owner=owner,query=query,api=None,rpc=None,errors=[])
    try:
        r = await http.get(f"{sol.API}/kamino-market/{sol.MARKET}/users/{owner}/obligations",timeout=15)
        r.raise_for_status()
        if r.status_code!=200 or 'rel="next"' in r.headers.get("link",""):
            raise ValueError("Incomplete response")
        packet["api"] = r.json()
    except ERRORS:
        packet["errors"].append("api_unavailable")
    try:
        packet["rpc"] = await sol._rpc(http,"getProgramAccounts",query)
    except ERRORS:
        packet["errors"].append("enumeration_unavailable")
    return packet


def assess(packet):
    try:
        return evaluate(packet["owner"],packet["api"],packet["rpc"])
    except ERRORS:
        return dict(usable=False,level="unknown",debt_free=False,details="Invalid Kamino identity, layout or valuation.")
