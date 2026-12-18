"""Frozen evidence packets, independent submissions and adjudicated reference labels."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import unicodedata
from collections import Counter

import krippendorff


DB_PATH = Path(__file__).parent / "results" / "annotation_rounds.sqlite3"
REVIEWERS = ("A", "B")


class RoundConflict(ValueError):
    """The requested action is unavailable in the current round state."""


def _fingerprint(cases, classes, source):
    payload = {"cases": sorted(cases, key=lambda case: case["id"]), "classes": list(classes), "source": source}
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _database(path, write=False):
    path = Path(path or DB_PATH)
    if not path.exists() and not write:
        yield None
        return
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS rounds (id INTEGER PRIMARY KEY, payload TEXT NOT NULL, source TEXT NOT NULL)")
            yield db
    finally:
        db.close()


def _active(db):
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'rounds' AND type = 'table'").fetchone():
        return None
    row = db.execute("SELECT id, payload FROM rounds ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    round_id, payload = row
    return {"id": round_id, **json.loads(payload)}


def frozen_inputs(path):
    """Read the immutable evidence and codebook of the active round, without reviewer drafts."""
    with _database(path) as db:
        state = _active(db)
        if state is None:
            return None
        source, = db.execute("SELECT source FROM rounds WHERE id = ?", (state["id"],)).fetchone()
        return state["cases"], tuple(state["classes"]), json.loads(source)


def _save(db, state):
    record = {key: value for key, value in state.items() if key != "id"}
    db.execute("UPDATE rounds SET payload = ? WHERE id = ?", (json.dumps(record, ensure_ascii=False), state["id"]))


def _check_current(state, fingerprint, round_id=None):
    if state is None:
        raise RoundConflict("No annotation round has been created.")
    if (round_id is not None and state["id"] != round_id) or state["fingerprint"] != fingerprint:
        raise RoundConflict("The evidence or active round changed. Reload the page after starting a round for the current evidence.")


def _reviewer(reviewer):
    if reviewer not in REVIEWERS:
        raise KeyError(reviewer)


def _identity(value):
    if not isinstance(value, str):
        raise ValueError("Reviewer identity required")
    value = " ".join(unicodedata.normalize("NFKC", value).split())
    if not value or any(unicodedata.category(c) == "Cf" for c in value):
        raise ValueError("Reviewer identity required")
    return value


def _require_reason(value):
    if not isinstance(value, str) or not any(c.isalnum() for c in value):
        raise ValueError("A reason describing the evidence is required for each label.")


def _check_person(state, reviewer, identity):
    identity = _identity(identity)
    ids = state.get("reviewer_ids", {})
    for role, value in ids.items():
        if role != reviewer and _identity(value).casefold() == identity.casefold():
            raise ValueError("Submissions require different reviewer identities")
    return identity


def _check_independence(state):
    ids = state.get("reviewer_ids", {})
    expected = {case["id"] for case in state["cases"]}
    for role in REVIEWERS:
        _check_person(state, role, ids.get(role))
        if set(state["labels"][role]) != expected:
            raise ValueError("Expected exactly one label per frozen case")
        for key, row in state["labels"][role].items():
            _class(state, row.get("label"))
            _require_reason(row.get("evidence"))
            _validate_citation(state, key, row["label"], row.get("evidence_citation"))
    disagreements = set(_disagreements(state))
    for key, decision in state["adjudications"].items():
        if key not in disagreements:
            raise ValueError("Only a disagreement may be adjudicated.")
        _class(state, decision.get("label"))
        _check_person(state, None, decision.get("adjudicator"))
        _require_reason(decision.get("reason"))
        _validate_citation(state, key, decision["label"], decision.get("evidence_citation"))


def _class(state, label, clear=False):
    if label not in state["classes"] and not (clear and label == ""):
        raise ValueError("Unknown label.")


def _case(state, case_id):
    if not any(case["id"] == case_id for case in state["cases"]):
        raise KeyError(case_id)


def _disagreements(state):
    first, second = (state["labels"][reviewer] for reviewer in REVIEWERS)
    return [case["id"] for case in state["cases"] if first[case["id"]]["label"] != second[case["id"]]["label"]]


def create_round(cases, classes, source=None, *, path=None):
    """Freeze a new evidence version without importing earlier drafts or replacing an older round."""
    case_ids = {case["id"] for case in cases}
    if not cases or len(case_ids) != len(cases) or "" in case_ids:
        raise ValueError("A round needs at least one case, with unique non-empty IDs.")
    if not classes or len(set(classes)) != len(classes) or "" in classes:
        raise ValueError("A round needs unique non-empty labels.")
    if any("label" in case or "evidence" in case for case in cases):
        raise ValueError("Round packets must contain evidence without any initial labels or reviewer reasons.")
    fingerprint = _fingerprint(cases, classes, source)
    with _database(path, write=True) as db:
        active = _active(db)
        if active and active["fingerprint"] == fingerprint:
            return {"round_id": active["id"], "cases": len(cases), "created": False}
        state = {"fingerprint": fingerprint, "created_at": _timestamp(), "cases": cases, "classes": list(classes),
                 "codebook": source.get("codebook", {}) if isinstance(source, dict) else {},
                 "labels": {reviewer: {} for reviewer in REVIEWERS}, "submitted": {}, "adjudications": {}}
        cursor = db.execute("INSERT INTO rounds (payload, source) VALUES (?, ?)",
                            (json.dumps(state, ensure_ascii=False), json.dumps(source, ensure_ascii=False)))
        return {"round_id": cursor.lastrowid, "cases": len(cases), "created": True}


def reviewer_view(reviewer, cases, classes, source=None, *, path=None):
    """Return only the requested user's drafts or frozen submission."""
    _reviewer(reviewer)
    with _database(path) as db:
        state = _active(db)
    if state is None:
        return None
    _check_current(state, _fingerprint(cases, classes, source))
    own = state["labels"][reviewer]
    return {"round_id": state["id"], "classes": state["classes"], "codebook": state["codebook"],
            "submitted_at": state["submitted"].get(reviewer),
            "cases": [{**case, **own.get(case["id"], {"label": "", "evidence": ""})} for case in state["cases"]]}


