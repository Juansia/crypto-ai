"""Transaction decoding and per-transaction intent, on sequences modelled on real wallets (2026-11)."""
from app.engines import actions, intent

MIN = 60
UNISWAP = {"hash": "0x0000000000004444c5dc75cb358380d2e3de08a90", "name": "PoolManager", "entity": "Uniswap"}
GATEWAY = {"hash": "0xd01607c3c5ecaba394d8be377a08590149325722", "name": "WrappedTokenGatewayV3", "entity": None}
AAVE_USDT = {"hash": "0x23878914efe38d27c4d67ab83ed1b93a74d4086a", "name": "Aave v3 USDT", "entity": None}
STRANGER = {"hash": "0x225a38bc71102999dd13478bfabd7c4d53f2dc17", "name": None, "entity": None}


def flow(minutes, tx, asset, amount, party, deposit=None):
    return {"tx": tx, "t": minutes * MIN, "asset": asset, "amount": amount, "deposit": deposit, "party": party}


def pool(minutes, tx, kind, asset, amount, platform="Aave"):
    return {"tx": tx, "t": minutes * MIN, "kind": kind, "platform": platform, "asset": asset, "amount": amount}


def run(flows, events):
    borrows = intent.classify(sorted(events, key=lambda e: e["t"]))
    return actions.explain(actions.decode(flows, events, {}), borrows)


def test_leverage_loop_borrow_swap_supply_borrow_again():
    # 0xd48738c3..., 2026-11-04 16:42-16:53: borrow USDT, swap to ETH on Uniswap, deposit ETH, borrow again.
    events = [pool(0, "0xb1", "borrow", "USDT", 1500), pool(4, "0xs1", "supply", "WETH", 0.61),
              pool(6, "0xb2", "borrow", "USDT", 1500)]
    flows = [flow(0, "0xb1", "USDT", 1500, AAVE_USDT),
             flow(2, "0xw1", "USDT", -1500, UNISWAP), flow(2, "0xw1", "ETH", 0.6105, UNISWAP),
             flow(4, "0xs1", "ETH", -0.61, GATEWAY),                     # deposit ETH through the gateway
             flow(6, "0xb2", "USDT", 1500, AAVE_USDT)]
    first, swap, supply, second = run(flows, events)
    assert first["what"] == "Borrowed 1,500 USDT on Aave"
    assert first["intent"] == "leverage" and first["linked_to"] is None
    assert swap["what"] == "Swapped 1,500 USDT for 0.6105 ETH on Uniswap"
    assert (swap["intent"], swap["linked_to"]) == ("leverage", "0xb1")
    assert swap["reason"] == "Bought WETH with the borrowed USDT, to supply it as collateral"
    assert supply["what"] == "Supplied 0.61 WETH on Aave"                # ETH sent to the gateway is not a trade
    assert (supply["intent"], supply["linked_to"]) == ("leverage", "0xb1")
    assert second["intent"] == "borrow"                                 # nothing followed it


def test_deleverage_withdraw_through_gateway_sell_and_repay():
    # 0xd48738c3..., 2026-11-01: aWETH to the gateway (ETH back), ETH sold for USDT on Uniswap, USDT repaid on Aave.
    events = [pool(3, "0xr", "repay", "USDT", 2243.6)]
    flows = [flow(0, "0xw", "WETH", -1.0, GATEWAY, deposit="Aave"), flow(0, "0xw", "ETH", 1.0, GATEWAY),
             flow(1, "0xs", "ETH", -1.0, UNISWAP), flow(1, "0xs", "USDT", 2243.6, UNISWAP),
             flow(3, "0xr", "USDT", -2243.6, AAVE_USDT)]
    withdraw, swap, repay = run(flows, events)
    assert withdraw["what"] == "Withdrew 1 WETH on Aave"
    assert withdraw["intent"] == "remove_collateral"
    assert swap["what"] == "Swapped 1 ETH for 2,244 USDT on Uniswap"
    assert (swap["intent"], swap["reason"]) == ("deleverage", "Sold ETH taken out of collateral to repay USDT debt")
    assert (repay["intent"], repay["linked_to"]) == ("deleverage", "0xs")


def test_refinancing_borrow_then_repay_on_spark():
    # 0x00a36bf3..., 2026-11-09: borrow 10,505 USDC on Aave, repay the same on Spark two minutes later.
    events = [pool(0, "0xb", "borrow", "USDC", 10505.2), pool(2, "0xr", "repay", "USDC", 10505.2, platform="Spark")]
    flows = [flow(0, "0xb", "USDC", 10505.2, AAVE_USDT), flow(2, "0xr", "USDC", -10505.2, STRANGER)]
    borrow, repay = run(flows, events)
    assert (borrow["intent"], borrow["reason"]) == ("refinancing", "Repaid USDC debt on Spark with the Aave loan")
    assert repay["what"] == "Repaid 10,505 USDC on Spark"
    assert (repay["intent"], repay["linked_to"]) == ("refinancing", "0xb")


