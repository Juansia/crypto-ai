"""Score actual analyst responses separately from the frozen risk_v4 replay."""
import csv
import json
import runpy

import pytest

from app import entry, risk_grade
from app.stage_c_evidence import BOOK, SCHEMA
from experiments import analyst_replay, empirical_readiness as study, stage_c_policy_replay as policy
from test_price_zones import risk_inputs


def packet(day=1):
    market, cases, wallets = risk_inputs()
    for case in cases:
        case["asset_contract"] = case["provenance"]["contract_or_mint"] = entry.ROUTES["ETH"][2]
    return dict(schema_version=SCHEMA, codebook_version=BOOK, policy_version="risk_v4",
                snapshot_time=f"2026-12-{day:02d}T08:00:00Z", symbol="ETH", market=market,
                cases=cases, wallets=wallets)


def make(tmp_path, values, *, references=False):
    packets, saved = [], []
    for i, value in enumerate(values):
        packets.append(tmp_path/f"p{i}.json")
        study.save(packets[-1], value)
        if references:
            saved.append(tmp_path/f"s{i}.json")
            study.save(saved[-1], policy.sensitivity(value))
    out = tmp_path/"kit"
    analyst_replay.make_kit(out, packets, saved or None)
    return out


def respond(kit, answers):
    with (kit/"analyst/responses.csv").open(encoding="utf-8", newline="") as handle:
        template = list(csv.reader(handle))
    path = kit.parent/"return.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(template[0])
        for row, answer in zip(template[1:], answers):
            writer.writerow([row[0], *answer])
    return path


def test_numeric_denominator_and_missingness_in_both_directions(tmp_path):
    data = [packet(i) for i in range(1, 6)]
    data[2]["wallets"].pop()
    data[3]["wallets"].pop()
    out = make(tmp_path, data)
    result = study.score_analyst(out, respond(out, [
        ("A", "ENTER", "80.0", ""), ("A", "WAIT", "WITHHELD", "C"),
        ("A", "WAIT", "75", "VETO"), ("A", "WAIT", "WITHHELD", "B"),
        ("A", "ENTER", "80.1", "")]))
    assert result["reference_source"] == "recomputed_risk_v4"
    assert result["numeric_n"] == 2 and result["numeric_accuracy"] == 0.5
    assert result["agreement"] == {"decision": 4/5, "withholding": 3/5, "reasons": 3/5}
    assert result["withholding"] == {"both_withheld": 1, "analyst_only": 1, "reference_only": 1}


def test_analyst_withholding_is_not_a_numeric_error(tmp_path):
    out = make(tmp_path, [packet(), packet(2)])
    result = study.score_analyst(out, respond(out, [
        ("A", "ENTER", "80", ""), ("A", "WAIT", "WITHHELD", "C")]))
    assert result["numeric_n"] == result["numeric_accuracy"] == 1
    assert result["withholding"]["analyst_only"] == 1
    result = study.score_analyst(out, respond(out, [("A", "WAIT", "WITHHELD", "B")] * 2))
    assert result["numeric_n"] == 0 and result["numeric_accuracy"] is None


def test_blinding_preserves_policy_and_excludes_answers(tmp_path, capsys):
    item = packet()
    item["result"] = {"decision": "ENTER", "score": 80}
    item["market"]["market_grade"]["points"] = 50
    item["market"]["market_grade"]["inputs"]["zones"]["points"] = 8
    item["cases"][0]["provenance"]["trace"]["answer"] = "ENTER"
    item["wallets"][0]["reason"] = "private answer"
    out = make(tmp_path, [item], references=True)
    folder = out/"analyst"
    assert not (folder/"key.json").exists()
    blind, = folder.glob("*.json")
    raw = blind.read_text(encoding="utf-8")
    for secret in ('"decision"', '"score"', '"points"', "ENTER", "private answer"):
        assert secret not in raw
    assert json.loads(raw)["market"]["trade_decision"] == "approve"
    runpy.run_path(str(folder/"zone_rule.py"), run_name="__main__")
    assert "Breakout retest held 8" in capsys.readouterr().out
    response = respond(out, [("new analyst", "ENTER", "80", "")])
    result = study.score_analyst(out, response)
    assert result["reference_source"] == "saved_replay"
    assert result["agreement"] == dict.fromkeys(("decision", "reasons", "withholding"), 1)
    (folder/"instructions.md").write_text("Changed", encoding="utf-8")
    with pytest.raises(ValueError, match="policy changed"):
        study.score_analyst(out, response)


