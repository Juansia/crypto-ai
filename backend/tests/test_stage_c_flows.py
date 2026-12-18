"""End-to-end checks for Stage C transfers, independent of scores and paid RPCs."""
from copy import deepcopy
import json

import pytest

from app import entry, onchain, reserve_flows as reserve, risk_grade, stage_c_evidence as evidence
from experiments import stage_c_flows as flows, stage_c_replay as replay, stage_c_cryo
from test_flow_labels import load, CAPTURE, EARLY, SOURCE
from test_stage_c_cryo import write_csv
from test_transaction_reconstruction import transfer, word


NETWORK, PROTOCOL, TOKEN = entry.ROUTES["ETH"]
WHEN = "2026-12-15T07:52:00Z"
BIG = 2**200 + 7


def address(n):
    return "0x" + word(n)[-40:]


def selection(n):
    return dict(case_id=f"case-{n}", network=NETWORK, protocol=PROTOCOL, asset_contract=TOKEN,
                account=address(n), event_time="2026-12-01T08:00:00Z", tx_hash=word(12), block=40)


def supply(n, log):
    return dict(address=onchain.AAVE_POOL, logIndex=hex(log), data=word(3) + word(BIG)[2:],
                topics=[next(iter(onchain.EVENTS)), onchain._topic(TOKEN), word(n), word(0)])


def receipt(legs):
    logs = [supply(1, 1), supply(2, 2)] + [
        dict(transfer(*leg, i), address=TOKEN) for i, leg in enumerate(legs, 3)]
    return dict(blockHash=word(10), blockNumber=hex(40), transactionIndex="0x0", status="0x1",
                transactionHash=word(12), logs=logs)


def case(n, tx):
    row = selection(n)
    p = evidence.provenance(row, reason="No indexed state")
    legs, wrapped, counts = replay._reserve_ledger(tx["logs"], TOKEN)
    event = reserve.pool_action(tx["logs"][n - 1], "supply")
    p["reserve_flow"] = reserve.capture(row, tx, [event], legs.get(word(n), []), word(n) in wrapped, counts)
    return dict(row, status="unavailable", provenance=p)


def save(tmp_path, *cards, seal=True):
    data = dict(asset="ETH", cases=cards, schema_version=evidence.SCHEMA)
    if seal:
        data.update(saved_at_utc=WHEN, completed_at_utc=WHEN)
        data["receipt_hash"] = evidence.digest(data)
    path = tmp_path/"replay.json"
    path.write_text(evidence.canonical(data), encoding="utf-8")
    return path


def tags(tmp_path):
    return load(tmp_path, "".join(
        f"- address: '{address(n)}'\n  label: Exchange\n  currency: ETH\n  actor: {actor}\n"
        for n, actor in ((1, "a"), (2, "b"), (3, "a"))))


def test_two_cases_share_one_receipt_and_internal_moves_stay_out_of_net(tmp_path):
    tx = receipt([(1, 2, BIG), (1, 3, 8), (4, 1, 9), (0, 1, 17), (2, 2, 6), (2, 1, 0)])
    path = save(tmp_path, case(1, tx), case(2, tx))
    labels = tags(tmp_path)
    report = flows.analyze(path, labels=labels, cutoff=CAPTURE)
    assert report["unique_transfers"] == 4 and report["coverage"] == {"account_transfers": 2}
    assert report["relation_counts"] == dict(distinct_actors=1, same_actor=1, unresolved=1, zero_address=1)
    one, two = report["actor_totals"]
    assert one["internal"] == "8" and one["unresolved_in"] == "9"
    assert one["attributed_net"] == str(-BIG) and two["attributed_net"] == str(BIG)
    first = report["cases"][0]["flow"]
    assert first["net"] == str(1 - BIG) and first["zero_address_in"] == "17"
    assert first["receipt_counts"] == dict(positive_transfers=4, self_transfers=1, zero_value=1)
    assert first["pool_events"][0]["participant"] == address(3)
    assert first["pool_events"][0]["amount_atomic"] == str(BIG)
    assert first["peer_count"] == 3
    out = tmp_path/"audit.json"
    args = [str(path), str(out), "--tagpack", str(tmp_path/"labels.yaml"), "--available-at", CAPTURE,
            "--sha256", labels.metadata["sha256"], "--trust-source", SOURCE, "--cutoff", CAPTURE]
    flows.main(args)
    assert json.loads(out.read_bytes()) == report
    with pytest.raises(SystemExit):
        flows.main([str(path), str(out)])
    assert json.loads(out.read_bytes()) == report


