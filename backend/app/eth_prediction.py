"""Read public ETH threshold quotes for the Stage A paper debate."""
from datetime import datetime, timedelta, timezone
import math

import httpx

URL = "https://external-api.kalshi.com/trade-api/v2/markets"
SERIES = "KXETHD"


def select(markets, spot, now):
    candidates = []
    for row in markets:
        try:
            ticker = row["ticker"]
            close = datetime.fromisoformat(row["close_time"].replace("Z", "+00:00"))
            strike = float(row["floor_strike"])
            bid, ask = (float(row[k]) for k in ("yes_bid_dollars", "yes_ask_dollars"))
            if (not ticker.startswith(SERIES + "-") or row.get("status") not in ("open", "active")
                    or row.get("strike_type") not in ("greater", "greater_or_equal")
                    or not now < close <= now + timedelta(days=7)
                    or not math.isfinite(strike) or strike <= 0 or not 0 < bid <= ask < 1):
                continue
            quote = {"ticker": ticker, "condition": row["strike_type"], "strike_usd": strike,
                     "close_time": close.isoformat(), "yes_bid_cents": round(bid * 100, 2),
                     "yes_ask_cents": round(ask * 100, 2)}
            if row.get("volume_24h_fp") is not None:
                volume = float(row["volume_24h_fp"])
                if math.isfinite(volume) and volume >= 0:
                    quote["volume_24h_contracts"] = volume
            candidates.append((close, abs(strike - spot), ask - bid, ticker, quote))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    # Prefer a settlement near the paper horizon, then a strike near spot.
    candidates.sort(key=lambda item: (-item[0].timestamp(), *item[1:4]))
    result = {"status": "available" if candidates else "no_eligible_quote",
              "observed_at": now.isoformat(), "series": SERIES}
    if candidates:
        result["quote"] = candidates[0][-1]
    return result


async def fetch(http, spot):
    params = {"series_ticker": SERIES, "status": "open", "limit": 1000}
    markets = []
    try:
        for _ in range(5):
            response = await http.get(URL, params=params, timeout=5)
            response.raise_for_status()
            page = response.json()
            markets.extend(page["markets"])
            if not page.get("cursor"):
                break
            params["cursor"] = page["cursor"]
        return select(markets, spot, datetime.now(timezone.utc))
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return {"status": "unavailable", "series": SERIES}
