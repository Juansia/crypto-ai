"""RQ2 case attrition and independent agreement across frozen observation windows."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from app import entry
from app.stage_c_evidence import SCHEMA, canonical, immutable
from experiments import annotation
from experiments.intent_study import STAGE_C_CODEBOOK
from experiments.stage_c_policy_replay import load


def agreement(pairs):
    return annotation.agreement(pairs, STAGE_C_CODEBOOK)


def collect(pilot, folder):
    records = []
    window_id = str(pilot.resolve())
    for report in sorted(folder.glob("*/replay.json")):
        r = load(report)
        sym, cohort = r["asset"], r["trace_cohort"]
        state = entry.saved_inputs(sym, cohort)
        db = entry.round_path(sym, cohort)
        ev = annotation.evaluation(*state, path=db)
        decisions = {}
        initial = ev["initial_labels"] or {}
        if initial and all(set(initial.get(role, {})) == {case["id"] for case in state[0]} for role in annotation.REVIEWERS):
            decisions = {c["id"]: c["decision"] for c in annotation.adjudicator_view(*state, path=db)["cases"]}
        base = pilot / "observations" / sym
        lending = load(base / "lending.json")
        wallets = {w["case_id"]: w for w in load(base / "wallets.json").get("data", [])}
        original = {c["case_id"] for c in lending["data"]["cases"]}
        if original != {c["case_id"] for c in state[2]["cases"]}:
            raise ValueError("Window and replay case IDs differ")
        window = (window_id, sym)
        if not original:
            records.append(dict(symbol=sym, observed_at=lending["started"], window=window,
                                discovered=lending["data"].get("discovered"), key=None))
        for c in state[2]["cases"]:
            cid = c["case_id"]
            pair = tuple(initial.get(k, {}).get(cid) for k in annotation.REVIEWERS)
            normalize = str.lower if c["network"] in ("ethereum", "hyperevm") else str
            w = wallets.get(cid, {})
            records.append({"symbol": sym, "event_time": c["event_time"], "observed_at": lending["started"],
                "window": window, "discovered": lending["data"].get("discovered"),
                "key": (c["network"], normalize(c["account"]), normalize(c["tx_hash"])), "usable": w.get("usable") is True and normalize(w.get("account") or "") == normalize(c["account"]),
                "state_status": c["provenance"]["state_status"], "failure_reason": c["provenance"]["failure_reason"],
                "pair": pair if all(pair) else None, "adjudicated": bool(decisions.get(cid)), "final": ev["status"] == "READY" and cid in ev["labels"]})
    # Empty observations have no frozen cohort and thus no replay file.
    seen = {r["symbol"] for r in records}
    for path in sorted((pilot / "observations").glob("*/lending.json")):
        sym = path.parent.name
        if sym in seen:
            continue
        lending = load(path)
        data = lending.get("data") or {}
        if data.get("cases") == []:
            records.append(dict(symbol=sym, observed_at=lending["started"], window=(window_id, sym),
                                discovered=data.get("discovered"), key=None))
    return records


def summary(rows):
    ordered = sorted(rows, key=lambda r: (r["observed_at"], r["window"], r["key"] or (), r["symbol"]))
    unique, windows = {}, {}
    recurring = defaultdict(set)
    duplicates = []
    def rank(row):
        exact = row["state_status"] == "exact"
        return (exact and row["usable"], exact, row["final"], bool(row["pair"]), row["usable"])

    for r in ordered:
        windows[r["window"]] = r["discovered"]
        if r["key"] is None:
            continue
        recurring[r["key"][:2]].add(r["window"][0])
        if r["key"] in unique:
            if rank(r) > rank(unique[r["key"]]):
                unique[r["key"]], r = r, unique[r["key"]]
            duplicates.append({"key": r["key"], "window": [Path(r["window"][0]).name, *r["window"][1:]]})
        else:
            unique[r["key"]] = r
    data = list(unique.values())
    usable = [r for r in data if r["usable"]]
    exact = [r for r in usable if r["state_status"] == "exact"]
    pairs = [r["pair"] for r in exact if r["pair"]]
    dates = sorted(r["event_time"] for r in data)
    observed = sorted(r["observed_at"] for r in ordered)
    return {"discovered": sum(windows.values()) if windows and all(v is not None for v in windows.values()) else None,
            "discovery_scope": "adapter candidates before selection; unknown for legacy windows",
            "linked": len(data), "usable": len(usable), "exact": len(exact),
            "independently_double_labeled": sum(bool(r["pair"]) for r in exact),
            "adjudicated": sum(r["adjudicated"] for r in exact), "finalized_exact": sum(r["final"] for r in exact),
            "case_denominator": len(data), "source_rows": len(data) + len(duplicates), "duplicate_cases": duplicates,
            "recurring_accounts": [list(k) for k,v in sorted(recurring.items()) if len(v)>1],
            "observation_range": [observed[0], observed[-1]] if observed else [],
            "event_range": [dates[0], dates[-1]] if dates else [],
            "state_failure_reasons": dict(Counter(r["failure_reason"] for r in data if r["failure_reason"])),
            **agreement(pairs)}


def report(windows, out, *, question="rq2"):
    rows = [r for pilot, root in windows for r in collect(Path(pilot), Path(root))]
    groups = {s: summary([r for r in rows if r["symbol"] == s]) for s in sorted(entry.ROUTES)}
    groups["Overall"] = summary(rows)
    if question not in ("rq1", "rq2"):
        raise ValueError("Unknown question")
    immutable(out / f"{question}.json", canonical({"schema_version": SCHEMA, "results": groups})+"\n")
    lines = [f"# {question.upper()} historical review", "", "Counts after linkage use distinct network, account and transaction keys. Usable means a linked, usable Stage B reading. Adjudicated counts resolved disagreements. Agreement uses initial paired labels for usable exact cases before adjudication.", "",
             "| Asset | Discovered | Linked | Usable | Exact | Double labeled among exact | Adjudicated | Finalized exact | Initial pairs | Agreement | κ | Observation range (UTC) |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for symbol, result in groups.items():
        keys = ("discovered","linked","usable","exact","independently_double_labeled","adjudicated","finalized_exact",
                "paired_label_count","initial_exact_agreement_rate","cohens_kappa")
        lines.append("| " + " | ".join([symbol, *[str(result[k]) if result[k] is not None else "unrecorded" for k in keys],
                                      " to ".join(result["observation_range"])]) + " |")
    for symbol, result in groups.items():
        lines.extend(["", f"## {symbol}", "", f"Historical event dates: {' to '.join(result['event_range'])}. "
                      f"Unique linked cases: {result['case_denominator']} of {result['source_rows']} rows."])
        if result["undefined_reason"]:
            lines.append(f"Agreement statistic: {result['undefined_reason']}.")
        matrix = result["confusion_matrix"]
        labels = sorted(matrix)
        lines.extend(["", "| Reviewer A / Reviewer B | " + " | ".join(labels) + " |",
                      "|---|" + "---:|" * len(labels)])
        for label in labels:
            lines.append("| " + label + " | " + " | ".join(str(matrix[label][k]) for k in labels) + " |")
    immutable(out / f"{question}.md", "\n".join(lines)+"\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--window", nargs=2, action="append", required=True, metavar=("PILOT", "REPLAYS"))
    args = p.parse_args()
    report(args.window, args.out)
