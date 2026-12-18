"""An offline agreement check must compare each ordered leg, including its peer and direction."""
import csv
import hashlib
import json

import pytest

from app import entry, reserve_flows, stage_c_evidence as evidence
from experiments import stage_c_cryo as cryo
from test_transaction_reconstruction import witness_case, word


def write_csv(path, rows, columns=None):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns or sorted(cryo.REQUIRED | {"block_hash"}))
        writer.writeheader()
        writer.writerows(rows)
    return path


def write_replay(path, case, symbol="ETH", sealed=True):
    body = dict(schema_version=evidence.SCHEMA, asset=symbol, cases=[case])
    if sealed:
        body["saved_at_utc"] = body["completed_at_utc"] = "2026-12-15T07:52:00Z"
        body["receipt_hash"] = evidence.digest(body)
    path.write_text(evidence.canonical(body), encoding="utf-8")
    return path


def fixture(symbol="ETH"):
    p = witness_case()["provenance"]
    network, protocol, reserve = entry.ROUTES[symbol]
    p.update(network=network, protocol=protocol, contract_or_mint=reserve, block_height_or_slot=40,
             tx_hash_or_signature=word(12), block_hash=word(10))
    trace = p["trace"]
    trace["block_id"] = p["block_hash"]
    w = trace["stage_c_trace"]
    w["contract"] = reserve
    big = 2**200
    w["movements"][0]["delta_atomic"] = str(-big - 8)
    w["movements"][1]["delta_atomic"] = str(big + 3)
    w["before_atomic"], w["after_atomic"] = str(big + 13), str(big + 8)
    case = dict(case_id="first", block=40, tx_hash=word(12), status="replayed", account=p["account"],
                provenance=p, **trace)
    common = dict(chain_id=1 if symbol == "ETH" else 999, block_number=40, block_hash=word(10),
                  transaction_hash=word(12), transaction_index=p["tx_index"], erc20=reserve.upper())
    a, b = w["owner"], case["account"]
    return case, [dict(common, log_index=4, from_address=a, to_address=b, value_string=str(big + 8)),
                  dict(common, log_index=9, from_address=b, to_address=a, value_string=str(big + 3))]


@pytest.mark.parametrize("symbol", ["ETH", "HYPE"])
def test_end_to_end_agreement_shards_and_immutable_report(tmp_path, symbol):
    case, rows = fixture(symbol)
    replay = write_replay(tmp_path/"replay.json", case, symbol)
    other = [dict(rows[0], log_index=14, value_string="0"),
             dict(rows[1], log_index=15, from_address=rows[1]["to_address"]),
             dict(rows[0], log_index=16, erc20="ab"*20)]
    first = write_csv(tmp_path/"A.csv", [rows[1], *other])
    last = write_csv(tmp_path/"B.csv", [rows[0]])
    out = tmp_path/"report.json"
    args = list(map(str, [replay, first, last, out]))
    cryo.main(args)
    data = json.loads(out.read_bytes())
    assert data["counts"] == {"matched": 1}
    assert data["matched_fraction"] == 1
    assert data["cases"][0]["observed_delta_atomic"] == "-5"
    assert data["replay_sha256"] == hashlib.sha256(replay.read_bytes()).hexdigest()
    assert data["csv_files"][0]["sha256"] == hashlib.sha256(first.read_bytes()).hexdigest()
    assert case["account"] not in out.read_text()
    cryo.main(args)
    write_csv(last, [])
    with pytest.raises(SystemExit):
        cryo.main(args)
    assert json.loads(out.read_bytes()) == data
    missing = cryo.audit(replay, [first, last])["cases"][0]
    assert missing["status"] == "missing" and missing["absent"] == [4]


@pytest.mark.parametrize("change", [
    dict(erc20="ab"*20), dict(transaction_hash=word(55)), dict(block_hash=word(70)),
    dict(transaction_index=4), dict(block_number=41), dict(from_address="fd"*20),
    dict(log_index=8), dict(value_string="500"), dict(to_address="ee"*20)])
def test_wrong_identity_or_value_cannot_match(tmp_path, change):
    case, rows = fixture()
    rows[0].update(change)
    if "block_hash" in change or "transaction_index" in change or "transaction_hash" in change:
        rows[1].update(change)
    data = cryo.audit(write_replay(tmp_path/"r", case), [write_csv(tmp_path/"t", rows)])
    assert data["counts"] == {"mismatch": 1}


