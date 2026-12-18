"""Paired paper-verdict evaluation on frozen Stage A and lending observations."""
import argparse
from datetime import timezone
import asyncio
import json
from pathlib import Path
import secrets

import numpy as np

from app import config, entry, llm, market_grade, net, pipeline
from app import observation_cutoff as timing
from app.engines.paper import debate_plan
from app.stage_a_artifacts import digest, write
from app.stage_a_roles import invoke
from app.stage_a_schemas import Risk
from app.stage_a_snapshot import freeze
from experiments import annotation, claim_comparison, stage_a_claims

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


def _fuse(folder, cutoff, *, scheduled=False):
    records = {}
    for name in ("snapshot", "lending", "wallets"):
        path = folder / (name + ".json")
        record = load(path) if path.is_file() else {}
        if record.get("status") != "ok" or record.get("data") is None:
            raise ValueError(f"Incomplete {name}: {record.get('error', 'missing')}")
        records[name] = record
    received = timing.capture_times(records, cutoff)
    snap, lending, wallets = (records[name]["data"] for name in ("snapshot", "lending", "wallets"))
    if snap["symbol"] != folder.name:
        raise ValueError("Invalid market observation for this window")
    timing.check_market(snap, cutoff)
    timing.check_wallets(wallets, cutoff)
    wallets = timing.wallets_at_cutoff(wallets, cutoff)
    for i, case in enumerate(lending["cases"]):
        for key in ("event_time", "retrieval_time", "available_at", "source_timestamp"):
            timing.by_cutoff(case.get(key), cutoff, f"lending[{i}].{key}", required=key == "event_time")
    cases = entry.select_cases(folder.name, lending["cases"], cutoff)
    if len(cases) != len(lending["cases"]):
        raise ValueError("Lending cases do not match the asset and cutoff")
    chain = entry.debate_inputs(cases, wallets, lending.get("cohort"))
    fused = {**snap, "as_of": cutoff.isoformat(), "lending": chain["counts"]}
    fused["stage_a"] = {**snap.get("stage_a", {}), **freeze(fused), "market_as_of": snap["as_of"],
                        "observation_window": {"cutoff": cutoff.isoformat(), "scheduled": scheduled,
                                               "received_at": received,
                                               "input_hash": digest(records)},
                        "lending_sources": chain}
    timing.check_snapshot(fused, scheduled=scheduled)
    return fused


def pilot_snapshots(pilot, symbols=None, *, scheduled=False, exclusions=None):
    """Use the predeclared deadline, never the end time of the slowest response."""
    path = pilot / "protocol.json"
    if not path.is_file():
        raise timing.CutoffError("Missing protocol.json with the predeclared cutoff")
    protocol = load(path)
    if scheduled and protocol.get("scheduled") is not True:
        raise timing.CutoffError("Only predeclared scheduled captures can enter a scheduled study")
    cutoff = timing.instant(protocol.get("cutoff"), "protocol.cutoff")
    if scheduled or protocol.get("scheduled"):
        timing.scheduled_cutoff(cutoff)
    coins = protocol.get("coins")
    if coins is None:
        coins = [p.name for p in (pilot / "observations").iterdir() if p.is_dir()]
    for symbol in sorted(coins):
        if symbols is not None and symbol not in symbols:
            continue
        if symbol not in entry.ROUTES:
            raise ValueError("Unknown asset in protocol")
        try:
            snapshot = _fuse(pilot / "observations" / symbol, cutoff, scheduled=protocol.get("scheduled") is True)
        except ValueError as exc:
            if exclusions is None:
                raise
            exclusions[symbol] = ["eligibility", str(exc)]
            continue
        yield snapshot


