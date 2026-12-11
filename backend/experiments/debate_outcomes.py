"""Read-only paired replay of recorded crypto debate decisions.

From backend: python -m experiments.debate_outcomes --symbol ETH --save-inputs eth_inputs.json
Replay offline: python -m experiments.debate_outcomes --inputs eth_inputs.json
Prints JSON. Input archives contain public OHLC and the decision fields used, without prompts.
"""
import argparse
import asyncio
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

import asyncpg

from app import config, net, sources
from app.assets import ASSETS
from app.engines.paper import PLAN_DAYS, debate_plan

DAY = 86_400_000
QUERY = """
SELECT id, created_at, mode, model, facts->>'as_of' AS snapshot,
       report->>'debate_profile' AS debate_profile, report->>'context_format' AS context_format,
       jsonb_build_object('entry',facts#>'{technical,1d,entry}',
                          'stop_loss',facts#>'{technical,1d,stop_loss}',
                          'take_profit',facts#>'{technical,1d,take_profit}') AS daily,
       report->>'trade_decision' AS decision,
       report->'paper_plan' AS paper_plan
FROM analyses WHERE symbol = $1 AND mode IN ('paper', 'debate', 'analogues')
ORDER BY created_at, id
"""


def millis(stamp):
    moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if moment.utcoffset() is None:
        raise ValueError("Timestamp must include an offset")
    return int(moment.timestamp() * 1000)


