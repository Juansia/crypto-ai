"""Paired paper-verdict evaluation on frozen Stage A and lending observations."""
import argparse
from datetime import timezone
import asyncio
import json
from pathlib import Path
import random

import numpy as np

from app import config, entry, llm, net, pipeline
from app.engines.paper import debate_plan
from app.stage_a_artifacts import digest, write
from app.stage_a_roles import invoke
from app.stage_a_schemas import Risk
from app.stage_a_snapshot import freeze
from experiments import annotation, stage_a_claims

ARMS = ("rules", "single_fused", "debate_market", "debate_fused")
BOOK = {"approve": "Take the risk-budgeted seven-day paper long at the supplied levels.",
        "reduce": "Take half the risk-budgeted paper position because the evidence is mixed.",
        "reject": "Remain in cash given the evidence or an invalid daily plan."}
QUESTION = "Assess the seven-day paper long at the daily reference levels. Decide approve, reduce or reject."


def single_prompt(view):
    instructions = [
        "You are the sole risk manager. Independently assess the strongest bullish and bearish cases.",
        QUESTION, pipeline.RULES, pipeline.REVIEW_RULES, pipeline.LENDING_RULE,
        "The daily entry is a reference. A paper fill is possible at the next UTC open inside the stop "
        "and target. Keep the supplied levels. Reject an invalid daily plan. Explain the decisive evidence, "
        "strongest objection, uncertainty and an observable invalidation condition in risk_notes. "
        "Use the same observation once even when several indicators repeat it. Return structured claims.",
        json.dumps(BOOK),
    ]
    for key, rule in (("analogues", pipeline.ANALOGUES), ("kalshi", pipeline.KALSHI_RULE),
                      ("eth_prediction", pipeline.ETH_PREDICTION_RULE)):
        if key in view:
            instructions.append(rule)
    return "\n".join(instructions)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def pilot_snapshots(pilot, symbols=None):
    for folder in sorted((pilot / "observations").iterdir()):
        if symbols is not None and folder.name not in symbols:
            continue
        records = [load(folder / (name + ".json")) for name in ("snapshot", "lending", "wallets")]
        if any(r["status"] != "ok" for r in records):
            raise ValueError(f"Incomplete observation at {folder}")
        snap, lending, wallets = (r["data"] for r in records)
        cutoff = max(entry.timestamp(r["ended"]) for r in records)
        if snap["symbol"] != folder.name or entry.timestamp(snap["as_of"]) > cutoff:
            raise ValueError("Invalid market observation for this window")
        cases = entry.select_cases(folder.name, lending["cases"], cutoff)
        if len(cases) != len(lending["cases"]):
            raise ValueError("Lending cases do not match the asset and cutoff")
        chain = entry.debate_inputs(cases, wallets, lending.get("cohort"))
        for row in chain["sources"]:
            if row["read_time"] and entry.timestamp(row["read_time"]) > cutoff:
                raise ValueError("Wallet observation is later than the joint cutoff")
        fused = {**snap, "as_of": cutoff.isoformat(), "lending": chain["counts"]}
        fused["stage_a"] = {**snap.get("stage_a", {}), **freeze(fused), "market_as_of": snap["as_of"],
                            "lending_sources": chain}
        yield fused


def prepare(root, snapshots):
    packets, seen = [], set()
    material = {}
    for snap in snapshots:
        key = snap["symbol"], entry.timestamp(snap["as_of"])
        if key in seen or snap["stage_a"]["lending_sources"]["counts"] != snap["lending"]:
            raise ValueError("Duplicate observation or inconsistent lending evidence")
        seen.add(key)
        cid = digest(snap)
        material[cid] = snap
        packets.append({"id": cid, "facts": pipeline.llm_view(snap)})
    if not packets:
        raise ValueError("No observations")
    root.mkdir(parents=True, exist_ok=False)
    for cid, snap in material.items():
        write(root / "snapshots" / (cid + ".json"), snap)
    source = {"codebook": BOOK, "question": QUESTION}
    annotation.create_round(packets, tuple(BOOK), source, path=root / "round.sqlite3")
    write(root / "review.json", {"question": QUESTION, "codebook": BOOK, "cases": packets})
    write(root / "submission-template.json", {"reviewer_id": "", "reviews": {
        p["id"]: {"label": "", "evidence": ""} for p in packets}})


