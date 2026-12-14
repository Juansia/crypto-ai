"""Four-arm frozen Stage A comparison. Run from backend with --help."""
import argparse
import asyncio
from collections import Counter
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import random
import re
import secrets
import tempfile
from uuid import uuid4

from app import config, kalshi, llm, net, pipeline
from experiments.five_coin_pilot import COINS, now, save

SECTIONS = ("bull_case", "bear_case", "answer", "risk_notes")
FIXTURE = Path(__file__).with_name("fixtures") / "synthetic_kalshi.json"
PILOT = Path(__file__).with_name("results") / "five_coin_pilot_01"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False, default=str).encode()).hexdigest()


class CutoffMismatch(ValueError):
    """Later rows changed the evidence that would reach the model."""


def audited_block(export, symbol, as_of):
    """Compare the normal evidence selector with a physically truncated export."""
    cutoff = kalshi.instant(as_of)
    before = dict(export)
    excluded = {}
    for key, ticker, fields in (("rows", kalshi.TICKERS[symbol], kalshi.FIELDS),
                                ("hyperliquid_rows", symbol, ("settled_funding_rate",))):
        relevant = [row for row in export.get(key, []) if row["ticker"] == ticker
                    and row["field"] in fields]
        before[key] = [row for row in relevant if kalshi.instant(row["available_at"]) < cutoff]
        excluded[key] = len(relevant) - len(before[key])
    evidence = kalshi.block(export, symbol, as_of)
    rebuilt = kalshi.block(before, symbol, as_of)
    if evidence != rebuilt:
        raise CutoffMismatch(f"Cutoff replay mismatch for {symbol} at {as_of}")
    return evidence, dict(symbol=symbol, cutoff=as_of, excluded_rows=excluded,
                          full_block_sha256=digest(evidence), truncated_block_sha256=digest(rebuilt))


async def scripted_chat(system, user, required):
    if "macro" in required:
        return {**{r: {"stance": "neutral", "analysis": "Mixed context."} for r in required[:-1]}, "headlines": []}
    if "argument" in required:
        return {"argument": "The market snapshot provides context."}
    note = "No supplementary observation."
    if '"kalshi"' in user:
        facts = json.JSONDecoder().raw_decode(user.split("FACTS:\n", 1)[1])[0]
        field = facts["kalshi"]["fields"]["bid_ask_spread"]
        if field["status"] == "available":
            note = f"Spread is {field['value']} USD/base [kalshi.bid_ask_spread@{field['observed_at']}]."
        else:
            note = "Spread unavailable."
    return dict(bull_case="Mixed context.", bear_case="Risk remains.", answer="Reduce paper exposure.",
                verdict="neutral", confidence="low", trade_decision="reduce", risk_notes=note)


