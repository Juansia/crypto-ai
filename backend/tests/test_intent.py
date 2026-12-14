from app.engines import intent

HOUR = 3600


def event(hours, kind, asset, amount=1.0, platform="Aave", **extra):
    return {"t": int(hours * HOUR), "tx": f"0x{int(hours * 100):04x}", "kind": kind, "platform": platform,
            "asset": asset, "amount": amount, **extra}


def send(hours, asset, amount, to="0xabc", to_name=None, lender=None):
    return event(hours, "send", asset, amount, platform=None, to=to, to_name=to_name, lender=lender)


def labels(events):
    return [(b["asset"], b["intent"], b["verified"]) for b in intent.classify(events)]


def test_borrow_then_buy_and_deposit_then_borrow_again_is_leverage():
    # Borrow USDC -> buy ETH -> deposit ETH -> borrow again.
    events = [event(0, "supply", "WETH", 10), event(1, "borrow", "USDC", 10_000),
              send(1.1, "USDC", 10_000, to_name="UniswapV3Pool"), event(1.2, "supply", "WETH", 4.8),
              event(1.3, "borrow", "USDC", 5_000)]
    first, second = intent.classify(events)
    assert (first["intent"], first["verified"]) == ("leverage_expansion", True)
    assert first["reason"] == ("Supplied 4.8 WETH as new collateral after borrowing USDC, then borrowed again: "
                               "a leveraged long on WETH")
    assert (first["direction"], first["supplied"]) == ("long", "WETH")
    assert (first["t"], first["tx"], first["asset"], first["amount"]) == (HOUR, "0x0064", "USDC", 10_000)
    assert second["intent"] == "unclassified"                     # nothing followed the second borrow
    assert second["reason"] == "No related action in the 24 hours after the borrow"
    assert (second["direction"], second["supplied"]) == (None, None)


def test_leverage_direction_depends_on_which_side_is_a_stablecoin():
    # Seen live (0xd48738c3...): borrow WETH, sell it, supply USDT. A rise in ETH is the danger.
    def leverage(borrowed, supplied):
        (borrow,) = intent.classify([event(0, "borrow", borrowed), event(1, "supply", supplied, 2_333)])
        return borrow["intent"], borrow["direction"], borrow["reason"].split(": ")[-1]

    assert leverage("WETH", "USDT") == ("leverage_expansion", "short", "a leveraged short on WETH")
    assert leverage("WETH", "WBTC") == ("leverage_expansion", "pair", "long WBTC against WETH")
    assert leverage("USDT", "sUSDe") == ("leverage_expansion", "stable", "a stablecoin loop")
    assert leverage("PYUSD", "cbBTC") == ("leverage_expansion", "long", "a leveraged long on cbBTC")


def test_borrow_then_repay_on_another_platform_is_refinancing():
    # Borrow USDC -> repay debt on another platform.
    assert labels([event(0, "borrow", "USDC", 5_000), event(0.5, "repay", "USDC", 5_000, platform="Spark")]) == [
        ("USDC", "refinancing", True)]


def test_sending_the_loan_to_another_lender_is_unverified_refinancing():
    events = [event(0, "borrow", "USDC", 5_000), send(0.5, "USDC", 5_000, lender="Compound V3 (USDC market)")]
    (borrow,) = intent.classify(events)
    assert (borrow["intent"], borrow["verified"]) == ("refinancing", False)
    assert borrow["reason"] == ("Sent 5,000 USDC to Compound V3 (USDC market); "
                                "whether it repaid a debt there is not verified")


def test_repaying_a_different_asset_on_aave_is_a_debt_switch():
    assert labels([event(0, "borrow", "USDC"), event(1, "repay", "DAI")]) == [("USDC", "refinancing", True)]


