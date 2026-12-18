from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from app.main import app, intent_study_results
from experiments import annotation, intent_study


@pytest.fixture
def inputs():
    cases = [{"id": "one", "target": "borrow USDC"}, {"id": "two", "target": "supply WETH"}]
    classes = ("LEVERAGING", "SAVINGS", "INSUFFICIENT")
    source = {"raw": [1, 2], "codebook": {"LEVERAGING": "Evidence of increased leverage"}}
    return cases, classes, source


def test_independent_submissions_and_explicit_adjudication(tmp_path, inputs):
    path = tmp_path / annotation.DB_PATH.name
    assert annotation.evaluation(*inputs, path=path)["status"] == "NO_ROUND"
    assert not path.exists()
    round_id = annotation.create_round(*inputs, path=path)["round_id"]
    assert not annotation.create_round(*inputs, path=path)["created"]
    with pytest.raises(annotation.RoundConflict, match="Label all cases"):
        annotation.submit("A", round_id, *inputs, path=path)

    for reviewer, disagreement in (("A", "LEVERAGING"), ("B", "SAVINGS")):
        annotation.save_label(reviewer, round_id, "one", disagreement, f"Reason {reviewer}", *inputs, path=path)
        annotation.save_label(reviewer, round_id, "two", "SAVINGS", "Both agree", *inputs, path=path)
    annotation.submit("A", round_id, *inputs, path=path, identity="Reviewer A")
    assert annotation.reviewer_view("B", *inputs, path=path)["cases"][0]["evidence"] == "Reason B"
    assert annotation.evaluation(*inputs, path=path)["initial_labels"] == {}
    with pytest.raises(annotation.RoundConflict, match="frozen"):
        annotation.save_label("A", round_id, "one", "", "", *inputs, path=path)
    with pytest.raises(annotation.RoundConflict, match="both reviews"):
        annotation.adjudicator_view(*inputs, path=path)
    with pytest.raises(annotation.RoundConflict, match="both reviews"):
        annotation.adjudicate(round_id, "one", "SAVINGS", "Reason", "Reviewer C", *inputs, path=path)

    annotation.submit("B", round_id, *inputs, path=path, identity="Reviewer B")
    view = annotation.adjudicator_view(*inputs, path=path)
    assert view["agreements"] == 1
    report = view["agreement"]
    assert report["initial_exact_agreement_rate"] == 0.5
    assert report["krippendorff_alpha_nominal"] == pytest.approx(0)
    assert [case["id"] for case in view["cases"]] == ["one"]
    assert view["cases"][0]["initial"]["A"] == {"label": "LEVERAGING", "evidence": "Reason A"}
    assert annotation.evaluation(*inputs, path=path)["status"] == "ADJUDICATION"
    assert annotation.evaluation(*inputs, path=path)["labels"] == {}
    with pytest.raises(ValueError, match="reason are required"):
        annotation.adjudicate(round_id, "one", "SAVINGS", " ", "Reviewer C", *inputs, path=path)
    with pytest.raises(annotation.RoundConflict, match="already the reference"):
        annotation.adjudicate(round_id, "two", "SAVINGS", "Reason", "Reviewer C", *inputs, path=path)

    decision = annotation.adjudicate(round_id, "one", "INSUFFICIENT", "Unclear funding", "Reviewer C", *inputs, path=path)
    assert decision["reason"] == "Unclear funding" and decision["adjudicator"] == "Reviewer C"
    assert annotation.adjudicator_view(*inputs, path=path)["agreement"] == report
    assert annotation.adjudicate(round_id, "one", "INSUFFICIENT", "Unclear funding", "Reviewer C", *inputs, path=path) == decision
    with pytest.raises(annotation.RoundConflict, match="already recorded"):
        annotation.adjudicate(round_id, "one", "SAVINGS", "Different reason", "Reviewer C", *inputs, path=path)
    final = annotation.evaluation(*inputs, path=path)
    assert final["status"] == "READY"
    assert final["initial_labels"]["A"]["one"] == "LEVERAGING"
    assert final["initial_labels"]["B"]["one"] == "SAVINGS"
    assert final["labels"] == {"one": "INSUFFICIENT", "two": "SAVINGS"}


