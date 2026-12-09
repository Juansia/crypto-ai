"""Information sets for the intent study: what a classifier may know about one target transaction.

One observation is a target transaction paired with an affected Aave account. Its history is
the account's pool activity strictly before the target in execution order, so nothing from
the target's own block position onward can enter. No network, no LLM.

Feature sets, each adding to the one before:
  M1  the target transaction's own pool events
  M2  M1 plus the position state before the transaction (the primary baseline)
  M3  M2 plus an unordered summary of the history
  M4  M2 plus the history in order, most recent transaction first
  SHUFFLED  M4 with the order of the history randomised (the control for order)
"""
import math
import random

KINDS = ("supply", "borrow", "repay", "withdraw", "liquidated")
CAP, DAYS = 20, 7          # history: the last CAP transactions within DAYS days (provisional, from the draft)
MODELS = ("M1", "M2", "M3", "M4", "SHUFFLED")
MAX_HEALTH = 10.0          # health factors above this say the same thing: far from liquidation


def split(events: list[dict], tx: str) -> tuple[list[dict], list[list[dict]]]:
    """(the target transaction's events, its history as transactions, oldest first).

    `events` are one account's pool events with block, log, t, tx and kind. History holds only
    events that executed before the target's first event and belong to another transaction.
    """
    target = [event for event in events if event["tx"] == tx]
    if not target:
        return [], []
    first = min((event["block"], event["log"]) for event in target)
    earliest = min(event["t"] for event in target) - DAYS * 86_400
    history = {}
    for event in sorted(events, key=lambda e: (e["block"], e["log"])):
        if (event["block"], event["log"]) < first and event["tx"] != tx and event["t"] >= earliest:
            history.setdefault(event["tx"], []).append(event)
    return target, list(history.values())[-CAP:]


def _counts(events: list[dict]) -> list[float]:
    return [float(sum(event["kind"] == kind for event in events)) for kind in KINDS]


def _transaction(target: list[dict]) -> list[float]:
    return _counts(target) + [float(len({e["token"] for e in target})), float(len({e["kind"] for e in target}) > 1)]


def _state(pre: dict | None) -> list[float]:
    """Collateral, debt and health factor before the transaction; the last value flags a missing state."""
    if pre is None:
        return [0.0, 0.0, 0.0, 0.0, 1.0]
    health = pre["health_factor"]
    return [math.log1p(pre["collateral_usd"]), math.log1p(pre["debt_usd"]),
            MAX_HEALTH if health is None else min(health, MAX_HEALTH), float(health is None), 0.0]


def _summary(target: list[dict], history: list[list[dict]]) -> list[float]:
    flat = [event for transaction in history for event in transaction]
    idle = (target[0]["t"] - flat[-1]["t"]) / 3600 if flat else DAYS * 24.0
    return _counts(flat) + [float(len(history)), float(len({event["token"] for event in flat})), idle]


def _ordered(history: list[list[dict]], rng: random.Random | None) -> list[float]:
    slots = history[::-1]                       # most recent first, so slot 0 is always the latest
    if rng:
        rng.shuffle(slots)
    slots = slots + [[]] * (CAP - len(slots))
    return [value for transaction in slots for value in _counts(transaction)]


def features(observation: dict, model: str, rng: random.Random | None = None) -> list[float]:
    """The feature vector of one observation ({"target", "history", "pre_state"}) for one model."""
    target, history = observation["target"], observation["history"]
    row = _transaction(target)
    if model != "M1":
        row += _state(observation["pre_state"])
    if model == "M3":
        row += _summary(target, history)
    if model in ("M4", "SHUFFLED"):
        row += _ordered(history, rng if model == "SHUFFLED" else None)
    return row
