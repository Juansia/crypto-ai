"""Offline readiness audit, blinded human review and independent replay scoring."""
import argparse
import csv
import hashlib
import json
import tempfile
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app import entry
from app.stage_a_artifacts import digest
from app.stage_c_evidence import immutable, canonical
from . import debate_risk_eval as debate, stage_c_report as report, stage_c_review as review
from . import stage_c_policy_replay as policy
from . import analyst_replay, evidence_quality as quality

BASE = Path(__file__).resolve().parent/"results"
OLD = BASE/"five_coin_pilot_01"
NEW = [BASE/f"public_window_20261214_0{i}" for i in (1, 2)]
WINDOWS = [(OLD, BASE/"stage_c_v1")] + [(p, p/"replays") for p in NEW]
ROUNDS = [BASE/"debate_risk_pilot"] + [p/"verdict_round" for p in NEW]
load = policy.load


def save(path, value):
    immutable(path, canonical(value)+"\n")


def form_data():
    """Review verdicts before showing any individual lending evidence."""
    rows, destinations = [], {}
    for root in ROUNDS:
        packet = load(root/"review.json")
        for case in packet["cases"]:
            cid = case["id"]
            snapshot = load(root/"snapshots"/(cid+".json"))
            if digest(snapshot) != cid or debate.pipeline.llm_view(snapshot) != case["facts"]:
                raise ValueError("Verdict packet differs from its snapshot")
            facts = case["facts"]
            rows.append(dict(kind="verdict", title=f"{facts['symbol']} · {facts['as_of'][:10]} · Paper verdict",
                             key=cid, book=packet["codebook"], prompt=packet["question"], facts=facts))
            destinations[cid] = (root, cid)
    seen = set()
    for window, folder in WINDOWS:
        for path in sorted(folder.glob("*/review/manifest.json")):
            manifest, (cases, _, source), _ = review.inputs(path.parent)
            exact = [c for c in cases if c["entry_case"]["provenance"]["state_status"] == "exact"]
            if not exact:
                continue
            identities = {c["id"] for c in cases}
            if identities <= seen:
                continue
            if identities & seen:
                raise ValueError("Partial overlap requires a new sampling plan")
            seen.update(identities)
            for c in cases:
                key = manifest["packets"][c["id"]]
                rows.append(dict(kind="history", key=key, title=f"{manifest['symbol']} · Historical case",
                                 book=source["codebook"], facts=c["entry_case"],
                                 prompt="Classify the historical event. Expand a label to read its definition. "
                                        "Use INSUFFICIENT for ambiguous evidence. Cite a listed ID for distress."))
                destinations[key] = (path.parent, c["id"])
    if len(destinations) != len(rows):
        raise ValueError("Review ID collision")
    return {"rows": rows, "fingerprint": digest(rows)}, destinations


def split_submission(path, output):
    """Validate the entire response before writing import files. No round is changed."""
    doc = load(path)
    packet, destinations = form_data()
    person = doc.get("reviewer_id")
    if (doc.get("final") is not True or not isinstance(person, str) or not person.strip() or
            doc.get("fingerprint") != packet["fingerprint"] or set(doc["answers"]) != set(destinations)):
        raise ValueError("Expected an identified, complete final review of this frozen form")
    groups = {}
    for row in packet["rows"]:
        a = doc["answers"][row["key"]]
        label, reason = a.get("label"), a.get("reason")
        if label not in row["book"] or not isinstance(reason, str) or not reason.strip():
            raise ValueError("Missing decision or justification")
        root, cid = destinations[row["key"]]
        group = groups.setdefault(root, dict(reviewer_id=person.strip()))
        response = dict(label=label, evidence=reason.strip())
        if row["kind"] == "verdict":
            group.setdefault("reviews", {})[cid] = response
        else:
            citation = a.get("citation") if label == "DISTRESS_LIQUIDATION" else None
            if label == "DISTRESS_LIQUIDATION" and citation not in row["facts"]["distress_citations"]:
                raise ValueError("Invalid distress citation")
            group.setdefault("cases", []).append(dict(response, case_id=cid, evidence_citation=citation,
                packet_hash=row["key"], cohort=load(root/"manifest.json")["cohort"]))
    output.mkdir(parents=True, exist_ok=False)
    for root, data in groups.items():
        save(output/root.relative_to(BASE)/"submission.json", data)