def test_debt_switch_in_one_transaction_repays_before_it_borrows():
    # Seen live: the old USDT debt is repaid first, then the USDC that paid for it is borrowed, in one transaction.
    (borrow,) = intent.classify([event(5, "repay", "USDT", 9_180_290), event(5, "borrow", "USDC", 9_179_060)])
    assert (borrow["intent"], borrow["verified"]) == ("refinancing", True)
    assert borrow["reason"] == "Repaid 9,180,290 USDT of Aave debt with the USDC loan: the debt changed asset"


def test_one_repayment_explains_one_borrow_only():
    # Seen live: a loan is bridged away, and minutes later a separate debt switch happens in one transaction.
    events = [event(0, "borrow", "USDC", 500_000), send(0.03, "USDC", 500_075, to_name="USDCTokenPoolProxy"),
              event(0.05, "repay", "USDT", 9_180_290), event(0.05, "borrow", "USDC", 9_179_060)]
    first, second = intent.classify(events)
    assert first["intent"] == "unclassified"
    assert first["reason"] == "Sent 500,075 USDC to USDCTokenPoolProxy; no purpose can be read from that"
    assert second["intent"] == "refinancing"


def test_collateral_supplied_after_the_next_borrow_belongs_to_that_borrow():
    events = [event(0, "borrow", "USDC"), event(1, "borrow", "USDT"), event(2, "supply", "WETH", 3)]
    assert labels(events) == [("USDC", "unclassified", False), ("USDT", "leverage_expansion", True)]


def test_the_largest_transfer_is_the_one_reported():
    events = [event(0, "borrow", "USDT", 68_050), send(0.02, "USDT", 10, to="0x79EF"), send(23, "USDT", 68_022.8, to="0x79EF")]
    assert intent.classify(events)[0]["reason"] == "Sent 68,023 USDT to 0x79EF; no purpose can be read from that"


def test_loan_repaid_before_anything_else_is_not_leverage():
    # An arbitrage pattern seen live: supply, borrow, repay, withdraw, then the next cycle supplies again.
    events = [event(0, "supply", "WETH"), event(0, "borrow", "USDT"), event(0.01, "repay", "USDT"),
              event(0.01, "withdraw", "WETH"), event(0.5, "supply", "WETH")]
    assert labels(events) == [("USDT", "repaid", True)]


def test_loan_sent_to_an_unknown_address_is_unclassified():
    (borrow,) = intent.classify([event(0, "borrow", "USDT", 4_500), send(0.05, "USDT", 4_500, to="0x98299D9B")])
    assert borrow["intent"] == "unclassified"
    assert borrow["reason"] == "Sent 4,500 USDT to 0x98299D9B; no purpose can be read from that"


def test_actions_outside_the_window_or_before_the_borrow_do_not_count():
    events = [event(0, "supply", "WETH"), event(1, "borrow", "USDC"), event(26, "supply", "WETH")]
    assert labels(events) == [("USDC", "unclassified", False)]


def test_depositing_the_borrowed_asset_itself_is_not_leverage():
    assert labels([event(0, "borrow", "USDC"), event(1, "supply", "USDC")]) == [("USDC", "unclassified", False)]


def test_borrows_on_other_platforms_are_not_labelled():
    assert labels([event(0, "borrow", "DAI", platform="Spark")]) == []


def borrowed(intent_name, days_ago, now=100 * 86_400, asset="USDC", direction=None, supplied=None):
    if intent_name == "leverage_expansion" and direction is None:
        direction, supplied = "long", "WETH"
    return {"t": now - days_ago * 86_400, "intent": intent_name, "asset": asset,
            "direction": direction, "supplied": supplied}


NOW = 100 * 86_400


def test_alert_from_health_factor_alone():
    assert intent.alert(None, [], NOW) == {"level": "none", "health_factor_only": "none", "reasons": []}
    assert intent.alert(3.06, [], NOW)["level"] == "low"
    assert intent.alert(1.35, [], NOW)["level"] == "elevated"
    assert intent.alert(1.05, [], NOW)["level"] == "high"


