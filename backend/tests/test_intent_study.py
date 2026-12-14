import asyncio
import json
import random

import pytest

from app.engines import sequence
from experiments import intent_study as study

T0 = 1_717_200_000   # 2024-06-01 00:00 UTC


def event(block, log, tx, kind, t=None, token="0xusdc"):
    return {"block": block, "log": log, "t": T0 + block * 12 if t is None else t, "tx": tx, "kind": kind,
            "token": token, "raw": 1, "platform": "Aave"}


EVENTS = [
    event(-60_000, 0, "old", "supply"),          # more than seven days before the target
    event(100, 5, "a", "supply"),
    event(200, 1, "b", "borrow"),
    event(300, 2, "same-block-before", "repay"),
    event(300, 7, "target", "borrow"),
    event(300, 8, "target", "supply", token="0xweth"),
    event(300, 9, "same-block-after", "withdraw"),
    event(400, 0, "later", "repay"),
]


def test_history_is_strictly_before_the_target_in_execution_order():
    target, history = sequence.split(EVENTS, "target")
    assert [e["kind"] for e in target] == ["borrow", "supply"]
    assert [tx[0]["tx"] for tx in history] == ["a", "b", "same-block-before"]   # oldest first
    assert sequence.split(EVENTS, "not-there") == ([], [])


def test_liquidation_collateral_units_and_standard_rpc_timestamp(monkeypatch):
    calls = []
    token = study.ETH_LIKE[0]
    collateral = study.onchain._topic(token)
    raw = f"{123456:064x}{2 * 10**18:064x}"
    async def rpc(_, method, params):
        calls.append((method, params))
        if method == "eth_getBlockByNumber":
            return {"timestamp": "0x90"}
        span = params[0]
        if span["topics"][0] != study.LIQUIDATION or int(span["fromBlock"], 16) != 1000:
            return []
        log = {"address": study.onchain.AAVE_POOL, "topics": [study.LIQUIDATION, collateral,
               study.onchain._topic(study.USDC), collateral], "blockNumber": "0x400",
               "logIndex": "0x1", "transactionHash": "0xAB", "data": "0x" + raw}
        return [log, dict(log, logIndex="0x2")]
    monkeypatch.setattr(study.onchain, "_rpc", rpc)
    events = asyncio.run(study.account_events(None, token, 1500))
    assert len(events) == 2
    assert [name for name, _ in calls].count("eth_getBlockByNumber") == 1
    spans = [params[0] for name, params in calls if name == "eth_getLogs"]
    assert [(s["fromBlock"], s["toBlock"]) for s in spans] == [
        ("0x0", hex(999)), ("0x0", hex(999)), (hex(1000), hex(1500)), (hex(1000), hex(1500))]
    assert sequence.split(events, "0xab")[0] == events
    assert events[0]["t"] == 144
    tokens = {token: {"symbol": "WETH", "decimals": 18}}
    assert "2.0000 WETH" in study._describe(events, tokens)
    del events[0]["amount_basis"]
    assert "legacy amount unavailable" in study._describe(events[:1], tokens)


def test_multi_operation_stratum_is_independent_of_log_order():
    pairs = [("tx", "who", kind) for kind in ("supply", "repay", "borrow")]
    assert study.choose(pairs, set(), 1) == study.choose(pairs[::-1], set(), 1)


def test_latest_fixed_preserves_recency_while_permuting_earlier_slots():
    history = [[event(i, 0, str(i), kind)] for i, kind in enumerate(("borrow", "supply", "repay"))]
    case = {**observation(), "history": history}
    prefix = len(sequence.features(case, "M3")) + len(sequence.KINDS)
    ordered = sequence.features(case, "M4")
    shuffled = sequence.features(case, "LATEST_FIXED", random.Random(1))
    assert ordered[:prefix] == shuffled[:prefix]
    assert ordered[prefix:] != shuffled[prefix:]


def test_concurrent_csv_saves_keep_both_labels(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(study, "RESULTS", tmp_path)
    path = tmp_path / "intent_labels_A.csv"
    path.write_text("id,cohort\none,scoped\ntwo,scoped\n")
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda key: study.save_label("A", key, "SAVINGS", "evidence"), ("one", "two")))
    assert study.read_labels()["A"] == {"one": "SAVINGS", "two": "SAVINGS"}


def test_legacy_csv_excludes_exact_only_and_unverified_liquidations():
    exact = {**observation(), "pre_state_status": "exact"}
    legacy = observation("liquidated", key="old")
    eligible, excluded = study.csv_population([exact, legacy, observation(key="valid")])
    assert [o["id"] for o in eligible] == ["valid"]
    assert set(excluded) == {"x", "old"}


