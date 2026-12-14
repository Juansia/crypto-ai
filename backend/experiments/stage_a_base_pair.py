"""Run a supplementary combined/economy pair on one frozen base observation."""
import argparse
import asyncio
from pathlib import Path
import random
from uuid import uuid4

from app import config, llm, net, pipeline
from app.stage_a_artifacts import digest, now, stamp, write
from app.stage_a_snapshot import freeze
from . import stage_a_claims as claims, stage_a_series as series


def recovery_inputs(batch):
    rows = [series.read(p) for p in batch.glob("runs/*/run.json")]
    if len(rows) != 2 or {r["profile"] for r in rows} != {"combined", "economy"}:
        raise ValueError("Expected a single original base pair")
    rows.sort(key=lambda r: r["order"])
    if all(r["status"] == "successful" for r in rows):
        raise ValueError("Pair already complete")
    first = rows[0]
    provider = config.LLM_PROVIDER
    if not all(c in "0123456789abcdef" for c in first["snapshot_id"]) or len(first["snapshot_id"]) != 64:
        raise ValueError("Invalid snapshot identifier")
    snap = series.read(batch.parent / "snapshots" / (first["snapshot_id"] + ".json"))
    expected = dict(kind="supplementary_base_pair", batch_id=batch.name, series_id=batch.parent.name,
                    provider=provider, exact_model_id=config.LLM_MODEL, request_settings=config.PROVIDERS[provider]["extra"],
                    temperature=.2, snapshot_id=digest(snap), symbol=snap["symbol"], cutoff=snap["as_of"],
                    question=f"Assess the seven-day daily paper long setup for {snap['symbol']}.",
                    order_seed=first["order_seed"])
    prior = {}
    for order, row in enumerate(rows):
        if row.get("parent_batch_id") or row["order"] != order or any(row.get(k) != v for k,v in expected.items()):
            raise ValueError("Incompatible recovery batch, model or snapshot")
        folder = batch / "runs" / row["review_id"]
        if folder.parent.resolve() != (batch / "runs").resolve() or series.read(folder/"run.json") != row:
            raise ValueError("Invalid run identity")
        roles = {p.stem:series.read(p) for p in folder.glob("*.json") if p.name != "run.json"}
        if row["status"] != "planned" or roles:
            if row.get("implementation_sha256") != series.implementation_digest():
                raise ValueError("Missing or changed implementation fingerprint. Start a fresh pair.")
            if row.get("checkpoint_hashes") != {k:digest(v) for k,v in roles.items()}:
                raise ValueError("Checkpoint integrity mismatch")
            if row.get("usage",series.telemetry({})) != series.telemetry(roles):
                raise ValueError("Checkpoint usage mismatch")
        prior[row["profile"]] = roles
    return snap, first["order_seed"], prior