def analyst_kit(out):
    """Apply the same coding and grade checks to the built-in historical audit."""
    grid = {}
    with tempfile.TemporaryDirectory() as workspace:
        packets = []
        for trace in sorted((BASE/"stage_c_v1").glob("*/replay.json")):
            asset = trace.parent.name
            path = Path(workspace)/(asset+".json")
            policy.export(OLD, trace, "risk_v4", path)
            packets.append(path)
            grid[asset] = policy.sensitivity(load(path))
        analyst_replay.make_kit(out, packets)
    save(out/"coordinator"/"sensitivity.json", grid)


def score_analyst(out, responses):
    key = load(out/"coordinator"/"key.json")
    if not key:
        raise ValueError("Expected a nonempty coordinator key")
    modern = "reference_source" in next(iter(key.values()))
    id_field = "case_id" if modern else "asset"
    expected = {id_field, "decision", "score", "reasons"}
    if modern:
        expected.add("analyst_id")
        analyst_replay.check_rules(out, key)
    with responses.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if len(reader.fieldnames or []) != len(expected) or set(reader.fieldnames) != expected:
            raise ValueError("Expected exactly the columns in the supplied template")
        rows = list(reader)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError("Malformed analyst response")
    if len(rows) != len(key) or {r[id_field] for r in rows} != set(key):
        raise ValueError("Expected one row per " + id_field)
    if modern:
        people = {r["analyst_id"].strip() for r in rows}
        if "" in people or len(people) != 1:
            raise ValueError("Expected one analyst ID throughout the submission")
    totals = Counter()
    withholding = Counter()
    for r in rows:
        case_id = r[id_field]
        target = key[case_id]
        path = out/"analyst"/(case_id+".json")
        if not path.is_file() or digest(load(path)) != target["packet_hash"]:
            raise ValueError("Analyst packet changed")
        action = r["decision"].strip().upper()
        value = r["score"].strip().upper()
        reasons = set(r["reasons"].upper().split())
        if action not in ("ENTER", "WAIT") or not reasons <= {"A","B","C","PLAN","VETO"}:
            raise ValueError("Invalid decision or reason")
        try:
            score = None if value == "WITHHELD" else Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("Expected a score or WITHHELD") from exc
        if score is not None and (not score.is_finite() or not 0 <= score <= 100):
            raise ValueError("Invalid score")
        totals["decision"] += action == target["decision"]
        totals["reasons"] += reasons == set(target["reasons"])
        totals["withholding"] += (score is None) == (target["score"] is None)
        if target["score"] is not None and score is not None:
            totals["numeric_n"] += 1
            totals["numeric"] += score == Decimal(str(target["score"]))
        elif target["score"] is None and score is None:
            withholding["both_withheld"] += 1
        elif score is None:
            withholding["analyst_only"] += 1
        else:
            withholding["reference_only"] += 1
    return {"cases": len(rows), "matched": dict(totals), "numeric_n": totals["numeric_n"],
            **({"analyst_id": next(iter(people)), "reference_source": next(iter(key.values()))["reference_source"]}
               if modern else {}),
            "withholding": {k: withholding[k] for k in ("both_withheld", "analyst_only", "reference_only")},
            "agreement": {k: totals[k]/len(rows) for k in ("decision", "reasons", "withholding")},
            "numeric_accuracy": totals["numeric"]/totals["numeric_n"] if totals["numeric_n"] else None}


FIELDS = quality.FIELDS


def inspect_fields(snapshot):
    """Inspect a fused verdict snapshot separately from its acquisition attempt."""
    return quality.inspect_fields(snapshot, cutoff=entry.timestamp(snapshot["as_of"]))


