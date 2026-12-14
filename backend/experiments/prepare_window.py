"""Lock the as-observed RQ2 inputs before attempting any later RQ1 reconstruction."""
import argparse
import asyncio
from pathlib import Path

from app import entry, entry_hype
from app.stage_c_evidence import immutable, canonical
from . import debate_risk_eval as debate, stage_c_replay as replay, stage_c_review as review


async def prepare(window):
    protocol = debate.load(window / "protocol.json")
    valid, skipped = [], {}
    for symbol in protocol["coins"]:
        folder = window / "observations" / symbol
        for name in ("snapshot", "lending", "wallets"):
            path = folder / (name + ".json")
            row = debate.load(path) if path.exists() else {}
            if row.get("status") != "ok":
                skipped[symbol] = [name, row.get("error", "missing")]
                break
        else:
            valid.append(symbol)
    snapshots = []
    for symbol in valid:
        try:
            snapshots.extend(debate.pilot_snapshots(window, [symbol]))
        except ValueError as error:
            skipped[symbol] = ["eligibility", str(error)]
    if {s["symbol"] for s in snapshots} != set(valid) - set(skipped):
        raise ValueError("Missing observation")
    immutable(window/"eligibility.json", canonical({"eligible": [s["symbol"] for s in snapshots], "skipped": skipped}))
    if snapshots:
        root = window / "verdict_round"
        debate.prepare(root, snapshots)
        await debate.predict(root, root/"rules", rules_only=True)
    for symbol in valid:
        folder = window/"observations"/symbol
        cases = debate.load(folder/"lending.json")["data"]["cases"]
        if len(cases) != entry.SIZE:
            continue
        output = window/"replays"/symbol
        cohort = entry.freeze(symbol, cases)
        url = entry_hype.ARCHIVE if symbol == "HYPE" else replay.DEFAULT_POOL_SOURCE
        await replay.replay(cohort, url, output/"replay.json", symbol)
        result = debate.load(output/"replay.json")
        review.export(symbol, result["trace_cohort"], output/"review", debate.load(folder/"lending.json")["started"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("window", type=Path)
    asyncio.run(prepare(parser.parse_args().window))