async def run(source, root, seed, sequential=False, *, resume=False):
    prior = {}
    if resume:
        snap, seed, prior = recovery_inputs(source)
        root = source.parent.parent
        sequential = True
    else:
        snap = series.read(source)["data"].copy()
        snap.pop("kalshi", None)
        snap.pop("eth_prediction", None)
        snap["stage_a"] = freeze(snap)
    snapshot_id = digest(snap)
    provider, model = config.LLM_PROVIDER, config.LLM_MODEL
    series_id = "base-pair-" + digest([provider, model])[:12]
    home = series.register(root, series_id, provider, model)
    batch_id = uuid4().hex
    batch = home / batch_id
    frozen = home / "snapshots" / (snapshot_id + ".json")
    if not frozen.exists():
        write(frozen, snap)
    # Use persisted key order for both fresh and recovered prompt serialization.
    snap = series.read(frozen)
    if digest(snap) != snapshot_id:
        raise ValueError("Existing frozen snapshot hash mismatch")
    profiles = ["combined", "economy"]
    random.Random(seed).shuffle(profiles)
    if resume and profiles != list(prior):
        raise ValueError("Parent order mismatch")
    concurrency = 1 if sequential or provider == "glm" else 2
    records = {}
    for order, profile in enumerate(profiles):
        row = {**stamp(now()), "series_id": series_id, "batch_id": batch_id,
               "kind": "supplementary_base_pair", "arm": "base", "symbol": snap["symbol"],
               "question": f"Assess the seven-day daily paper long setup for {snap['symbol']}.",
               "snapshot_id": snapshot_id, "cutoff": snap["as_of"], "provider": provider,
               "exact_model_id": model, "profile": profile, "temperature": .2,
               "request_settings": config.PROVIDERS[provider]["extra"], "status": "planned",
               "order": order, "order_seed": seed, "order_seed_scope": "condition order only",
               "provider_concurrency": concurrency,
               "review_id": uuid4().hex}
        if resume:
            row["parent_batch_id"] = source.name
        records[profile] = row
        write(batch / "runs" / row["review_id"] / "run.json", row)
    async with net.client() as http:
        slots = asyncio.Semaphore(concurrency)
        async def chat(system, user, required):
            async with slots:
                return await llm.chat_json(http, system, user, required, provider=provider)

        for profile, row in records.items():
            folder = batch / "runs" / row["review_id"]
            roles = await series.execute(folder, row, snap, chat, prior=prior.get(profile))
            records[profile] = series.read(folder / "run.json")
            if records[profile]["status"] == "successful":
                packet = claims.packet(roles["risk_manager"]["checked_note"], pipeline.llm_view(snap),
                                       snapshot_id, snap["stage_a"]["field_manifest"], row["utc_timestamp"])
                name = row["review_id"] + ".json"
                write(batch / "review" / name, packet)
                write(batch / "labels" / name, claims.submission_template(packet))
    return report_pair(batch)


def report_pair(batch):
    records = {r["profile"]: r for path in batch.glob("runs/*/run.json") if
               (r := series.read(path)).get("kind") == "supplementary_base_pair"}
    if set(records) != {"combined", "economy"}:
        raise ValueError("Expected one base-only batch containing both profiles")
    first = records["combined"]
    delta = series.difference(batch, records["combined"], records["economy"])
    report = {**stamp(max(r.get("ended",r["utc_timestamp"]) for r in records.values())),
              **{k:first[k] for k in ("batch_id","kind","provider","exact_model_id","snapshot_id")},
              "provider_concurrency": first.get("provider_concurrency",2),
              "planned": 2, "successful": sum(r["status"] == "successful" for r in records.values()),
              "economy_minus_combined": delta, "verdict_changed": None,
              "outcomes": {p: {k: r[k] for k in ("status","verdict","failure","usage","review_id") if k in r}
                           for p,r in records.items()}}
    if delta["paired_verdict"]:
        report["verdict_changed"] = records["combined"]["verdict"] != records["economy"]["verdict"]
    if first.get("implementation_sha256"):
        report["implementation_sha256"] = first["implementation_sha256"]
    if first.get("parent_batch_id"):
        report.update(parent_batch_id=first["parent_batch_id"], usage_scope="cumulative_including_parent")
    write(batch / "summary.json", report)
    return batch / "summary.json"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Frozen snapshot, or existing batch with --report")
    parser.add_argument("root", type=Path, nargs="?", help="Root directory for new batches")
    parser.add_argument("--report", action="store_true", help="Refresh results after human label import")
    parser.add_argument("--resume", action="store_true", help="Continue a stopped original batch in a new sibling batch (calls provider)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--sequential", action="store_true")
    args = parser.parse_args()
    if sum((args.report, args.resume, bool(args.root))) != 1:
        parser.error("Supply SNAPSHOT ROOT, BATCH --report or BATCH --resume")
    summary = report_pair(args.path) if args.report else asyncio.run(
        run(args.path, args.root, args.seed, args.sequential, resume=args.resume))
    print(summary)
    raise SystemExit(int(series.read(summary)["successful"] < 2))