def _validate_citation(state, case_id, label, citation):
    if label != "DISTRESS_LIQUIDATION":
        return
    packet = next(c["entry_case"] for c in state["cases"] if c["id"] == case_id)
    if citation not in packet.get("distress_citations", []):
        raise ValueError("Select a documented distress evidence ID from this packet.")


def import_submission(reviewer, identity, reviews, cases, classes, source, *, path):
    """Validate the entire independently completed file before publishing any labels."""
    _reviewer(reviewer)
    with _database(path, write=True) as db:
        state = _active(db)
        _check_current(state, _fingerprint(cases, classes, source))
        if set(reviews) != {c["id"] for c in cases}:
            raise ValueError("Expected exactly one label per frozen case")
        identities = state.setdefault("reviewer_ids", {})
        identity = _check_person(state, reviewer, identity)
        for case_id, row in reviews.items():
            _class(state, row["label"])
            _require_reason(row.get("evidence"))
            _validate_citation(state, case_id, row["label"], row.get("evidence_citation"))
        if reviewer in state["submitted"]:
            if identities.get(reviewer) == identity and state["labels"][reviewer] == reviews:
                return
            raise RoundConflict("This reviewer already submitted a different file.")
        if state["labels"][reviewer]:
            raise RoundConflict("Existing dashboard drafts must be completed in the dashboard.")
        identities[reviewer] = identity
        state["labels"][reviewer] = reviews
        state["submitted"][reviewer] = _timestamp()
        _save(db, state)


def save_label(reviewer, round_id, case_id, label, evidence, cases, classes, source=None, *, path=None, evidence_citation=None):
    _reviewer(reviewer)
    fingerprint = _fingerprint(cases, classes, source)
    with _database(path, write=True) as db:
        state = _active(db)
        _check_current(state, fingerprint, round_id)
        _case(state, case_id)
        _class(state, label, clear=True)
        if reviewer in state["submitted"]:
            raise RoundConflict("This reviewer's submission is frozen.")
        if label:
            _require_reason(evidence)
            # Older clients supplied the exact ID in the reason field.
            citation = (evidence if evidence_citation is None else evidence_citation).strip()
            _validate_citation(state, case_id, label, citation)
            state["labels"][reviewer][case_id] = {"label": label, "evidence": evidence}
            if label == "DISTRESS_LIQUIDATION":
                state["labels"][reviewer][case_id]["evidence_citation"] = citation
        else:
            state["labels"][reviewer].pop(case_id, None)
        _save(db, state)


def submit(reviewer, round_id, cases, classes, source=None, *, path=None, identity=None):
    _reviewer(reviewer)
    fingerprint = _fingerprint(cases, classes, source)
    with _database(path, write=True) as db:
        state = _active(db)
        _check_current(state, fingerprint, round_id)
        if reviewer in state["submitted"]:
            if _identity(identity) != state.get("reviewer_ids", {}).get(reviewer):
                raise RoundConflict("Submission already locked for another reviewer.")
            return state["submitted"][reviewer]
        remaining = len(state["cases"]) - len(state["labels"][reviewer])
        if remaining:
            raise RoundConflict(f"Label all cases before submitting. {remaining} cases remain.")
        for row in state["labels"][reviewer].values():
            _require_reason(row.get("evidence"))
        state.setdefault("reviewer_ids", {})[reviewer] = _check_person(state, reviewer, identity)
        state["submitted"][reviewer] = _timestamp()
        _save(db, state)
        return state["submitted"][reviewer]


