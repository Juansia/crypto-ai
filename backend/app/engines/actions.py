"""What each transaction did, and the likely reason, from rules over the wallet's own movements.

Rules only: no network, no model. `decode` turns one transaction's token and ETH
movements plus its Aave and Spark pool events into actions. Movements the pool
events explain are taken out first (a borrow brings the asset in, a supply sends
it out); what is left is a swap (one asset out, another in), a send or a receipt.
WETH and ETH count as one asset, so wrapping is never read as a trade.

`explain` then labels each transaction by what links it to the loans around it:
a swap that turns a loan into the asset supplied next is part of a leverage loop;
a swap that turns withdrawn collateral into the asset repaid next is deleveraging.

Known limits: gas is ignored; a transaction with several assets out and in is one
swap; a swap is linked to a loan only by asset and time, not by tracing the coins.
"""
from collections import defaultdict

from .intent import WINDOW

SAME = {"WETH": "ETH"}                                        # wrapping is not a trade
DUST = 1e-9                                                   # smaller leftovers are rounding or 1-wei spam
EFFECT = {"borrow": 1, "withdraw": 1, "supply": -1, "repay": -1}  # what a pool event does to the wallet's balance
VENUES = (("uniswap", "Uniswap"), ("poolmanager", "Uniswap"), ("universalrouter", "Uniswap"), ("1inch", "1inch"), ("aggregationrouter", "1inch"),
          ("gpv2", "CoW Swap"), ("paraswap", "ParaSwap"), ("augustus", "ParaSwap"), ("curve", "Curve"),
          ("balancer", "Balancer"))
LABELS = ("leverage", "refinancing", "deleverage", "borrow", "add_collateral", "remove_collateral",
          "repay_debt", "trade", "transfer_out", "transfer_in")
BORROW_LABEL = {"leverage_expansion": "leverage", "refinancing": "refinancing", "repaid": "borrow", "unclassified": "borrow"}


def _key(asset: str) -> str:
    asset = asset.upper()  # Blockscout spells some symbols both ways (wstETH, WSTETH)
    return SAME.get(asset, asset)


def _fmt(amount: float, asset: str) -> str:
    return f"{amount:,.0f} {asset}" if amount >= 1000 else f"{amount:.6g} {asset}"


def _assets(amounts: dict) -> str:
    return " and ".join(_fmt(amount, asset) for asset, amount in amounts.items())


def _who(party: dict) -> str:
    return party["entity"] or party["name"] or f"{party['hash'][:6]}…{party['hash'][-4:]}"


def _known(party: dict) -> str | None:
    """The project behind an address, from Blockscout's tag or a known contract name."""
    if party["entity"] and not party["entity"].startswith("MEV Bot"):  # a market maker filling an order is no venue
        return party["entity"]
    name = (party["name"] or "").lower()
    return next((venue for needle, venue in VENUES if needle in name), None)


def _venue(called: dict | None, parties: list[dict]) -> str | None:
    """The contract the wallet called, when it has any name; otherwise the best-known party the coins went through."""
    if called and (_known(called) or called["name"]):
        return _known(called) or called["name"]
    return next((v for v in map(_known, parties) if v), None) or next((p["name"] for p in parties if p["name"]), None)


def _phrase(action: dict) -> str:
    kind = action["kind"]
    if kind == "swap":
        venue = f" on {action['venue']}" if action["venue"] else ""
        return f"Swapped {_assets(action['sold'])} for {_assets(action['bought'])}{venue}"
    if kind == "send":
        return f"Sent {_fmt(action['amount'], action['asset'])} to {action['to']}"
    if kind == "receive":
        return f"Received {_fmt(action['amount'], action['asset'])} from {action['from']}"
    verb = {"borrow": "Borrowed", "supply": "Supplied", "repay": "Repaid", "withdraw": "Withdrew"}[kind]
    return f"{verb} {_fmt(action['amount'], action['asset'])} on {action['platform']}"


def decode(flows: list[dict], pool: list[dict], meta: dict, since: int = 0) -> list[dict]:
    """One record per transaction since `since`, oldest first: its actions and a sentence saying what it did."""
    by_tx = defaultdict(lambda: {"flows": [], "pool": []})
    for item in flows:
        by_tx[item["tx"]]["flows"].append(item)
    for event in pool:
        by_tx[event["tx"]]["pool"].append(event)

    decoded = []
    for tx, parts in by_tx.items():
        t = min(item["t"] for item in parts["flows"] + parts["pool"])
        if t < since:
            continue
        actions = [{key: event[key] for key in ("kind", "platform", "asset", "amount")} for event in parts["pool"]]
        net, scale, parties = defaultdict(float), defaultdict(float), defaultdict(list)
        for item in parts["flows"]:
            if item["deposit"]:
                # A deposit token handed to the ETH gateway is a withdrawal credited to the gateway, not the wallet.
                if item["amount"] < 0 and not any(a["kind"] == "withdraw" and _key(a["asset"]) == _key(item["asset"])
                                                  for a in actions):
                    actions.append({"kind": "withdraw", "platform": item["deposit"], "asset": item["asset"],
                                    "amount": -item["amount"]})
                continue
            asset = _key(item["asset"])
            net[asset] += item["amount"]
            scale[asset] = max(scale[asset], abs(item["amount"]))
            parties[asset].append(item["party"])
        for action in actions:
            asset = _key(action["asset"])
            net[asset] -= EFFECT[action["kind"]] * action["amount"]
            scale[asset] = max(scale[asset], action["amount"])
        # An asset with no observed movement is left to its pool event: its transfer was not in the pages read.
        left = {asset: amount for asset, amount in net.items()
                if abs(amount) > max(1e-6 * scale[asset], DUST) and parties[asset]}
        sold = {asset: -amount for asset, amount in left.items() if amount < 0}
        bought = {asset: amount for asset, amount in left.items() if amount > 0}
        if sold and bought:
            around = [party for asset in left for party in parties[asset]]
            called = meta[tx]["to"] if tx in meta else None
            actions.append({"kind": "swap", "sold": sold, "bought": bought, "venue": _venue(called, around)})
        else:
            for asset, amount in sold.items():
                actions.append({"kind": "send", "asset": asset, "amount": amount, "to": _who(parties[asset][0])})
            for asset, amount in bought.items():
                actions.append({"kind": "receive", "asset": asset, "amount": amount, "from": _who(parties[asset][0])})
        if actions:
            decoded.append({"tx": tx, "t": t, "actions": actions, "what": "; ".join(map(_phrase, actions))})
    return sorted(decoded, key=lambda record: (record["t"], record["tx"]))


