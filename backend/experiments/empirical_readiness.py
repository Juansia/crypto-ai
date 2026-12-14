"""Offline readiness audit, blinded human review and independent replay scoring."""
import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

from app import entry
from app.stage_a_artifacts import digest
from app.stage_c_evidence import immutable, canonical
from . import debate_risk_eval as debate, stage_c_report as report, stage_c_review as review
from . import stage_c_policy_replay as policy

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


def reason_codes(result):
    codes = []
    for reason in result["missing_requirements"]:
        if reason.startswith("Stage "):
            codes.append(reason.split()[1])
        elif reason.startswith("A valid stop"):
            codes.append("PLAN")
        else:
            raise ValueError("Unmapped missing requirement")
    if result["blocking_reasons"]:
        codes.append("VETO")
    return sorted(codes)


def analyst_kit(out):
    scores, grid = {}, {}
    for trace in sorted((BASE/"stage_c_v1").glob("*/replay.json")):
        asset = trace.parent.name
        path = out/"analyst"/(asset+".json")
        policy.export(OLD, trace, "risk_v4", path)
        packet = load(path)
        result = policy.sensitivity(packet)
        check = result["named_policies"]["risk_v4"]
        scores[asset] = {"packet_hash": digest(packet), "decision": check["decision"],
                         "score": check["score"], "reasons": reason_codes(check)}
        grid[asset] = result
    save(out/"coordinator"/"key.json", scores)
    save(out/"coordinator"/"sensitivity.json", grid)
    immutable(out/"analyst"/"responses.csv", "asset,decision,score,reasons\n"+"".join(f"{a},,,\n" for a in scores))
    immutable(out/"analyst"/"instructions.md", """# Independent paper-entry replay

Review only this folder. Use the frozen evidence in each JSON file. Do not refresh observations or consult the original decisions. Complete one CSV row per asset. Record ENTER or WAIT, a numeric score or WITHHELD, and all applicable reason categories separated by spaces. Leave the reasons cell empty if none apply.

* A means incomplete or invalid market inputs. Require four directional stances (macro, technical, onchain, sentiment), a manager verdict, positive entry, SMA20 and ATR14, and usable zone evidence.
* PLAN means the reference prices fail 0 < stop < entry < target.
* B means fewer than five distinct, matched and scorable wallet readings. A verified debt-free reading or a valid risk tier with consistent positive debt and health evidence qualifies. High risk is scorable at zero.
* C means fewer than five exact, independently reviewed transactions with matching provenance, a verified receipt delta, valid balances and the current codebook.
* VETO means at least one explicit blocker. Include Reduce or Reject, a high-risk tier, health below 1.1, a verified historical liquidation or liquidation-boundary breach, a final distress, unresolved-risk or insufficient label, or a completed score below 80. Missing verdict alone is A. Check all evidence even when a score is withheld.

Any of A, PLAN, B or C withholds the score. ENTER requires a completed score of at least 80 and no veto. Otherwise record WAIT. This exercise tests incomplete-input handling. For any fully scorable packet obtain the frozen version of the market and risk grading formulas from the coordinator before scoring.
""")


def score_analyst(out, responses):
    key = load(out/"coordinator"/"key.json")
    with responses.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) != len(key) or {r["asset"] for r in rows} != set(key):
        raise ValueError("Expected one row per asset")
    totals = Counter()
    for r in rows:
        asset = r["asset"]
        target = key[asset]
        if digest(load(out/"analyst"/(asset+".json"))) != target["packet_hash"]:
            raise ValueError("Analyst packet changed")
        action = r["decision"].strip().upper()
        value = r["score"].strip().upper()
        reasons = set(r["reasons"].upper().split())
        if action not in ("ENTER", "WAIT") or not reasons <= {"A","B","C","PLAN","VETO"}:
            raise ValueError("Invalid decision or reason")
        score = None if value == "WITHHELD" else float(value)
        if score is not None and not 0 <= score <= 100:
            raise ValueError("Invalid score")
        totals["decision"] += action == target["decision"]
        totals["reasons"] += reasons == set(target["reasons"])
        totals["withholding"] += (score is None) == (target["score"] is None)
        if target["score"] is not None:
            totals["numeric_n"] += 1
            totals["numeric"] += score == target["score"]
    return {"cases": len(rows), "matched": dict(totals), "numeric_n": totals["numeric_n"],
            "numeric_accuracy": totals["numeric"]/totals["numeric_n"] if totals["numeric_n"] else None}


FIELDS = ("market.price", "technical.1d.entry", "technical.1d.sma_20", "technical.1d.atr_14",
          "technical.4h.entry", "perp.funding_apr_pct")


def inspect_fields(snapshot):
    """Count presence and point-in-time provenance separately. Do not infer missing times."""
    cutoff = entry.timestamp(snapshot["as_of"])
    metadata = snapshot["stage_a"]["field_manifest"]
    states = {}
    for key in FIELDS:
        value = snapshot
        for part in key.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        field = metadata.get(key, {})
        status = {"present": value is not None, "unit": field.get("unit","unknown")}
        for name in ("source_timestamp", "retrieval_time"):
            stamp = field.get(name)
            status[name] = ("unknown" if stamp in (None,"","unknown") else
                            "by_cutoff" if entry.timestamp(stamp) <= cutoff else "future")
        states[key] = status
    return states


def audit(out):
    packet, _ = form_data()
    template = Path(__file__).with_name("review_form.html").read_text(encoding="utf-8")
    immutable(out/"independent-review.html", template.replace("/*DATA*/", canonical(packet).replace("<", "\\u003c")))
    analyst_kit(out)
    report.report(WINDOWS, out/"coordinator"/"evidence", question="rq1")
    rows = []
    for window, folder in WINDOWS:
        raw = report.collect(window, folder)
        for path in sorted((window/"observations").glob("*/snapshot.json")):
            symbol = path.parent.name
            snap = load(path)
            selected = [a for a in raw if a["symbol"] == symbol and a["key"]]
            cases = [a for a in selected if a["usable"]]
            trace = folder/symbol/"replay.json"
            rows.append(dict(window=window.name, asset=symbol, market=snap["status"],
                             linked=len(selected), usable=len(cases),
                             exact=sum(a["state_status"]=="exact" for a in selected),
                             usable_exact=sum(a["state_status"]=="exact" for a in cases),
                             replay_status="attempted" if trace.exists() else "no cohort",
                             time=snap.get("data",{}).get("as_of")))
    save(out/"coordinator"/"windows.json",rows)
    provenance = {}
    for root in ROUNDS:
        for path in sorted((root/"snapshots").glob("*.json")):
            snap = load(path)
            if digest(snap) != path.stem:
                raise ValueError("Snapshot hash mismatch")
            provenance[path.stem] = dict(symbol=snap["symbol"], cutoff=snap["as_of"], fields=inspect_fields(snap))
    save(out/"coordinator"/"field-audit.json", provenance)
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


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["audit", "split", "score"])
    ap.add_argument("output", type=Path)
    ap.add_argument("response", type=Path, nargs="?")
    args = ap.parse_args()
    if args.action == "audit":
        audit(args.output)
    elif args.action == "split":
        split_submission(args.response, args.output)
    else:
        print(json.dumps(score_analyst(args.output, args.response), indent=2))
