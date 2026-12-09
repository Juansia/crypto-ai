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
    labels = sorted(STAGE_C_CODEBOOK)
    matrix = {a: {b: 0 for b in labels} for a in labels}
    a_counts, b_counts = Counter(), Counter()
    for a, b in pairs:
        matrix[a][b] += 1
        a_counts[a] += 1
        b_counts[b] += 1
    n = len(pairs)
    hits = sum(matrix[a][a] for a in labels)
    expected = sum(a_counts[a] * b_counts[a] for a in labels)
    reason = "No paired initial labels" if n == 0 else "Expected agreement is 1" if expected == n*n else None
    return {"paired_label_count": n, "initial_exact_agreement_rate": hits / n if n else "undefined",
            "confusion_matrix": matrix, "cohens_kappa": "undefined" if reason else (hits*n - expected)/(n*n - expected),
            "undefined_reason": reason}


def collect(pilot, folder):
    records = []
    for report in sorted(folder.glob("*/replay.json")):
        r = load(report)
        sym, cohort = r["asset"], r["trace_cohort"]
        state = entry.saved_inputs(sym, cohort)
        db = entry.round_path(sym, cohort)
        ev = annotation.evaluation(*state, path=db)
        decisions = {}
        if ev["initial_labels"]:
            decisions = {c["id"]: c["decision"] for c in annotation.adjudicator_view(*state, path=db)["cases"]}
        base = pilot / "observations" / sym
        lending = load(base / "lending.json")
        wallets = {w["case_id"]: w for w in load(base / "wallets.json").get("data", [])}
        original = {c["case_id"] for c in lending["data"]["cases"]}
        if original != {c["case_id"] for c in state[2]["cases"]}:
            raise ValueError("Window and replay case IDs differ")
        for c in state[2]["cases"]:
            cid = c["case_id"]
            pair = tuple(ev["initial_labels"][k][cid] for k in ("A","B")) if ev["initial_labels"] else None
            w = wallets.get(cid, {})
            records.append({"symbol": sym, "event_time": c["event_time"], "observed_at": lending["started"],
                "window": (lending["started"], cohort), "discovered": lending["data"].get("discovered"),
                "key": (c["network"], c["account"], c["tx_hash"]), "usable": w.get("usable") is True and w.get("account") == c["account"],
                "state_status": c["provenance"]["state_status"], "failure_reason": c["provenance"]["failure_reason"],
                "pair": pair, "adjudicated": bool(decisions.get(cid)), "final": cid in ev["labels"] or
                bool(pair and (pair[0] == pair[1] or decisions.get(cid)))})
    return records


def summary(rows):
    ordered = sorted(rows, key=lambda r: (r["observed_at"], r["window"], r["key"], r["symbol"]))
    unique, windows = {}, {}
    recurring = defaultdict(set)
    duplicates = []
    for r in ordered:
        windows[r["window"]] = r["discovered"]
        recurring[r["key"][:2]].add(r["window"][0])
        if r["key"] in unique:
            duplicates.append({"key": r["key"], "window": r["window"]})
        else:
            unique[r["key"]] = r
    data = list(unique.values())
    usable = [r for r in data if r["usable"]]
    exact = [r for r in usable if r["state_status"] == "exact"]
    pairs = [r["pair"] for r in data if r["pair"]]
    dates = sorted(r["event_time"] for r in data)
    observed = sorted(r["observed_at"] for r in ordered)
    return {"discovered": sum(windows.values()) if windows and all(v is not None for v in windows.values()) else None,
            "discovery_scope": "adapter candidates before selection; unknown for legacy windows",
            "linked": len(data), "usable": len(usable), "exact": len(exact),
            "independently_double_labeled": sum(bool(r["pair"]) for r in exact),
            "adjudicated": sum(r["adjudicated"] for r in exact), "finalized_exact": sum(r["final"] for r in exact),
            "case_denominator": len(data), "source_rows": len(rows), "duplicate_cases": duplicates,
            "recurring_accounts": [list(k) for k,v in sorted(recurring.items()) if len(v)>1],
            "observation_range": [observed[0], observed[-1]] if observed else [],
            "event_range": [dates[0], dates[-1]] if dates else [],
            "state_failure_reasons": dict(Counter(r["failure_reason"] for r in data if r["failure_reason"])),
            **agreement(pairs)}


def report(windows, out):
    rows = [r for pilot, root in windows for r in collect(Path(pilot), Path(root))]
    groups = {s: summary([r for r in rows if r["symbol"] == s]) for s in sorted(entry.ROUTES)}
    groups["Overall"] = summary(rows)
    immutable(out / "rq2.json", canonical({"schema_version": SCHEMA, "results": groups})+"\n")
    lines = ["# RQ2 historical review", "", "Counts after linkage use distinct network, account and transaction keys. Usable means a linked, usable Stage B reading. Adjudicated counts resolved disagreements. Agreement uses initial paired labels before adjudication.", "",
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
    immutable(out / "rq2.md", "\n".join(lines)+"\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--window", nargs=2, action="append", required=True, metavar=("PILOT", "REPLAYS"))
    args = p.parse_args()
    report(args.window, args.out)