@pytest.mark.parametrize("symbol", ["ETH", "HYPE", "SOL"])
def test_only_coordinator_keeps_raw_links_and_case_grades_are_preserved(tmp_path, symbol):
    p = packet()
    p["symbol"] = symbol
    network, protocol, reserve = entry.ROUTES[symbol]
    evm = symbol != "SOL"
    private = {reserve, "free-text-wallet-secret", "hidden-pivot", "hidden-trace",
               p["snapshot_time"], "receipt-secret", "hidden-stance"}
    inputs = p["market"]["market_grade"]["inputs"]
    inputs["zones"]["support"][0]["pivots"] = [{"tx": "hidden-pivot"}]
    inputs["stances"]["extra"] = "hidden-stance"
    p["market"]["lending"] = {"sources": [{"transaction": "receipt-secret"}]}
    for i, (case, wallet) in enumerate(zip(p["cases"], p["wallets"])):
        account = "0x" + "ab"*19 + f"{i:02d}" if evm else f"SolAccountPrivate{i}"
        tx = "0x" + "cd"*31 + f"{i:02d}" if evm else f"SolSignaturePrivate{i}"
        cid = f"unblinded-case-{i}"
        private.update((cid, account, account.upper(), tx, tx.upper(), reserve.upper()))
        case.update(case_id=cid, network=network, protocol=protocol,
                    account=account, tx_hash=tx, asset_contract=reserve)
        case["provenance"].update(network=network, account=account.upper() if evm else account,
                                  contract_or_mint=reserve.upper() if evm else reserve,
                                  tx_hash_or_signature=tx.upper() if evm else tx)
        case["provenance"]["trace"]["block_id"] = "hidden-trace"
        wallet.update(case_id=cid, account=account.upper() if evm else account,
                      account_data={"position": {"health_factor": 1.5 + i/10, "debt_usd": 25}},
                      details="free-text-wallet-secret")
    # Both within-observation linkage and the network's comparison rules matter.
    if not evm:
        p["cases"][0]["provenance"]["tx_hash_or_signature"] = p["cases"][0]["tx_hash"].upper()
        p["wallets"][2]["account"] = p["wallets"][2]["account"].upper()
    p["wallets"].reverse()
    p["cases"][1]["provenance"]["trace"]["liquidations"] = [{"log": "hidden-trace"}]
    out = make(tmp_path, [p], references=True)
    worker = out/"analyst"
    material = "".join(f.read_text(encoding="utf-8") for f in worker.rglob("*") if f.is_file())
    assert all(secret not in material for secret in private)
    path, = worker.glob("*.json")
    coded = policy.load(path)
    links = policy.load(out/"coordinator/linkage.json")[path.stem]
    assert links["symbol"] == symbol and links["origin"] == "legacy"
    assert links["snapshot_time"] == entry.timestamp(p["snapshot_time"]).isoformat()
    raw_grades, coded_grades = [analyst_replay._target(v) for v in (p, coded)]
    assert analyst_replay._answer(raw_grades) == analyst_replay._answer(coded_grades)
    assert raw_grades["reviewed_cases"] == raw_grades["usable_wallets"] == (5 if evm else 4)
    for i, (before, after) in enumerate(zip(p["cases"], coded["cases"])):
        assert risk_grade.historical(before) == risk_grade.historical(after)
        assert coded_grades["wallet_breakdown"].get(after["case_id"]) == (
            raw_grades["wallet_breakdown"].get(before["case_id"]))
        assert links["identifiers"][after["case_id"]] == before["case_id"]
        assert links["identifiers"][after["account"]].lower() == before["account"].lower()
        assert links["identifiers"][after["tx_hash"]].lower() == before["tx_hash"].lower()
        assert links["identifiers"][after["asset_contract"]].lower() == reserve.lower()
        assert (after["tx_hash"] == after["provenance"]["tx_hash_or_signature"]) == (evm or i != 0)
        assert (after["account"] == coded["wallets"][4-i]["account"]) == (evm or i != 2)
    assert len({case["account"] for case in coded["cases"]}) == 5