def agreement(pairs, classes):
    """Nominal agreement on paired, locked first-pass ratings."""
    labels = sorted(classes)
    matrix = {a: {b: 0 for b in labels} for a in labels}
    left, right = Counter(), Counter()
    for a, b in pairs:
        matrix[a][b] += 1
        left[a] += 1
        right[b] += 1
    n = len(pairs)
    hits = sum(matrix[a][a] for a in labels)
    expected = sum(left[a] * right[a] for a in labels)
    reason = "No paired initial labels" if not n else "Expected agreement is 1" if expected == n*n else None
    alpha = kappa = "undefined"
    if reason is None:
        kappa = (hits*n - expected) / (n*n - expected)
        codes = {label: i for i, label in enumerate(sorted(left.keys() | right.keys()))}
        ratings = [[codes[pair[i]] for pair in pairs] for i in (0, 1)]
        alpha = float(krippendorff.alpha(reliability_data=ratings, level_of_measurement="nominal"))
    return {"paired_label_count": n, "matched": hits, "disagreements": n-hits,
            "initial_exact_agreement_rate": hits/n if n else "undefined",
            "confusion_matrix": matrix, "cohens_kappa": kappa,
            "krippendorff_alpha_nominal": alpha, "undefined_reason": reason}


def adjudicator_view(cases, classes, source=None, *, path=None):
    with _database(path) as db:
        state = _active(db)
    _check_current(state, _fingerprint(cases, classes, source))
    if len(state["submitted"]) != len(REVIEWERS):
        raise RoundConflict("Adjudication opens after both reviews have been submitted.")
    _check_independence(state)
    disagreements = set(_disagreements(state))
    pairs = [(state["labels"]["A"][c["id"]]["label"], state["labels"]["B"][c["id"]]["label"])
             for c in state["cases"]]
    return {"round_id": state["id"], "classes": state["classes"], "codebook": state["codebook"],
            "agreement": agreement(pairs, state["classes"]),
            "agreements": len(state["cases"]) - len(disagreements),
            "cases": [{**case, "initial": {reviewer: state["labels"][reviewer][case["id"]] for reviewer in REVIEWERS},
                       "decision": state["adjudications"].get(case["id"])}
                      for case in state["cases"] if case["id"] in disagreements]}


def adjudicate(round_id, case_id, label, reason, adjudicator, cases, classes, source=None, *, path=None, evidence_citation=None):
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("An adjudicator name and a reason are required.")
    _require_reason(reason)
    adjudicator = _identity(adjudicator)
    fingerprint = _fingerprint(cases, classes, source)
    decision = {"label": label, "reason": reason.strip(), "adjudicator": adjudicator.strip()}
    with _database(path, write=True) as db:
        state = _active(db)
        _check_current(state, fingerprint, round_id)
        _case(state, case_id)
        _class(state, label)
        if len(state["submitted"]) != len(REVIEWERS):
            raise RoundConflict("Adjudication opens after both reviews have been submitted.")
        _check_independence(state)
        _check_person(state, None, adjudicator)
        if case_id not in _disagreements(state):
            raise RoundConflict("The reviewers agreed on this case. Their label is already the reference.")
        if label == "DISTRESS_LIQUIDATION":
            citation = evidence_citation or next((s for s in reason.split() if s in next(c["entry_case"] for c in cases if c["id"] == case_id)["distress_citations"]), None)
            _validate_citation(state, case_id, label, citation)
            decision["evidence_citation"] = citation
        existing = state["adjudications"].get(case_id)
        if existing:
            if all(existing[key] == value for key, value in decision.items()):
                return existing
            raise RoundConflict("A decision is already recorded for this case.")
        decision["decided_at"] = _timestamp()
        state["adjudications"][case_id] = decision
        _save(db, state)
        return decision


def evaluation(cases, classes, source=None, *, path=None):
    """Expose initial labels after both submissions and reference labels only for a complete current round."""
    with _database(path) as db:
        state = _active(db)
    result = {"status": "NO_ROUND", "round_id": None, "fingerprint": None,
              "counts": {reviewer: 0 for reviewer in REVIEWERS}, "labelled_by_both": 0,
              "submitted": {}, "pending": None, "initial_labels": {}, "labels": {}}
    if state is None:
        return result
    result["round_id"] = state["id"]
    result["fingerprint"] = state["fingerprint"]
    if state["fingerprint"] != _fingerprint(cases, classes, source):
        return {**result, "status": "STALE"}
    result["counts"] = {reviewer: len(state["labels"][reviewer]) for reviewer in REVIEWERS}
    result["labelled_by_both"] = len(state["labels"]["A"].keys() & state["labels"]["B"].keys())
    result["submitted"] = state["submitted"]
    if len(state["submitted"]) != len(REVIEWERS):
        return {**result, "status": "LABELLING"}
    try:
        _check_independence(state)
    except ValueError as error:
        # Keep historical submissions readable. Never promote unverified labels.
        return {**result, "status": "UNVERIFIED", "reason": str(error)}
    result["initial_labels"] = {reviewer: {case_id: review["label"] for case_id, review in labels.items()}
                                for reviewer, labels in state["labels"].items()}
    pending = set(_disagreements(state)) - state["adjudications"].keys()
    result["pending"] = len(pending)
    if pending:
        return {**result, "status": "ADJUDICATION"}
    decisions = {case_id: item["label"] for case_id, item in state["adjudications"].items()}
    return {**result, "status": "READY", "labels": {**result["initial_labels"]["A"], **decisions}}
