"""Collect a new Stage B observation, or recompute its comparisons offline."""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from app import entry, entry_ethereum as eth, entry_hype as hype, net, onchain, stage_b_evm as evm
from app.engines import intent
from app.stage_a_artifacts import commit, now
from app.stage_c_evidence import canonical, digest, immutable

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "experiments/results/five_coin_pilot_01"


def selection(case):
    return {k:case[k] for k in ("case_id","network","protocol","asset_contract","account","tx_hash","event_time")}


def matching_logs(case, receipt, observation):
    if (receipt["transactionHash"].lower()!=case["tx_hash"].lower() or int(receipt["status"],16)!=1
            or not int(receipt["blockNumber"],16)<observation["block"]):
        return []
    return [log for log in receipt["logs"] if not log.get("removed") and
            log["address"].lower()==observation["pool"] and len(log["topics"])>=3 and
            log["topics"][0].lower() in onchain.EVENTS and
            log["topics"][1].lower()==onchain._topic(case["asset_contract"]) and
            log["topics"][2].lower()==onchain._topic(case["account"]) and
            log["transactionHash"].lower()==receipt["transactionHash"].lower() and
            log["blockHash"]==receipt["blockHash"] and log["blockNumber"]==receipt["blockNumber"]]


def compare(row):
    risk = row["stage_b"]
    data = risk.get("account_data",{})
    result = dict(linked=False, raw_match=None, decoded_match=None, base_match=None,
                  adjusted_match=None, verified=False, qualified=None)
    obs = risk.get("observation")
    if not obs:
        return result
    if row.get("receipt"):
        result["linked"] = bool(matching_logs(row["selection"],row["receipt"],obs))
    raw = row.get("direct")
    try:
        if not raw or len(raw)!=386 or not raw.startswith("0x"):
            return result
        words = [int(raw[i:i+64],16) for i in range(2,386,64)]
        collateral,debt,available,threshold,ltv,hf = words
        if (debt==0)!=(hf==2**256-1):
            return result
        expected = dict(collateral_usd=collateral/10**8,debt_usd=debt/10**8,
                        available_borrow_usd=available/10**8,liquidation_threshold_pct=threshold/100,
                        max_ltv_pct=ltv/100,health_factor=hf/10**18 if debt else None)
        base = "none" if not debt else "high" if hf<11*10**17 else "elevated" if hf<15*10**17 else "low"
        result.update(reference_base=base,reference_debt_raw=str(debt),reference_health_raw=str(hf))
        if "position" not in data:
            return result
        result.update(raw_match=data["raw"].lower()==raw.lower() and data["words"]==list(map(str,words)),
                      decoded_match=data["position"]==expected)
        if not risk.get("usable"):
            return result
        if obs["chain_id"]==1:
            actual_base = risk["details"]["base_level"]
            borrows = intent.classify(risk["history"]["events"]) if base in ("low","elevated") else []
            leverage = any(b["intent"]=="leverage_expansion" and
                           0<=obs["timestamp"]-b["t"]<=30*86400 for b in borrows)
        else:
            actual_base = risk["base_level"]
            leverage = (hype._recent_leverage(risk["history"]) if "history" in risk
                        else risk.get("recent_leverage",False))
        adjusted = {"low":"elevated","elevated":"high"}.get(base,base) if leverage else base
        result.update(base_match=actual_base==base,reference_adjusted=adjusted,
                      adjusted_match=risk["level"]==adjusted and risk["debt_free"]==(debt==0))
        result["verified"] = all(result[k] for k in ("linked","raw_match","decoded_match","base_match","adjusted_match"))
        if result["verified"]:
            result["qualified"] = adjusted in ("none","low")
    except (KeyError,TypeError,ValueError,AttributeError):
        pass
    return result


def summarize(rows):
    checks = [compare(r) for r in rows]
    verified = sum(c["verified"] for c in checks)
    return dict(wallets=len(rows), verified=verified, linked=sum(c["linked"] for c in checks),
                usable=sum(r["stage_b"].get("usable",False) for r in rows),
                aggregate3=sum(r["stage_b"].get("account_data",{}).get("method")=="aggregate3" for r in rows),
                verified_points=6*sum(c["qualified"] is True for c in checks) if verified==len(rows)==5 else None,
                comparisons=checks)