def test_position_moved_in_one_transaction_is_one_refinancing_record():
    # 0x3b0e0185..., 2026-10-30: one transaction repays Spark, moves the collateral, borrows on Aave.
    events = [pool(0, "0xm", "repay", "WETH", 1072, "Spark"), pool(0, "0xm", "withdraw", "wstETH", 949.8, "Spark"),
              pool(0, "0xm", "supply", "wstETH", 949.8), pool(0, "0xm", "borrow", "WETH", 1072)]
    (moved,) = run([], events)
    assert moved["what"] == ("Repaid 1,072 WETH on Spark; Withdrew 949.8 wstETH on Spark; "
                             "Supplied 949.8 wstETH on Aave; Borrowed 1,072 WETH on Aave")
    assert moved["intent"] == "refinancing"


def test_sends_receipts_and_unlinked_swaps():
    flows = [flow(0, "0xa", "USDT", -2000, STRANGER), flow(5, "0xb", "USDC", 300, STRANGER),
             flow(9, "0xc", "ETH", -0.1, UNISWAP), flow(9, "0xc", "PEPE", 1e9, UNISWAP)]
    sent, received, trade = run(flows, [])
    assert (sent["what"], sent["intent"]) == ("Sent 2,000 USDT to 0x225a…dc17", "transfer_out")
    assert (received["what"], received["intent"]) == ("Received 300 USDC from 0x225a…dc17", "transfer_in")
    assert (trade["what"], trade["intent"]) == ("Swapped 0.1 ETH for 1,000,000,000 PEPE on Uniswap", "trade")


def test_movements_before_the_covered_period_are_left_out():
    flows = [flow(0, "0xold", "USDT", -5, STRANGER), flow(10, "0xnew", "USDT", -5, STRANGER)]
    assert [record["tx"] for record in actions.decode(flows, [], {}, since=10 * MIN)] == ["0xnew"]


def test_only_the_first_repayment_after_a_refinancing_loan_is_linked_to_it():
    # 0x00a36bf3..., 2026-11-09: later repayments were paid from other swaps, not from the loan.
    events = [pool(0, "0xb", "borrow", "USDC", 10505.2), pool(2, "0xr1", "repay", "USDC", 10505.2, platform="Spark"),
              pool(13, "0xr2", "repay", "USDT", 12045)]
    flows = [flow(0, "0xb", "USDC", 10505.2, AAVE_USDT), flow(2, "0xr1", "USDC", -10505.2, STRANGER),
             flow(13, "0xr2", "USDT", -12045, AAVE_USDT)]
    _, first, later = run(flows, events)
    assert (first["intent"], first["linked_to"]) == ("refinancing", "0xb")
    assert (later["intent"], later["linked_to"]) == ("repay_debt", None)


def test_debt_switch_through_a_swap_links_the_swap_to_the_loan():
    # 0xd48738c3..., 2026-11-09 12:37: borrow USDT, swap it to ETH, repay the WETH debt.
    events = [pool(0, "0xb", "borrow", "USDT", 1000), pool(3, "0xr", "repay", "WETH", 0.27)]
    flows = [flow(0, "0xb", "USDT", 1000, AAVE_USDT),
             flow(1, "0xs", "USDT", -1000, UNISWAP), flow(1, "0xs", "ETH", 0.47, UNISWAP),
             flow(3, "0xr", "ETH", -0.27, GATEWAY)]
    borrow, swap, repay = run(flows, events)
    assert borrow["intent"] == "refinancing"
    assert (swap["intent"], swap["linked_to"]) == ("refinancing", "0xb")
    assert (repay["intent"], repay["linked_to"]) == ("refinancing", "0xb")


def test_dust_is_ignored_and_a_market_maker_is_not_the_venue():
    mev = {"hash": "0xeff6000000000000000000000000000000000167", "name": None, "entity": "MEV Bot: 0xeff6...167"}
    router = {"hash": "0x66a9893cc07d91d95644aedd05d03f95e1dba8af", "name": "UniversalRouter", "entity": None}
    flows = [flow(0, "0xd", "ETH", 1e-18, STRANGER),
             flow(1, "0xs", "USDT", -810, router), flow(1, "0xs", "ETH", 0.3875, mev)]
    (swap,) = actions.decode(flows, [], {})
    assert swap["what"] == "Swapped 810 USDT for 0.3875 ETH on Uniswap"
    meta = {"0xs": {"to": {"hash": "0x1111", "name": "LiFiDiamond", "entity": None}, "method": "swap", "sent": True}}
    assert actions.decode(flows, [], meta)[0]["what"].endswith("on LiFiDiamond")    # the contract the wallet called