def rules(snapshot):
    daily = snapshot["technical"]["1d"]
    counts = snapshot["lending"]
    if debate_plan(daily, "approve")["status"] == "unavailable" or counts["high_risk_wallets"]:
        return "reject"
    if counts["usable_wallets"] != entry.SIZE or not daily.get("sma_20"):
        return "reduce"
    return "approve" if daily["entry"] > daily["sma_20"] else "reduce"


async def predict(root, out, *, chat=None, rules_only=False):
    packets, _, _ = annotation.frozen_inputs(root / "round.sqlite3")
    out.mkdir(parents=True, exist_ok=False)
    write(out / "run.json", {"cases": [p["id"] for p in packets],
                             "arms": ["rules"] if rules_only else list(ARMS),
                             "provider": None if rules_only else config.LLM_PROVIDER,
                             "model": None if rules_only else config.LLM_MODEL})
    async with net.client() as client:
        async def provider(system, user, required):
            return await llm.chat_json(client, system, user, required, provider=config.LLM_PROVIDER)

        for packet in packets:
            cid = packet["id"]
            snapshot = load(root / "snapshots" / (cid + ".json"))
            if digest(snapshot) != cid:
                raise ValueError("Changed snapshot")
            arms = ["rules"] if rules_only else list(ARMS)
            random.Random(cid).shuffle(arms)
            for arm in arms:
                directory = out / cid / arm
                def checkpoint(stage, record):
                    write(directory / (stage + ".json"), record)
                result = {"case": cid, "arm": arm, "model": None if arm == "rules" else config.LLM_MODEL}
                facts = snapshot
                if arm == "debate_market":
                    facts = {k: v for k, v in snapshot.items() if k != "lending"}
                    manifest = snapshot["stage_a"]["field_manifest"]
                    facts["stage_a"] = {"field_manifest": {k: v for k, v in manifest.items() if not k.startswith("lending.")}}
                try:
                    verdict = None
                    if arm == "rules":
                        verdict = rules(facts)
                    elif arm == "single_fused":
                        view = pipeline.llm_view(facts)
                        prompt = single_prompt(view)
                        daily = pipeline._plan(view)["1d"]
                        user = (f"QUESTION: {QUESTION}\n\nFACTS:\n{json.dumps(view)}"
                                f"\n\nTRADE PLAN:\n{json.dumps({'1d': daily})}")
                        note = await invoke(chat or provider, "risk_manager", Risk, prompt,
                                            user,
                                            tuple(Risk.model_fields), facts, pipeline.REVIEW_PROFILE, checkpoint,
                                            evidence=view, financial=True, require_lending=True)
                        verdict = note["trade_decision"]
                        if debate_plan(facts["technical"]["1d"], verdict)["status"] == "unavailable":
                            verdict = "reject"
                    else:
                        async for stage, note in pipeline.run_debate(chat or provider, facts, QUESTION, paper_mode=True,
                                profile=pipeline.REVIEW_PROFILE, checkpoint=checkpoint):
                            if stage == "synthesis":
                                verdict = note["trade_decision"]
                                write(directory / "synthesis.json", note)
                    if verdict not in BOOK:
                        raise ValueError("No valid verdict")
                    if arm != "rules":
                        manager = load(directory / "risk_manager.json")
                        claims = stage_a_claims.packet(manager["checked_note"], pipeline.llm_view(facts), cid,
                                                      facts["stage_a"]["field_manifest"], manager["ended"])
                        blind_id = digest([cid, arm, claims])
                        write(out / "claim-review" / (blind_id + ".json"), claims)
                        write(out / "claim-forms" / (blind_id + ".json"), stage_a_claims.submission_template(claims))
                        result["claim_review_id"] = blind_id
                    result.update(status="ok", verdict=verdict)
                except Exception as exc:
                    result.update(status="failed", error=type(exc).__name__)
                write(directory / "prediction.json", result)


