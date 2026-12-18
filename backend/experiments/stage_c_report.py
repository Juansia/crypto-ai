"""RQ1 evidence coverage and independent agreement across frozen observation windows."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from app import entry, observation_cutoff as timing
from app.stage_c_evidence import SCHEMA, canonical, immutable, witness_check
from experiments import annotation, evidence_quality as quality
from experiments.intent_study import STAGE_C_CODEBOOK
from experiments import stage_c_flows


def agreement(pairs):
    return annotation.agreement(pairs, STAGE_C_CODEBOOK)


def _key(row):
    network, owner, tx = (row.get(k) for k in ("network", "account", "tx_hash"))
    if not all(isinstance(v, str) and v.strip() for v in (network, owner, tx)):
        return None
    if network in ("ethereum", "hyperevm"):
        owner, tx = owner.lower(), tx.lower()
    return network, owner, tx


def _history(path, symbol, cases):
    """Join by the bound replay cohort. Absent review data must not discard a linked event."""
    if not path.is_file():
        return {}, "missing", None
    raw = path.read_bytes()
    trace = json.loads(raw)
    completion = timing.replay_completion(trace)
    ended = completion.isoformat() if completion is not None else None
    if trace.get("status") == "failed":
        return {}, "failed", ended
    if trace.get("asset") != symbol:
        raise ValueError("Replay belongs to another asset")
    if "source_cohort" in trace and trace["source_cohort"] != entry.cohort_id(symbol, cases):
        raise ValueError("Replay belongs to a different observation cohort")
    cohort = trace.get("trace_cohort")
    if not cohort or not entry.round_path(symbol, cohort).is_file():
        return {}, "unverified_cohort", ended
    state = entry.saved_inputs(symbol, cohort)
    saved = state[2]["cases"]

    def identities(items):
        return {c["case_id"]: (_key(c), c.get("asset_contract"), c.get("event_time")) for c in items}

    if (entry.cohort_id(symbol, saved) != cohort or identities(cases) != identities(saved)
            or len(identities(cases)) != len(cases) or len(cases) != len(saved)):
        raise ValueError("Window and replay identities differ")
    # Only count captured movements after reconciling the sealed export with
    # the exact evidence frozen for both reviewers. Keep legacy coverage intact.
    flows = {}
    cards = trace.get("cases", [])
    if any({"vault_flow", "reserve_flow"}.intersection(c.get("provenance") or {}) for c in saved + cards):
        report = stage_c_flows.analyze_bytes(raw)
        frozen = {c["case_id"]: c.get("provenance") for c in saved}
        exported = {c["case_id"]: c.get("provenance") for c in cards}
        if canonical(frozen) != canonical(exported):
            raise ValueError("Transfer evidence differs from the frozen reviewer cohort")
        flows = {c["case_id"]: r["status"] for c, r in zip(cards, report["cases"])}
    db = entry.round_path(symbol, cohort)
    ev = annotation.evaluation(*state, path=db)
    initial = ev["initial_labels"] or {}
    resolved = {}
    if initial and all(set(initial.get(role, {})) == {c["id"] for c in state[0]} for role in annotation.REVIEWERS):
        resolved = {c["id"]: c["decision"] for c in annotation.adjudicator_view(*state, path=db)["cases"]}
    history = {}
    for c in saved:
        cid = c["case_id"]
        audit = c.get("provenance") or {}
        status = audit.get("state_status", "missing")
        witness = witness_check(audit)
        if status == "exact" and (audit.get("finality_or_receipt_verified") is not True or
                                  audit.get("post_tx_receipt_delta_match") is not True or witness == "inconsistent"):
            status = "unverified"
        pair = tuple(initial.get(k, {}).get(cid) for k in annotation.REVIEWERS)
        history[cid] = dict(state_status=status, witness=witness, flow=flows.get(cid, "no_flow_ledger"),
                            failure_reason="Inconsistent reserve balance evidence" if witness == "inconsistent"
                            else audit.get("failure_reason"),
                            pair=pair if all(pair) else None, adjudicated=bool(resolved.get(cid)),
                            final=bool(resolved.get(cid)) or all(pair) and pair[0] == pair[1])
    return history, "recorded", ended


def collect(pilot, folder, *, attempts=None):
    """Use acquisition records as the denominator. Replays and reviews are optional joins."""
    records = []
    for obs in (quality.observations(pilot) if attempts is None else attempts):
        symbol, cutoff = obs["symbol"], obs["cutoff"]
        raw = obs["records"]
        lending, wallets = raw["lending"], raw["wallets"]
        data = lending.get("data") or {}
        cases = data.get("cases") or []
        readings = wallets.get("data") or []
        history, replay, completed = _history(folder/symbol/"replay.json", symbol, cases)
        discovery = data.get("discovered")
        common = dict(symbol=symbol, window=(str(pilot.resolve()), symbol),
                      observed_at=lending.get("started") or obs["selection_cutoff"] or "",
                      discovered=discovery, raw_search_total=data.get("raw_search_total"),
                      search_audit=data.get("search_audit"),
                      discovery_status=quality.status(lending), replay_status=replay, completed_at_utc=completed)
        if not cases:
            records.append(dict(common, key=None))
            continue
        # Keep the archived acquisition count. The current study also checks freshness
        # at the declared decision time without changing the saved wallet evidence.
        eligible = [c for c in cases if _key(c) and c.get("case_id")]
        risks = [w for w in readings if w.get("case_id")] if quality.status(wallets) == "ok" else []
        usable = {w["case_id"] for w in entry.linked_wallets(eligible, risks)}
        deadline = cutoff is not None and not obs["legacy"]
        checked = timing.wallets_at_cutoff(risks, cutoff) if deadline else []
        current = {w["case_id"]: w for w in checked}
        timely = {w["case_id"] for w in entry.linked_wallets(eligible, checked)}
        def timely_receipt(name):
            record = raw[name]
            if not deadline or quality.at_deadline(record.get("ended"), cutoff) != "by_cutoff":
                return False
            return record.get("started") is None or quality.at_deadline(
                record["started"], timing.instant(record["ended"], "receipt")) == "by_cutoff"

        received = {k: timely_receipt(k) for k in ("lending", "wallets")}
        network, protocol, reserve = entry.ROUTES[symbol]
        for c in cases:
            cid, key = c.get("case_id"), _key(c)
            asset = c.get("asset_contract")
            if network != "solana" and isinstance(asset, str):
                asset = asset.lower()
            wrong_asset = (c.get("network"), c.get("protocol"), asset) != (network, protocol, reserve)
            if not key or wrong_asset:
                records.append(dict(common, key=None, unlinked="asset mismatch" if wrong_asset else "missing identity"))
                continue
            detail = history.get(cid, {})
            state = detail.get("state_status", "missing")
            linked_by_cutoff = (deadline and quality.status(lending) == "ok" and received["lending"]
                                and quality.at_deadline(c.get("event_time"), cutoff) == "by_cutoff"
                                and all(quality.at_deadline(c.get(k), cutoff) in ("unknown", "by_cutoff")
                                        for k in ("source_timestamp", "retrieval_time", "available_at")))
            current_at_cutoff = linked_by_cutoff and received["wallets"] and cid in timely
            replay_at_cutoff = linked_by_cutoff and quality.at_deadline(completed, cutoff) == "by_cutoff"
            exact_at_cutoff = replay_at_cutoff and state == "exact"
            records.append(dict(common, key=key, case_id=cid, event_time=c.get("event_time"), usable=cid in usable,
                                witness=detail.get("witness", "unrecorded"),
                                flow=detail.get("flow", "unavailable"),
                                state_status=state, failure_reason=detail.get("failure_reason") or
                                (None if detail else f"Replay {replay}"),
                                pair=detail.get("pair"), adjudicated=detail.get("adjudicated", False),
                                final=detail.get("final", False),
                                cutoff_status=current.get(cid, {}).get("cutoff_status", "missing") if deadline else None,
                                linked_by_cutoff=linked_by_cutoff if deadline else None,
                                replay_by_cutoff=replay_at_cutoff if deadline else None,
                                usable_by_cutoff=current_at_cutoff if deadline else None,
                                exact_by_cutoff=exact_at_cutoff if deadline else None))
    return records


def summary(rows):
    ordered = sorted(rows, key=lambda r: (r["observed_at"], r["window"], r["key"] or (), r["symbol"]))
    groups, recurring = defaultdict(list), defaultdict(set)
    windows, duplicates = {}, []
    for row in ordered:
        key = row["key"]
        windows[row["window"]] = row
        if key is None:
            continue
        recurring[key[:2]].add(row["window"][0])
        if groups[key]:
            duplicates.append({"key": key, "window": [Path(row["window"][0]).name, row["symbol"]]})
        groups[key].append(row)

    # A distinct case can have a usable reading on one date and an exact history
    # on another. Only count joint coverage when both exist on a single attempt.
    def count(predicate):
        return sum(any(predicate(row) for row in attempts) for attempts in groups.values())

    def exact(row):
        return row["state_status"] == "exact"

    def total(field):
        values = [row.get(field) for row in windows.values()]
        return sum(values) if values and None not in values else None

    linked = len(groups)
    counts = dict(usable=count(lambda r: r["usable"]), exact=count(exact),
                  usable_exact=count(lambda r: r["usable"] and exact(r)),
                  finalized_exact=count(lambda r: exact(r) and r["final"]),
                  adjudicated=count(lambda r: exact(r) and r["adjudicated"]))
    # Select a pair before adjudication and without regard to agreement or final label.
    pairs = []
    for attempts in groups.values():
        first = next((r["pair"] for r in attempts if exact(r) and r["pair"]), None)
        if first:
            pairs.append(first)
    counts["independently_double_labeled"] = len(pairs)
    cutoff_keys = {r["key"] for r in rows if r["key"] and r.get("usable_by_cutoff") is not None}
    def has_ledger(r):
        return r.get("flow") in ("account_transfers", "no_direct_transfers", "vault_only")

    transfers = dict(by_record=dict(Counter(r.get("flow", "unavailable") for r in rows if r["key"])),
                     distinct_with_ledger=count(has_ledger), cutoff_denominator=len(cutoff_keys),
                     distinct_by_cutoff=count(lambda r: has_ledger(r) and r.get("replay_by_cutoff")))
    timely = dict(denominator=len(cutoff_keys),
                  linked=count(lambda r: r.get("linked_by_cutoff")),
                  usable=count(lambda r: r.get("usable_by_cutoff")),
                  exact=count(lambda r: r.get("exact_by_cutoff")),
                  usable_exact=count(lambda r: r.get("usable_by_cutoff") and r.get("exact_by_cutoff")))
    observed = sorted(r["observed_at"] for r in ordered if r.get("observed_at"))
    dates = sorted(r["event_time"] for r in ordered if r["key"] and r.get("event_time"))
    return {
        "attempts": len(windows), "discovered": total("discovered"),
        "known_adapter_candidates": sum(r.get("discovered") or 0 for r in windows.values()),
        "missing_adapter_totals": sum(r.get("discovered") is None for r in windows.values()),
        "discovery_scope": "Adapter candidates after adapter filtering, before entry selection",
        "raw_search_total": total("raw_search_total"),
        "bounded_searches": [dict(window=Path(r["window"][0]).name, asset=r["symbol"],
                                  observed_at=r["observed_at"], search=r["search_audit"])
                             for r in windows.values() if r.get("search_audit") is not None],
        "missing_search_totals": sum(r.get("raw_search_total") is None for r in windows.values()),
        "discovery_status": dict(Counter(r.get("discovery_status", "unknown") for r in windows.values())),
        "replay_status": dict(Counter(r.get("replay_status", "unknown") for r in windows.values())),
        "unlinked": dict(Counter(r["unlinked"] for r in rows if r.get("unlinked"))),
        "linked": linked, **counts, "case_denominator": linked, "by_cutoff": timely,
        "coverage": {k: v / linked if linked else None for k, v in counts.items()},
        "source_rows": linked + len(duplicates), "duplicate_cases": duplicates,
        "balance_checks_by_record": dict(Counter(r.get("witness", "unrecorded") for r in rows if r["key"])),
        "transfer_evidence": transfers,
        "recurring_accounts": [list(k) for k, v in sorted(recurring.items()) if len(v) > 1],
        "observation_range": [observed[0], observed[-1]] if observed else [],
        "event_range": [dates[0], dates[-1]] if dates else [],
        "state_failure_reasons": dict(Counter(r["failure_reason"] for r in rows if r.get("failure_reason"))),
        **agreement(pairs)}


def report(windows, out, *, question="rq2", attempts=None):
    if question not in ("rq1", "rq2"):
        raise ValueError("Unknown question")
    if len({Path(pilot).resolve() for pilot, _ in windows}) != len(windows):
        raise ValueError("Duplicate observation directory")
    if attempts is not None and len(attempts) != len(windows):
        raise ValueError("Missing observation window")
    rows = [r for i, (pilot, root) in enumerate(windows)
            for r in collect(Path(pilot), Path(root), attempts=None if attempts is None else attempts[i])]
    groups = {s: summary([r for r in rows if r["symbol"] == s]) for s in sorted(entry.ROUTES)}
    groups["Overall"] = summary(rows)
    immutable(out / f"{question}.json", canonical({"schema_version": SCHEMA, "results": groups})+"\n")
    lines = [f"# {question.upper()} historical review", "",
             "Coverage uses distinct network, account and transaction identifiers across all linked observations. "
             "Usable and exact are independent acquisition counts. The Both column counts cases with a usable reading and an exact replay on the same attempt. "
             "The acquisition counts include later reconstructions. The deadline counts in the JSON cover declared windows only. "
             "When available, bounded_searches lists archive matches, pool logs or vault signatures separately by asset. "
             "These counts use different units and cannot be pooled. "
             "Agreement uses the earliest available pair of initial reviews of each exact case.", "",
             "| Asset | Attempts | Unknown search totals | Linked | Usable | Exact | Both | Paired | Adjudicated | Finalized | Agreement | κ | α |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    keys = ("attempts", "missing_search_totals", "linked", "usable", "exact", "usable_exact",
            "paired_label_count", "adjudicated", "finalized_exact", "initial_exact_agreement_rate",
            "cohens_kappa", "krippendorff_alpha_nominal")
    for symbol, result in groups.items():
        lines.append("| " + " | ".join([symbol, *(str(result[k]) for k in keys)]) + " |")
    lines.extend(["", "## Balance checks by linked record", "",
                  "These counts include repeated attempts. Legacy receipts retain balance deltas but lack the "
                  "movement list needed to recheck every link. A different address provides evidence of transaction "
                  "order only. A Solana vault match covers the entire transaction and cannot establish account value.", "",
                  "| Asset | Balance check | Records |", "|---|---|---:|"])
    for symbol, result in groups.items():
        for scope, count in sorted(result["balance_checks_by_record"].items()):
            lines.append(f"| {symbol} | {scope.replace('_', ' ')} | {count} |")
    lines.extend(["", "## Transfer evidence", "",
                  "The four evidence categories count linked records, including repeated attempts. "
                  "The final two columns count distinct cases with a validated ledger, including receipts "
                  "without a direct transfer. A missing ledger leaves the transfer amount unknown. "
                  "Only declared deadlines enter the cutoff denominator. Vault observations cover a whole transaction.", "",
                  "| Asset | Account transfers | No direct transfer | Vault only | No ledger | Cases with ledger | By cutoff |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for symbol, result in groups.items():
        transfer = result["transfer_evidence"]
        counts = Counter(transfer["by_record"])
        deadline = (f"{transfer['distinct_by_cutoff']} / {transfer['cutoff_denominator']}"
                    if transfer["cutoff_denominator"] else "Undeclared")
        lines.append(f"| {symbol} | {counts['account_transfers']} | {counts['no_direct_transfers']} | "
                     f"{counts['vault_only']} | {counts['no_flow_ledger'] + counts['unavailable']} | "
                     f"{transfer['distinct_with_ledger']} / {result['linked']} | {deadline} |")
    for symbol, result in groups.items():
        lines.extend(["", f"## {symbol}", "",
                      f"{result['linked']} distinct cases from {result['source_rows']} linked records. "
                      f"{result['known_adapter_candidates']} adapter candidates were recorded. "
                      f"{result['missing_adapter_totals']} attempts lack adapter counts."])
        if result["undefined_reason"]:
            lines.append(f"Agreement coefficients are undefined ({result['undefined_reason']}).")
        matrix = result["confusion_matrix"]
        labels = sorted(matrix)
        lines.extend(["", "| Reviewer A / Reviewer B | " + " | ".join(labels) + " |",
                      "|---|" + "---:|" * len(labels)])
        for label in labels:
            lines.append("| " + label + " | " + " | ".join(str(matrix[label][k]) for k in labels) + " |")
    immutable(out / f"{question}.md", "\n".join(lines)+"\n")
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--window", nargs=2, action="append", required=True, metavar=("PILOT", "REPLAYS"))
    p.add_argument("--question", choices=["rq1", "rq2"], default="rq1")
    args = p.parse_args()
    report(args.window, args.out, question=args.question)
