"""The likely purpose of an Aave borrow, read from what the account did next, and a risk alert that uses it.

Rules only: no network, no model. `events` are one account's actions, oldest
first. Each has t (unix seconds), tx, kind (supply, borrow, repay, withdraw,
send), platform (Aave, Spark, or None for a send), asset and amount. A send
also has `to`, `to_name` and `lender` (the lending platform at that address, or None).

Known limits: the rules report what followed a borrow, not what the person meant.
An unrelated deposit made within the window is read as leverage. Collateral
supplied before the borrow in the same transaction is not read as leverage,
because an ordinary deposit-and-borrow looks the same. The direction of leverage
(long, short, pair, stablecoin loop) comes only from which side is a stablecoin,
using known symbols or Ethereum mainnet contracts. Unknown contracts have unresolved direction.
"""

from decimal import Decimal

from app.assets import ETHEREUM_MARKETS

MIN_ACTION_FRACTION = 0.01  # exploratory materiality threshold for comparable amounts
HF_LEVERAGE_CEILING = 2.0  # exploratory cap on escalation for buffered positions

WINDOW = 24 * 3600  # seconds after a borrow in which later actions are read as its purpose

# Alert settings. Placeholders: the thesis should justify the values.
HF_HIGH, HF_ELEVATED = 1.1, 1.5  # health factor below these gives a high or an elevated alert
RECENT = 30 * 86_400             # borrows this recent can change the alert
LEVELS = ("none", "low", "elevated", "high")

# Stablecoins by symbol (upper case). Which side of a borrow-then-supply loop is a stablecoin
# decides the direction of the price exposure it adds.
STABLES = {"USDC", "USDT", "DAI", "USDS", "USDE", "SUSDE", "SDAI", "SUSDS", "PYUSD", "GHO", "FRAX",
           "LUSD", "CRVUSD", "RLUSD", "USDTB", "USDC.E", "USDBC", "USD0", "EURC"}
# Ethereum mainnet contracts used by the historical reader.
STABLE_ADDRESSES = {"0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
                    "0xdac17f958d2ee523a2206206994597c13d831ec7",
                    "0x6b175474e89094c44da98b954eedeac495271d0f"}


def _stable(asset):
    return asset.upper() in STABLES or asset.lower() in STABLE_ADDRESSES


def _amount(event: dict) -> str:
    amount = event["amount"]
    return f"{amount:,.0f} {event['asset']}" if amount >= 1000 else f"{amount:.6g} {event['asset']}"


def _direction(borrowed: str, supplied: str) -> tuple[str, str]:
    """(direction, description) of the price exposure added by borrowing one asset and supplying another."""
    borrowed_stable, supplied_stable = _stable(borrowed), _stable(supplied)
    for asset in (borrowed.lower(), supplied.lower()):
        if (asset.startswith("0x") and asset not in STABLE_ADDRESSES and asset not in ETHEREUM_MARKETS
                and asset != "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0"):
            return "unknown", "a collateral loop with unresolved token identity"
    if borrowed_stable and supplied_stable:
        return "stable", "a stablecoin loop"
    if borrowed_stable:
        return "long", f"a leveraged long on {supplied}"
    if supplied_stable:
        return "short", f"a leveraged short on {borrowed}"
    return "pair", f"long {supplied} against {borrowed}"


def _label(evidence_at: int, intent: str, verified: bool, reason: str, direction: str | None = None, supplied: str | None = None) -> dict:
    return {"evidence_at": evidence_at, "intent": intent, "verified": verified, "reason": reason, "direction": direction, "supplied": supplied}


def _is_borrow(event: dict) -> bool:
    return event["kind"] == "borrow" and event["platform"] == "Aave"


def _purpose(borrow: dict, evidence: list[dict], again: bool, require_materiality: bool) -> dict:
    """The label from the first action that settles it. Leverage also gets its direction and supplied asset."""
    asset = borrow["asset"]
    for event in evidence:
        kind, same_asset, on_aave = event["kind"], event["asset"].lower() == asset.lower(), event["platform"] == "Aave"
        if same_asset:
            value, principal = event["amount"], borrow["amount"]
        else:
            value, principal = event.get("amount_usd"), borrow.get("amount_usd")
        if require_materiality and (value is None or principal is None or principal <= 0):
            continue
        if event["amount"] <= 0 or (value is not None and principal is not None and value < principal * MIN_ACTION_FRACTION):
            continue
        if kind == "repay" and on_aave and same_asset:
            return dict(_label(event["t"], "repaid", True, f"Repaid {asset} on Aave within 24 hours of borrowing it"),
                        evidence_tx=event["tx"])
        if kind == "supply" and on_aave and not same_asset:
            direction, exposure = _direction(asset, event["asset"])
            return dict(_label(event["t"], "leverage_expansion", True,
                          f"Supplied {_amount(event)} as new collateral after borrowing {asset}"
                          + (", then borrowed again" if again else "") + f": {exposure}",
                          direction, event["asset"]), materiality_checked=value is not None and principal is not None)
        if kind == "repay" and same_asset:
            return _label(event["t"], "refinancing", True, f"Repaid {asset} debt on {event['platform']} with the Aave loan")
        if kind == "repay" and on_aave:
            return dict(_label(event["t"], "refinancing", True,
                          f"Repaid {_amount(event)} of Aave debt with the {asset} loan: the debt changed asset"),
                        materiality_checked=value is not None and principal is not None)
        if kind == "send" and same_asset and event["lender"]:
            return _label(event["t"], "refinancing", False,
                          f"Sent {_amount(event)} to {event['lender']}; whether it repaid a debt there is not verified")
    sends = [e for e in evidence if e["kind"] == "send" and e["asset"].lower() == asset.lower()]
    if sends:
        largest = max(sends, key=lambda e: e["amount"])
        return _label(largest["t"], "unclassified", False,
                      f"Sent {_amount(largest)} to {largest['to_name'] or largest['to']}; no purpose can be read from that")
    return _label(borrow["t"], "unclassified", False, "No related action in the 24 hours after the borrow")


