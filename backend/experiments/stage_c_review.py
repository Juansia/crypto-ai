"""Exchange independent labels against the same SQLite round used by the dashboard."""
import argparse
import json
from pathlib import Path
from xml.etree import ElementTree as ET

from app import entry
from app.stage_a_artifacts import write as replace_status
from app.stage_c_evidence import BOOK, SCHEMA, canonical, digest, immutable
from experiments import annotation


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, obj):
    immutable(path, canonical(obj) + "\n")


def inputs(folder):
    manifest = load(folder / "manifest.json")
    symbol, cohort = manifest["symbol"], manifest["cohort"]
    state = entry.saved_inputs(symbol, cohort)
    check = {c["id"]: digest(c["entry_case"]) for c in state[0]}
    if manifest["packets"] != check or manifest["codebook_version"] != BOOK:
        raise ValueError("Manifest or round fingerprint mismatch")
    return manifest, state, entry.round_path(symbol, cohort)


def export(symbol, cohort, folder, timestamp):
    frozen, classes, source = entry.saved_inputs(symbol, cohort)
    if "DISTRESS_LIQUIDATION" not in classes:
        raise ValueError("Replay the cohort under the risk codebook first")
    tasks, hashes = [], {}
    for case in sorted(frozen, key=lambda item: item["id"]):
        p = case["entry_case"]
        h = digest(p)
        hashes[p["id"]] = h
        write(folder / "packets" / (h + ".json"), p)
        tasks.append({"data": {"case_id": p["id"], "packet_hash": h, "cohort": cohort,
                               "evidence": json.dumps(p, ensure_ascii=False, sort_keys=True, indent=2)}})
    write(folder / "tasks.json", tasks)
    write(folder / "argilla.json", {
        "guidelines": "\n\n".join(f"{key} — {source['codebook'][key]}" for key in classes)
                      + "\n\nFor distress, enter one exact ID from distress_citations. For UNRESOLVED_RISK, describe the supporting evidence in reason.",
        "labels": list(classes),
        "records": [{"id": task["data"]["packet_hash"], "fields": task["data"]} for task in tasks],
    })
    view = ET.Element("View")
    ET.SubElement(view, "Text", name="packet", value="$evidence")
    choices = ET.SubElement(view, "Choices", name="intent", toName="packet", choice="single", required="true")
    for key in classes:
        ET.SubElement(choices, "Choice", value=key)
        ET.SubElement(view, "Header", value=f"{key}: {source['codebook'][key]}")
    ET.SubElement(view, "Header", value="For distress, enter one exact ID from distress_citations. For UNRESOLVED_RISK, describe the supporting evidence in reason.")
    ET.SubElement(view, "TextArea", name="evidence_citation", toName="packet", rows="1")
    ET.SubElement(view, "TextArea", name="reason", toName="packet", rows="3", required="true")
    immutable(folder / "label_config.xml", ET.tostring(view, encoding="unicode"))
    write(folder / "manifest.json", {"schema_version": SCHEMA, "codebook_version": BOOK, "symbol": symbol,
                                      "cohort": cohort, "observed_at": entry.timestamp(timestamp).isoformat(), "packets": hashes})


def prepare_review(pilot, out):
    """Prepare full rounds containing at least one exact case without changing the archived pilot."""
    manifests = sorted(pilot.glob("*/review/manifest.json"))
    if not manifests:
        raise ValueError("No archived cohort manifests found")
    cohorts = []
    for path in manifests:
        manifest, (cases, _, _), _ = inputs(path.parent)
        symbol = manifest["symbol"]
        if symbol != path.parent.parent.name:
            raise ValueError("Archive directory and manifest symbol differ")
        exact = sum(case["entry_case"]["provenance"]["state_status"] == "exact" for case in cases)
        # Imports require a submission for the entire frozen round.
        prepared = len(cases) if exact else 0
        if prepared:
            export(symbol, manifest["cohort"], out / symbol, manifest["observed_at"])
        cohorts.append({"symbol": symbol, "cohort": manifest["cohort"], "linked": len(cases),
                        "exact": exact, "prepared": prepared, "deferred": len(cases) - prepared})
    totals = {key: sum(row[key] for row in cohorts) for key in ("linked", "exact", "prepared", "deferred")}
    write(out / "review_index.json", {"cohorts": cohorts, "totals": totals})
    return totals


