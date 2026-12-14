"""Experimental Stage A long-setup index. See STAGE_A_GRADING.md for assumptions."""
import math
from .engines import zones

ZONED = "zones_v3"

VERSION = "graded_v2"
ROLES = ("macro", "technical", "onchain", "sentiment")
STANCE = {"bearish": 0, "neutral": 2, "bullish": 4}
MANAGER = {"reject": 0, "reduce": 10, "approve": 20}


def inputs(panel, daily, zones=None):
    panel, daily = panel or {}, daily or {}
    return {"stances": {role: (panel.get(role) or {}).get("stance") for role in ROLES},
            "zones": zones if zones is not None else daily.get("zones"),
            **{key: daily.get(key) for key in ("entry", "sma_20", "atr_14")}}


def grade(verdict, data, version=VERSION):
    """Recompute from saved inputs. Never substitute a low score for missing data."""
    data = data or {}
    views = data.get("stances") or {}
    missing = [role for role in ROLES if views.get(role) not in STANCE]
    if verdict not in MANAGER:
        missing.append("risk manager verdict")
    for key in ("entry", "sma_20", "atr_14"):
        value = data.get(key)
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            missing.append(key)
    if version not in (VERSION, ZONED):
        raise ValueError("Unknown grade version")
    if version == ZONED:
        state = zones.classify(data.get("zones"))
        if state is None:
            missing.append("support and resistance")
    result = {"version": version, "inputs": data, "verdict": verdict, "missing": missing}
    if missing:
        return dict(result, points=None, components={})
    distance = (data["entry"] - data["sma_20"]) / data["atr_14"]
    trend_max = 5 if version == ZONED else 13
    trend = math.floor(trend_max * (min(2, max(-2, distance)) + 2) / 4 + 0.5)
    parts = {"base": 1, "manager": MANAGER[verdict],
             **{role: STANCE[views[role]] for role in ROLES}, "trend": trend}
    if version == ZONED:
        parts["zones"] = zones.POINTS[state]
    return dict(result, points=sum(parts.values()), components=parts)