def paired_scores(rows, arms=ARMS, *, clusters=None):
    """Paired case bootstrap. All arms use identical draws and reference-supported classes."""
    count = len(rows)
    if not count:
        return {"accuracy": {}, "macro_f1": {}, "severe_error_rate": {}, "severe_errors": {},
                "fused_minus_baseline_accuracy": {}, "paired_differences": {}}
    codes = {label: index for index, label in enumerate(BOOK)}
    actual = np.array([codes[row["reference"]] for row in rows])
    predicted = np.array([[codes[row["predictions"][arm]] for row in rows] for arm in arms])
    rng = np.random.default_rng(0)
    weights = np.ones((1, count), dtype=int)
    # All assets observed on one date share a market window.
    group, indices = np.unique(clusters if clusters is not None else np.arange(count), return_inverse=True)
    if len(indices) != count:
        raise ValueError("One sampling unit per observation is required")
    if len(group) > 1:
        draws = rng.multinomial(len(group), np.full(len(group), 1 / len(group)), size=2000)
        weights = np.vstack([weights, draws[:, indices]])
    severe = ((predicted == codes["approve"]) & (actual == codes["reject"]) |
              (predicted == codes["reject"]) & (actual == codes["approve"]))
    f1 = np.zeros((len(weights), len(arms)))
    supported = np.zeros(len(weights))
    for code in codes.values():
        truth = actual == code
        claims = predicted == code
        support = weights @ truth
        hits = weights @ (claims & truth).T
        denominator = support[:, None] + weights @ claims.T
        f1 += np.divide(2 * hits, denominator, out=np.zeros_like(f1), where=support[:, None] > 0)
        supported += support > 0
    sizes = weights.sum(axis=1, keepdims=True)
    scores = {"accuracy": weights @ (predicted == actual).T / sizes,
              "severe_error_rate": weights @ severe.T / sizes, "macro_f1": f1 / supported[:, None]}
    result = {name: dict(zip(arms, values[0].tolist())) for name, values in scores.items()}
    result["severe_errors"] = dict(zip(arms, severe.sum(axis=1).tolist()))
    differences = {}
    for i, arm in enumerate(arms):
        if arm == "debate_fused":
            continue
        differences[arm] = {}
        for name, values in scores.items():
            delta = values[:, arms.index("debate_fused")] - values[:, i]
            differences[arm][name] = {"difference": float(delta[0]),
                                      "interval_95": np.quantile(delta[1:], [.025, .975]).tolist() if len(group) > 1 else None}
    result["paired_differences"] = differences
    result["fused_minus_baseline_accuracy"] = {arm: d["accuracy"]["difference"] for arm, d in differences.items()}
    result["sampling_units"] = len(group)
    unit = "UTC observation dates" if clusters is not None else "cases"
    result["method"] = (f"Fused debate minus comparators on matched {len(arms)}-arm rows. "
                        f"Reference-supported macro-F1. Paired percentile bootstrap over {unit}, "
                        "2000 draws, seed 0. No interval for a single unit.")
    return result


def debate_contrast(rows):
    """Do not discard a complete debate pair when a secondary comparator failed."""
    arms = ("debate_market", "debate_fused")
    observed = [r for r in rows if all(a in r["predictions"] for a in arms)]
    eligible = [r for r in observed if r["reference"]]
    transitions = {a: dict.fromkeys(BOOK, 0) for a in BOOK}
    for r in observed:
        transitions[r["predictions"][arms[0]]][r["predictions"][arms[1]]] += 1
    return {"complete_pairs": len(observed), "scored_pairs": len(eligible),
            "market_to_fused": transitions, **paired_scores(eligible, arms, clusters=[r["date"] for r in eligible])}


