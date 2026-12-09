from app import onchain
from app.engines import flows

BINANCE_A = {"hash": "0xB1", "name": "Binance: Hot Wallet", "entity": "Binance", "kind": "exchange", "ens": None}
BINANCE_B = {"hash": "0xB2", "name": "Binance 14", "entity": "Binance", "kind": "exchange", "ens": None}
STRANGER = {"hash": "0xAb", "name": None, "entity": None, "kind": "address", "ens": None}


def flow(party, asset, amount, price=None, tx="0x1"):
    return {"tx": tx, "t": 100, "asset": asset, "amount": amount, "deposit": None, "price": price, "party": party}


def test_addresses_of_one_organisation_become_one_node_valued_in_usd():
    result = flows.graph([flow(BINANCE_A, "USDC", 500.0, 1.0), flow(BINANCE_B, "ETH", -2.0, tx="0x2"),
                          flow(STRANGER, "USDC", -10.0, 1.0, tx="0x3")], eth_price=2000.0)
    binance, stranger = result["nodes"]
    assert (binance["label"], binance["kind"], binance["addresses"], binance["transactions"]) == ("Binance", "exchange", 2, 2)
    assert (binance["in_usd"], binance["out_usd"], binance["assets"]) == (500.0, 4000.0, ["ETH", "USDC"])
    assert (stranger["label"], stranger["kind"], stranger["out_usd"]) == (None, "address", 10.0)
    assert result["by_kind"]["exchange"] == {"count": 1, "in_usd": 500.0, "out_usd": 4000.0}
    assert result["by_kind"]["address"]["out_usd"] == 10.0 and result["omitted"]["count"] == 0


def test_a_movement_without_a_price_is_counted_but_not_valued():
    result = flows.graph([flow(STRANGER, "ETH", 1.0), flow(STRANGER, "WETH", -3.0)], eth_price=None)
    assert result["nodes"][0]["in_usd"] == result["nodes"][0]["out_usd"] == 0.0
    assert result["unvalued"] == result["transfers"] == 2


def test_small_counterparties_beyond_the_limit_are_summed_not_dropped():
    many = [flow({**STRANGER, "hash": f"0x{i}"}, "USDC", -float(i + 1), 1.0) for i in range(flows.MAX_NODES + 2)]
    result = flows.graph(many, eth_price=None)
    assert len(result["nodes"]) == flows.MAX_NODES and result["nodes"][0]["out_usd"] == flows.MAX_NODES + 2
    assert result["omitted"] == {"count": 2, "in_usd": 0.0, "out_usd": 3.0}
    assert result["by_kind"]["address"]["count"] == flows.MAX_NODES + 2


def test_a_counterparty_kind_comes_from_public_labels_only():
    def kind(**fields):
        return onchain._party({"hash": "0x1", **fields})["kind"]
    exchange_tag = {"tags": [{"slug": "exchange", "tagType": "generic", "meta": {}, "name": "Exchange"}]}
    assert kind(metadata=exchange_tag) == "exchange"
    assert kind(is_contract=True, name="PoolManager") == "protocol"
    assert kind(is_contract=True) == "contract"
    assert kind(is_contract=True, proxy_type="eip7702") == "address"     # a key holder that delegates to code
    assert kind() == "address"
    assert kind(metadata={"tags": [{"slug": "x", "tagType": "name", "meta": {}, "name": "Some Fund"}]}) == "labelled"
