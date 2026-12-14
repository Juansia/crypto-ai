"""Information sets for the intent study: what a classifier may know about one target transaction.

One observation is a target transaction paired with an affected Aave account. Its history is
the account's pool activity strictly before the target in execution order, so nothing from
the target's own block position onward can enter. No network, no LLM.

Feature sets, each adding to the one before:
  M1  the target transaction's own pool events
  M2  M1 plus the position state before the transaction (the primary baseline)
  M3  M2 plus an unordered summary of the history
  M4  M3 plus the history in order, most recent transaction first
  SHUFFLED  M4 with all history slots shuffled
  LATEST_FIXED  M4 with only slots older than the most recent transaction shuffled
"""
import math
import random

KINDS = ("supply", "borrow", "repay", "withdraw", "liquidated")
CAP, DAYS = 20, 7          # history: the last CAP transactions within DAYS days (provisional, from the draft)
MODELS = ("M1", "M2", "M3", "M4", "SHUFFLED", "LATEST_FIXED")
MAX_HEALTH = 10.0          # health factors above this say the same thing: far from liquidation


def split(events: list[dict], tx: str) -> tuple[list[dict], list[list[dict]]]:
    """(the target transaction's events, its history as transactions, oldest first).

    `events` are one account's pool events with block, log, t, tx and kind. History holds only
    events that executed before the target's first event and belong to another transaction.
    """
    tx = tx.lower()
    target = sorted((e for e in events if e["tx"].lower() == tx), key=lambda e: (e["block"], e["log"]))
    if not target:
        return [], []
    first = min((event["block"], event["log"]) for event in target)
    earliest = min(event["t"] for event in target) - DAYS * 86_400
    history = {}
    for event in sorted(events, key=lambda e: (e["block"], e["log"])):
        if (event["block"], event["log"]) < first and event["tx"].lower() != tx and event["t"] >= earliest:
            history.setdefault(event["tx"].lower(), []).append(event)
    return target, list(history.values())[-CAP:]


def _counts(events: list[dict]) -> list[float]:
    return [math.log1p(sum(event["kind"] == kind for event in events)) for kind in KINDS]


def _transaction(target: list[dict]) -> list[float]:
    return _counts(target) + [math.log1p(len({e["token"].lower() for e in target})), float(len({e["kind"] for e in target}) > 1),
                              float(any(e.get("platform") == "Spark" for e in target))]


def _state(pre: dict | None) -> list[float]:
    """Collateral, debt and health factor before the transaction; the last value flags a missing state."""
    if pre is None:
        return [0.0, 0.0, 0.0, 0.0, 1.0]
    health = pre["health_factor"]
    return [math.log1p(pre["collateral_usd"]), math.log1p(pre["debt_usd"]),
            MAX_HEALTH if health is None else min(health, MAX_HEALTH), float(health is None), 0.0]


def _financial_ratios(target, pre):
    """Log ratios of Aave target flows to the corresponding Aave pre-state in USD."""
    values = []
    for kind, denominator in (("repay", "debt_usd"), ("supply", "collateral_usd")):
        amounts = [e.get("amount_usd") for e in target if e["kind"] == kind and e.get("platform") == "Aave"]
        balance = (pre or {}).get(denominator)
        usable = balance is not None and balance > 0 and all(
            v is not None and math.isfinite(v) and v >= 0 for v in amounts)
        values.extend([math.log1p(sum(amounts) / balance) if usable else 0.0, float(not usable)])
    return values


def _summary(target: list[dict], history: list[list[dict]]) -> list[float]:
    flat = [event for transaction in history for event in transaction]
    idle = (target[0]["t"] - max(e["t"] for e in flat)) / 3600 if flat else DAYS * 24.0
    tokens = {e["token"].lower() for e in target}
    return _counts(flat) + [math.log1p(len(history)), math.log1p(len({e["token"].lower() for e in flat})),
                            math.log1p(max(0.0, idle)), float(bool(history)), float(any(e.get("platform") == "Spark" for e in flat)),
                            math.log1p(sum(e["token"].lower() in tokens for e in flat))]


def _ordered(history: list[list[dict]], rng: random.Random | None, keep_latest: bool = False) -> list[float]:
    slots = history[::-1]                       # most recent first, so slot 0 is always the latest
    if rng:
        offset = int(keep_latest)
        tail = slots[offset:]
        rng.shuffle(tail)
        slots[offset:] = tail
    slots = slots + [[]] * (CAP - len(slots))
    return [value for transaction in slots for value in _counts(transaction)]


def features(observation: dict, model: str, rng: random.Random | None = None) -> list[float]:
    """The feature vector of one observation ({"target", "history", "pre_state"}) for one model."""
    target, history = observation["target"], observation["history"]
    row = _transaction(target)
    if model != "M1":
        row += _state(observation["pre_state"]) + _financial_ratios(target, observation["pre_state"])
    if model in ("M3", "M4", "SHUFFLED", "LATEST_FIXED"):
        row += _summary(target, history)
    if model in ("M4", "SHUFFLED", "LATEST_FIXED"):
        row += _ordered(history, rng if model != "M4" else None, keep_latest=model == "LATEST_FIXED")
    return row