def argilla_reviews(records, identity):
    if not identity or identity in ("None", "null"):
        raise ValueError("Supply an Argilla reviewer ID")
    rows = []
    for record in records:
        fields = record["fields"]
        packet = json.loads(fields["evidence"])
        if digest(packet) != fields["packet_hash"] or packet["id"] != fields["case_id"]:
            raise ValueError("Edited Argilla evidence")
        answers = {}
        for response in record["responses"]:
            if str(response["user_id"]) != identity or response["status"] != "submitted":
                continue
            name = response["question_name"]
            if name in answers or not isinstance(response["value"], str):
                raise ValueError("Duplicate or invalid Argilla response")
            answers[name] = response["value"]
        if not answers.get("intent"):
            raise ValueError("Every case needs a submitted intent from this reviewer")
        rows.append({**fields, "label": answers["intent"], "evidence": answers.get("reason", ""),
                     "evidence_citation": answers.get("evidence_citation", "")})
    return rows


def normalize(label):
    if not isinstance(label, str):
        raise ValueError("Expected a single review label")
    label = label.strip().upper()
    return "INSUFFICIENT" if label == "INSUFFICIENT_EVIDENCE" else label


def import_file(folder, role, path, argilla_user=None):
    manifest, state, db = inputs(folder)
    raw = load(path)
    if argilla_user is not None:
        identity = argilla_user.strip()
        rows = argilla_reviews(raw["argilla_records"], identity)
    elif isinstance(raw, list):
        rows, people = [], set()
        for task in raw:
            annotations = [a for a in task["annotations"] if not a.get("was_cancelled")]
            if len(annotations) != 1:
                raise ValueError("Expected one completed independent annotation per task")
            a = annotations[0]
            person = a["completed_by"]
            if isinstance(person, dict):
                person = person.get("email") or person.get("id")
            if not isinstance(person, (str, int)) or isinstance(person, bool) or not str(person).strip():
                raise ValueError("Missing Label Studio identity")
            people.add(str(person))
            values = {}
            for item in a.get("result", []):
                name = item.get("from_name")
                if name in values or not isinstance(item.get("value"), dict):
                    raise ValueError("Duplicate or invalid Label Studio response")
                values[name] = item["value"]
            choices = values.get("intent", {}).get("choices")
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError("Expected exactly one Label Studio intent")
            label = choices[0]
            data = task["data"]
            if digest(json.loads(data["evidence"])) != data["packet_hash"]:
                raise ValueError("Edited Label Studio evidence")
            rows.append({**data, "label": label, "evidence": "\n".join(values.get("reason", {}).get("text", [])),
                         "evidence_citation": "\n".join(values.get("evidence_citation", {}).get("text", []))})
        if len(people) != 1:
            raise ValueError("One reviewer identity per export required")
        identity, = people
    else:
        identity, rows = raw["reviewer_id"], raw["cases"]
    reviews = {}
    for row in rows:
        cid = row["case_id"]
        if cid in reviews or manifest["packets"].get(cid) != row["packet_hash"] or row["cohort"] != manifest["cohort"]:
            raise ValueError("Duplicate, unknown or stale packet")
        label = normalize(row["label"])
        reason = row.get("evidence", "")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Describe the evidence for every review label")
        citation = row.get("evidence_citation")
        if citation is not None and not isinstance(citation, str):
            raise ValueError("Invalid evidence citation")
        reviews[cid] = {"label": label, "evidence": reason,
                        "evidence_citation": (citation or "").strip()}
    if not isinstance(identity, (str, int)) or isinstance(identity, bool) or not str(identity).strip():
        raise ValueError("Missing reviewer identity")
    annotation.import_submission(role, str(identity).strip(), reviews, *state, path=db)