def audit_windows(out, windows, *, archived=None):
    """Report all planned assets, including unsuccessful downloads and missing replay files."""
    coordinator = out / "coordinator"
    attempts = [list(quality.observations(window)) for window, _ in windows]
    raw = report.report(windows, coordinator / "evidence", question="rq1", attempts=attempts)
    rows, provenance = [], {}
    for index, ((window, _), observations) in enumerate(zip(windows, attempts), 1):
        for obs in observations:
            symbol = obs["symbol"]
            if obs["legacy"]:
                # Original pilot eligibility used the last receipt, not today's declared cutoff.
                if archived and (window, symbol) in archived:
                    obs["eligibility"] = "eligible"
            elif obs["cutoff"] is not None:
                # Use the same checks as verdict preparation, even before any review is created.
                try:
                    debate._fuse(window / "observations" / symbol, obs["cutoff"], scheduled=obs["scheduled"])
                except (ValueError, TypeError, KeyError, IndexError) as exc:
                    obs.update(eligibility="excluded", exclusion=["eligibility", str(exc)])
                else:
                    obs.update(eligibility="eligible", exclusion=None)
            attempt_id = f"{index}:{window.name}:{symbol}"
            fields = quality.field_audit(obs)
            provenance[attempt_id] = dict(fields, window=window.name)
            selected = [a for a in raw if a["window"] == (str(window.resolve()), symbol)]
            info = selected[0]
            linked = [a for a in selected if a["key"]]
            rows.append(dict(
                attempt_id=attempt_id, window=window.name, asset=symbol,
                market=fields["capture"]["snapshot"]["status"], time=fields["market_as_of"],
                cutoff=fields["cutoff"], cutoff_basis=fields["cutoff_basis"],
                eligibility=fields["eligibility"], exclusion=fields["exclusion"],
                scheduled=fields["scheduled"], deadline_eligible=fields["deadline_eligible"],
                discovery_status=info["discovery_status"], discovered=info["discovered"],
                raw_search_total=info["raw_search_total"], replay_status=info["replay_status"],
                completed_at_utc=info["completed_at_utc"], linked=len(linked),
                usable=sum(a["usable"] for a in linked),
                exact=sum(a["state_status"] == "exact" for a in linked),
                usable_exact=sum(a["usable"] and a["state_status"] == "exact" for a in linked),
                records=[{k: v for k, v in a.items() if k not in ("window", "symbol", "pair")}
                         for a in selected if a["key"] or a.get("unlinked")]))
    save(coordinator / "windows.json", rows)
    save(coordinator / "field-audit.json", provenance)
    save(coordinator / "field-summary.json", quality.field_summary(list(provenance.values())))


def audit(out, windows=None):
    if windows is not None:
        return audit_windows(out, windows)
    packet, _ = form_data()
    template = Path(__file__).with_name("review_form.html").read_text(encoding="utf-8")
    analyst_kit(out)
    immutable(out/"independent-review.html", template.replace("/*DATA*/", canonical(packet).replace("<", "\\u003c")))
    provenance, archived = {}, set()
    for (window, _), root in zip(WINDOWS, ROUNDS):
        for path in sorted((root/"snapshots").glob("*.json")):
            snap = load(path)
            if digest(snap) != path.stem:
                raise ValueError("Snapshot hash mismatch")
            archived.add((window, snap["symbol"]))
            provenance[path.stem] = dict(symbol=snap["symbol"], cutoff=snap["as_of"], fields=inspect_fields(snap))
    save(out/"coordinator"/"verdict-field-audit.json", provenance)
    audit_windows(out, WINDOWS, archived=archived)
    runs = {}
    for root in ROUNDS:
        for path in sorted(root.glob("*/run.json")):
            result = debate.report(root, path.parent)
            runs[str(path.relative_to(BASE).as_posix())] = result
    save(out/"coordinator"/"runs.json",runs)
    sources = [p for directory in ("app","experiments") for p in (BASE.parents[1]/directory).rglob("*.py")
               if "results" not in p.parts]
    sources += [Path(__file__).with_name("review_form.html")]
    hashes = {p.relative_to(BASE.parents[1]).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}
    save(out/"coordinator"/"source-hashes.json", hashes)
    print("review_tasks", Counter(r["kind"] for r in packet["rows"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["audit", "split", "score", "kit"])
    ap.add_argument("output", type=Path)
    ap.add_argument("response", type=Path, nargs="?")
    ap.add_argument("--packet", type=Path, action="append", help="Frozen risk_v4 packet. Repeat for multiple cases.")
    ap.add_argument("--reference", type=Path, action="append", help="Saved stage_c_policy_replay run per packet, in order.")
    ap.add_argument("--window", type=Path, action="append", nargs=2, metavar=("WINDOW", "REPLAYS"),
                    help="Audit one raw acquisition window and its replay directory. Repeat for RQ1.")
    args = ap.parse_args(argv)
    if (args.action in ("score", "split")) != (args.response is not None):
        ap.error("Only split and score require a response file")
    if args.action != "kit" and (args.packet or args.reference):
        ap.error("--packet and --reference are only valid for kit")
    if args.action != "audit" and args.window:
        ap.error("--window is only valid for audit")
    if args.action == "audit":
        audit(args.output, args.window)
    elif args.action == "kit":
        if not args.packet:
            ap.error("kit requires at least one --packet")
        analyst_replay.make_kit(args.output, args.packet, args.reference)
    elif args.action == "split":
        split_submission(args.response, args.output)
    else:
        print(json.dumps(score_analyst(args.output, args.response), indent=2))


if __name__ == "__main__":
    main()