def test_recent_leverage_raises_the_alert_one_level():
    result = intent.alert(1.8, [borrowed("leverage_expansion", 3)], NOW)
    assert (result["level"], result["health_factor_only"]) == ("elevated", "low")
    assert result["reasons"] == ["Recent borrowing was turned into new collateral: a leveraged long on WETH. "
                                 "A fall in WETH weakens this position faster."]
    assert intent.alert(1.35, [borrowed("leverage_expansion", 3)], NOW)["level"] == "high"
    assert intent.alert(1.05, [borrowed("leverage_expansion", 3)], NOW)["level"] == "high"   # already the top level


def test_old_leverage_and_other_intents_do_not_raise_the_alert():
    assert intent.alert(1.8, [borrowed("leverage_expansion", 45)], NOW)["level"] == "low"
    assert intent.alert(1.8, [borrowed("repaid", 1), borrowed("unclassified", 1)], NOW) == {
        "level": "low", "health_factor_only": "low", "reasons": []}


def test_refinancing_adds_a_note_without_changing_the_level():
    result = intent.alert(1.35, [borrowed("refinancing", 2)], NOW)
    assert (result["level"], result["health_factor_only"]) == ("elevated", "elevated")
    assert "refinancing" in result["reasons"][0]


def test_leverage_without_debt_left_raises_nothing():
    assert intent.alert(None, [borrowed("leverage_expansion", 1)], NOW)["level"] == "none"


def test_asset_casing_and_unpriced_action_before_priced_evidence():
    events = [event(0, "borrow", "USDC", 100), event(1, "supply", "WETH", 1),
              event(2, "repay", "usdc", 100)]
    assert intent.classify(events)[0]["repaid_at"] == 2 * HOUR
    assert intent.classify(events, require_materiality=True)[0]["intent"] == "repaid"


def test_alert_at_replay_time_waits_for_evidence_and_stops_after_repayment():
    events = [event(1, "borrow", "USDC.e", 100_000), event(2, "repay", "USDC.e", 1),
              event(3, "supply", "WETH", 20), event(4, "repay", "USDC.e", 100_000)]
    borrows = intent.classify(events)
    assert borrows[0]["direction"] == "long"
    for hour, expected in [(0, "low"), (2, "low"), (3, "elevated"), (4, "low")]:
        assert intent.alert(1.8, borrows, hour * HOUR)["level"] == expected
    assert intent.alert(8.0, borrows, 3 * HOUR)["level"] == "low"


def test_wad_boundary_uses_configured_threshold(monkeypatch):
    monkeypatch.setattr(intent, "HF_HIGH", 1.25)
    assert intent.alert(1.25, [], NOW, raw_wad=125 * 10**16 - 1)["level"] == "high"
    assert intent.alert(1.25, [], NOW, raw_wad=125 * 10**16)["level"] == "elevated"


def test_alert_names_the_price_move_that_hurts_each_direction():
    borrows = [borrowed("leverage_expansion", 1, asset="WETH", direction="short", supplied="USDT"),
               borrowed("leverage_expansion", 2, asset="USDT", direction="long", supplied="WETH"),
               borrowed("leverage_expansion", 3, asset="USDC", direction="long", supplied="cbBTC"),
               borrowed("leverage_expansion", 4, asset="WETH", direction="pair", supplied="WBTC"),
               borrowed("leverage_expansion", 5, asset="USDT", direction="stable", supplied="sUSDe")]
    result = intent.alert(1.8, borrows, NOW)
    assert result["level"] == "elevated"                        # one level up, whatever the direction
    assert result["reasons"] == [
        "Recent borrowing was turned into new collateral: a leveraged long on WETH, cbBTC. "
        "A fall in WETH, cbBTC weakens this position faster.",
        "Recent borrowing of WETH was followed by new stablecoin collateral: a leveraged short. "
        "A rise in WETH weakens this position faster.",
        "Recent borrowing built a pair position: long WBTC against WETH. "
        "The collateral falling against the borrowed asset weakens this position faster.",
        "Recent stablecoin borrowing was supplied as other stablecoin collateral. "
        "Debt grew; a stablecoin losing its peg would weaken this position."]
