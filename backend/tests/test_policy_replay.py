"""Paired RQ3 comparisons and conversion of the entry panel's JSON download."""
from copy import deepcopy

import pytest

from app import entry, observation_cutoff
from app.stage_c_evidence import canonical, digest
from experiments import analyst_replay, stage_c_policy_replay as replay
from test_evidence_removal import packet


def at(report, reviews, threshold):
    return next(v for v in report["variants"]
                if (v["minimum_reviews"], v["threshold"]) == (reviews, threshold))


def test_paired_policy_summary_on_complete_below_threshold_and_incomplete_cases(tmp_path):
    complete = packet()
    below = packet("2026-12-18T08:00:00Z")
    below["wallets"][0]["health_factor"] = 1.4
    partial = packet("2026-12-22T08:00:00Z")
    partial["cases"][0]["review_final"] = False
    values = [complete, below, partial]
    before = deepcopy(values)
    report = replay.policy_report(values)
    assert values == before
    assert report["origin"] == "legacy"
    assert report["observations"] == 3 and report["baseline_withheld"] == 1
    assert len(report["variants"]) == 9
    base = dict(pairs=3, enter_to_wait=0, wait_to_enter=0, newly_scored=0, newly_withheld=0)
    assert report["named_policies"] == {
        "risk_v4": base, "pilot_v1": dict(base, newly_scored=1, wait_to_enter=2),
        "proposed_v1": dict(base, newly_scored=None, newly_withheld=None, wait_to_enter=1)}
    assert at(report, 5, 80) == dict(base, minimum_reviews=5, threshold=80)
    assert at(report, 5, 85) == dict(base, minimum_reviews=5, threshold=85, enter_to_wait=1)
    assert at(report, 3, 75) == dict(base, minimum_reviews=3, threshold=75, newly_scored=1, wait_to_enter=2)
    assert at(report, 1, 80) == dict(base, minimum_reviews=1, threshold=80, newly_scored=1)
    assert [r["named_policies"]["risk_v4"]["score"] for r in report["rows"]] == [80, 79.4, None]
    row = at(report["rows"][2], 3, 75)
    assert row["market_points"] + row["wallet_points"] + row["coverage_points"] == row["score"] == 77
    assert (row["usable_wallets"], row["reviewed_cases"]) == (5, 4)
    paths = [tmp_path/f"packet-{i}.json" for i in range(len(values))]
    for path, value in zip(paths, values):
        path.write_text(canonical(value), encoding="utf-8")
    output = tmp_path/"comparison.json"
    replay.main(["compare", *map(str, paths), str(output)])
    assert replay.load(output) == report


@pytest.mark.parametrize("verdict, reasons", [
    (None, ["A"]), ("reduce", ["VETO"]), ("reject", ["VETO"]), ("approve", [])])
def test_default_grid_preserves_reference_reasons(verdict, reasons):
    source = packet()
    source["market"]["trade_decision"] = verdict
    report = replay.sensitivity(source)
    baseline = report["named_policies"]["risk_v4"]
    assert replay._outcome(at(report, 5, 80)) == replay._outcome(baseline)
    assert analyst_replay.reason_codes(baseline) == reasons


def test_relaxed_review_minimum_keeps_ungraded_adverse_signal():
    source = packet()
    case = source["cases"][0]
    case["pre_state_exact"] = False
    case["provenance"]["trace"]["liquidations"] = [1]
    relaxed = at(replay.sensitivity(source), 3, 75)
    assert relaxed["score"] == 77 and relaxed["decision"] == "WAIT"
    assert any("Liquidation" in b for b in relaxed["blocking_reasons"])


def site_download(*, expired=False):
    # Match /api/entry SSE fields and the saveJson object in EntryWorkflow.jsx.
    source = packet()
    market, cases, wallets = (source[k] for k in ("market", "cases", "wallets"))
    started = "2026-12-15T07:56:00+00:00"
    deadline = entry.timestamp(source["snapshot_time"])
    for c in cases:
        c["event_time"] = "2026-12-14T17:00:00+00:00"
    for w in wallets:
        w.update(chain_time="2026-12-15T07:45:00+00:00", checked_at=started)
    if expired:
        wallets[0]["chain_time"] = "2026-12-15T07:44:59.999999+00:00"
    cohort = entry.cohort_id("ETH", cases)
    market.update(as_of="2026-12-15T07:58:00Z", lending=entry.debate_inputs(cases, wallets, cohort))
    checked = observation_cutoff.wallets_at_cutoff(wallets, deadline)
    result = dict(entry.decision(market, cases, checked, "risk_v4"),
                  symbol="ETH", network="ethereum", protocol="aave-v3", started_at=started,
                  decision_at=deadline.isoformat(), cases=cases, error=None, freshness_warning=None)
    return dict(origin="interactive", schema_version="interactive_entry_v1", result=result,
                market=market, wallets=checked, cohort=cohort, discovery_id=None,
                reserve=cases[0]["asset_contract"], lending_source="Frozen case cohort", discovery_note=None)