def test_reviewer_independence_import_and_legacy_round(tmp_path, inputs):
    path = tmp_path/"review.sqlite3"
    rid = annotation.create_round(*inputs, path=path)["round_id"]
    first = {c["id"]: dict(label="SAVINGS", evidence="Asset deposited") for c in inputs[0]}
    second = dict(first, one=dict(label="LEVERAGING", evidence="Borrowed funds"))
    for bad in (" ", "\u200b", None, False):
        with pytest.raises(ValueError, match="identity"):
            annotation.import_submission("A", bad, first, *inputs, path=path)
        with pytest.raises(ValueError, match="reason"):
            annotation.import_submission("A", "Alex Doe", dict(first, one=dict(label="SAVINGS", evidence=bad)),
                                         *inputs, path=path)
    annotation.import_submission("A", " Alex   Doe ", first, *inputs, path=path)
    for duplicate in ("alex doe", "ＡＬＥＸ Doe"):
        with pytest.raises(ValueError, match="different"):
            annotation.import_submission("B", duplicate, second, *inputs, path=path)
    annotation.import_submission("B", "Sam", second, *inputs, path=path)
    for duplicate in ("aLeX doe", " SAM "):
        with pytest.raises(ValueError, match="different"):
            annotation.adjudicate(rid, "one", "SAVINGS", "Debt unchanged", duplicate, *inputs, path=path)
    annotation.adjudicate(rid, "one", "SAVINGS", "Debt unchanged", "Kim", *inputs, path=path)
    assert annotation.evaluation(*inputs, path=path)["status"] == "READY"
    with sqlite3.connect(path) as db:
        payload = json.loads(db.execute("SELECT payload FROM rounds").fetchone()[0])
        payload["adjudications"]["one"]["adjudicator"] = "Sam"
        db.execute("UPDATE rounds SET payload=?", (json.dumps(payload),))
    legacy = annotation.evaluation(*inputs, path=path)
    assert legacy["status"] == "UNVERIFIED" and not legacy["labels"]


def test_evidence_refresh_invalidates_round_even_when_display_text_matches(tmp_path, inputs):
    path = tmp_path / annotation.DB_PATH.name
    cases, classes, source = inputs
    first = annotation.create_round(*inputs, path=path)["round_id"]
    annotation.save_label("A", first, "one", "SAVINGS", "Reason", *inputs, path=path)
    updated = cases, classes, {**source, "raw": [1, 3]}
    assert annotation.evaluation(*updated, path=path)["status"] == "STALE"
    with pytest.raises(annotation.RoundConflict, match="evidence or active round changed"):
        annotation.reviewer_view("A", *updated, path=path)
    second = annotation.create_round(*updated, path=path)["round_id"]
    assert second != first
    assert annotation.reviewer_view("A", *updated, path=path)["cases"][0]["label"] == ""
    with pytest.raises(annotation.RoundConflict, match="evidence or active round changed"):
        annotation.save_label("A", first, "one", "SAVINGS", "Reason", *updated, path=path)
    with sqlite3.connect(path) as db:
        payload, original_source = db.execute("SELECT payload, source FROM rounds WHERE id = ?", (first,)).fetchone()
    assert json.loads(payload)["labels"]["A"]["one"]["label"] == "SAVINGS"
    assert json.loads(original_source) == source


def test_concurrent_saves_keep_both_reviewers_and_cases(tmp_path, inputs):
    path = tmp_path / annotation.DB_PATH.name
    round_id = annotation.create_round(*inputs, path=path)["round_id"]

    def save(selection):
        reviewer, case_id = selection
        annotation.save_label(reviewer, round_id, case_id, "SAVINGS", f"{reviewer}-{case_id}", *inputs, path=path)

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(save, [(reviewer, case) for reviewer in annotation.REVIEWERS for case in ("one", "two")]))
    for reviewer in annotation.REVIEWERS:
        view = annotation.reviewer_view(reviewer, *inputs, path=path)
        assert [case["evidence"] for case in view["cases"]] == [f"{reviewer}-one", f"{reviewer}-two"]


