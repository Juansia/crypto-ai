"""Who the wallet's money moved with: one node per counterparty, valued in USD.

Rules only: no network, no model. A counterparty's kind comes from public labels
(`onchain._party`), so an unlabelled address stays unlabelled: nothing here says
whether a person or an organisation controls it.

Known limits: only the movements in the pages read are counted; a movement
without a price is counted but not valued; tokens are valued at today's price,
not the price when they moved.
"""
MAX_NODES = 12   # counterparties drawn; the smaller ones are summed into `omitted`
KINDS = ("exchange", "protocol", "labelled", "contract", "address")


def graph(flows: list[dict], eth_price: float | None) -> dict:
    """Counterparties by value moved, largest first, with totals per kind. `in` is what the wallet received."""
    nodes = {}
    for item in flows:
        party = item["party"]
        if not party["hash"]:
            continue
        node = nodes.setdefault(party["entity"] or party["hash"].lower(), {
            "label": party["entity"] or party["name"] or party.get("ens"), "kind": party.get("kind") or "address",
            "hash": party["hash"], "addresses": set(), "in_usd": 0.0, "out_usd": 0.0, "transfers": 0, "unvalued": 0,
            "assets": set(), "transactions": set()})
        price = eth_price if item["asset"] == "ETH" else item.get("price")
        if price is None:
            node["unvalued"] += 1
        else:
            node["in_usd" if item["amount"] > 0 else "out_usd"] += abs(item["amount"]) * price
        node["transfers"] += 1
        node["addresses"].add(party["hash"].lower())
        node["assets"].add(item["asset"])
        node["transactions"].add(item["tx"])

    ranked = sorted(nodes.values(), key=lambda node: (-(node["in_usd"] + node["out_usd"]), -node["transfers"]))
    for node in ranked:
        node["addresses"], node["transactions"] = len(node["addresses"]), len(node["transactions"])
        node["assets"] = sorted(node["assets"])
    rest = ranked[MAX_NODES:]
    return {
        "nodes": ranked[:MAX_NODES],
        "omitted": {"count": len(rest), "in_usd": sum(node["in_usd"] for node in rest),
                    "out_usd": sum(node["out_usd"] for node in rest)},
        "by_kind": {kind: {"count": sum(node["kind"] == kind for node in ranked),
                           "in_usd": sum(node["in_usd"] for node in ranked if node["kind"] == kind),
                           "out_usd": sum(node["out_usd"] for node in ranked if node["kind"] == kind)}
                    for kind in KINDS},
        "from": min((item["t"] for item in flows), default=None),
        "transfers": sum(node["transfers"] for node in ranked),
        "unvalued": sum(node["unvalued"] for node in ranked),
    }