@pytest.mark.parametrize("expired,legacy", [(False, False), (False, True), (True, False)])
def test_site_to_packet_to_policy_report(tmp_path, expired, legacy):
    data = site_download(expired=expired)
    if legacy:
        del data["origin"], data["schema_version"]
    download, converted = tmp_path/"web.json", tmp_path/"replay.json"
    download.write_text(canonical(data), encoding="utf-8")
    with pytest.raises(ValueError, match="from-site"):
        replay.sensitivity(data)
    replay.main(["from-site", str(download), str(converted)])
    frozen = replay.load(converted)
    assert frozen["download_hash"] == digest(data)
    assert frozen["snapshot_time"] == data["result"]["decision_at"]
    assert "snapshot_id" not in frozen and frozen["wallets"] == data["wallets"]
    report = replay.policy_report([frozen])
    assert report["origin"] == "interactive"
    assert report["rows"][0]["named_policies"]["risk_v4"] == replay._outcome(data["result"])
    assert report["baseline_withheld"] == int(expired)
    assert replay.removal_report([frozen])["origin"] == "interactive"
    with pytest.raises(ValueError, match="scheduled"):
        replay.policy_report([dict(frozen, snapshot_id="study")])
    with pytest.raises(ValueError, match="changed frozen replay"):
        replay.policy_report([frozen, dict(frozen, snapshot_time="2026-12-15T16:00:00+08:00")])
    with pytest.raises(ValueError, match="distinct asset"):
        replay.policy_report([frozen, frozen])
    other = dict(packet("2026-12-18T08:00:00Z"), snapshot_id="study")
    other["replay_hash"] = digest(other)
    for report_fn in (replay.policy_report, replay.removal_report):
        with pytest.raises(ValueError, match="separate"):
            report_fn([frozen, other])
    scheduled = tmp_path/"scheduled.json"
    scheduled.write_text(canonical(other), encoding="utf-8")
    with pytest.raises(ValueError, match="separate"):
        analyst_replay.make_kit(tmp_path/"kit", [converted, scheduled])
    assert not (tmp_path/"kit").exists()


@pytest.mark.parametrize("change", [
    lambda p: p.update(origin="scheduled"),
    lambda p: p.update(reserve=entry.ROUTES["UNI"][2]),
    lambda p: p["market"].update(symbol="SOL"),
    lambda p: p["result"].update(protocol="kamino"),
    lambda p: p["result"].update(score=81),
    lambda p: p["result"].update(blocking_reasons=["fabricated"]),
    lambda p: p["result"].update(wallet_points=18),
    lambda p: p["result"].update(policy_version="pilot_v1"),
    lambda p: p["result"].update(started_at="2026-12-15T08:00:00.000001Z"),
    lambda p: p["market"].update(as_of="2026-12-15T08:00:00.000001Z"),
    lambda p: p["market"]["lending"]["sources"][0].update(transaction="elsewhere"),
    lambda p: p["result"]["cases"][0].update(event_time="2026-12-15T07:56:00.000001Z"),
    lambda p: p["wallets"][0].update(chain_time="2026-12-15T07:44:59.999999Z"),
    lambda p: p["wallets"][0].update(chain_time="2026-12-15T08:00:00.000001Z"),
    lambda p: p["wallets"][0].pop("chain_time"),
])
def test_bad_site_download_cannot_be_promoted(tmp_path, change):
    data = site_download()
    change(data)
    download, output = tmp_path/"web.json", tmp_path/"converted.json"
    download.write_text(canonical(data), encoding="utf-8")
    with pytest.raises(ValueError):
        replay.export_site(download, output)
    assert not output.exists()
