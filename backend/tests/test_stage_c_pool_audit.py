"""Regression checks on copies of the archived, filtered Stage B events."""
import json
from pathlib import Path

import pytest

from app.stage_c_evidence import canonical, digest
from experiments import stage_c_pool_audit as audit


ROOT = Path(__file__).resolve().parents[1]/"experiments"/"results"


def pair(asset):
    return ROOT/"stage_b_v1"/(asset + ".json"), ROOT/"stage_c_v1"/asset/"replay.json"


@pytest.mark.parametrize("asset, different", [("ETH", 2), ("AAVE", 1), ("UNI", 1), ("HYPE", 4)])
def test_archive_roles_do_not_impute_money_transfers(asset, different):
    first, second = pair(asset)
    if not first.is_file() and not second.is_file():
        pytest.skip("Requires the archived pilot pair for " + asset)
    report = audit.compare(first, second)
    assert report["counts"] == {"matched": 5} and report["matched_events"] == 5
    assert report["different_address"] == different
    assert report["same_address"] == 5 - different
    assert report["sealed_replay"] is False
    for row in report["cases"]:
        event, = row["events"]
        assert event["matched_fields"] == ["action", "log_index"]
        assert "participant" not in event and "transfers" not in event
        assert event["participant_role"] in {"supplier", "recipient", "repayer", "initiator"}
    for case in json.loads(second.read_bytes())["cases"]:
        assert case["account"] not in canonical(report) and case["tx_hash"] not in canonical(report)


@pytest.fixture(params=["synthetic"] + (["pilot"] if all(p.is_file() for p in pair("ETH")) else []))
def pool_pair(tmp_path, request):
    """Exercise altered copies of synthetic receipts and the pilot when present."""
    if request.param == "pilot":
        return pair("ETH")
    from app import onchain
    from app.stage_c_evidence import SCHEMA, provenance
    from test_stage_c_flows import selection, supply, word

    rows, cards = [], []
    pool = onchain.AAVE_POOL.lower()
    for i in range(1, 6):
        case = dict(selection(i), block=40+i, tx_hash=word(100+i))
        location = dict(blockNumber=hex(40+i), blockHash=word(50+i), transactionIndex="0x0",
                        transactionHash=case["tx_hash"])
        log = dict(supply(i, 1), **location)
        rows.append(dict(selection=case, receipt=dict(location, status="0x1", logs=[log]),
                         stage_b=dict(observation=dict(pool=pool, chain_id=1, block=60))))
        trace = dict(pool=pool, tx_index=0, block_id=location["blockHash"],
                     source_events=[dict(action="supply", log_index=1)])
        audit_record = dict(provenance(case), trace=trace, tx_index=0, block_hash=location["blockHash"],
                            state_status="exact", finality_or_receipt_verified=True, post_tx_receipt_delta_match=True)
        cards.append(dict(case, provenance=audit_record, status="replayed", **trace))
    packet = dict(symbol="ETH", schema="stage_b_v1", rows=rows)
    first, second = tmp_path/"packet.json", tmp_path/"replay.json"
    first.write_text(canonical(dict(packet=packet, sha256=digest(packet))), encoding="utf-8")
    second.write_text(canonical(dict(schema_version=SCHEMA, asset="ETH", cases=cards)), encoding="utf-8")
    return first, second


def test_pool_case_rejects_tampering_and_missing_evidence(tmp_path, pool_pair):
    first, second = pool_pair
    source = json.loads(first.read_bytes())
    source["packet"]["rows"][0]["receipt"]["logs"].clear()
    altered = tmp_path/"B.json"
    altered.write_text(canonical(source), encoding="utf-8")
    with pytest.raises(ValueError, match="intact"):
        audit.compare(altered, second)
    source["sha256"] = digest(source["packet"])
    altered.write_text(canonical(source), encoding="utf-8")
    assert audit.compare(altered, second)["counts"] == {"matched": 4, "missing_pool_logs": 1}


@pytest.mark.parametrize("edit,expected", [
    (lambda row: row.update(block_id="unrelated"), "identity_mismatch"),
    (lambda row: row["provenance"].update(tx_index=-1), "identity_mismatch"),
    (lambda row: row.update(status="unavailable"), "position_unavailable"),
    (lambda row: row.update(case_id="other"), "missing_selection"),
    (lambda row: row.update(account="other"), "identity_mismatch"),
])
def test_altered_case_cannot_count_as_match(tmp_path, edit, expected, pool_pair):
    first, second = pool_pair
    report = json.loads(second.read_bytes())
    edit(report["cases"][0])
    path = tmp_path/"C.json"
    path.write_text(canonical(report), encoding="utf-8")
    results = audit.compare(first, path)
    assert results["counts"] == {"matched": 4, expected: 1}
    assert results["matched_events"] == 4 and "events" not in results["cases"][0]


def test_changed_event_and_duplicate_replay_do_not_inflate_matches(tmp_path, pool_pair):
    first, second = pool_pair
    report = json.loads(second.read_bytes())
    row = report["cases"][0]
    for trace in (row, row["provenance"]["trace"]):
        trace["source_events"][0]["amount_atomic"] = "0"
    path = tmp_path/"C.json"
    path.write_text(canonical(report), encoding="utf-8")
    assert audit.compare(first, path)["counts"] == {"matched": 4, "event_mismatch": 1}
    args = ["--pair", str(first), str(second)]
    with pytest.raises(SystemExit):
        audit.main([str(tmp_path/"bad.json"), *args, *args])
    assert not (tmp_path/"bad.json").exists()