def status(folder):
    manifest, state, db = inputs(folder)
    ev = annotation.evaluation(*state, path=db)
    pending, final, initial = [], {}, ev["initial_labels"] or {}
    if initial and all(set(initial.get(role, {})) == set(manifest["packets"]) for role in annotation.REVIEWERS):
        submitted = {
            role: {c["id"]: c for c in annotation.reviewer_view(role, *state, path=db)["cases"]}
            for role in annotation.REVIEWERS
        }
        for cid, label in initial["A"].items():
            if initial["B"][cid] == label:
                final[cid] = {"label": label, "resolution": "agreement", "packet_hash": manifest["packets"][cid],
                              "initial_reviews": {role: {k: submitted[role][cid].get(k) for k in
                                                  ("label", "evidence", "evidence_citation")} for role in submitted}}
        for c in annotation.adjudicator_view(*state, path=db)["cases"]:
            if c["decision"]:
                final[c["id"]] = {**c["decision"], "resolution": "adjudicated", "adjudication_reason": c["decision"]["reason"],
                                  "packet_hash": manifest["packets"][c["id"]], "initial_reviews": c["initial"]}
            else:
                pending.append({"case_id": c["id"], "packet_hash": manifest["packets"][c["id"]], "initial": c["initial"]})
    return ev, pending, final


def publish_status(folder, out):
    manifest, _, _ = inputs(folder)
    ev, queue, final = status(folder)
    head = {k: manifest[k] for k in ("cohort", "schema_version", "codebook_version", "observed_at")}
    head.update(status=ev["status"], round_id=ev["round_id"], fingerprint=ev["fingerprint"])
    replace_status(out / "adjudication_queue.json", {**head, "cases": queue})
    replace_status(out / "finalized_cases.json", {**head, "submitted": ev["submitted"], "cases": final})
    initial = ev["initial_labels"] or {}
    left, right = (initial.get(role, {}) for role in annotation.REVIEWERS)
    _, state, _ = inputs(folder)
    report = annotation.agreement([(left[k], right[k]) for k in left.keys() & right.keys()], state[1])
    replace_status(out / "agreement.json", {**head, "basis": "initial submissions", **report})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare-review", help="Prepare exact cohorts from an archived pilot")
    p.add_argument("pilot", type=Path)
    p.add_argument("out", type=Path)
    p = sub.add_parser("export")
    for key in ("symbol", "cohort", "observed_at"):
        p.add_argument(key)
    p.add_argument("folder", type=Path)
    for name in ("import", "adjudicate", "status"):
        p = sub.add_parser(name)
        p.add_argument("folder", type=Path)
        if name == "import":
            p.add_argument("role", choices=["A", "B"])
            p.add_argument("--argilla-user", help="Argilla user ID whose submitted responses to import")
        if name != "status":
            p.add_argument("file", type=Path)
        p.add_argument("out", type=Path)
    a = parser.parse_args(argv)
    if a.action == "prepare-review":
        print(json.dumps(prepare_review(a.pilot, a.out), sort_keys=True))
        return
    if a.action == "export":
        return export(a.symbol, a.cohort, a.folder, a.observed_at)
    if a.action == "import":
        import_file(a.folder, a.role, a.file, a.argilla_user)
    elif a.action == "adjudicate":
        doc = load(a.file)
        manifest, state, db = inputs(a.folder)
        if doc["cohort"] != manifest["cohort"]:
            raise ValueError("Wrong cohort for adjudication")
        round_id = annotation.evaluation(*state, path=db)["round_id"]
        ids = [c["case_id"] for c in doc["cases"]]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate adjudication case")
        for c in doc["cases"]:
            if c["case_id"] not in manifest["packets"] or c["packet_hash"] != manifest["packets"][c["case_id"]]:
                raise ValueError("Stale adjudication")
            for field in ("adjudication_reason", "adjudicator"):
                if not isinstance(c.get(field), str) or not c[field].strip():
                    raise ValueError(f"Missing {field} for {c['case_id']}")
            c["label"] = normalize(c.get("label"))
            if c["label"] not in state[1]:
                raise ValueError("Invalid adjudication label")
        for c in doc["cases"]:
            annotation.adjudicate(round_id, c["case_id"], c["label"], c["adjudication_reason"],
                                  c["adjudicator"], *state, path=db, evidence_citation=c.get("evidence_citation"))
    publish_status(a.folder, a.out)


if __name__ == "__main__":
    main()