def test_net_agreement_cannot_mask_changed_legs(tmp_path):
    case, rows = fixture()
    for r in rows:
        r["value_string"] = str(int(r["value_string"])+1)
    result = cryo.audit(write_replay(tmp_path/"r", case), [write_csv(tmp_path/"t", rows)])
    row, = result["cases"]
    assert row["observed_delta_atomic"] == row["expected_delta_atomic"]
    assert row["changed"] == [4, 9] and row["status"] == "mismatch"


@pytest.mark.parametrize("change", [dict(chain_id=999), dict(value_string="1e18"), dict(value_string="-1"),
                                     dict(value_string=str(2**256)), dict(to_address="short")])
def test_bad_export_rejected(tmp_path, change):
    case, rows = fixture()
    rows[0].update(change)
    with pytest.raises(ValueError):
        cryo.audit(write_replay(tmp_path/"r", case), [write_csv(tmp_path/"t", rows)])


def test_incomplete_header_default_export_duplicate_log_and_seal(tmp_path):
    case, rows = fixture()
    replay = write_replay(tmp_path/"r", case)
    for r in rows:
        del r["block_hash"]
    csv_path = write_csv(tmp_path/"t", rows, sorted(cryo.REQUIRED))
    assert cryo.audit(replay, [csv_path])["counts"] == {"missing_block_hash": 1}
    with pytest.raises(ValueError, match="Duplicate"):
        cryo.audit(replay, [csv_path, csv_path])
    csv_path.write_text("chain_id,block_number,value_f64\n")
    with pytest.raises(ValueError, match="Cryo columns"):
        cryo.audit(replay, [csv_path])
    payload = json.loads(replay.read_bytes())
    payload["cases"][0]["tx_index"] += 1
    replay.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="receipt"):
        cryo.audit(replay, [csv_path])


def test_mint_and_burn_count_for_participant(tmp_path):
    case, rows = fixture()
    w = case["stage_c_trace"]
    w.update(owner=case["account"], scope="lending_account", role="participant")
    zero = "0x"+"00"*20
    for leg in w["movements"]:
        leg["peer"] = zero
    rows[0].update(from_address=w["owner"], to_address=zero)
    rows[1].update(from_address=zero, to_address=w["owner"])
    result = cryo.audit(write_replay(tmp_path/"r", case), [write_csv(tmp_path/"t", rows)])
    assert result["counts"] == {"matched": 1}


def test_old_delta_or_unavailable_never_grants_full_match(tmp_path):
    case, rows = fixture()
    csv_path = write_csv(tmp_path/"t", rows)
    del case["provenance"]["witness_version"]
    for key in ("movements", "version", "participants", "scope"):
        del case["stage_c_trace"][key]
    result = cryo.audit(write_replay(tmp_path/"r", case, sealed=False), [csv_path])
    assert result["counts"] == {"legacy_no_ledger": 1} and result["matched_fraction"] is None
    case["status"] = "unavailable"
    result = cryo.audit(write_replay(tmp_path/"r", case), [csv_path])
    assert result["counts"] == {"unavailable": 1} and result["movement_ledgers"] == 0
    assert result["account_flows"]["counts"] == {"unrecorded": 1}


def with_account_flow(*, unavailable=False, empty=False):
    case, rows = fixture()
    p, owner = case["provenance"], case["stage_c_trace"]["owner"]
    case["event_time"] = p["event_time"]
    case["source_events"][0].update(participant_role="recipient", amount_atomic="3")
    legs = [dict(m, peer=owner, delta_atomic=str(-int(m["delta_atomic"])))
            for m in case["stage_c_trace"]["movements"]]
    legs.append(dict(receipt_position=5, log_index=11, peer=reserve_flows.ZERO, delta_atomic="10"))
    rows.append(dict(rows[0], from_address=reserve_flows.ZERO, log_index=11, value_string="10"))
    p["reserve_flow"] = reserve_flows.capture(
        dict(case, network=p["network"], asset_contract=p["contract_or_mint"]),
        dict(blockHash=p["block_hash"], transactionIndex=hex(p["tx_index"]), logs=[]),
        case["source_events"], [] if empty else legs, False,
        dict(positive_transfers=len(rows), self_transfers=0, zero_value=0))
    if unavailable:
        p.update(trace=None, block_hash=None, tx_index=None, state_status="missing",
                 finality_or_receipt_verified=False, post_tx_receipt_delta_match=False)
        case = {k: case[k] for k in ("case_id", "block", "tx_hash", "account", "event_time", "provenance")}
        case["status"] = "unavailable"
    return case, rows