def _has(record: dict, kind: str, asset: str | None = None) -> bool:
    return any(a["kind"] == kind and (asset is None or _key(a["asset"]) == asset) for a in record["actions"])


def _swaps(record: dict):
    return [a for a in record["actions"] if a["kind"] == "swap"]


def _label(record: dict, borrows: list[dict], decoded: list[dict]) -> tuple[str, str, str | None]:
    """(label, reason, the borrow transaction it belongs to)."""
    t = record["t"]
    own = next((b for b in borrows if b["tx"] == record["tx"]), None)
    if own:
        return BORROW_LABEL[own["intent"]], own["reason"], None

    # Inside the window of the latest earlier borrow: is this a step of that loan's purpose?
    for position in range(len(borrows) - 1, -1, -1):
        loan = borrows[position]
        end = min(loan["t"] + WINDOW, borrows[position + 1]["t"] if position + 1 < len(borrows) else loan["t"] + WINDOW)
        if not loan["t"] <= t < end or loan["tx"] == record["tx"]:
            continue
        borrowed = _key(loan["asset"])
        if loan["intent"] == "leverage_expansion":
            supplied = _key(loan["supplied"])
            if any(borrowed in s["sold"] and supplied in s["bought"] for s in _swaps(record)):
                return "leverage", f"Bought {loan['supplied']} with the borrowed {loan['asset']}, to supply it as collateral", loan["tx"]
            if _has(record, "supply", supplied):
                return "leverage", f"Supplied the {loan['supplied']} as collateral after borrowing {loan['asset']}", loan["tx"]
        if loan["intent"] == "refinancing":
            # Only the first repayment after the loan is the one it paid for, as in the borrow's own label.
            first = next((o for o in decoded if loan["t"] <= o["t"] < end and o["tx"] != loan["tx"]
                          and _has(o, "repay")), None)
            if first is record:
                return "refinancing", f"Repaid debt with the borrowed {loan['asset']}", loan["tx"]
            repaid = {_key(a["asset"]) for a in first["actions"] if a["kind"] == "repay"} if first else set()
            if first and t <= first["t"] and any(borrowed in s["sold"] and repaid & set(s["bought"]) for s in _swaps(record)):
                return "refinancing", f"Swapped the borrowed {loan['asset']} into the asset repaid next", loan["tx"]
        break

    # Deleveraging: collateral withdrawn, sold for the debt asset, and that asset repaid (within 24 hours each way).
    nearby = [other for other in decoded if abs(other["t"] - t) <= WINDOW]
    for swap in _swaps(record):
        withdrawn = [a for a in swap["sold"] if any(_has(o, "withdraw", a) for o in nearby if o["t"] <= t)]
        repaid = [a for a in swap["bought"] if any(_has(o, "repay", a) for o in nearby if o["t"] >= t)]
        if withdrawn and repaid:
            return "deleverage", f"Sold {withdrawn[0]} taken out of collateral to repay {repaid[0]} debt", None
    for asset in {_key(a["asset"]) for a in record["actions"] if a["kind"] == "repay"}:
        funding = [o for o in nearby if o["t"] <= t and o is not record
                   and any(asset in s["bought"] and any(_has(w, "withdraw", sold) for w in nearby if w["t"] <= o["t"])
                           for s in _swaps(o) for sold in s["sold"])]
        if funding:
            return "deleverage", f"Repaid {asset} debt with the proceeds of selling collateral", funding[-1]["tx"]

    kinds = {a["kind"] for a in record["actions"]}
    for kind, label, reason in (("swap", "trade", "A swap not linked to a loan"),
                                ("repay", "repay_debt", "Debt repaid"),
                                ("supply", "add_collateral", "Collateral added"),
                                ("withdraw", "remove_collateral", "Collateral taken out"),
                                ("send", "transfer_out", "Funds sent out of the wallet"),
                                ("receive", "transfer_in", "Funds received"),
                                ("borrow", "borrow", "Borrowed on another platform")):
        if kind in kinds:
            return label, reason, None
    return "transfer_out", "Funds moved", None


def explain(decoded: list[dict], borrows: list[dict]) -> list[dict]:
    """Add `intent`, `reason` and `linked_to` (the borrow a step belongs to) to every decoded transaction."""
    explained = []
    for record in decoded:
        label, reason, linked = _label(record, borrows, decoded)
        explained.append({**record, "intent": label, "reason": reason, "linked_to": linked})
    return explained