def test_label_time_does_not_leak_and_unresolved_does_not_become_balanced(tmp_path):
    path = save(tmp_path, case(1, receipt([(1, 4, 8)])))
    labels = tags(tmp_path)
    with pytest.raises(ValueError, match="explicit"):
        flows.analyze(path, labels=labels)
    report = flows.analyze(path, labels=labels, cutoff=EARLY)
    assert not report["actor_totals"] and report["addresses"][address(1)]["status"] == "late"
    assert report["relation_counts"] == {"unresolved": 1}
    a, = flows.analyze(path, labels=labels, cutoff=CAPTURE)["actor_totals"]
    assert a["attributed_net"] is None and a["unresolved_out"] == "8"


@pytest.mark.parametrize("legs,net,count", [([], None, 0), ([(1, 2, 5), (2, 1, 5)], "0", 2),
                                              ([(0, 1, 1)], None, 1), ([(2, 3, 31)], None, 0)])
def test_unknown_net_differs_from_zero(tmp_path, legs, net, count):
    report = flows.analyze(save(tmp_path, case(1, receipt(legs))))
    assert report["cases"][0]["flow"]["net"] == net and report["unique_transfers"] == count


def test_unsealed_late_legacy_and_resealed_corrupt_records(tmp_path):
    c = case(1, receipt([(1, 2, BIG)]))
    late = flows.analyze(save(tmp_path, c), cutoff="2026-12-15T07:51:59.999999Z")
    assert late["cases"] == [dict(case_index=0, status="after_cutoff")]
    assert late["unique_transfers"] is None and not late["transfers"]
    with pytest.raises(ValueError, match="completion"):
        flows.analyze(save(tmp_path, c, seal=False))
    c["provenance"]["reserve_flow"]["net"] = "0"
    with pytest.raises(ValueError, match="changed"):
        flows.analyze(save(tmp_path, c))
    del c["provenance"]["reserve_flow"]
    path = save(tmp_path, c, seal=False)
    assert flows.analyze(path)["coverage"] == {"no_flow_ledger": 1}
    assert flows.analyze(path, cutoff=WHEN)["cases"] == [dict(case_index=0, status="unverified_time")]


@pytest.mark.parametrize("field,value", [("block_id", word(100)), ("tx_index", 1), ("account", address(9)),
                                         ("event_time", CAPTURE), ("tx_hash", word(21))])
def test_conflicting_case_identity_without_historical_state(tmp_path, field, value):
    c = case(1, receipt([(1, 2, 7)]))
    with pytest.raises(ValueError):
        flows.analyze(save(tmp_path, dict(c, **{field: value})))


def test_reject_duplicate_cases_or_inconsistent_receipt_positions(tmp_path):
    tx = receipt([(1, 2, 7)])
    first, second = case(1, tx), case(2, tx)
    with pytest.raises(ValueError, match="duplicate"):
        flows.analyze(save(tmp_path, first, deepcopy(first)))
    f = second["provenance"]["reserve_flow"]
    f["transfers"][0]["receipt_position"] += 1
    f["flow_hash"] = evidence.digest({k: v for k, v in f.items() if k != "flow_hash"})
    with pytest.raises(ValueError, match="log identity"):
        flows.analyze(save(tmp_path, first, second))


def test_reject_one_sided_transfers_and_wrong_pool_roles(tmp_path):
    tx = receipt([(1, 2, 8)])
    first, second = case(1, tx), case(2, tx)
    f = second["provenance"]["reserve_flow"]
    f.update(transfers=[], gross_in=None, gross_out=None, net=None, transfer_count=0, peer_count=0)
    f["flow_hash"] = evidence.digest({k: v for k, v in f.items() if k != "flow_hash"})
    with pytest.raises(ValueError, match="omitted a shared transfer"):
        flows.analyze(save(tmp_path, first, second))
    f["pool_events"][0]["participant_role"] = "initiator"
    f["flow_hash"] = evidence.digest({k: v for k, v in f.items() if k != "flow_hash"})
    with pytest.raises(ValueError, match="pool event role"):
        flows.analyze(save(tmp_path, second))


