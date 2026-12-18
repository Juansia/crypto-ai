"""Freeze coordinator inputs and replay named paper-entry policies offline."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from app import entry, market_grade
from app.stage_c_evidence import BOOK, SCHEMA, canonical, digest, immutable


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def export_study(root, run, window, symbol, output):
    """Bind one scheduled fused verdict to its original market, wallets and case cohort."""
    from app import observation_cutoff as timing
    from app.stage_a_artifacts import digest as snapshot_hash
    from experiments import annotation, debate_risk_eval
    from app.engines.paper import debate_plan

    protocol = load(window / "protocol.json")
    if protocol.get("scheduled") is not True or symbol not in protocol.get("coins", []):
        raise ValueError("Expected a scheduled observation of this asset")
    cutoff = timing.scheduled_cutoff(protocol["cutoff"])
    packets, classes, source = annotation.frozen_inputs(root / "round.sqlite3")
    debate_risk_eval._check_review_packet(root, packets, classes, source)
    manifest = load(run / "run.json")
    if not source.get("scheduled") or manifest["cases"] != [p["id"] for p in packets]:
        raise ValueError("Expected the matching scheduled round")
    ids = [p["id"] for p in packets if p["facts"]["symbol"] == symbol
           and entry.timestamp(p["facts"]["as_of"]) == cutoff]
    if len(ids) != 1 or "debate_fused" not in manifest["arms"]:
        raise ValueError("Expected one matched asset and cutoff in a fused debate run")
    cid = ids[0]
    reviewed = next(p for p in packets if p["id"] == cid)
    snapshot = debate_risk_eval._reviewed_snapshot(root, reviewed)
    if timing.check_snapshot(snapshot, scheduled=True) != cutoff:
        raise ValueError("Changed study snapshot")
    folder = window / "observations" / symbol
    records = {key: load(folder / (key + ".json")) for key in ("snapshot", "lending", "wallets")}
    if snapshot_hash(records) != snapshot["stage_a"]["observation_window"]["input_hash"]:
        raise ValueError("Observation records differ from the frozen debate inputs")
    raw_market = dict(records["snapshot"]["data"], as_of=cutoff.isoformat())
    if ({k: v for k, v in raw_market.items() if k != "stage_a"} !=
            {k: v for k, v in snapshot.items() if k not in ("stage_a", "lending")}):
        raise ValueError("Market evidence differs from the frozen debate inputs")
    lending = records["lending"]["data"]
    cases = entry.select_cases(symbol, lending["cases"], cutoff)
    timing.check_wallets(records["wallets"]["data"], cutoff)
    wallets = timing.wallets_at_cutoff(records["wallets"]["data"], cutoff)
    if (len(cases) != len(lending["cases"]) or
            entry.debate_inputs(cases, wallets, lending.get("cohort")) != snapshot["stage_a"]["lending_sources"]):
        raise ValueError("Lending evidence differs from the frozen debate inputs")
    prediction = debate_risk_eval.verified_prediction(run, manifest, cid, "debate_fused", require_frozen=True)
    # Keep a failed inference as missing market evidence. Never substitute a benchmark.
    verdict, stances = None, {}
    if prediction["status"] == "ok":
        verdict, stances = prediction["verdict"], prediction["stances"]
        if verdict not in market_grade.MANAGER:
            raise ValueError("Invalid fused verdict")
    daily = snapshot["technical"]["1d"]
    plan = debate_plan(daily, verdict)
    market = {"profile": "trading_agents", "trade_decision": verdict,
              "levels": {k: plan.get(k) for k in ("reference_entry", "stop_loss", "take_profit")},
              "market_grade": {"inputs": market_grade.inputs(
                  {k: {"stance": v} for k, v in stances.items()}, daily, snapshot.get("zones"))}}
    cases = lending["cases"]
    cohort = entry.cohort_id(symbol, cases)
    trace_path = window / "replays" / symbol / "replay.json"
    trace_status = "unavailable"
    # Only human labels may be added retrospectively. Later reconstructed balances
    # remain in the acquisition audit and cannot increase an earlier score.
    if trace_path.is_file():
        trace = load(trace_path)
        if trace["asset"] != symbol or trace["source_cohort"] != cohort:
            raise ValueError("Replay belongs to a different cohort")
        completed = timing.replay_completion(trace)
        trace_status = "unverified" if completed is None else "late"
        if completed is not None and completed <= cutoff:
            cohort = trace["trace_cohort"]
            _, _, saved = entry.saved_inputs(symbol, cohort)
            def identity(rows):
                return sorted((r["case_id"], r["account"], r["tx_hash"], r["event_time"]) for r in rows)
            if entry.cohort_id(symbol, saved["cases"]) != cohort or identity(saved["cases"]) != identity(cases):
                raise ValueError("Reviewed transactions differ from the original cohort")
            cases = entry.historical_cases(symbol, {"cohort": cohort, "cases": saved["cases"]})
            trace_status = "by_cutoff"
    if trace_status != "by_cutoff":
        cases = [dict(c, review_final=False, review_label=None, review_codebook_version=None) for c in cases]
    packet = dict(schema_version=SCHEMA, codebook_version=BOOK, policy_version="risk_v4",
                  symbol=symbol, snapshot_time=cutoff.isoformat(), snapshot_id=cid, cohort=cohort,
                  prediction_status=prediction["status"], replay_status=trace_status, market=market,
                  wallets=wallets, cases=cases)
    packet["replay_hash"] = digest(packet)
    validate_risk_packet(packet)
    immutable(output, canonical(packet) + "\n")


def export(pilot, report, policy, output):
    if policy not in entry.POLICIES:
        raise ValueError("Unknown entry policy")
    trace = load(report)
    symbol = trace["asset"]
    base = load(pilot / "review_materials" / "replay" / f"{symbol}.json")
    cohort = trace["trace_cohort"]
    _, _, source = entry.saved_inputs(symbol, cohort)
    cases = entry.historical_cases(symbol, {"cohort": cohort, "cases": source["cases"]})
    if {c["case_id"] for c in base["cases"]} != {c["case_id"] for c in cases}:
        raise ValueError("Replay and observation cover different cases")
    keep = ("case_id", "account", "tx_hash", "event_time", "network", "asset_contract",
            "pre_state_exact", "review_final", "review_label", "review_codebook_version", "provenance")
    folder = pilot / "observations" / symbol

    def observation(name):
        path = folder / (name + ".json")
        return load(path) if path.exists() else {}

    snapshot = observation("snapshot").get("data") or {}
    if snapshot and (snapshot.get("symbol") != symbol or snapshot.get("as_of") != base["snapshot_time"]):
        raise ValueError("Snapshot does not match the replay")
    # Older packets implicitly used economy. Never mix roles from two profiles.
    requested = base.get("profile")
    if requested not in (None, "economy", "trading_agents"):
        raise ValueError("Unsupported frozen market profile")
    events, profile = {}, None
    for name in ((requested,) if requested else ("economy", "trading_agents")):
        note = observation(name)
        if note.get("status") != "ok":
            continue
        candidate = dict(note.get("events") or [])
        synthesis = candidate.get("synthesis")
        if not synthesis or not synthesis.get("trade_decision"):
            continue
        if synthesis["trade_decision"] != base["market_verdict"]:
            raise ValueError(f"{name} verdict differs from the frozen packet")
        events, profile = candidate, name
        break
    daily = (snapshot.get("technical") or {}).get("1d")
    inputs = market_grade.inputs(events.get("specialists"), daily, snapshot.get("zones"))
    wallets = base["wallets"]
    readings = observation("wallets").get("data") or []
    if readings:
        linked = {r["case_id"]: r for r in readings}
        if len(linked) != len(readings) or set(linked) != {w["case_id"] for w in wallets}:
            raise ValueError("Wallet cohort mismatch")
        for w in wallets:
            reading = linked[w["case_id"]]
            if any(reading.get(k) != w.get(k) for k in ("account", "level", "usable", "debt_free")):
                raise ValueError("Wallet reading differs from the frozen packet")
            pos = (reading.get("account_data") or {}).get("position") or reading.get("details")
            if isinstance(pos, dict):
                w["details"] = {k: pos[k] for k in ("health_factor", "debt_usd") if k in pos}
            w["health_factor"] = reading.get("health_factor")
    packet = {"schema_version": SCHEMA, "codebook_version": BOOK, "policy_version": policy,
              "cohort": cohort, "symbol": symbol, "snapshot_time": base["snapshot_time"],
              "reconstruction_time": trace["saved_at_utc"],
              "market": {"profile": profile, "trade_decision": base["market_verdict"], "levels": base["levels"],
                         "market_grade": {"inputs": inputs}},
              "wallets": wallets, "cases": [{k: c.get(k) for k in keep} for c in cases]}
    immutable(output, canonical(packet) + "\n")


def sensitivity(packet):
    _require_packet(packet)
    cases, wallets, market = packet["cases"], packet["wallets"], packet["market"]
    policy = packet["policy_version"]
    named = {v: entry.decision(market, cases, wallets, v)
             for v in dict.fromkeys(("pilot_v1", "proposed_v1", "risk_v4", policy))}
    vetoes = entry.safety_vetoes(market, cases, entry.linked_wallets(cases, wallets))
    variants = []
    for minimum in (1, 3, 5):
        for threshold in ((None,) if policy == "proposed_v1" else (75, 80, 85)):
            result = entry.decision(market, cases, wallets, policy, minimum_reviews=minimum, threshold=threshold)
            # risk_v4 already distinguishes an absent verdict from an explicit rejection.
            # Keep its own reasons. In a relaxed variant never allow a newly scorable
            # total to bypass a known adverse signal from an ungraded historical case.
            extra = vetoes if policy != "risk_v4" or result["decision"] == "ENTER" else []
            blockers = list(dict.fromkeys(result.get("blocking_reasons", []) + extra))
            ceiling = 80 + 4 * result["reviewed_cases"] if threshold is not None else None
            variants.append({"minimum_reviews": minimum, "threshold": threshold,
                             "coverage_ceiling": ceiling,
                             "threshold_reachable_by_coverage": threshold <= ceiling if ceiling is not None else None,
                             **{k: result[k] for k in ("market_points", "wallet_points", "coverage_points",
                                                       "usable_wallets", "reviewed_cases")},
                             "score": result["score"], "missing_requirements": result["missing_requirements"],
                             "blocking_reasons": blockers, "decision": "WAIT" if blockers else result["decision"]})
    return {"schema_version": SCHEMA, "snapshot_time": packet["snapshot_time"], "input_hash": digest(packet),
            "policy_version": policy, "named_policies": named, "variants": variants,
            **({"pilot_variants": variants} if policy == "pilot_v1" else {})}


# These fields are graded directly. Hold the plan, specialist opinions and manager verdict fixed.
MARKET_FIELDS = {"entry": "entry", "sma_20": "sma_20", "atr_14": "atr_14",
                 "zones": "support and resistance"}


def _risk_result(packet):
    return entry.decision(packet["market"], packet["cases"], packet["wallets"], "risk_v4",
                          minimum_reviews=entry.SIZE, threshold=entry.THRESHOLD)


def _outcome(result):
    return {key: result.get(key, []) for key in (
        "decision", "score", "market_points", "wallet_points", "coverage_points",
        "usable_wallets", "reviewed_cases", "missing_requirements", "blocking_reasons")}


def _require_packet(packet):
    if isinstance(packet, dict) and "result" in packet and "cases" not in packet:
        raise ValueError("Convert the interactive website download with from-site before replay")
    if isinstance(packet, dict) and (origin(packet) != "legacy" or "replay_hash" in packet or "download_hash" in packet):
        body = {k: v for k, v in packet.items() if k != "replay_hash"}
        if packet.get("replay_hash") != digest(body):
            raise ValueError("Missing or changed frozen replay packet. Re-export from the original evidence.")


def origin(packet):
    if packet.get("origin") == "interactive":
        if "snapshot_id" in packet:
            raise ValueError("Interactive downloads cannot be scheduled snapshots")
        return "interactive"
    if packet.get("origin") is not None:
        raise ValueError("Unrecognized observation origin")
    return "scheduled" if "snapshot_id" in packet else "legacy"


def export_site(download, output):
    """Convert the website's risk_v4 result. Never count a web request as a scheduled observation."""
    from app import observation_cutoff as timing

    data = load(download)
    if not isinstance(data, dict) or "snapshot_id" in data or (data.get("origin"), data.get("schema_version")) not in (
            ("interactive", "interactive_entry_v1"), (None, None)):
        raise ValueError("Expected an interactive entry download")
    result, market, wallets = (data.get(k) for k in ("result", "market", "wallets"))
    if (not isinstance(result, dict) or not isinstance(market, dict) or not isinstance(wallets, list)
            or result.get("policy_version") != "risk_v4" or result.get("threshold") != entry.THRESHOLD):
        raise ValueError("Expected a completed interactive risk_v4 run")
    symbol = result.get("symbol")
    if (not isinstance(symbol, str) or symbol not in entry.ROUTES
            or (result.get("network"), result.get("protocol")) != entry.ROUTES[symbol][:2]):
        raise ValueError("Wrong network or protocol for the downloaded asset")
    reserve = data.get("reserve")
    if isinstance(reserve, str) and result["network"] != "solana":
        reserve = reserve.lower()
    if (market.get("symbol", symbol) != symbol
            or reserve is not None and reserve != entry.ROUTES[symbol][2]):
        raise ValueError("Wrong market or reserve for the downloaded asset")
    cutoff = timing.instant(result.get("decision_at"), "decision_at")
    started = timing.by_cutoff(result.get("started_at"), cutoff, "started_at", required=True)
    if market.get("as_of") is not None or market.get("trade_decision") is not None:
        timing.check_market(market, cutoff)
    packet = dict(schema_version=SCHEMA, codebook_version=BOOK, origin="interactive",
                  policy_version="risk_v4", symbol=symbol, snapshot_time=cutoff.isoformat(),
                  download_hash=digest(data), market=market, wallets=wallets, cases=result.get("cases"))
    _validate_risk_fields(packet)
    for case in packet["cases"]:
        timing.by_cutoff(case.get("event_time"), started, "case.event_time", required=True)
    # The debate and the final score can legitimately have different freshness
    # counts. They must still refer to the same transactions and accounts.
    lending = market.get("lending")
    if lending is not None:
        sources = lending.get("sources")
        expected = {c["case_id"]: c for c in packet["cases"]}
        if (not isinstance(sources, list) or len(sources) != len(expected)
                or {s.get("case_id") for s in sources} != set(expected)
                or lending.get("cohort") != data.get("cohort")):
            raise ValueError("Downloaded debate belongs to a different lending cohort")
        for source in sources:
            case = expected[source["case_id"]]
            if any(source.get(k) != case.get(v) for k, v in (
                    ("account", "account"), ("transaction", "tx_hash"), ("event_time", "event_time"))):
                raise ValueError("Downloaded debate refers to a different lending transaction")
            timing.by_cutoff(source.get("read_time"), cutoff, "lending.read_time")
    timing.check_wallets(wallets, cutoff)
    checked = timing.wallets_at_cutoff(wallets, cutoff)
    if any(old.get("usable") and (not old.get("chain_time") or not new.get("usable"))
           for old, new in zip(wallets, checked)):
        raise ValueError("Missing or expired wallet observation at the interactive decision time")
    packet["wallets"] = checked
    outcome = _outcome(_risk_result(packet))
    if any(k not in result or result[k] != v for k, v in outcome.items()):
        raise ValueError("Downloaded outcome does not match the recorded risk_v4 evidence")
    packet["replay_hash"] = digest(packet)
    immutable(output, canonical(packet) + "\n")


