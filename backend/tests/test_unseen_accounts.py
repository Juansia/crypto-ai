"""Regression checks for temporal and unseen-account evaluation membership."""
from datetime import datetime, timezone

import pytest

from experiments import intent_study as study


def observation(key, month, account, transaction=None):
    stamp = int(datetime(2024, month, 10, tzinfo=timezone.utc).timestamp())
    return {
        "id": key, "account": account, "t": stamp, "tx_hash": transaction or f"0xtx{key}",
        "target": [{"kind": "supply", "token": "0xweth", "t": stamp}], "history": [],
        "pre_state": {"collateral_usd": 10, "debt_usd": 0, "health_factor": None},
        "state_is_stale": False,
    }


@pytest.fixture(autouse=True)
def bounded_bootstrap(monkeypatch):
    monkeypatch.setattr(study, "RESAMPLES", 40)


def labels(rows):
    return {row["id"]: "SAVINGS" for row in rows}


def test_unseen_accounts_excludes_training_and_validation_accounts_case_insensitively():
    rows = [observation("train", 1, "0xAbC"), observation("validation", 9, "0xDef"),
            observation("seen_train", 11, "0xaBC"), observation("seen_validation", 12, "0xDEF"),
            observation("new_1", 11, "0x987"), observation("new_2", 12, "0x987")]
    result = study.compare(rows, labels(rows), {"history": study.GROUPS["history"]})

    assert result["status"] == "EVALUATED"
    assert (result["train"], result["test"], result["test_accounts"]) == (1, 4, 3)
    unseen = result["unseen_accounts"]
    assert unseen["status"] == "EVALUATED"
    assert (unseen["test"], unseen["test_accounts"], unseen["excluded_cases"]) == (2, 1, 2)
    assert {row["id"]: row["seen_in"] for row in unseen["excluded"]} == {
        "seen_train": ["train"], "seen_validation": ["validation"],
    }
    assert [row["id"] for row in result["split_manifest"]["unseen_accounts"]] == ["new_1", "new_2"]
    assert unseen["by_group"]["history"]["no prior history"]["cases"] == 2
    assert unseen["history_gain"]["interval_95"] == [0.0, 0.0]
    assert all(set(result["predictions"][key]["models"]) == {"RULES", *study.sequence.MODELS} for key in ("new_1", "new_2"))


def test_accounts_with_earlier_unlabelled_or_missing_target_rows_are_already_seen():
    rows = [observation("train", 2, "0xa"), observation("unlabelled", 8, "0xb"),
            {**observation("missing_target", 9, "0xc"), "target": []},
            observation("seen_b", 11, "0xB"), observation("seen_c", 12, "0xC"),
            observation("new", 12, "0xd"), observation("unlabelled_test", 11, "0xe"),
            {**observation("empty_test", 11, "0xf"), "target": []}]
    available = labels(rows)
    del available["unlabelled"]
    del available["unlabelled_test"]
    result = study.compare(rows, available)

    assert result["test"] == 3
    assert result["unseen_accounts"]["test"] == 1
    assert {row["id"] for row in result["unseen_accounts"]["excluded"]} == {"seen_b", "seen_c"}
    assert result["split_manifest"]["validation"] == []


def test_linked_transaction_rows_cannot_cross_time_partitions():
    rows = [observation("train", 3, "0xa"), observation("cross_train", 8, "0xb", "0xAbCd"),
            observation("cross_validation", 10, "0xc", "0xabCD"),
            observation("cross_test", 11, "0xd", "0xABCD"), observation("test", 12, "0xe")]
    result = study.compare(rows, labels(rows))

    assert (result["train"], result["test"], result["unseen_accounts"]["test"]) == (1, 1, 1)
    excluded = result["split_manifest"]["excluded_cross_partition_transactions"]
    assert {row["id"] for row in excluded} == {"cross_train", "cross_validation", "cross_test"}
    assert {row["transaction"] for row in excluded} == {"0xabcd"}
    assert set(result["predictions"]) == {"test"}


def test_linked_rows_in_one_partition_remain_together():
    rows = [observation("train", 3, "0xa"), observation("target_1", 11, "0xb", "0xAbCd"),
            observation("target_2", 11, "0xc", "0xabCD")]
    result = study.compare(rows, labels(rows))
    assert result["test"] == result["unseen_accounts"]["test"] == 2
    assert result["split_manifest"]["excluded_cross_partition_transactions"] == []


def test_no_unseen_accounts_keeps_temporal_result_and_reports_no_estimate():
    rows = [observation("train", 2, "0xa"), observation("test", 12, "0xA")]
    result = study.compare(rows, labels(rows))
    assert result["status"] == "EVALUATED" and result["macro_f1"]["M1"] == 1
    unseen = result["unseen_accounts"]
    assert unseen["status"] == "UNAVAILABLE"
    assert unseen["test"] == 0 and unseen["macro_f1"] is None and unseen["history_gain"] is None
    assert unseen["blocked_by"] and result["split_manifest"]["unseen_accounts"] == []


@pytest.mark.parametrize("months", [[], [2], [11]])
def test_missing_train_or_test_returns_blocked_without_fitting(months, monkeypatch):
    rows = [observation(str(month), month, f"0x{month}") for month in months]

    def unexpected_fit(*args, **kwargs):
        pytest.fail("An empty partition must be reported before fitting.")

    monkeypatch.setattr(study, "fit", unexpected_fit)
    result = study.compare(rows, labels(rows))
    assert result["status"] == "BLOCKED" and result["macro_f1"] is None and result["blocked_by"]
    assert result["unseen_accounts"]["status"] == "UNAVAILABLE"


def test_bootstrap_receives_normalized_addresses_for_both_populations(monkeypatch):
    rows = [observation("train", 2, "0xa"), observation("seen", 11, "0xA"),
            observation("new_1", 11, "0xAB"), observation("new_2", 12, "0xab")]
    sampled = []
    original = study.bootstrap

    def capture(accounts, truth, ours, base, seed=0):
        sampled.append(accounts)
        return original(accounts, truth, ours, base, seed)

    monkeypatch.setattr(study, "bootstrap", capture)
    study.compare(rows, labels(rows))
    assert sampled == [["0xa", "0xab", "0xab"], ["0xa", "0xab", "0xab"],
                       ["0xab", "0xab"], ["0xab", "0xab"]]