@pytest.mark.anyio
async def test_indexed_positions_and_account_ledger_are_verified_together(tmp_path, monkeypatch):
    tx = receipt([(1, 2, BIG)])
    stamp = hex(int(entry.timestamp(selection(1)["event_time"]).timestamp()))
    position = "0x" + "".join(word(n)[2:] for n in (10**9, 10**8, 0, 8000, 7000, 2*10**18))

    async def rpc(client, url, method, args):
        if method == "eth_chainId":
            return "0x1"
        if method == "eth_getTransactionReceipt":
            return tx
        if method == "eth_getBlockByNumber":
            return dict(hash=word(10), number=hex(40), transactions=[word(12)], timestamp=stamp)
        if method == "eth_callMany":
            if args[1]["transactionIndex"] > 0:
                raise replay.StreamError("Transaction index out of range")
            return [[dict(value=position), dict(value=word(BIG))]]
        if method == "eth_call":
            return word(0) if args[0]["to"] == TOKEN else position
        assert method == "eth_getStorageAt"
        return word(0)
    monkeypatch.setattr(replay, "read_rpc", rpc)
    records, cards, _ = await replay.reconstruct_cases("ETH", [selection(1)], "https://fixture.invalid")
    assert records[0]["pre_state_exact"] and not records[0]["review_final"]
    assert risk_grade.historical(records[0])["points"] is None
    result, = flows.analyze(save(tmp_path, *cards))["cases"]
    assert result["position_status"] == "exact" and result["balance_scope"] == "lending_account"
    assert result["flow"]["net"] == str(-BIG)
    cards[0]["status"] = "unavailable"
    with pytest.raises(ValueError, match="position status"):
        flows.analyze(save(tmp_path, *cards))


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["missing_state", "wrong_block", "reorg", "wrong_chain",
                                  "wrong_time", "wrong_log_time", "removed", "bad_hash"])
async def test_real_replay_path_keeps_only_canonical_receipts(tmp_path, monkeypatch, mode):
    tx = receipt([(1, 2, BIG)])
    stamp = int(entry.timestamp(selection(1)["event_time"]).timestamp())
    if mode == "wrong_time":
        stamp += 1
    if mode == "wrong_log_time":
        tx["logs"][0]["blockTimestamp"] = hex(stamp - 1)
    if mode == "removed":
        tx["logs"][-1]["removed"] = True
    if mode == "bad_hash":
        tx["blockHash"] = "0x123"
    if mode == "wrong_block":
        tx["logs"][-1]["blockHash"] = word(11)
    async def fake(client, url, method, args):
        if method == "eth_chainId":
            return "0x2" if mode == "wrong_chain" else "0x1"
        if method == "eth_getTransactionReceipt":
            return tx
        if method == "eth_getBlockByNumber":
            return dict(hash=tx["blockHash"], number=hex(40), transactions=[word(12)], timestamp=hex(stamp))
        raise replay.StreamError("No indexed state")
    monkeypatch.setattr(replay, "read_rpc", fake)
    if mode == "reorg":
        async def changed(*args, **kwargs):
            raise replay.BlockChanged("Block changed")
        monkeypatch.setattr(replay, "snapshot", changed)
    rows, cards, _ = await replay.reconstruct_cases("ETH", [selection(1)], "https://fixture.invalid")
    p = cards[0]["provenance"]
    assert p["state_status"] == "missing" and risk_grade.historical(rows[0])["points"] is None
    assert rows[0]["review_final"] is False and not rows[0]["pre_state_exact"]
    if mode != "missing_state":
        assert "reserve_flow" not in p
        return
    path = save(tmp_path, *cards)
    assert flows.analyze(path)["cases"][0]["flow"]["net"] == str(-BIG)
    table = write_csv(tmp_path/"legs.csv", [dict(chain_id=1, block_number=40, transaction_index=0,
                      transaction_hash=word(12), block_hash=word(10), log_index=3, erc20=TOKEN,
                      from_address=address(1), to_address=address(2), value_string=str(BIG))])
    check = stage_c_cryo.audit(path, [table])
    assert check["account_flows"]["counts"] == {"matched": 1}
    assert check["counts"] == {"unavailable": 1}