def test_changing_anything_from_the_target_onward_leaves_the_history_alone():
    changed = [e if (e["block"], e["log"]) < (300, 7) else {**e, "kind": "liquidated", "raw": 99} for e in EVENTS]
    changed.append(event(300, 10, "new-later", "borrow"))
    assert sequence.split(changed, "target")[1] == sequence.split(EVENTS, "target")[1]


def test_history_keeps_only_the_last_twenty_transactions():
    many = [event(i, 0, f"tx{i}", "supply") for i in range(30)] + [event(40, 0, "target", "borrow")]
    history = sequence.split(many, "target")[1]
    assert [tx[0]["tx"] for tx in history] == [f"tx{i}" for i in range(10, 30)]


def observation(history_kind=None, label_time=T0, account="0xa", key="x"):
    history = [[event(1, 0, "h", history_kind, t=label_time - 3600)]] if history_kind else []
    return {"id": key, "account": account, "cohort": study.CONFIRMATORY, "t": label_time, "history": history,
            "tx_hash": f"0xt{key}", "state_is_stale": False, "stratum": "repay",
            "target": [event(9, 0, "t", "repay", t=label_time)],
            "pre_state": {"collateral_usd": 1000.0, "debt_usd": 400.0, "health_factor": 2.0}}


def test_each_model_adds_to_the_one_before_and_only_the_order_models_see_order():
    o = observation("borrow")
    sizes = {model: len(sequence.features(o, model)) for model in sequence.MODELS}
    assert sizes == {"M1": 8, "M2": 17, "M3": 28, "M4": 128, "SHUFFLED": 128, "LATEST_FIXED": 128}
    assert sequence.features(o, "M2")[:8] == sequence.features(o, "M1")
    two = {**o, "history": [[event(1, 0, "h1", "borrow")], [event(2, 0, "h2", "supply")]]}
    swapped = {**two, "history": two["history"][::-1]}
    assert sequence.features(two, "M3") == sequence.features(swapped, "M3")     # counts ignore order
    assert sequence.features(two, "M4")[:sizes["M3"]] == sequence.features(two, "M3")
    assert sequence.features(two, "M4") != sequence.features(swapped, "M4")
    assert sequence.features({**o, "pre_state": None}, "M2")[8:13] == [0.0, 0.0, 0.0, 0.0, 1.0]


def test_ratios_and_rules_require_comparable_amounts():
    o = observation()
    repay = dict(o["target"][0], raw=100, amount_usd=200)
    assert sequence._financial_ratios([repay], o["pre_state"]) == pytest.approx([sequence.math.log1p(.5), 0, 0, 0])
    assert sequence._financial_ratios(o["target"], o["pre_state"])[1] == 1
    borrow = dict(repay, tx="prior", kind="borrow", t=repay["t"]-1)
    assert study.rule_prediction(dict(o, target=[repay], history=[[borrow]])) == "SHORT_TERM_CYCLING"
    supply = dict(repay, kind="supply", token="weth", amount_usd=None)
    assert study.rule_prediction(dict(o, target=[dict(borrow, tx="t"), supply])) == "INSUFFICIENT"
    assert study.rule_prediction(dict(o, target=[dict(borrow, tx="t"), dict(supply, amount_usd=200)])) == "LEVERAGING"


def test_permutation_gain_means_seed_scores_and_reports_zero_for_identical_models():
    truth = ["LEVERAGING", "SAVINGS"]
    flipped = truth[::-1]
    gain = study.permutation_gain(["a", "b"], truth, truth, [truth, flipped])
    assert gain["seed_differences"] == [0, 1] and gain["difference"] == .5
    assert study.permutation_gain(["a", "a"], truth, truth, [truth, truth])["interval_95"] == [0, 0]


def test_macro_f1_kappa_and_the_reference_label():
    truth = ["LEVERAGING", "LEVERAGING", "DELEVERAGING", "REFINANCING"]
    assert study.macro_f1(truth, truth) == 1.0
    assert study.macro_f1(["LEVERAGING", "LEVERAGING"], ["LEVERAGING", "SAVINGS"]) == pytest.approx(2/3)
    # LEVERAGING: 1 hit, 1 claimed, 2 actual = 2/3; DELEVERAGING: 1 hit, 2 claimed, 1 actual = 2/3; REFINANCING 1; INSUFFICIENT absent.
    assert study.macro_f1(truth, ["LEVERAGING", "DELEVERAGING", "DELEVERAGING", "REFINANCING"]) == pytest.approx((2 / 3 + 2 / 3 + 1) / 3)
    assert study.kappa(["LEVERAGING", "REFINANCING"], ["LEVERAGING", "REFINANCING"]) == 1.0
    assert study.kappa(["LEVERAGING", "REFINANCING"], ["REFINANCING", "LEVERAGING"]) == -1.0
    labels = {"A": {"1": "LEVERAGING", "2": "REFINANCING", "3": "REFINANCING"}, "B": {"1": "LEVERAGING", "2": "DELEVERAGING"}}
    assert study.reference(labels) == {"1": "LEVERAGING", "2": "INSUFFICIENT"}          # 3 has one reviewer only


