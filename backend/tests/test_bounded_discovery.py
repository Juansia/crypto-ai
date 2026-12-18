"""Discovery bounds apply to adapter responses, not the whole lending population."""
from unittest.mock import AsyncMock

import pytest

from app import entry_ethereum as eth, entry_hype as hype, entry_sol as sol
from app.stage_a_artifacts import write
from experiments import stage_c_report as report


@pytest.mark.anyio
async def test_archive_and_returned_reserve_logs_stay_separate(monkeypatch):
    monkeypatch.setattr(eth, "_archived", lambda *args: [])
    monkeypatch.setattr(eth, "MAX_WINDOWS", 1)
    monkeypatch.setattr(eth.onchain, "_rpc", AsyncMock(return_value=[dict(removed=True, topics=[])]))
    result = await eth.loan_cases(None, eth.STUDY_END, "ETH")
    info = result["search_audit"]
    assert not result["cases"] and info["archive_matches"] == 0
    assert info["windows"] == [dict(first_block=eth.LAST_STUDY_BLOCK-eth.LOG_WINDOW+1,
                                    last_block=eth.LAST_STUDY_BLOCK, returned_logs=1)]


@pytest.mark.anyio
async def test_partial_hyperlend_scan_preserves_only_received_windows(monkeypatch):
    monkeypatch.setattr(hype, "_anchor", AsyncMock(return_value=(9000, 0)))
    monkeypatch.setattr(hype, "_rpc", AsyncMock(side_effect=[[{"removed": True}], ValueError()]))
    info = (await hype.loan_cases(None, eth.STUDY_END))["search_audit"]
    assert info["interrupted"] and info["max_windows"] == 8
    assert info["windows"] == [dict(first_block=4905, last_block=9000, returned_logs=1)]


@pytest.mark.anyio
async def test_kamino_signature_counts_survive_zero_selected_accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(sol, "_archived", lambda before: [])
    monkeypatch.setattr(sol, "_rpc", AsyncMock(return_value=[{"err": True}]))
    result = await sol.loan_cases(None, eth.STUDY_END)
    info = result["search_audit"]
    assert info["signature_page_sizes"] == [1]
    assert info["selected_signatures"] == info["transactions_inspected"] == 0
    write(tmp_path / "observations/SOL/lending.json", dict(status="ok", data=dict(result, discovered=0)))
    stats = report.summary(report.collect(tmp_path, tmp_path / "empty"))
    assert stats["raw_search_total"] is None and stats["discovered"] == 0
    assert stats["bounded_searches"][0]["search"] == info