def _mask(packet, family, targets):
    # Each intervention starts from a fresh copy. A hidden review does not erase
    # independent evidence such as a recorded liquidation in the underlying trace.
    masked = deepcopy(packet)
    if family == "wallet":
        masked["wallets"] = [row for row in masked["wallets"] if row["case_id"] not in targets]
    elif family == "review":
        for case in masked["cases"]:
            if case["case_id"] in targets:
                case.update(review_final=False, review_label=None, review_codebook_version=None)
    elif family == "market":
        for field in targets:
            masked["market"]["market_grade"]["inputs"].pop(field)
    else:
        raise ValueError("Unknown evidence family")
    return masked


def validate_risk_packet(packet):
    """Check frozen input identity and policy before either RQ3 exercise. Return the UTC timestamp."""
    _require_packet(packet)
    return _validate_risk_fields(packet)


def _validate_risk_fields(packet):
    if (not isinstance(packet, dict) or packet.get("policy_version") != "risk_v4"
            or packet.get("schema_version") != SCHEMA or packet.get("codebook_version") != BOOK
            or not isinstance(packet.get("symbol"), str) or packet["symbol"] not in entry.ROUTES
            or packet.get("threshold", 80) != 80 or packet.get("minimum_reviews", 5) != 5
            or not isinstance(packet.get("market"), dict) or not isinstance(packet.get("cases"), list)
            or not isinstance(packet.get("wallets"), list)):
        raise ValueError("Expected a frozen risk_v4 policy export with matching schema, codebook and default gates")
    when = entry.timestamp(packet.get("snapshot_time")).isoformat()
    cases = packet["cases"]
    for row in cases + packet["wallets"]:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str) or not row["case_id"].strip():
            raise ValueError("Missing case ID in frozen observation")
    ids = [case["case_id"] for case in cases]
    if (len(ids) > entry.SIZE or len(set(ids)) != len(ids)
            or len({entry.account_key(c) for c in cases}) != len(ids)):
        raise ValueError("Expected at most five distinct linked cases and accounts")
    network, protocol, reserve = entry.ROUTES[packet["symbol"]]
    for case in cases:
        asset = case.get("asset_contract")
        if isinstance(asset, str) and network != "solana":
            asset = asset.lower()
        if (case.get("network"), case.get("protocol", protocol), asset) != (network, protocol, reserve):
            raise ValueError("Case does not belong to the frozen asset")
    return when