def test_account_and_witness_legs_are_independent(tmp_path):
    case, rows = with_account_flow()
    replay = write_replay(tmp_path/"r", case)
    report = cryo.audit(replay, [write_csv(tmp_path/"t", rows)])
    assert report["counts"] == report["account_flows"]["counts"] == {"matched": 1}
    first = report["cases"][0]
    assert first["expected_delta_atomic"] == "-5"
    assert first["account_flow"]["observed_delta_atomic"] == "15"
    rows[-1]["value_string"] = "11"
    report = cryo.audit(replay, [write_csv(tmp_path/"t", rows)])
    assert report["counts"] == {"matched": 1}
    assert report["account_flows"]["counts"] == {"mismatch": 1}
    assert report["cases"][0]["account_flow"]["changed"] == [11]


def test_direct_movements_survive_unavailable_replay(tmp_path):
    case, rows = with_account_flow(unavailable=True)
    replay = write_replay(tmp_path/"r", case)
    report = cryo.audit(replay, [write_csv(tmp_path/"t", rows)])
    assert report["counts"] == {"unavailable": 1}
    assert report["account_flows"] == dict(counts={"matched": 1}, records_with_flow=1,
                                            records_with_transfers=1, records_without_transfers=0, matched_fraction=1)
    for row in rows:
        row["block_hash"] = word(99)
    assert cryo.audit(replay, [write_csv(tmp_path/"t", rows)])["account_flows"]["counts"] == {"mismatch": 1}
    for row in rows:
        del row["block_hash"]
    path = write_csv(tmp_path/"t", rows, sorted(cryo.REQUIRED))
    assert cryo.audit(replay, [path])["account_flows"]["counts"] == {"missing_block_hash": 1}


def test_absence_in_both_sources_is_inconclusive(tmp_path):
    case, rows = with_account_flow(unavailable=True, empty=True)
    replay = write_replay(tmp_path/"r", case)
    result = cryo.audit(replay, [write_csv(tmp_path/"t", [])])
    assert result["account_flows"] == dict(counts={"unconfirmed_empty": 1}, records_with_flow=1,
                                            records_with_transfers=0, records_without_transfers=1,
                                            matched_fraction=None)
    unexpected = cryo.audit(replay, [write_csv(tmp_path/"t", rows)])
    assert unexpected["account_flows"]["counts"] == {"mismatch": 1}
    assert unexpected["cases"][0]["account_flow"]["unexpected"] == [4, 9, 11]


def test_flow_requires_seal_case_hash_and_log_index(tmp_path):
    case, rows = with_account_flow(unavailable=True)
    csv_path = write_csv(tmp_path/"t", rows)
    with pytest.raises(ValueError, match="sealed"):
        cryo.audit(write_replay(tmp_path/"r", case, sealed=False), [csv_path])
    case["provenance"]["block_hash"] = word(31)
    with pytest.raises(ValueError, match="boundary"):
        cryo.audit(write_replay(tmp_path/"r", case), [csv_path])
    case["provenance"]["block_hash"] = None
    flow = case["provenance"]["reserve_flow"]
    flow["transfers"][0]["log_index"] = None
    with pytest.raises(ValueError, match="changed"):
        cryo.audit(write_replay(tmp_path/"r", case), [csv_path])
    flow["flow_hash"] = evidence.digest({k: v for k, v in flow.items() if k != "flow_hash"})
    result = cryo.audit(write_replay(tmp_path/"r", case), [csv_path])
    assert result["account_flows"]["counts"] == {"missing_log_index": 1}
    flow["transaction_hash"] = word(42)
    flow["flow_hash"] = evidence.digest({k: v for k, v in flow.items() if k != "flow_hash"})
    with pytest.raises(ValueError, match="different case"):
        cryo.audit(write_replay(tmp_path/"r", case), [csv_path])