def test_inconsistent_shared_transfer_invalid_even_when_both_ledgers_balance():
    from test_stage_c_cryo import with_account_flow
    c, _ = with_account_flow()
    p = c["provenance"]
    f = p["reserve_flow"]
    reserve.verify(f, p, c)
    t = f["transfers"][0]
    t["value"] = str(int(t["value"]) + 1)
    f["gross_in"] = t["value"]
    f["net"] = str(int(f["net"]) + 1)
    f["flow_hash"] = evidence.digest({k: v for k, v in f.items() if k != "flow_hash"})
    with pytest.raises(ValueError, match="Shared transfers"):
        reserve.verify(f, p, c)


def test_web_reconstruction_download_survives_round_trip_to_flow_audit(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from test_coin_entry import Cache
    monkeypatch.setattr(entry, "ROUND_DIR", tmp_path/"history")
    monkeypatch.setattr(main.app.state, "redis", Cache(), raising=False)
    monkeypatch.setattr(main.app.state, "http", object(), raising=False)
    inputs = [dict(selection(n), tx_hash=word(n + 100), block=40+n) for n in range(1, 6)]
    original = entry.freeze("ETH", inputs)
    stamp = hex(int(entry.timestamp(inputs[0]["event_time"]).timestamp()))

    async def fixture_rpc(client, url, method, params):
        if method == "eth_chainId":
            return "0x1"
        if method == "eth_getTransactionReceipt":
            n = int(params[0], 16) - 100
            return dict(receipt([]), blockNumber=hex(40+n), transactionHash=params[0], blockHash=word(20+n),
                        logs=[supply(n, 1), dict(transfer(n, 20, BIG, 3), address=TOKEN)])
        if method == "eth_getBlockByNumber":
            n = int(params[0], 16) - 40
            return dict(hash=word(20+n), number=params[0], transactions=[word(100+n)], timestamp=stamp)
        raise replay.StreamError("Missing historical state")

    monkeypatch.setattr(replay, "read_rpc", fixture_rpc)
    client = TestClient(main.app)
    url = f"/api/entry/ETH/cohorts/{original}"
    assert "replay_json" not in client.post(url, params={"include_replay": True}).json()
    response = client.post(url, params={"include_replay": True, "reconstruct": True})
    assert response.status_code == 200
    data = response.json()
    report = json.loads(data["replay_json"])
    assert report["trace_cohort"] == data["cohort"] != original
    assert report["source_cohort"] == original and report["exact_in_this_run"] == 0
    path = tmp_path/"download.json"
    path.write_bytes(data["replay_json"].encode())
    audit = flows.analyze(path)
    assert audit["coverage"] == {"account_transfers": 5}
    assert audit["unique_transfers"] == 5 and audit["transfers"][0]["value"] == str(BIG)
    frozen, _, _ = entry.saved_inputs("ETH", data["cohort"])
    assert frozen[0]["entry_case"]["provenance"]["reserve_flow"]["net"] == str(-BIG)
    assert "provenance" not in entry.saved_inputs("ETH", original)[2]["cases"][0]

    # The RQ1 report counts only evidence in the actual reviewer cohort. A late
    # completion stays in acquisition counts but is excluded from cutoff coverage.
    from experiments import stage_c_report
    from datetime import timedelta
    directory = tmp_path/"ETH"
    directory.mkdir()
    export = directory/"replay.json"
    export.write_bytes(path.read_bytes())
    end = entry.timestamp(report["completed_at_utc"])
    for lateness, expected in [(0, 5), (1, 0)]:
        cutoff = end - timedelta(microseconds=lateness)
        attempts = [dict(symbol="ETH", cutoff=cutoff, legacy=False, selection_cutoff=cutoff.isoformat(),
                         records=dict(lending=dict(status="ok", ended=cutoff.isoformat(), data=dict(cases=inputs)),
                                      wallets=dict(status="failed")))]
        rows = stage_c_report.collect(tmp_path, tmp_path, attempts=attempts)
        counts = stage_c_report.summary(rows)["transfer_evidence"]
        assert counts == dict(by_record={"account_transfers": 5}, distinct_with_ledger=5,
                              cutoff_denominator=5, distinct_by_cutoff=expected)
    report["cases"][0]["provenance"]["failure_reason"] = "different"
    report.pop("receipt_hash")
    export.write_text(evidence.canonical(dict(report, receipt_hash=evidence.digest(report))), encoding="utf-8")
    with pytest.raises(ValueError, match="frozen reviewer cohort"):
        stage_c_report.collect(tmp_path, tmp_path, attempts=attempts)