async def collect(http, symbol, cases, tag):
    if symbol=="HYPE":
        risks = await hype.wallet_risks(http,cases,datetime.now(timezone.utc),
            pinned=None if tag=="latest" else int(tag,16),audit=True)
        rpc = hype._rpc
    else:
        risks = await eth.wallet_risks(http,cases,tag=tag,audit=True)
        rpc = onchain._rpc

    async def read(case,risk):
        row = dict(selection=selection(case),stage_b=risk,receipt=None,direct=None,errors=[])
        obs = risk.get("observation")
        if obs:
            try:
                receipt = await rpc(http,"eth_getTransactionReceipt",[case["tx_hash"]])
                row["receipt"] = {k:receipt[k] for k in ("transactionHash","blockNumber","blockHash","transactionIndex","status")}
                row["receipt"]["logs"] = matching_logs(case,receipt,obs)
            except evm.ERRORS:
                row["receipt"] = None
                row["errors"].append("receipt_unavailable")
            try:
                row["direct"] = await rpc(http,"eth_call",[evm.call(obs["pool"],case["account"]),hex(obs["block"])])
            except evm.ERRORS:
                row["errors"].append("direct_read_unavailable")
        return row

    rows = await asyncio.gather(*(read(c,r) for c,r in zip(cases,risks,strict=True)))
    obs = next((r["observation"] for r in risks if "observation" in r),None)
    if obs:
        try:
            await evm.confirm(lambda m,p:rpc(http,m,p),obs)
        except evm.ERRORS:
            for row in rows:
                row["stage_b"].update(evm.unknown("Final block confirmation failed"))
                row["errors"].append("unconfirmed_block")
    return rows


async def run(args):
    if args.output.exists():
        raise ValueError("Choose a new output file")
    source = args.pilot/"observations"/args.symbol/"lending.json"
    cases = json.loads(source.read_bytes())["data"]["cases"]
    if (len(cases)!=5 or len({c["account"].lower() for c in cases})!=5 or
            len({c["case_id"] for c in cases})!=5 or
            any(tuple(c[k] for k in ("network","protocol","asset_contract"))!=entry.ROUTES[args.symbol] for c in cases)):
        raise ValueError("Expected five distinct cases in the selected reserve")
    started = now()
    async with net.client() as http:
        if args.symbol=="SOL":
            from .stage_b_sol import collect_sol, summarize as report
            rows = await collect_sol(http,cases)
        else:
            report = summarize
            rows = await collect(http,args.symbol,cases,hex(args.block) if args.block is not None else "latest")
    files = [Path(__file__),*ROOT.glob("experiments/stage_b_sol.py"),*ROOT.glob("app/stage_b*.py"),
             *ROOT.glob("app/entry*.py"),ROOT/"app/onchain.py",ROOT/"app/engines/intent.py"]
    packet = dict(schema="stage_b_v1",symbol=args.symbol,started=started,ended=now(),implementation_commit=commit(),
                  references=json.loads((ROOT/"experiments/stage_b_sources.json").read_bytes()),
                  source_sha256={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                  cohort_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),rows=rows,summary=report(rows))
    immutable(args.output,canonical(dict(packet=packet,sha256=digest(packet)))+"\n")
    return packet["summary"]


def replay(path):
    saved = json.loads(path.read_bytes())
    packet = saved["packet"]
    if digest(packet)!=saved["sha256"]:
        raise ValueError("Packet checksum mismatch")
    report = summarize
    if packet["symbol"]=="SOL":
        from .stage_b_sol import summarize as report
    result = report(packet["rows"])
    if result!=packet["summary"]:
        raise ValueError("Comparison changed")
    return result


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("--symbol",choices=list(entry.ROUTES),default="ETH")
    parser.add_argument("--pilot",type=Path,default=PILOT)
    parser.add_argument("--block",type=int,help="EVM observation height, default latest")
    parser.add_argument("--replay",action="store_true",help="Verify checksum and recompute comparisons locally")
    args = parser.parse_args()
    if args.block is not None and (args.symbol=="SOL" or args.block<0):
        parser.error("--block requires a nonnegative EVM height")
    print(canonical(replay(args.output) if args.replay else asyncio.run(run(args))))