def next_open(record):
    return (millis(record["created_at"]) // DAY + 1) * DAY


async def collect(symbol, candles_path):
    db = await asyncpg.connect(config.DATABASE_URL, timeout=10)
    try:
        rows = await db.fetch(QUERY, symbol)
    finally:
        await db.close()
    records = [{**dict(row), "created_at": row["created_at"].isoformat(),
                "daily": json.loads(row["daily"]) if row["daily"] else {},
                "paper_plan": json.loads(row["paper_plan"]) if row["paper_plan"] else None} for row in rows]
    collected = datetime.now(timezone.utc).isoformat()
    if candles_path:
        candles = json.loads(candles_path.read_text(encoding="utf-8"))
    elif records:
        start = min(next_open(row) for row in records)
        end = min(max(next_open(row) for row in records) + PLAN_DAYS * DAY - 1, millis(collected))
        candles = []
        if start <= end:
            async with net.client() as http:
                candles = await sources._hyperliquid(http, {"type": "candleSnapshot", "req": {
                    "coin": symbol, "interval": "1d", "startTime": start, "endTime": end}})
    else:
        candles = []
    return {"schema": 1, "symbol": symbol, "collected_at": collected,
            "candle_source": str(candles_path) if candles_path else sources.HYPERLIQUID,
            "records": records, "candles": candles}


def index_candles(data):
    indexed = {}
    cutoff = millis(data["collected_at"])
    for candle in data["candles"]:
        t = int(candle["t"])
        if candle["s"] != data["symbol"] or candle["i"] != "1d" or t % DAY:
            raise ValueError("Expected matching symbol and UTC daily Hyperliquid candles")
        if t + DAY > cutoff:
            continue
        prices = {key: float(candle[key]) for key in ("o", "h", "l", "c")}
        o, h, low, c = (prices[k] for k in ("o", "h", "l", "c"))
        if not all(math.isfinite(v) and v > 0 for v in prices.values()) or not low <= min(o, c) <= max(o, c) <= h:
            raise ValueError(f"Invalid OHLC at {t}")
        if t in indexed:
            raise ValueError(f"Duplicate candle at {t}")
        indexed[t] = prices
    return indexed


def settle(plan, bars, fee):
    if plan["status"] == "cash":
        return {"exit": "cash", "return_pct": 0.0}
    stop, target = plan["stop_loss"], plan["take_profit"]
    entry = bars[0]["o"]
    if not stop < entry < target:
        return {"exit": "gap_no_entry", "return_pct": 0.0}
    price, reason = bars[-1]["c"], "horizon"
    for day, bar in enumerate(bars, 1):
        if bar["o"] <= stop or bar["o"] >= target:
            price, reason = bar["o"], "stop_gap" if bar["o"] <= stop else "target_gap"
        elif bar["l"] <= stop:
            price, reason = stop, "stop"
        elif bar["h"] >= target:
            price, reason = target, "target"
        else:
            continue
        break
    return {"entry_price": entry, "exit_price": price, "exit_day": day, "exit": reason,
            "allocation_pct": plan["allocation_pct"],
            "return_pct": plan["allocation_pct"] * (price * (1 - fee) / (entry * (1 + fee)) - 1)}


def evaluate(data, fee_bps=5):
    if data.get("schema") != 1:
        raise ValueError("Expected a schema-1 debate_outcomes input archive with decision times and levels")
    if not math.isfinite(fee_bps) or not 0 <= fee_bps < 10000:
        raise ValueError("Fee must be between zero and 10,000 basis points (exclusive upper bound)")
    candles = index_candles(data)
    groups = defaultdict(list)
    rows = []
    for record in data["records"]:
        start = next_open(record)
        row = {k: record[k] for k in ("id", "model", "mode", "snapshot", "created_at", "decision")}
        row["debate_profile"] = record.get("debate_profile") or "baseline"
        row["context_format"] = record.get("context_format") or (
            "original" if row["debate_profile"] == "baseline" else "unknown")
        row["entry_date_utc"] = datetime.fromtimestamp(start / 1000, timezone.utc).date().isoformat()
        rows.append(row)
        if not record["snapshot"] or millis(record["snapshot"]) > millis(record["created_at"]):
            row["excluded"] = "missing or late fact snapshot"
            continue
        if record["decision"] not in {"approve", "reject", "reduce"}:
            row["excluded"] = "missing or invalid decision"
            continue
        persisted = record["mode"] == "paper"
        plan = record["paper_plan"] if persisted else debate_plan(record["daily"], record["decision"])
        base = debate_plan(record["daily"], "approve")
        if not plan or plan.get("version") != 1 or plan["status"] == "unavailable" or base["status"] != "active":
            row["excluded"] = "missing or unsupported plan"
            continue
        bars = [candles.get(start + i * DAY) for i in range(PLAN_DAYS)]
        if None in bars:
            row["excluded"] = "missing or unfinished seven-day candle window"
            continue
        row["plan_source"] = "stored paper plan" if persisted else "retrospective sizing of saved decision"
        row["decision_result"] = settle(plan, bars, fee_bps / 10000)
        row["always_approve"] = settle(base, bars, fee_bps / 10000)
        row["delta_pp"] = row["decision_result"]["return_pct"] - row["always_approve"]["return_pct"]
        groups[(row["model"], row["mode"], row["debate_profile"], row["context_format"])].append(row)
    summary = []
    for (model, mode, profile, context_format), group in groups.items():
        entry_days = defaultdict(list)
        for row in group:
            entry_days[row["entry_date_utc"]].append(row)
        def mean_return(arm):
            return mean(mean(r[arm]["return_pct"] for r in day) for day in entry_days.values())
        actual, baseline = mean_return("decision_result"), mean_return("always_approve")
        exits = Counter(r["decision_result"]["exit"] for r in group)
        accepted = len(group) - exits["cash"]
        summary.append({"model": model, "mode": mode, "debate_profile": profile, "context_format": context_format,
                        "notes": len(group),
                        "accepted_plans": accepted, "accepted_fraction": accepted / len(group),
                        "cash_plans": exits["cash"], "gap_no_entry": exits["gap_no_entry"],
                        "filled_entries": accepted - exits["gap_no_entry"],
                        "loss_making_plans": sum(r["decision_result"]["return_pct"] < 0 for r in group),
                        "fact_timestamps": len({r["snapshot"] for r in group}), "entry_dates": len(entry_days),
                        "decision_return_pct_equal_entry_dates": actual,
                        "approve_return_pct_equal_entry_dates": baseline,
                        "cash_return_pct_equal_entry_dates": 0.0,
                        "mean_delta_vs_cash_pp_equal_entry_dates": actual,
                        "mean_paired_delta_pp_equal_entry_dates": actual - baseline})
    return {"symbol": data["symbol"], "fee_bps_each_side": fee_bps, "horizon_days": PLAN_DAYS,
            "collected_at": data["collected_at"], "candle_source": data["candle_source"],
            "assumptions": "Unlevered paper allocation at first UTC daily open after note storage. "
                           "Skip opening gaps outside the bracket. Stop first on intraday ambiguity. "
                           "Exit at day-seven close on timeout. Excludes funding, spread and slippage. "
                           "Each note starts with fresh paper equity. Entry dates may have overlapping outcomes.",
            "candidates": len(rows), "included": sum(map(len, groups.values())),
            "excluded_by_reason": dict(Counter(r["excluded"] for r in rows if "excluded" in r)),
            "records": rows, "groups": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", choices=ASSETS, default="ETH")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--inputs", type=Path, help="replay a previously saved JSON archive offline")
    source.add_argument("--candles", type=Path, help="read raw Hyperliquid daily candle JSON alongside local DB notes")
    parser.add_argument("--fee-bps", type=float, default=5)
    parser.add_argument("--save-inputs", type=Path, help="create a fresh JSON input archive for offline replication")
    args = parser.parse_args()
    data = json.loads(args.inputs.read_text(encoding="utf-8")) if args.inputs else asyncio.run(collect(args.symbol, args.candles))
    result = evaluate(data, args.fee_bps)
    if args.save_inputs:
        with args.save_inputs.open("x", encoding="utf-8") as file:
            json.dump(data, file, indent=2, allow_nan=False)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