def prepare(root, snapshots, *, scheduled=False):
    packets, seen = [], set()
    material = {}
    for snap in snapshots:
        key = snap["symbol"], timing.check_snapshot(snap, scheduled=scheduled)
        if key in seen:
            raise ValueError("Duplicate observation")
        seen.add(key)
        cid = digest(snap)
        material[cid] = snap
        packets.append({"id": cid, "facts": pipeline.llm_view(snap)})
    if not packets:
        raise ValueError("No observations")
    root.mkdir(parents=True, exist_ok=False)
    for cid, snap in material.items():
        write(root / "snapshots" / (cid + ".json"), snap)
    source = {"codebook": BOOK, "question": QUESTION, "scheduled": scheduled}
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


RUN_VERSION = "paired_verdict_v2"


def _single_synthesis(note, view):
    """Apply the same final numeric and invalid-plan gates as the debates."""
    report = {k: v for k, v in note.items() if k != "claims"}
    report, ungrounded = pipeline.gate(report, pipeline.fact_values(view), evidence=view)
    report["ungrounded"] = ungrounded
    plan = debate_plan(view["technical"]["1d"], report["trade_decision"])
    report["paper_plan"] = plan
    if plan["status"] == "unavailable":
        report.update(trade_decision="reject", risk_notes=plan["reason"], confidence="low",
                      answer="The daily paper setup is unavailable. " + plan["reason"])
    return report


def _reviewed_snapshot(root, packet):
    path = root / "snapshots" / (packet["id"] + ".json")
    if not path.is_file():
        raise ValueError("Missing frozen snapshot")
    snapshot = load(path)
    if digest(snapshot) != packet["id"] or pipeline.llm_view(snapshot) != packet["facts"]:
        raise ValueError("Changed snapshot or review evidence")
    return snapshot


def _check_review_packet(root, packets, classes, source):
    """Reference verdicts and predictions must use exactly the same question and evidence."""
    review = root / "review.json"
    expected = {"question": QUESTION, "codebook": BOOK, "cases": packets}
    if (not review.is_file() or digest(load(review)) != digest(expected) or classes != tuple(BOOK)
            or source.get("codebook") != BOOK or source.get("question") != QUESTION):
        raise ValueError("Missing or changed verdict review packet")


