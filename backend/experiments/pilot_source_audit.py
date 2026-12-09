"""Re-read each pilot case from the chain and compare the stored identifiers."""
import argparse
import asyncio
from datetime import datetime
import json
from pathlib import Path

from app import entry_hype, entry_sol, net, onchain
from experiments.five_coin_pilot import COINS, now, save


async def matches(http, case, cutoff):
    tx = case["tx_hash"]
    if case["network"] == "solana":
        options = {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "finalized"}
        source = await entry_sol._rpc(http, "getTransaction", [tx, options])
        rows = entry_sol._cases_in_transaction(source, tx, cutoff)
        keys = ("account", "slot", "tx_hash", "asset_contract", "market", "event_time")
        return any(all(row[k] == case[k] for k in keys) for row in rows)
    hype = case["network"] == "hyperevm"
    rpc, pool = (entry_hype._rpc, entry_hype.POOL) if hype else (onchain._rpc, onchain.AAVE_POOL)
    receipt = await rpc(http, "eth_getTransactionReceipt", [tx])
    block = await rpc(http, "eth_getBlockByHash", [receipt["blockHash"], False])
    if (receipt["transactionHash"].lower() != tx.lower() or int(receipt["status"], 16) != 1
            or int(block["number"], 16) != case["block"]
            or int(block["timestamp"], 16) != datetime.fromisoformat(case["event_time"]).timestamp()):
        return False
    for log in receipt["logs"]:
        topics = [word.lower() for word in log["topics"]]
        if (log["address"].lower() == pool and len(topics) >= 3 and topics[0] in onchain.EVENTS
                and topics[1][-40:] == case["asset_contract"][2:].lower()
                and topics[2][-40:] == case["account"][2:].lower()):
            return True
    return False


async def run(root):
    cutoff = datetime.fromisoformat(json.loads((root / "protocol.json").read_text())["cutoff"])
    rows = []
    async with net.client() as http:
        for symbol in COINS:
            selected = json.loads((root / "observations" / symbol / "lending.json").read_text(encoding="utf-8"))
            for c in selected.get("data", {}).get("cases", []):
                row = {"symbol": symbol, "case_id": c["case_id"], "tx": c["tx_hash"], "checked_at": now()}
                try:
                    match = await asyncio.wait_for(matches(http, c, cutoff), 40)
                    row["status"] = "matched" if match else "mismatch"
                except Exception as error:
                    row.update(status="unavailable", error=type(error).__name__)
                rows.append(row)
                save(root / "source_audit.json", rows)
            print(symbol, [row["status"] for row in rows if row["symbol"] == symbol], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    asyncio.run(run(parser.parse_args().root))