def synthetic(count, month, start):
    """Repayments whose label depends only on the history: a prior borrow means deleveraging."""
    rng, made, labels = random.Random(month), [], {}
    stamp = int(study.datetime(2024, month, 10, tzinfo=study.timezone.utc).timestamp())
    for i in range(count):
        prior = rng.choice(["borrow", "supply"])
        key = f"s{start + i}"
        made.append(observation(prior, stamp + i, account=f"0x{(start + i) % 15}", key=key))
        labels[key] = "DELEVERAGING" if prior == "borrow" else "REFINANCING"
    return made, labels


def test_the_comparison_finds_an_effect_that_was_built_into_synthetic_data():
    train, train_labels = synthetic(80, 3, 0)
    test, test_labels = synthetic(40, 11, 100)
    result = study.compare(train + test, train_labels | test_labels)
    assert (result["train"], result["test"], result["test_accounts"]) == (80, 40, 15)
    assert result["macro_f1"]["M3"] == 1.0 and result["macro_f1"]["M2"] < 0.8             # only history separates them
    low, high = result["history_gain"]["interval_95"]
    assert 0 < low <= result["history_gain"]["difference"] <= high
    split = study.compare(train + test, train_labels | test_labels, {"history": study.GROUPS["history"]})["by_group"]["history"]
    assert split == {"with prior history": {"cases": 40, "correct": split["with prior history"]["correct"]}}   # one side only
    assert split["with prior history"]["correct"]["M3"] == 40 > split["with prior history"]["correct"]["M2"]


def test_disagreement_counts_classes_operations_and_clashes():
    cases = [{"id": "1", "stratum": "borrow"}, {"id": "2", "stratum": "borrow"}, {"id": "3", "stratum": "repay"}]
    panel = {"human": {"1": "LEVERAGING", "2": "LEVERAGING", "3": "DELEVERAGING"},
             "claude": {"1": "LEVERAGING", "2": "INSUFFICIENT", "3": "DELEVERAGING"},
             "chatgpt": {"1": "LEVERAGING", "2": "INSUFFICIENT", "3": "DELEVERAGING"}}
    result = study.disagreement(panel, cases)
    assert result["per_class"]["LEVERAGING"] == {"chosen_by_any": 2, "chosen_by_all": 1, "by": {"human": 2, "claude": 1, "chatgpt": 1}}
    assert result["per_operation"] == {"borrow": {"cases": 2, "all_agree": 1}, "repay": {"cases": 1, "all_agree": 1}}
    assert result["clashes"]["human-claude"] == [{"first": "LEVERAGING", "second": "INSUFFICIENT", "cases": 1}]
    assert result["clashes"]["claude-chatgpt"] == []


def test_a_router_is_an_account_with_no_position_that_only_withdraws():
    withdrawals = [[event(i, 0, f"h{i}", "withdraw")] for i in range(3)]
    router = {"pre_state": {"collateral_usd": 0.0, "debt_usd": 0.0}, "history": withdrawals, "target": [event(9, 0, "t", "withdraw")]}
    assert study.is_router(router)
    assert not study.is_router({**router, "pre_state": {"collateral_usd": 5000.0, "debt_usd": 0.0}})
    assert not study.is_router({**router, "history": withdrawals[:2]})
    assert not study.is_router({**router, "target": [event(9, 0, "t", "repay")]})


def test_the_sample_is_reproducible_and_skips_used_transactions():
    pairs = [(f"0xtx{i}", f"0xacct{i % 4}", "borrow") for i in range(30)]
    picked = study.choose(pairs, {"0xtx3", "0xtx7"}, 10)
    assert picked == study.choose(pairs[::-1] + pairs, {"0xtx3", "0xtx7"}, 10)        # order and repeats do not matter
    assert len(picked) == 10 and not {"0xtx3", "0xtx7"} & {tx for tx, _, _ in picked}
    assert study.choose(pairs, set(), 99) != pairs and len(study.choose(pairs, set(), 99)) == 30