def test_swapped_grades_with_identical_total_cannot_pass_blinding(tmp_path, monkeypatch):
    source = packet()
    source["wallets"][0].update(health_factor=2)
    original = analyst_replay._blind

    def swap(packet, linkage):
        blind = original(packet, linkage)
        a, b = blind["wallets"][:2]
        a["details"], b["details"] = b["details"], a["details"]
        return blind

    monkeypatch.setattr(analyst_replay, "_blind", swap)
    with pytest.raises(ValueError, match="Blinding altered"):
        make(tmp_path, [source])
    assert not (tmp_path/"kit").exists()


def test_duplicate_time_mismatched_reference_and_policy(tmp_path):
    changed = packet()
    changed["snapshot_time"] = "2026-12-01T16:00:00+08:00"
    with pytest.raises(ValueError, match="Duplicate"):
        make(tmp_path, [packet(), changed])
    assert not (tmp_path/"kit").exists()
    saved = policy.sensitivity(packet(2))
    study.save(tmp_path/"ref.json", saved)
    with pytest.raises(ValueError, match="reference"):
        analyst_replay.make_kit(tmp_path/"kit", [tmp_path/"p0.json"], [tmp_path/"ref.json"])
    changed["policy_version"] = "pilot_v1"
    study.save(tmp_path/"wrong.json", changed)
    with pytest.raises(ValueError, match="risk_v4"):
        analyst_replay.make_kit(tmp_path/"kit", [tmp_path/"wrong.json"])


def test_reject_spliced_responses_and_changed_packet(tmp_path):
    out = make(tmp_path, [packet(), packet(2)])
    row = ("A", "ENTER", "80", "")
    with pytest.raises(ValueError, match="one analyst"):
        study.score_analyst(out, respond(out, [row, ("B", "ENTER", "80", "")]))
    responses = respond(out, [row, row])
    first = next((out/"analyst").glob("*.json"))
    first.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="packet changed"):
        study.score_analyst(out, responses)


@pytest.mark.parametrize("change", [{"symbol": "SOL"}, {"minimum_reviews": 1}, {"threshold": 75}])
def test_wrong_asset_or_gates_rejected_for_both_experiments(tmp_path, change):
    source = dict(packet(), **change)
    with pytest.raises(ValueError):
        make(tmp_path, [source])
    with pytest.raises(ValueError):
        policy.evidence_removal(source)
    assert not (tmp_path/"kit").exists()


@pytest.mark.parametrize("answer", [
    ("", "ENTER", "80", ""), ("A", "ENTER", "NaN", ""), ("A", "ENTER", "Infinity", ""),
    ("A", "ENTER", "-1", ""), ("A", "ENTER", "101", ""), ("A", "WAIT", "", "B"),
    ("A", "SKIP", "WITHHELD", "B"), ("A", "WAIT", "WITHHELD", "unknown")])
def test_invalid_response_rejected(tmp_path, answer):
    out = make(tmp_path, [packet()])
    with pytest.raises(ValueError):
        study.score_analyst(out, respond(out, [answer]))
