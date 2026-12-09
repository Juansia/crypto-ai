from datetime import datetime, timezone

from app.eth_prediction import select


def test_selects_two_sided_near_spot_and_excludes_expired_or_outside_horizon():
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    base = dict(ticker="KXETHD-TEST", floor_strike=1650, close_time="2026-12-01T00:00:00Z",
                status="active", strike_type="greater", yes_bid_dollars="0.42", yes_ask_dollars="0.45")
    invalid = [dict(base, close_time=date) for date in ("2026-11-29T00:00:00Z", "2026-12-08T00:00:00Z")]
    invalid.extend([dict(base, strike_type="between"), dict(base, yes_bid_dollars="0.46")])
    assert select(invalid, 1651, now)["status"] == "no_eligible_quote"
    q = select([*invalid, dict(base, floor_strike=1800), base], 1651, now)["quote"]
    assert (q["strike_usd"], q["yes_bid_cents"], q["yes_ask_cents"]) == (1650, 42, 45)
