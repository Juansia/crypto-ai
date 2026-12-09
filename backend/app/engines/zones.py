"""Local price zones from confirmed swings. All times are UTC candle opens in ms."""
import math

HOUR = 3600000
POINTS = {"Breakdown": 0, "Testing resistance": 1, "Between zones": 4, "No nearby test": 4,
          "Testing support": 5, "Breakout": 6, "Support bounce": 7, "Breakout retest held": 8,
          "Below support, awaiting close": 0, "Above resistance, awaiting close": 2}


def pivots(rows, frame, duration):
    for i in range(2, len(rows)-2):
        for key, extreme in (("high", max), ("low", min)):
            value = rows[i][key]
            others = [rows[j][key] for j in (i-2, i-1, i+1, i+2)]
            if value == extreme([value] + others) and value != extreme(others):
                yield dict(price=value, kind=key, frame=frame, t=rows[i]["t"],
                           known=rows[i+2]["t"] + duration)


def cluster(points, width):
    groups = []
    for p in sorted(points, key=lambda x: x["price"]):
        if not groups or p["price"] - groups[-1][0]["price"] > width:
            groups.append([])
        groups[-1].append(p)
    kept = [g for g in groups if len(g) > 1 or g[0]["frame"] != "1h"]
    for index, group in enumerate(kept):
        # One isolated hourly wick is too weak. Keep confirmed higher-timeframe swings.
        left, right = group[0]["price"], group[-1]["price"]
        pad = max(width/4, (width - (right-left))/2)
        lo, hi = left-pad, right+pad
        if index:
            lo = max(lo, (left + kept[index-1][-1]["price"])/2)
        if index+1 < len(kept):
            hi = min(hi, (right + kept[index+1][0]["price"])/2)
        yield dict(low=lo, high=hi,
                   known=max(p["known"] for p in group), pivots=group)


def classify(data):
    """Replay the position using the saved zones and last four completed hourly bars."""
    if not data or data.get("error") or not all(k in data for k in ("price","near","bars","support","resistance")):
        return None
    price, near, bars = data["price"], data["near"], data["bars"]
    supports, ceilings = data["support"], data["resistance"]
    if not (supports or ceilings) or len(bars) != 4:
        return None
    if supports and price < supports[0]["low"]:
        return "Below support, awaiting close"
    if ceilings and price > ceilings[0]["high"]:
        return "Above resistance, awaiting close"
    # A nearby ceiling limits upside even after a bounce from a lower zone.
    for z in ceilings:
        if bars[-2]["close"] > z["high"] and bars[-1]["close"] < z["low"] and price < z["low"] and z["known"] <= bars[-2]["t"]:
            return "Breakdown"
    if ceilings and price >= ceilings[0]["low"] - near:
        return "Testing resistance"
    for z in supports:
        lo, hi = z["low"], z["high"]
        if price < hi or bars[-1]["close"] <= hi or price - hi > 3 * near:
            continue
        for i in range(1,4):
            if z["known"] > bars[i-1]["t"] or bars[i-1]["close"] >= lo or bars[i]["close"] <= hi:
                continue
            if any(b["close"] <= hi for b in bars[i+1:]):
                continue
            if any(lo <= b["low"] <= hi for b in bars[i+1:]):
                return "Breakout retest held"
            return "Breakout"
        if (z["known"] <= bars[-2]["t"] and bars[-2]["close"] > hi
                and lo <= bars[-1]["low"] <= hi and bars[-1]["close"] > bars[-1]["open"]):
            return "Support bounce"
    if supports and price <= supports[0]["high"] + near:
        return "Testing support"
    return "Between zones" if supports and ceilings else "No nearby test"


def build(hourly, four, daily, atr, cutoff_ms):
    hourly = [b for b in hourly if b["t"] <= cutoff_ms]
    four = [b for b in four if b["t"] + 4*HOUR <= cutoff_ms]
    daily = [b for b in daily if b["t"] + 24*HOUR <= cutoff_ms]
    closed = [b for b in hourly if b["t"] + HOUR <= cutoff_ms]
    if (len(closed) < 30 or not four or not daily or not atr or not math.isfinite(atr) or atr <= 0
            or closed[-1]["t"] != (cutoff_ms // HOUR - 1) * HOUR
            or any(b["t"]-a["t"] != HOUR for a,b in zip(closed[-4:],closed[-3:]))):
        return {"error": "Recent hourly candles or four-hour volatility unavailable."}
    # The forming hourly quote is used only for proximity, never as confirmation.
    price = hourly[-1]["close"]
    width = min(0.25 * atr, 0.008 * closed[-1]["close"])
    points = [*pivots(closed[-168:], "1h", HOUR), *pivots(four[-84:], "4h", 4*HOUR),
              *pivots(daily[-60:], "1d", 24*HOUR)]
    support, resistance = [], []
    for z in cluster(points, width):
        # Use the last settled side outside the band, including when price is inside it.
        side = None
        flips = 0
        for b in closed:
            if b["t"] < z["known"]:
                continue
            new = "support" if b["close"] > z["high"] else "resistance" if b["close"] < z["low"] else None
            if new:
                flips += int(side is not None and side != new)
                side = new
        if flips > 2:
            continue
        if not side:
            last = closed[-1]["close"]
            side = "support" if last > z["high"] else "resistance" if last < z["low"] else (
                "support" if z["pivots"][-1]["kind"] == "low" else "resistance")
        z["former"] = any(p["kind"] == ("high" if side == "support" else "low") for p in z["pivots"])
        (support if side == "support" else resistance).append(z)
    data = dict(price=price, range_low=min(b["low"] for b in daily[-30:]),
                range_high=max(b["high"] for b in daily[-30:]), near=min(atr * .35, price * .012), support=support[::-1][:3],
                resistance=resistance[:3], bars=[{k:b[k] for k in ("t","open","low","high","close")} for b in closed[-4:]])
    if not support and not resistance:
        return {"error": "No confirmed swing zones available."}
    data["state"] = classify(data)
    data["points"] = POINTS[data["state"]]
    return data