def report(root, run):
    db = root / "round.sqlite3"
    inputs = annotation.frozen_inputs(db)
    manifest = load(run / "run.json")
    if manifest["cases"] != [p["id"] for p in inputs[0]]:
        raise ValueError("Run belongs to a different frozen round")
    ev = annotation.evaluation(*inputs, path=db)
    planned = manifest.get("arms", ARMS)
    if len(set(planned)) != len(planned) or not set(planned) <= set(ARMS):
        raise ValueError("Invalid arm list")
    references = ev["labels"] if ev["status"] == "READY" else {}
    first, second = ((ev["initial_labels"] or {}).get(role, {}) for role in annotation.REVIEWERS)
    agreement = annotation.agreement([(first[k], second[k]) for k in sorted(first.keys() & second.keys())], BOOK)
    rows = []
    complete = dict.fromkeys(ARMS, 0)
    failures = dict.fromkeys(ARMS, 0)
    missing = dict.fromkeys(ARMS, 0)
    for case in inputs[0]:
        cid = case["id"]
        predictions = {}
        for arm in planned:
            path = run / cid / arm / "prediction.json"
            if not path.exists():
                missing[arm] += 1
                continue
            r = load(path)
            if (r["case"], r["arm"]) != (cid, arm):
                raise ValueError("Prediction belongs to another observation or arm")
            if r["status"] == "failed":
                failures[arm] += 1
                continue
            if r["status"] != "ok" or r["verdict"] not in BOOK:
                raise ValueError("Invalid prediction status or verdict")
            predictions[arm] = r["verdict"]
            complete[arm] += 1
        day = entry.timestamp(case["facts"]["as_of"]).astimezone(timezone.utc).date().isoformat()
        rows.append({"case": cid, "date": day, "predictions": predictions, "reference": references.get(cid)})
    paired = [row for row in rows if row["reference"] and set(row["predictions"]) == set(ARMS)]
    return {"round_status": ev["status"], "round_fingerprint": ev["fingerprint"], "observations": len(rows),
            "planned_arms": list(planned), "completed": complete, "failed": failures, "missing": missing,
            "references": len(references), "paired": len(paired), "rows": rows,
            "initial_agreement": agreement, "primary_contrast": debate_contrast(rows),
            **paired_scores(paired, clusters=[r["date"] for r in paired])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("root", type=Path)
    prep.add_argument("--pilot", type=Path, action="append", default=[])
    prep.add_argument("--snapshot", type=Path, action="append", default=[])
    for action in ("predict", "report", "submit", "adjudicate"):
        p = sub.add_parser(action)
        p.add_argument("root", type=Path)
        if action in ("predict", "report"):
            p.add_argument("run", type=Path)
        if action == "predict":
            p.add_argument("--rules-only", action="store_true")
        if action == "submit":
            p.add_argument("role", choices=annotation.REVIEWERS)
            p.add_argument("file", type=Path)
        if action == "adjudicate":
            for name in ("case", "label", "reason", "reviewer"):
                p.add_argument(name)
    a = parser.parse_args()
    if a.action == "prepare":
        snapshots = [s for pilot in a.pilot for s in pilot_snapshots(pilot)]
        prepare(a.root, snapshots + [load(p) for p in a.snapshot])
    elif a.action == "predict":
        asyncio.run(predict(a.root, a.run, rules_only=a.rules_only))
    elif a.action == "report":
        print(json.dumps(report(a.root, a.run), indent=2))
    else:
        db = a.root / "round.sqlite3"
        inputs = annotation.frozen_inputs(db)
        if a.action == "submit":
            doc = load(a.file)
            annotation.import_submission(a.role, doc["reviewer_id"], doc["reviews"], *inputs, path=db)
        else:
            rid = annotation.evaluation(*inputs, path=db)["round_id"]
            annotation.adjudicate(rid, a.case, a.label, a.reason, a.reviewer, *inputs, path=db)


if __name__ == "__main__":
    main()