async def benchmark(root, frozen, export_path, *, smoke=False, seed=None):
    export = kalshi.read_export(export_path, synthetic=smoke)
    if smoke != (export["kind"] == "synthetic"):
        raise ValueError("Fixture and run mode disagree")
    if root.resolve().is_relative_to(frozen.resolve()) or root.resolve().is_relative_to(PILOT.resolve()):
        raise ValueError("Output must be separate from the original pilot")
    root.mkdir(parents=True, exist_ok=False)
    seed = secrets.randbits(32) if seed is None else seed
    order = [(s, p, k) for s in COINS for p in ("combined", "economy") for k in (False, True)]
    random.Random(seed).shuffle(order)
    model = "synthetic-script" if smoke else config.LLM_MODEL
    provider = "offline" if smoke else config.LLM_PROVIDER
    save(root / "protocol.json", dict(kind=export["kind"], model=model, provider=provider, order=order,
         seed=seed, export_hash=digest(export), permission=export.get("permission"),
         cutoff_definition="Per-coin frozen market snapshot as_of", horizon_days=7))
    inputs, errors = {}, {}
    for symbol in COINS:
        try:
            snap = load(frozen / "observations" / symbol / "snapshot.json")["data"].copy()
            if snap["symbol"] != symbol:
                raise ValueError("Frozen symbol mismatch")
            snap.pop("kalshi", None)
            kalshi.instant(snap["as_of"])
            save(root / "snapshots" / (digest(snap) + ".json"), snap)
            inputs[symbol, False] = snap
            evidence, audit = audited_block(export, symbol, snap["as_of"])
            save(root / "cutoff_audits" / (symbol + ".json"), audit)
            enriched = dict(snap, kalshi=evidence)
            save(root / "snapshots" / (digest(enriched) + ".json"), enriched)
            inputs[symbol, True] = enriched
        except (OSError, ValueError, KeyError, TypeError) as error:
            errors[symbol] = str(error) if isinstance(error, CutoffMismatch) else type(error).__name__
    key = {}
    async with (nullcontext() if smoke else net.client()) as client:
        for index, (symbol, profile, added) in enumerate(order, 1):
            code = uuid4().hex
            question = f"Assess the seven-day daily paper long setup for {symbol}."
            record = dict(order=index, symbol=symbol, profile=profile, kalshi=added, question=question,
                          model=model, provider=provider, kind=export["kind"], started=now(),
                          snapshot_id=None, raw=None, displayed=None, verdict=None, cited_evidence={})
            usage = llm.TokenUsage()

            async def chat(system, user, required):
                obj = (await scripted_chat(system, user, required) if smoke else
                       await llm.chat_json(client, system, user, required, provider=provider))
                if "trade_decision" in required:
                    record["raw"] = obj.copy()
                return obj

            try:
                if (symbol, added) not in inputs:
                    raise ValueError("Frozen input: " + errors[symbol])
                base = inputs[symbol, False]
                snapshot = inputs[symbol, added]
                record.update(snapshot_id=digest(snapshot), base_snapshot_id=digest(base), cutoff=base["as_of"])
                with llm.track_usage(usage):
                    events = [e async for e in pipeline.run_debate(chat, snapshot, question,
                              paper_mode=True, profile=profile, legacy_replay=smoke)]
                note = dict(events)["synthesis"]
                if str(record["raw"]["trade_decision"]).lower() not in pipeline.DECISIONS:
                    record["displayed"] = note
                    raise ValueError("Invalid provider verdict")
                record.update(status="ok", displayed=note, verdict=note["trade_decision"],
                              cited_evidence=kalshi.citations(" ".join(note[k] for k in SECTIONS), snapshot))
                # Reviewers see exactly the evidence available to the judge.
                units = []
                for section in SECTIONS:
                    for sentence in re.split(r"(?<=[.!?])\s+", note[section].strip()):
                        if sentence:
                            units.append(dict(section=section, passage=sentence, claims=[dict(text=sentence, label="")]))
                save(root / "review" / (code + ".json"), dict(question=question, evidence=pipeline.llm_view(snapshot),
                     units=units))
            except Exception as error:
                failure = type(error).__name__ if (symbol, added) in inputs else errors[symbol]
                record.update(status="failed", failure=failure)
                status = re.search(r"refused the request \((\d+)\)", str(error))
                if status:
                    record["http_status"] = int(status[1])
            record.update(ended=now(), usage=usage.summary())
            save(root / "runs" / (code + ".json"), record)
            key[code] = dict(symbol=symbol, profile=profile, kalshi=added)
    save(root / "coordinator_key.json", key)
    return summarize(root)


def summarize(root):
    key = load(root / "coordinator_key.json")
    paired = {}
    for code, condition in key.items():
        run = load(root / "runs" / (code + ".json"))
        counts = Counter()
        if run["status"] == "ok":
            units = load(root / "review" / (code + ".json"))["units"]
            for unit in units:
                for claim in unit["claims"]:
                    label = claim["label"]
                    if label not in ("", "nonfactual", "supported", "contradicted", "insufficient"):
                        raise ValueError(f"Unknown reviewer label in {code}")
                    counts[label] += 1
        labeled = sum(counts[k] for k in ("supported", "contradicted", "insufficient"))
        eligible = labeled + counts[""]
        pair = paired.setdefault(condition["symbol"] + "/" + condition["profile"], {})
        pair["plus" if condition["kalshi"] else "base"] = dict(status=run["status"], verdict=run["verdict"],
            usage=run["usage"], counts=dict(counts), coverage=labeled / eligible if eligible else None,
            supported_rate=counts["supported"] / labeled if labeled else None,
            evidence_coverage=(counts["supported"] + counts["contradicted"]) / labeled if labeled else None)
    for pair in paired.values():
        a, b = pair["base"], pair["plus"]
        pair["verdict_changed"] = a["verdict"] != b["verdict"] if a["status"] == b["status"] == "ok" else None
        complete = all(x["status"] == "ok" and x["usage"]["status"] == "complete" for x in (a, b))
        pair["delta"] = {k: b["usage"][k] - a["usage"][k] if complete else None
                         for k in ("input_tokens", "output_tokens")}
        pair["delta"]["supported_rate"] = (b["supported_rate"] - a["supported_rate"]
            if a["coverage"] == b["coverage"] == 1 else None)
    save(root / "summary.json", dict(kind=load(root / "protocol.json")["kind"], pairs=paired))
    return paired


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("smoke")
    run = commands.add_parser("run")
    for name in ("frozen", "export", "output"):
        run.add_argument(name, type=Path)
    run.add_argument("--seed", type=int)
    commands.add_parser("report").add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "smoke":
        with tempfile.TemporaryDirectory() as tmp:
            pairs = asyncio.run(benchmark(Path(tmp) / "synthetic", PILOT, FIXTURE, smoke=True, seed=7))
            if not all(p[k]["status"] == "ok" for p in pairs.values() for k in ("base", "plus")):
                raise RuntimeError("Offline smoke failed")
            print("Passed 20 synthetic scripted conditions. No model calls or research results.")
    elif args.command == "report":
        summarize(args.output)
    else:
        asyncio.run(benchmark(args.output, args.frozen, args.export, seed=args.seed))


if __name__ == "__main__":
    main()