def test_api_separates_legacy_and_private_drafts_until_both_submitted(tmp_path, monkeypatch, inputs):
    monkeypatch.setattr(intent_study, "RESULTS", tmp_path)
    monkeypatch.setattr(intent_study, "annotation_inputs", lambda: inputs)
    monkeypatch.setattr(intent_study, "label_cases", lambda reviewer: [{"id": "old", "label": "LEVERAGING"}])
    client = TestClient(app)
    legacy = client.get("/api/intent-labels/A").json()
    assert legacy["legacy"] and legacy["cases"][0]["id"] == "old"
    assert client.put("/api/intent-labels/A/old", json={"round_id": 1, "label": "SAVINGS"}).status_code == 409
    assert client.get("/api/intent-labels/C").status_code == 404

    round_id = annotation.create_round(*inputs, path=tmp_path / annotation.DB_PATH.name)["round_id"]
    assert client.get("/api/intent-adjudication").status_code == 409
    for reviewer, label in (("A", "SAVINGS"), ("B", "LEVERAGING")):
        for case_id in ("one", "two"):
            response = client.put(f"/api/intent-labels/{reviewer}/{case_id}",
                                  json={"round_id": round_id, "label": label, "evidence": f"{reviewer}'s reason"})
            assert response.status_code == 200
        url = f"/api/intent-labels/{reviewer}/submission"
        assert client.post(url, json={"round_id": round_id}).status_code == 422
        if reviewer == "B":
            assert client.post(url, json={"round_id": round_id, "reviewer_id": " a "}).status_code == 400
        response = client.post(f"/api/intent-labels/{reviewer}/submission",
                               json={"round_id": round_id, "reviewer_id": reviewer})
        assert response.status_code == 200
        if reviewer == "A":
            assert client.get("/api/intent-adjudication").status_code == 409
            assert all(case["evidence"] == "" for case in client.get("/api/intent-labels/B").json()["cases"])

    response = client.get("/api/intent-adjudication")
    assert response.status_code == 200
    assert response.json()["cases"][0]["initial"]["A"]["label"] == "SAVINGS"
    response = client.put("/api/intent-adjudication/one", json={"round_id": round_id, "label": "SAVINGS",
                                                             "reason": "Verified no debt", "adjudicator": "C"})
    assert response.status_code == 200 and response.json()["adjudicator"] == "C"


def test_result_view_hides_stale_scores_and_preserves_saved_report(tmp_path, monkeypatch, inputs):
    observations = tmp_path / "observations.json"
    observations.write_text(json.dumps({"observations": []}))
    monkeypatch.setattr(intent_study, "OBSERVATIONS", observations)
    monkeypatch.setattr(intent_study, "RESULTS", tmp_path)
    monkeypatch.setattr(intent_study, "annotation_inputs", lambda stored: inputs)
    path = tmp_path / annotation.DB_PATH.name
    active = annotation.create_round(*inputs, path=path)["round_id"]
    annotation.save_label("A", active, "one", "LEVERAGING", "Private rationale", *inputs, path=path)
    snapshot = {"status": "EVALUATED", "annotation": {"round_id": 0, "fingerprint": "old"}, "macro_f1": {"M1": 0.9}}
    report_path = tmp_path / "intent_study.json"
    report_path.write_text(json.dumps(snapshot))

    view = intent_study_results()
    assert view["annotation"]["status"] == "LABELLING"
    assert view["annotation"]["fingerprint"]
    assert view["labels"] == {"A": 1, "B": 0}
    assert "initial_labels" not in view["annotation"] and "labels" not in view["annotation"]
    assert "Private rationale" not in json.dumps(view)
    assert view["evaluation"]["status"] == "STALE" and view["evaluation"]["macro_f1"] is None
    assert json.loads(report_path.read_text()) == snapshot
