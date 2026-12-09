import pytest

from app.engines import tokenomics


def test_metrics():
    result = tokenomics.analyze(price=2.0, circulating_supply=400, max_supply=1000, tvl=100)
    assert result["market_cap"] == 800
    assert result["fdv"] == 2000
    assert result["float_pct"] == pytest.approx(40.0)
    assert result["mcap_to_tvl"] == pytest.approx(8.0)
    assert result["fdv_to_tvl"] == pytest.approx(20.0)
    assert result["flags"] == ["low_float", "high_fdv_to_tvl"]


def test_no_flags_for_fully_circulating_token_with_deep_tvl():
    result = tokenomics.analyze(price=1.0, circulating_supply=900, max_supply=1000, tvl=500)
    assert result["flags"] == []


def test_uncapped_supply_and_no_tvl():
    result = tokenomics.analyze(price=3000.0, circulating_supply=120e6)
    assert result["market_cap"] == 360e9
    assert result["fdv"] is None
    assert result["float_pct"] is None
    assert result["mcap_to_tvl"] is None
    assert result["flags"] == []