def evidence_removal(packet):
    """Paired scoring-time removals on one frozen risk_v4 observation, with no new inference."""
    when = validate_risk_packet(packet)
    ids = [case["case_id"] for case in packet["cases"]]
    original = _risk_result(packet)
    # Use exactly the scoring engine's linkage, validity and provenance checks.
    # Zero-point readings and adverse reviews remain eligible for removal.
    available = {
        "wallet": [key for key in ids if original["wallet_breakdown"].get(key, {}).get("points") is not None],
        "review": [key for key in ids if original["history_breakdown"][key].get("reviewed")],
        "market": [key for key, label in MARKET_FIELDS.items() if label not in original["market_grade"]["missing"]],
    }
    unavailable = {}
    variants = []
    for family, keys in available.items():
        universe = MARKET_FIELDS if family == "market" else ids
        unavailable[family] = [key for key in universe if key not in keys]
        masks = [("single", [key]) for key in keys]
        if keys:
            masks.append(("all_available", keys))
        for scope, targets in masks:
            masked = _mask(packet, family, targets)
            result = _risk_result(masked)
            variants.append({"family": family, "scope": scope, "removed": targets,
                             "masked_hash": digest(masked), **_outcome(result)})
    return {"symbol": packet["symbol"], "snapshot_time": when, "input_hash": digest(packet),
            "policy_version": "risk_v4", "minimum_reviews": entry.SIZE, "threshold": entry.THRESHOLD,
            "baseline": _outcome(original), "unavailable": unavailable, "variants": variants}