async def predict(root, out, *, chat=None, rules_only=False, scheduled=False):
    packets, classes, source = annotation.frozen_inputs(root / "round.sqlite3")
    _check_review_packet(root, packets, classes, source)
    scheduled = scheduled or source.get("scheduled", False)
    # Validate the entire round before publishing a run or spending model quota.
    material = {}
    for packet in packets:
        cid = packet["id"]
        snapshot = _reviewed_snapshot(root, packet)
        timing.check_snapshot(snapshot, scheduled=scheduled)
        material[cid] = snapshot
    out.mkdir(parents=True, exist_ok=False)
    # Keep this salt in the coordinator's manifest. A public hash of the arm
    # and packet alone can be identified by trying the three method names.
    review_salt = None if rules_only else secrets.token_hex(16)
    run = {"version": RUN_VERSION, "cases": [p["id"] for p in packets],
           "arms": ["rules"] if rules_only else list(ARMS),
           "review_salt": review_salt, "method_order": {}, "outputs": {},
           "provider": None if rules_only else config.LLM_PROVIDER,
           "model": None if rules_only else config.LLM_MODEL}
    write(out / "run.json", run)
    reviews = {}
    rng = secrets.SystemRandom()
    async with net.client() as client:
        async def provider(system, user, required):
            return await llm.chat_json(client, system, user, required, provider=config.LLM_PROVIDER)

        for packet in packets:
            cid = packet["id"]
            snapshot = material[cid]
            arms = list(run["arms"])
            rng.shuffle(arms)
            run["method_order"][cid] = arms
            run["outputs"][cid] = {}
            for arm in arms:
                directory = out / cid / arm
                hashes = {}
                def checkpoint(stage, record):
                    write(directory / (stage + ".json"), record)
                    hashes[stage] = digest(record)
                result = {"case": cid, "arm": arm, "version": RUN_VERSION,
                          "model": None if arm == "rules" else config.LLM_MODEL}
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
                        synthesis = _single_synthesis(note, view)
                        verdict = synthesis["trade_decision"]
                    else:
                        panel = {}
                        async for stage, note in pipeline.run_debate(chat or provider, facts, QUESTION, paper_mode=True,
                                profile=pipeline.REVIEW_PROFILE, checkpoint=checkpoint):
                            if stage == "specialists":
                                panel = note
                            elif stage == "synthesis":
                                verdict = note["trade_decision"]
                                synthesis = note
                        if arm == "debate_fused":
                            result["stances"] = {role: panel.get(role, {}).get("stance") for role in market_grade.ROLES}
                    if verdict not in BOOK:
                        raise ValueError("No valid verdict")
                    if arm != "rules":
                        checkpoint("synthesis", synthesis)
                        manager = load(directory / "risk_manager.json")
                        # Reviewers receive identical full evidence for every
                        # method, after inference. Only final narrative counts.
                        narrative = {**synthesis, "claims": manager["checked_note"]["claims"]}
                        claims = stage_a_claims.packet(
                            narrative, packet["facts"], claim_comparison.alias(cid, arm, review_salt),
                            snapshot["stage_a"]["field_manifest"], None, final_only=True)
                        blind_id = claim_comparison.review_id(cid, arm, claims, review_salt)
                        reviews[blind_id] = claims
                        result["claim_review_id"] = blind_id
                    result.update(status="ok", verdict=verdict)
                except Exception as exc:
                    result.update(status="failed", error=type(exc).__name__)
                checkpoint("prediction", result)
                run["outputs"][cid][arm] = digest(hashes)
    # Publish in review order as well. File modification times must not reveal generation order.
    review_order = list(reviews)
    rng.shuffle(review_order)
    for blind_id in review_order:
        claims = reviews[blind_id]
        write(out / "claim-review" / (blind_id + ".json"), claims)
        write(out / "claim-forms" / (blind_id + ".json"), stage_a_claims.submission_template(claims))
    if review_order:
        write(out / "claim-order.json", review_order)
        run["review_order_hash"] = digest(review_order)
    write(out / "run.json", run)
    write(out / "frozen.json", {"run_hash": digest(run)})


def verified_prediction(run, manifest, cid, arm, *, require_frozen=False):
    """Read a frozen result. Checksums detect changes, not malicious re-signing.

    Only descriptive reports can read the earlier, unsealed archive format.
    """
    if cid not in manifest["cases"] or arm not in ARMS or arm not in manifest.get("arms", ARMS):
        raise ValueError("Case or method outside this run")
    folder = run / cid / arm
    seal = run / "frozen.json"
    frozen = "version" in manifest or "outputs" in manifest or seal.exists()
    if require_frozen and not frozen:
        raise ValueError("A frozen prediction run is required for replay")
    if frozen:
        path = run / "run.json"
        if (manifest.get("version") != RUN_VERSION or not path.is_file() or load(path) != manifest
                or not seal.is_file()
                or load(seal).get("run_hash") != digest(manifest)):
            raise ValueError("Changed or unfinished prediction manifest")
        records = {path.stem: load(path) for path in folder.glob("*.json")}
        observed = digest({stage: digest(record) for stage, record in records.items()})
        if observed != manifest["outputs"].get(cid, {}).get(arm) or "prediction" not in records:
            raise ValueError("Missing or changed prediction or checkpoint")
        result = records["prediction"]
    else:
        path = folder / "prediction.json"
        if not path.is_file():
            return None
        result = load(path)
        if result.get("version") == RUN_VERSION:
            raise ValueError("Missing frozen manifest for versioned prediction")
    if result["case"] != cid or result["arm"] != arm:
        raise ValueError("Prediction belongs to another observation or arm")
    if arm != "rules" and "model" in manifest and result.get("model") != manifest["model"]:
        raise ValueError("Prediction model differs from the frozen run")
    if result["status"] == "failed":
        return result
    if result["status"] != "ok" or result.get("verdict") not in BOOK:
        raise ValueError("Invalid prediction status or verdict")
    if frozen and arm != "rules":
        final = records.get("synthesis", {})
        manager = records.get("risk_manager", {})
        if (manager.get("status") != "successful" or final.get("trade_decision") != result["verdict"]
                or (final.get("paper_plan", {}).get("status") == "unavailable" and result["verdict"] != "reject")):
            raise ValueError("Verdict and final explanation do not match")
        if arm == "debate_fused":
            panel = records.get("panel", {}).get("checked_note", {})
            stances = {role: panel.get(role, {}).get("stance") for role in market_grade.ROLES}
            if stances != result.get("stances") or any(s not in market_grade.STANCE for s in stances.values()):
                raise ValueError("Fused stances do not match the checked panel")
        key = result["claim_review_id"]
        path = run / "claim-review" / (key + ".json")
        if not path.is_file() or claim_comparison.review_id(cid, arm, load(path), manifest["review_salt"]) != key:
            raise ValueError("Missing or changed final claim packet")
    return result


