"""Supported assets and their identifiers on each data source.

All IDs were checked against the live APIs on 2026-11-11. The Hyperliquid coin
name is the symbol itself. `llama` is ("chain", name) or ("protocol", slug).
"""
import re

ASSETS = {
    "ETH": {"name": "Ethereum", "paprika": "eth-ethereum", "llama": ("chain", "Ethereum"), "dex": False},
    "SOL": {"name": "Solana", "paprika": "sol-solana", "llama": ("chain", "Solana"), "dex": False},
    "HYPE": {"name": "Hyperliquid", "paprika": "hype-hyperliquid", "llama": ("protocol", "hyperliquid"), "dex": True},
    "AAVE": {"name": "Aave", "paprika": "aave-new", "llama": ("protocol", "aave"), "dex": False},
    "UNI": {"name": "Uniswap", "paprika": "uni-uniswap", "llama": ("protocol", "uniswap"), "dex": True},
}


ETHEREUM_MARKETS = {
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": "ETH",  # WETH
    "0x7fc66500c84a76ad7e9c93437bfc5ac33e2ddae9": "AAVE",
    "0x1f9840a85d5af5bf1d1762f925bdaddc4201f984": "UNI",
}


def related_markets(contracts) -> list[str]:
    return sorted({ETHEREUM_MARKETS[c.lower()] for c in contracts if c and c.lower() in ETHEREUM_MARKETS})


def find_symbol(text: str) -> str | None:
    """First supported asset mentioned in `text`, by symbol or name."""
    words = set(re.findall(r"[a-z]+", text.lower()))
    for symbol, asset in ASSETS.items():
        if symbol.lower() in words or asset["name"].lower() in words:
            return symbol
    return None
