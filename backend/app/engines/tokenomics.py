"""Deterministic tokenomics metrics and risk flags. No network, no LLM.

Not covered yet (no free data source wired in): token unlock schedules and
whale-wallet concentration.
"""

# Flag thresholds. PLACEHOLDERS: there is no standard value for these, so
# calibrate and justify them in the thesis.
LOW_FLOAT_PCT = 50.0  # under this share of max supply circulating -> dilution risk
HIGH_FDV_TVL = 10.0   # fully diluted valuation above this multiple of TVL


def analyze(price: float, circulating_supply: float, max_supply: float | None = None,
            tvl: float | None = None) -> dict:
    """`max_supply` is None for uncapped tokens (e.g. ETH); `tvl` is None when not a DeFi protocol."""
    market_cap = price * circulating_supply
    fdv = None if max_supply is None else price * max_supply
    float_pct = None if max_supply is None else circulating_supply / max_supply * 100
    mcap_to_tvl = market_cap / tvl if tvl else None
    fdv_to_tvl = fdv / tvl if fdv is not None and tvl else None

    flags = []
    if float_pct is not None and float_pct < LOW_FLOAT_PCT:
        flags.append("low_float")
    if fdv_to_tvl is not None and fdv_to_tvl > HIGH_FDV_TVL:
        flags.append("high_fdv_to_tvl")

    return {
        "market_cap": market_cap,
        "fdv": fdv,
        "float_pct": float_pct,
        "mcap_to_tvl": mcap_to_tvl,
        "fdv_to_tvl": fdv_to_tvl,
        "flags": flags,
    }