def _transitions(pairs):
    """Each pair is a baseline and a single intervention on the same observation."""
    return {"pairs": len(pairs),
            "enter_to_wait": sum(a["decision"] == "ENTER" and b["decision"] == "WAIT" for a, b in pairs),
            "wait_to_enter": sum(a["decision"] == "WAIT" and b["decision"] == "ENTER" for a, b in pairs),
            "newly_withheld": sum(a["score"] is not None and b["score"] is None for a, b in pairs),
            "newly_scored": sum(a["score"] is None and b["score"] is not None for a, b in pairs)}


def _batch(packets):
    packets = list(packets)
    keys = [(validate_risk_packet(p), p["symbol"]) for p in packets]
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Expected one packet per distinct asset and observation time")
    if len({origin(p) for p in packets}) != 1:
        raise ValueError("Keep scheduled, interactive and legacy observations separate")
    return packets


def policy_report(packets):
    """Pair each alternative with the same asset and instant under the default risk_v4 rule."""
    packets = _batch(packets)
    rows = []
    for packet in packets:
        report = sensitivity(packet)
        named = {k: _outcome(v) for k, v in report["named_policies"].items()}
        rows.append(dict(symbol=packet["symbol"], snapshot_time=report["snapshot_time"],
                         input_hash=report["input_hash"], named_policies=named, variants=report["variants"]))
    baseline = [row["named_policies"]["risk_v4"] for row in rows]
    summary = {}
    for name in rows[0]["named_policies"]:
        change = _transitions([(a, row["named_policies"][name]) for a, row in zip(baseline, rows)])
        # The proposed gate has no numeric total by design. It cannot withhold one.
        if name == "proposed_v1":
            change.update(newly_scored=None, newly_withheld=None)
        summary[name] = change
    grid = []
    for i, v in enumerate(rows[0]["variants"]):
        pairs = [(a, row["variants"][i]) for a, row in zip(baseline, rows)]
        grid.append(dict(minimum_reviews=v["minimum_reviews"], threshold=v["threshold"], **_transitions(pairs)))
    return dict(schema_version=SCHEMA, experiment="policy_comparison_v1", origin=origin(packets[0]),
                observations=len(rows), baseline_policy="risk_v4", minimum_reviews=entry.SIZE,
                threshold=entry.THRESHOLD, baseline_withheld=sum(a["score"] is None for a in baseline),
                named_policies=summary, variants=grid, rows=rows)