def classify(events: list[dict], *, require_materiality: bool = False) -> list[dict]:
    """One labelled record per Aave borrow, oldest first.

    The evidence for a borrow is what happened after it, within the window and
    before the next borrow, so that one action explains one borrow only. A
    repayment in the borrow's own transaction also counts, even when it comes
    first: a debt switch repays the old debt before it draws the new one.
    """
    borrows = [index for index, event in enumerate(events) if _is_borrow(event)]
    labelled = []
    for position, index in enumerate(borrows):
        borrow = events[index]
        end = borrows[position + 1] if position + 1 < len(borrows) else len(events)
        following = events[end] if end < len(events) else None
        same_tx = [e for e in events[:index] if e["tx"] == borrow["tx"] and e["kind"] == "repay"
                   and not (e["platform"] == "Aave" and e["asset"].lower() == borrow["asset"].lower())]
        later = [e for e in events[index + 1:end] if e["t"] - borrow["t"] <= WINDOW
                 and not (following and e["tx"] == following["tx"] and e["kind"] == "repay")]
        again = following is not None and following["t"] - borrow["t"] <= WINDOW
        purpose = _purpose(borrow, same_tx + later, again, require_materiality)
        if purpose["intent"] == "unclassified" and again and not (same_tx or later):
            purpose["reason"] = "Another borrow occurred before an action could be attributed to this loan"
        if purpose["intent"] == "leverage_expansion":
            # Same-token pool units are comparable even in a raw historical replay.
            # Require repayments to cover the draw and any subsequent draws first.
            balance = borrow["amount"]
            for event in events[index + 1:]:
                if event["platform"] == "Aave" and event["asset"].lower() == borrow["asset"].lower():
                    if event["kind"] == "borrow":
                        balance += event["amount"]
                    elif event["kind"] == "repay":
                        balance -= event["amount"]
                        if balance <= 0:
                            purpose["repaid_at"] = event["t"]
                            break
        labelled.append({"t": borrow["t"], "tx": borrow["tx"], "asset": borrow["asset"], "amount": borrow["amount"],
                         **purpose})
    return labelled


def _leverage_reasons(borrows: list[dict]) -> list[str]:
    """One sentence per direction of recent leverage, naming the price move that would hurt."""
    def assets(direction, describe):
        return ", ".join(sorted({describe(b) for b in borrows if b["direction"] == direction}))

    longs = assets("long", lambda b: b["supplied"])
    shorts = assets("short", lambda b: b["asset"])
    pairs = assets("pair", lambda b: f"{b['supplied']} against {b['asset']}")
    reasons = []
    if assets("unknown", lambda b: b["asset"]):
        reasons.append("A different asset was supplied after borrowing. The direction of exposure is unresolved.")
    if longs:
        reasons.append(f"Recent borrowing was turned into new collateral: a leveraged long on {longs}. "
                       f"A fall in {longs} weakens this position faster.")
    if shorts:
        reasons.append(f"Recent borrowing of {shorts} was followed by new stablecoin collateral: a leveraged short. "
                       f"A rise in {shorts} weakens this position faster.")
    if pairs:
        reasons.append(f"Recent borrowing built a pair position: long {pairs}. "
                       "The collateral falling against the borrowed asset weakens this position faster.")
    if assets("stable", lambda b: b["asset"]):
        reasons.append("Recent stablecoin borrowing was supplied as other stablecoin collateral. "
                       "Debt grew; a stablecoin losing its peg would weaken this position.")
    return reasons


def alert(health_factor: float | None, borrows: list[dict], now: int, *, raw_wad=None) -> dict:
    """Alert level from the health factor alone, then adjusted by recent borrow intents."""
    if health_factor is None:
        base = "none"
    elif raw_wad is not None:
        # An integer one unit below a boundary can round up in the displayed float.
        base = "high" if raw_wad < Decimal(str(HF_HIGH)) * 10**18 else "elevated" if raw_wad < Decimal(str(HF_ELEVATED)) * 10**18 else "low"
    elif health_factor < HF_HIGH:
        base = "high"
    elif health_factor < HF_ELEVATED:
        base = "elevated"
    else:
        base = "low"
    recent_borrows = [borrow for borrow in borrows if 0 <= now - borrow["t"] <= RECENT
                      and borrow.get("evidence_at", borrow["t"]) <= now]
    recent = {borrow["intent"] for borrow in recent_borrows}
    level, reasons = base, []
    within_ceiling = (raw_wad < Decimal(str(HF_LEVERAGE_CEILING)) * 10**18 if raw_wad is not None
                      else health_factor is not None and health_factor < HF_LEVERAGE_CEILING)
    open_leverage = [b for b in recent_borrows if b["intent"] == "leverage_expansion"
                     and ("repaid_at" not in b or now < b["repaid_at"])]
    if open_leverage and base != "none" and within_ceiling:
        level = LEVELS[min(LEVELS.index(base) + 1, len(LEVELS) - 1)]
        reasons += _leverage_reasons(open_leverage)
    if "refinancing" in recent:
        reasons.append("Recent borrowing looks like refinancing: the loan repaid other debt, so debt may have "
                       "moved rather than grown. A position on another platform is not visible here.")
    return {"level": level, "health_factor_only": base, "reasons": reasons}