def test_a_label_sheet_keeps_its_rows_and_takes_new_cases(tmp_path, monkeypatch):
    made, _ = synthetic(3, 11, 0)
    monkeypatch.setattr(study, "OBSERVATIONS", tmp_path / "observations.json")
    monkeypatch.setattr(study, "RESULTS", tmp_path)
    study.OBSERVATIONS.write_text(json.dumps({"tokens": {}, "observations": made[:2]}))
    study.sheet()
    path = tmp_path / "intent_labels_A.csv"
    path.write_text(path.read_text().replace(",,\n", ",LEVERAGING,why\n", 1))            # the reviewer labels the first case
    study.OBSERVATIONS.write_text(json.dumps({"tokens": {}, "observations": made}))
    study.sheet()
    rows = path.read_text().splitlines()
    assert len(rows) == 4 and rows[1].endswith(",LEVERAGING,why") and rows[3].startswith("s2,")
    assert study.read_labels() == {"A": {"s0": "LEVERAGING"}, "B": {}}


def test_evaluate_reports_no_score_without_labels_from_both_reviewers(tmp_path, monkeypatch, capsys):
    from experiments import annotation

    made, _ = synthetic(4, 11, 0)
    monkeypatch.setattr(study, "OBSERVATIONS", tmp_path / "observations.json")
    monkeypatch.setattr(study, "RESULTS", tmp_path)
    monkeypatch.setattr(annotation, "DB_PATH", tmp_path / "rounds.sqlite3")
    study.OBSERVATIONS.write_text(json.dumps({"tokens": {}, "observations": made + [{**made[0], "id": "p", "cohort": "pilot"}]}))
    study.sheet()
    study.evaluate()
    status = json.loads((tmp_path / "intent_study.json").read_text())
    assert status["status"] == "BLOCKED" and status["macro_f1"] is None
    assert status["confirmatory"] == 4 and status["labels"] == {"A": 0, "B": 0}
    assert status["annotation"]["status"] == "NO_ROUND"
    assert status["eligible_exact_state"] == 0
    assert len(status["excluded_state"]) == 4
    assert "0xusdc" in (tmp_path / "intent_labels_A.csv").read_text()                     # unnamed tokens show by address


def test_the_dashboard_summary_counts_each_cohort_and_reports_labels_without_scoring():
    made = [{**o, "stratum": "repay"} for o in synthetic(4, 11, 0)[0]]
    pilot = {**made[0], "id": "p", "cohort": "pilot", "history": []}
    labels = {"A": {"s0": "LEVERAGING", "s1": "REFINANCING"}, "B": {"s0": "REFINANCING"}}
    result = study.summary(made + [pilot], {"counts": {r: len(v) for r, v in labels.items()}, "labelled_by_both": 1}, None)
    assert result["pilot"]["cases"] == 1 and result["pilot"]["with_history"] == 0
    assert result["confirmatory"]["cases"] == 4 and result["confirmatory"]["with_history"] == 4
    assert result["confirmatory"]["split"] == {"train": 0, "validation": 0, "test": 4}
    assert result["labels"] == {"A": 2, "B": 1} and result["labelled_by_both"] == 1 and result["label_rows"] == 4   # the pilot needs no label
    assert result["evaluation"] is None


def test_the_labelling_page_saves_one_reviewers_label_and_leaves_the_rest_alone(tmp_path, monkeypatch):
    made, _ = synthetic(3, 11, 0)
    monkeypatch.setattr(study, "OBSERVATIONS", tmp_path / "observations.json")
    monkeypatch.setattr(study, "RESULTS", tmp_path)
    study.OBSERVATIONS.write_text(json.dumps({"tokens": {}, "observations": made + [{**made[0], "id": "p", "cohort": "pilot"}]}))
    study.sheet()
    before = (tmp_path / "intent_labels_B.csv").read_bytes()
    assert [case["id"] for case in study.label_cases("A")] == ["s0", "s1", "s2"]          # the pilot is not labelled
    study.save_label("A", "s1", "LEVERAGING", "supply, then borrow")
    assert study.read_labels() == {"A": {"s1": "LEVERAGING"}, "B": {}}
    assert study.label_cases("A")[1]["evidence"] == "supply, then borrow" and study.label_cases("A")[0]["label"] == ""
    assert (tmp_path / "intent_labels_B.csv").read_bytes() == before
    study.save_label("A", "s1", "", "")
    assert study.read_labels()["A"] == {}
    with pytest.raises(ValueError):
        study.save_label("A", "s1", "MAYBE", "")
    with pytest.raises(KeyError):
        study.save_label("A", "nope", "REFINANCING", "")


