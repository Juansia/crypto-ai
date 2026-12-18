"""RQ1 uses every attempted acquisition, independent of replay or review success."""
import pytest

from app import entry
from app.stage_a_artifacts import digest, write
from experiments import empirical_readiness as audit, stage_c_report as report
from test_observation_cutoff import DEADLINE, EARLY, LATE, window
from test_stage_c_upgrade import sample


def test_window_audit_includes_partial_failed_and_unstarted_assets(tmp_path):
    first, retry, out = tmp_path / "first", tmp_path / "retry", tmp_path / "out"
    eth = window(first)
    lending = audit.load(eth / "lending.json")
    lending["data"].update(discovered=4, raw_search_total=9)
    write(eth / "lending.json", lending)
    aave = window(first, "AAVE")
    write(aave / "snapshot.json", dict(status="failed", error="TimeoutError", ended=DEADLINE))
    write(first / "replays/AAVE/replay.json", {"status": "failed"})
    protocol = audit.load(first / "protocol.json")
    protocol["coins"].append("SOL")
    write(first / "protocol.json", protocol)
    second = window(retry, wallets=LATE)
    snapshot = audit.load(second / "snapshot.json")
    snapshot["data"]["stage_a"]["field_manifest"]["market.price"]["source_timestamp"] = LATE
    write(second / "snapshot.json", snapshot)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    audit.main(["audit", str(out), "--window", str(first), str(first / "replays"),
               "--window", str(retry), str(retry / "replays")])
    assert all(p.read_bytes() == data for p, data in before.items())
    coordinator = out / "coordinator"
    assert not (out / "analyst").exists()
    assert (coordinator / "evidence/rq1.md").is_file()
    attempts = audit.load(coordinator / "windows.json")
    fields = audit.load(coordinator / "field-audit.json")
    assert {r["attempt_id"] for r in attempts} == fields.keys()
    assert len(attempts) == 4
    by_symbol = {(r["window"], r["asset"]): r for r in attempts}
    assert by_symbol["first", "ETH"]["replay_status"] == "missing"
    assert by_symbol["first", "AAVE"]["replay_status"] == "failed"
    assert by_symbol["first", "SOL"]["records"] == []
    assert by_symbol["retry", "ETH"]["records"][0]["usable_by_cutoff"] is False
    stats = audit.load(coordinator / "field-summary.json")
    assert stats["eligibility"] == {"eligible": 1, "excluded": 3}
    assert stats["scheduled_eligible"] == stats["deadline_eligible"] == 1
    assert stats["market_status"] == {"ok": 2, "failed": 1, "missing": 1}
    price = stats["planned_fields"]["market.price"]
    assert (price["expected"], price["present"], price["absent"]) == (4, 2, 2)
    assert price["source_timestamp"] == {"future": 1, "unknown": 1}
    assert stats["by_eligibility"]["excluded"]["market.price"]["source_timestamp"] == {"future": 1}
    result = audit.load(coordinator / "evidence/rq1.json")["results"]["Overall"]
    assert (result["source_rows"], result["linked"], result["exact"]) == (3, 1, 0)
    assert result["known_adapter_candidates"] == 4
    assert result["missing_adapter_totals"] == result["missing_search_totals"] == 3
    assert result["discovered"] is result["raw_search_total"] is None
    assert result["paired_label_count"] == 0 and result["initial_exact_agreement_rate"] == "undefined"
    with pytest.raises(ValueError, match="Duplicate observation"):
        audit.audit(tmp_path / "duplicate", [(first, first), (first, first)])


def test_failed_discovery_is_not_a_zero_search(tmp_path):
    folder = window(tmp_path)
    write(folder / "lending.json", dict(status="failed", error="TimeoutError", ended=DEADLINE))
    failed = report.summary(report.collect(tmp_path, tmp_path / "replays"))
    assert failed["attempts"] == failed["missing_search_totals"] == 1
    assert failed["discovery_status"] == {"failed": 1}
    assert failed["linked"] == 0 and failed["coverage"]["exact"] is None
    write(folder / "lending.json", dict(status="ok", data=dict(cases=[], discovered=0, raw_search_total=0)))
    empty = report.summary(report.collect(tmp_path, tmp_path / "replays"))
    assert empty["raw_search_total"] == empty["discovered"] == empty["missing_search_totals"] == 0


@pytest.mark.parametrize("completed, expected", [(DEADLINE, 5), (LATE, 0), (None, 0)])
def test_exact_replay_count_requires_a_verified_receipt_for_deadline(tmp_path, monkeypatch, completed, expected):
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path / "rounds")
    folder = window(tmp_path)
    _, cases, wallets = sample()
    for case, wallet in zip(cases, wallets):
        case["provenance"].update(finality_or_receipt_verified=True, post_tx_receipt_delta_match=True)
        wallet.update(chain_time=EARLY, checked_at=EARLY)
    write(folder / "lending.json", dict(status="ok", ended=DEADLINE, data={"cases": cases}))
    write(folder / "wallets.json", dict(status="ok", ended=DEADLINE, data=wallets))
    cohort = entry.freeze("ETH", cases)
    trace = dict(asset="ETH", source_cohort=cohort, trace_cohort=cohort, saved_at_utc=completed or EARLY)
    if completed:
        trace["completed_at_utc"] = completed
        trace["receipt_hash"] = digest(trace)
    path = tmp_path / "replays/ETH/replay.json"
    write(path, trace)
    result = report.summary(report.collect(tmp_path, tmp_path / "replays"))
    assert result["exact"] == result["usable_exact"] == 5
    assert result["balance_checks_by_record"] == {"unrecorded": 5}
    assert result["by_cutoff"] == dict(denominator=5, linked=5, usable=5, exact=expected, usable_exact=expected)
    trace["completed_at_utc"] = EARLY
    write(path, trace)
    with pytest.raises(ValueError, match="receipt"):
        report.collect(tmp_path, tmp_path / "replays")


def test_distinct_case_requires_joint_success_on_one_attempt(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    window(first)
    folder = window(second)
    lending = audit.load(folder / "lending.json")
    lending["data"]["cases"][0].update(tx_hash="HASH", account="ONE")
    write(folder / "lending.json", lending)
    write(folder / "wallets.json", {"status": "failed"})
    a, = report.collect(first, first)
    b, = report.collect(second, second)
    assert a["usable"] and not b["usable"]
    b.update(state_status="exact", exact_by_cutoff=True)
    for rows in ([a, b], [b, a]):
        stats = report.summary(rows)
        assert stats["linked"] == stats["exact"] == stats["usable"] == 1
        assert stats["usable_exact"] == stats["by_cutoff"]["usable_exact"] == 0
        assert stats["source_rows"] == 2 and len(stats["duplicate_cases"]) == 1