def _failure_evidence(folder):
    """Count attempts in transport logs only. A local block may follow a real request."""
    stages = [load(p) for p in folder.glob("*.json") if p.stem not in ("prediction", "synthesis")]
    attempts = [a for stage in stages for a in stage.get("attempts", [])]
    blocked = any(s.get("blocked_by_limit") for s in stages)
    return {
        "with_recorded_attempts": bool(attempts),
        "without_recorded_attempts": not attempts,
        "blocked_by_limit": blocked,
        "blocked_without_attempts": blocked and not attempts,
        "with_http_429": any(a.get("http_status") == 429 for a in attempts),
        "recorded_http_attempts": len(attempts),
        "http_429_attempts": sum(a.get("http_status") == 429 for a in attempts),
    }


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
    corrected = introduced = 0
    for row in eligible:
        correct = [row["predictions"][arm] == row["reference"] for arm in arms]
        corrected += correct == [False, True]
        introduced += correct == [True, False]
    return {"complete_pairs": len(observed), "scored_pairs": len(eligible),
            "errors_corrected": corrected, "errors_introduced": introduced,
            "market_to_fused": transitions, **paired_scores(eligible, arms, clusters=[r["date"] for r in eligible])}


def report(root, run, *, claim_labels=None):
    db = root / "round.sqlite3"
    inputs = annotation.frozen_inputs(db)
    if not (run / "run.json").is_file():
        raise ValueError("Missing prediction manifest")
    manifest = load(run / "run.json")
    if manifest["cases"] != [p["id"] for p in inputs[0]]:
        raise ValueError("Run belongs to a different frozen round")
    if manifest.get("version") == RUN_VERSION:
        _check_review_packet(root, *inputs)
    if "review_order_hash" in manifest:
        order = run / "claim-order.json"
        if not order.is_file() or digest(load(order)) != manifest["review_order_hash"]:
            raise ValueError("Missing or changed blinded review order")
    ev = annotation.evaluation(*inputs, path=db)
    planned = manifest.get("arms", ARMS)
    if not planned or len(set(planned)) != len(planned) or not set(planned) <= set(ARMS):
        raise ValueError("Invalid arm list")
    references = ev["labels"] if ev["status"] == "READY" else {}
    first, second = ((ev["initial_labels"] or {}).get(role, {}) for role in annotation.REVIEWERS)
    agreement = annotation.agreement([(first[k], second[k]) for k in sorted(first.keys() & second.keys())], BOOK)
    rows, review_ids = [], {}
    complete = dict.fromkeys(ARMS, 0)
    failures = dict.fromkeys(ARMS, 0)
    diagnostics = {}
    missing = dict.fromkeys(ARMS, 0)
    for case in inputs[0]:
        cid = case["id"]
        if manifest.get("version") == RUN_VERSION:
            _reviewed_snapshot(root, case)
        predictions = {}
        for arm in planned:
            r = verified_prediction(run, manifest, cid, arm)
            if r is None:
                missing[arm] += 1
                continue
            if r["status"] == "failed":
                failures[arm] += 1
                counts = diagnostics.setdefault(arm, {})
                for key, value in _failure_evidence(run / cid / arm).items():
                    counts[key] = counts.get(key, 0) + value
                continue
            predictions[arm] = r["verdict"]
            if arm != "rules":
                review_ids[cid, arm] = r.get("claim_review_id")
            complete[arm] += 1
        day = entry.timestamp(case["facts"]["as_of"]).astimezone(timezone.utc).date().isoformat()
        rows.append({"case": cid, "date": day, "predictions": predictions, "reference": references.get(cid)})
    paired = [row for row in rows if row["reference"] and set(row["predictions"]) == set(ARMS)]
    return {"round_status": ev["status"], "round_fingerprint": ev["fingerprint"], "observations": len(rows),
            "planned_arms": list(planned), "completed": complete, "failed": failures, "missing": missing,
            "failure_diagnostics": diagnostics,
            "integrity": "frozen" if manifest.get("version") == RUN_VERSION else "legacy_unsealed",
            "references": len(references), "paired": len(paired), "rows": rows,
            "initial_agreement": agreement, "primary_contrast": debate_contrast(rows),
            "factual_support": claim_comparison.compare(run, planned, rows, review_ids, claim_labels,
                                                        manifest.get("review_salt")),
            **paired_scores(paired, clusters=[r["date"] for r in paired])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("root", type=Path)
    prep.add_argument("--pilot", type=Path, action="append", default=[])
    prep.add_argument("--snapshot", type=Path, action="append", default=[])
    prep.add_argument("--exploratory", action="store_true", help="Allow unscheduled dates, still reject late evidence")
    for action in ("predict", "report", "submit", "adjudicate"):
        p = sub.add_parser(action)
        p.add_argument("root", type=Path)
        if action in ("predict", "report"):
            p.add_argument("run", type=Path)
        if action == "predict":
            p.add_argument("--rules-only", action="store_true")
            p.add_argument("--exploratory", action="store_true", help="Allow a previously prepared unscheduled round")
        if action == "report":
            p.add_argument("--claim-labels", type=Path,
                           help="Completed claim forms, named by blind ID. Defaults to RUN/claim-labels, "
                                "then RUN/claim-forms if no separate submissions exist.")
        if action == "submit":
            p.add_argument("role", choices=annotation.REVIEWERS)
            p.add_argument("file", type=Path)
        if action == "adjudicate":
            for name in ("case", "label", "reason", "reviewer"):
                p.add_argument(name)
    a = parser.parse_args()
    if a.action == "prepare":
        scheduled = not a.exploratory
        snapshots, windows = [], []
        for pilot in a.pilot:
            skipped = {}
            eligible = list(pilot_snapshots(pilot, scheduled=scheduled, exclusions=skipped))
            snapshots.extend(eligible)
            windows.append({"window": pilot.name, "cutoff": load(pilot / "protocol.json")["cutoff"],
                            "eligible": [s["symbol"] for s in eligible], "skipped": skipped})
        snapshots.extend(load(p) for p in a.snapshot)
        if not snapshots:
            if windows:
                a.root.mkdir(parents=True, exist_ok=False)
                write(a.root / "eligibility.json", windows)
            parser.error("No eligible observations. No verdict round created.")
        prepare(a.root, snapshots, scheduled=scheduled)
        if windows:
            write(a.root / "eligibility.json", windows)
    elif a.action == "predict":
        asyncio.run(predict(a.root, a.run, rules_only=a.rules_only, scheduled=not a.exploratory))
    elif a.action == "report":
        print(json.dumps(report(a.root, a.run, claim_labels=a.claim_labels), indent=2))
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