def test_the_panel_takes_the_majority_and_measures_agreement():
    assert study.majority(["LEVERAGING", "SAVINGS", "LEVERAGING"]) == "LEVERAGING"
    assert study.majority(["LEVERAGING", "SAVINGS", "REFINANCING"]) == "INSUFFICIENT"
    same = {name: {"1": "LEVERAGING", "2": "SAVINGS"} for name in ("human", "claude", "chatgpt")}
    result = study.panel_agreement(same, ["1", "2"])
    assert result["fleiss_kappa"] == 1.0 and result["all_agree"] == 2 and result["pairs"]["human-claude"]["raw"] == 1.0
    mixed = {"human": {"1": "LEVERAGING", "2": "SAVINGS"}, "claude": {"1": "LEVERAGING", "2": "REFINANCING"},
             "chatgpt": {"1": "SAVINGS", "2": "INSUFFICIENT"}}
    result = study.panel_agreement(mixed, ["1", "2"])
    assert (result["all_agree"], result["two_agree"], result["none_agree"]) == (0, 1, 1)
    assert result["pairs"]["human-claude"]["raw"] == 0.5 and result["pairs"]["human-chatgpt"]["raw"] == 0.0
    # Fleiss: observed (1/3 + 0) / 2 = 1/6; chance = (2/6)^2 + (2/6)^2 + (1/6)^2 + (1/6)^2 = 5/18.
    assert result["fleiss_kappa"] == pytest.approx((1 / 6 - 5 / 18) / (1 - 5 / 18))


def test_the_panel_run_waits_for_all_three_annotators_and_is_saved_apart(tmp_path, monkeypatch, capsys):
    train, train_labels = synthetic(40, 3, 0)
    test, test_labels = synthetic(20, 11, 100)
    labels = train_labels | test_labels
    monkeypatch.setattr(study, "OBSERVATIONS", tmp_path / "observations.json")
    monkeypatch.setattr(study, "RESULTS", tmp_path)
    study.OBSERVATIONS.write_text(json.dumps({"tokens": {}, "observations": train + test}))
    study.sheet()
    lines = "id,label,evidence\n" + "".join(f"{key},{label},why\n" for key, label in labels.items())
    (tmp_path / study.AI_LABELS).write_text(lines)
    (tmp_path / study.GPT_LABELS).write_text(lines)
    study.evaluate_panel()
    blocked = json.loads((tmp_path / "intent_study_panel.json").read_text())
    assert blocked["status"] == "BLOCKED" and blocked["labelled"] == {"human": 0, "claude": 60, "chatgpt": 60}
    for key in labels:                                                # the human disagrees with both models everywhere
        study.save_label("A", key, "SAVINGS", "")
    study.evaluate_panel()
    done = json.loads((tmp_path / "intent_study_panel.json").read_text())
    assert done["status"] == "EVALUATED" and done["agreement"]["two_agree"] == 60 and done["macro_f1"]["M3"] == 1.0
    assert done["classes"]["test"] == {"SAVINGS": 20}
    assert done["agreement"]["pairs"]["claude-chatgpt"]["raw"] == 1.0 and done["agreement"]["pairs"]["human-claude"]["raw"] == 0.0
    assert not (tmp_path / "intent_study.json").exists()


def test_ai_labels_are_scored_apart_and_never_become_the_human_result(tmp_path, monkeypatch, capsys):
    train, train_labels = synthetic(40, 3, 0)
    test, test_labels = synthetic(20, 11, 100)
    old = {**train[0], "id": "old", "cohort": "main"}                                      # the superseded cohort
    monkeypatch.setattr(study, "OBSERVATIONS", tmp_path / "observations.json")
    monkeypatch.setattr(study, "RESULTS", tmp_path)
    study.OBSERVATIONS.write_text(json.dumps({"tokens": {}, "observations": train + test + [old]}))
    (tmp_path / study.AI_LABELS).write_text("id,label,evidence\n" + "".join(
        f"{key},{label},why\n" for key, label in (train_labels | test_labels).items()))
    study.evaluate_ai()
    status = json.loads((tmp_path / "intent_study_ai.json").read_text())
    assert status["status"] == "EVALUATED" and status["confirmatory"] == 60 and "Not a human" in status["label_source"]
    assert status["macro_f1"]["M3"] == 1.0 and sum(status["classes"]["test"].values()) == 20
    assert not (tmp_path / "intent_study.json").exists()
    assert study.read_labels() == {"A": {}, "B": {}}
