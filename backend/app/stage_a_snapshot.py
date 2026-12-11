"""Field provenance shared by all arms of a frozen observation."""
from datetime import timezone
from email.utils import parsedate_to_datetime
from .assets import ASSETS
from .stage_a_artifacts import leaves, stamp

SOURCES = {"zones":"Hyperliquid","market":"CoinPaprika","technical":"Hyperliquid","perp":"Hyperliquid",
           "chart":"Hyperliquid","defi":"DeFiLlama","sentiment":"alternative.me","headlines":"CoinDesk",
           "tokenomics":"CoinPaprika + DeFiLlama","kalshi":"Kalshi","symbol":"asset registry","name":"asset registry"}


def unit(path):
    k = path.split(".")[-1]
    if "pct" in k: return "percent"
    if k in ("rsi_14","fear_greed"): return "index points"
    if k in ("circulating_supply","max_supply"): return "base tokens"
    if k in ("rank","mcap_to_tvl","fdv_to_tvl","t"): return {"rank":"rank","mcap_to_tvl":"ratio","fdv_to_tvl":"ratio","t":"unix milliseconds"}[k]
    if k in ("price","ath_price","entry","close","take_profit","stop_loss","support","resistance","atr_14") or k.startswith(("sma_", "macd")) and k!="macd_state": return "USD/base"
    if k.startswith(("fees_", "dex_volume", "volume_", "market_cap","perp_volume")) or k in ("tvl","fdv","open_interest_usd"): return "USD"
    return "unknown"


def freeze(snapshot, timings=None):
    cutoff = snapshot["as_of"]
    times = timings or {}
    asset = ASSETS.get(snapshot["symbol"], {})
    manifest = {}
    for path, value in leaves(snapshot):
        group,*parts = path.split(".")
        if group in ("stage_a","chart_cache"): continue
        frame = parts[0] if group == "technical" else ""
        src = times.get(group+"."+frame, times.get(group, {}))
        interval = frame or next((x for x in ("30d","24h","7d","1h","1y") if x in path), "point")
        observed = src.get("source_timestamp","unknown")
        transformation = "source field"
        instrument = snapshot["symbol"]
        source = SOURCES.get(group, "system")
        field_unit = unit(path)
        if field_unit == "unknown" and isinstance(value,str):
            field_unit = "text"
        if group in ("technical","chart","perp"):
            instrument += " Hyperliquid perpetual"
        if group == "zones":
            instrument += " Hyperliquid perpetual"
            interval = "1h, 4h, 1d"
            transformation = "Confirmed swing clusters and closed hourly signals with latest hourly quote"
            key = parts[-1]
            if key in ("low", "high", "open", "close", "near", "price", "range_low", "range_high"):
                field_unit = "USD/base"
            elif key in ("known", "t"):
                field_unit = "unix milliseconds"
            elif key in ("points", "former"):
                field_unit = "points" if key == "points" else "boolean"
        if group == "lending":
            source = "Paper entry linked wallet reads and historical transaction evidence"
            instrument = snapshot["symbol"] + " selected lending cohort"
            interval, field_unit = "cohort", "count"
            transformation = "Counts over linked cases; leverage flags require a completed rule check"
        if group == "market":
            instrument = asset.get("paprika",instrument) + " USD"
        if group == "defi":
            instrument = "/".join(asset.get("llama", ("unknown",instrument)))
        if group in ("technical","chart"):
            transformation = "computed from closed OHLCV candles" if times else "archived candle calculation; closure provenance unknown"
        if group == "tokenomics":
            transformation = "computed from frozen market and DeFi inputs"
            if parts[0] not in ("mcap_to_tvl","fdv_to_tvl","flags"):
                src = times.get("market",{})
                observed = src.get("source_timestamp","unknown")
                source = "CoinPaprika"
        if group == "headlines":
            instrument = "CoinDesk RSS"
            try:
                observed = parsedate_to_datetime(snapshot["headlines"][int(parts[0])]["published"]).astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, KeyError):
                observed = "unknown"
        if group == "sentiment":
            instrument = "Crypto Fear & Greed Index"
        if group == "perp":
            transformation = {"open_interest_usd":"openInterest * markPx","funding_1h_pct":"hourly funding * 100",
                              "funding_apr_pct":"hourly funding * 24 * 365 * 100"}.get(parts[-1],"dayNtlVlm")
        is_venue_field = parts[:1] == ["fields"] or parts[:2] == ["funding_comparison", "hyperliquid"]
        if group == "kalshi" and len(parts)>2 and is_venue_field:
            row = snapshot["kalshi"][parts[0]][parts[1]]
            observed = row.get("observed_at") or "unknown"
            instrument = row["ticker"]
            source = row["source"]
            interval = (row["window_start"] + "/" + row["window_end"]) if "window_start" in row else "point"
            if parts[-1] in ("value","decimal_value"):
                field_unit = row["unit"]
        if group == "chart" and parts:
            observed = times.get("chart_rows",{}).get(parts[0],"unknown")
        manifest[path] = dict(source=source, instrument=instrument,
                              unit=field_unit,
                              observation_interval=interval, source_timestamp=observed,
                              retrieval_time=src.get("retrieval_time","unknown"),decision_cutoff=cutoff,transformation=transformation)
    previous = snapshot.get("stage_a",{}).get("field_manifest",{})
    for path in manifest.keys() & previous.keys():
        if not path.startswith("kalshi."):
            manifest[path] = {**previous[path], "decision_cutoff":cutoff}
    daily=snapshot["technical"]["1d"]
    return {**stamp(cutoff),"field_manifest":manifest,
            "provenance_gaps":[k for k,v in manifest.items() if "unknown" in (v["source_timestamp"],v["retrieval_time"],v["unit"])],
            "levels":{"entry_price":daily.get("entry"),"stop_loss":daily.get("stop_loss"),"take_profit":daily.get("take_profit")}}