def removal_report(packets):
    """Summarize each intervention family separately, never pooling masks as independent dates."""
    packets = _batch(packets)
    rows = [evidence_removal(packet) for packet in packets]
    summary = {}
    for family in ("wallet", "review", "market"):
        summary[family] = {}
        for scope in ("single", "all_available"):
            pairs = [(r["baseline"], v) for r in rows for v in r["variants"]
                     if (v["family"], v["scope"]) == (family, scope)]
            summary[family][scope] = {
                "baseline_scored": _transitions([(a, b) for a, b in pairs if a["score"] is not None]),
                "baseline_withheld": _transitions([(a, b) for a, b in pairs if a["score"] is None]),
            }
    return {"schema_version": SCHEMA, "experiment": "evidence_removal_v1", "observations": len(rows),
            "origin": origin(packets[0]),
            "baseline_withheld": sum(r["baseline"]["score"] is None for r in rows),
            "summary": summary, "rows": rows}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    e = sub.add_parser("export")
    e.add_argument("pilot", type=Path)
    e.add_argument("report", type=Path)
    e.add_argument("policy", choices=entry.POLICIES)
    r = sub.add_parser("run")
    r.add_argument("packet", type=Path)
    s = sub.add_parser("from-study", help="Freeze one scheduled debate for policy replay")
    for name in ("root", "run", "window"):
        s.add_argument(name, type=Path)
    s.add_argument("symbol", choices=entry.ROUTES)
    site = sub.add_parser("from-site", help="Validate and convert a risk_v4 download from the interactive website")
    site.add_argument("download", type=Path)
    m = sub.add_parser("remove-evidence", help="Replay one or more frozen risk_v4 packets with inputs removed")
    compare = sub.add_parser("compare", help="Compare named policies and thresholds across frozen risk_v4 packets")
    for cmd in (m, compare):
        cmd.add_argument("packets", type=Path, nargs="+")
    for cmd in (e, r, m, s, site, compare):
        cmd.add_argument("output", type=Path)
    args = p.parse_args(argv)
    if args.action == "export":
        export(args.pilot, args.report, args.policy, args.output)
    elif args.action == "from-study":
        export_study(args.root, args.run, args.window, args.symbol, args.output)
    elif args.action == "from-site":
        export_site(args.download, args.output)
    elif args.action in ("remove-evidence", "compare"):
        report = removal_report if args.action == "remove-evidence" else policy_report
        immutable(args.output, canonical(report(load(path) for path in args.packets)) + "\n")
    else:
        immutable(args.output, canonical(sensitivity(load(args.packet))) + "\n")


if __name__ == "__main__":
    main()
