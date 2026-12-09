"""One wallet's Aave V3 activity on Ethereum mainnet, read without an API key.

Aave actions come from the Pool contract's own events over a public RPC, so
amounts are exact and spoofed tokens cannot fake them. Blockscout supplies token
names, where the wallet sent the assets it borrowed, and the general overview
(ETH balance, token holdings, latest transactions).

Response shapes were captured from the live services on 2026-11-11; trimmed
copies are in tests/fixtures.
"""
import asyncio
from datetime import datetime

import httpx

RPCS = ("https://mainnet.gateway.tenderly.co", "https://rpc.mevblocker.io")  # tried in order
BLOCKSCOUT = "https://eth.blockscout.com/api/v2"
LOOKBACK_BLOCKS = 650_000  # about 90 days at 12 seconds per block

POOLS = {  # Spark is an Aave fork and emits the same events
    "0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2": "Aave",
    "0xc13e21b648a5ee794902342038ff3adab66be987": "Spark",
}
AAVE_POOL = "0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2"

# topic0 of the Pool events, and the 32-byte word of `data` that holds the amount.
EVENTS = {
    "0x2b627736bca15cd5381dcf80b0bf11fd197d01a037c52b927a881a10fb73ba61": ("supply", 1),
    "0xb3d084820fb1a9decffb176436bd02558d15fac9b0ddfed8c465bc7359d7dce0": ("borrow", 1),
    "0xa534c8dbe71f871f9f3530e97a74601fea17b426cae02e1c5aee42c96c784051": ("repay", 0),
    "0x3115d1449a7b732c986cba18244e897a450f61e1bb8d589cd2e69e6c8924f9f7": ("withdraw", 0),
}

# Other lending contracts a borrowed asset may be sent to. Addresses checked on Blockscout on 2026-11-11.
LENDERS = {
    "0xc3d688b66703497daa19211eedff47f25384cdc3": "Compound V3 (USDC market)",
    "0xa17581a9e3356d9a858b789d68b4d866e593ae94": "Compound V3 (WETH market)",
    "0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb": "Morpho",
}

NO_DEBT = 2 ** 256 - 1  # the Pool reports this health factor for an account without debt

# Wallet overview. Placeholders: the thesis should justify the values.
MIN_MARKET_CAP = 1_000_000  # USD; below this a token's quoted price is too thin to value a holding
MIN_HOLDING_USD = 1         # smaller holdings are dust
MAX_TOKENS, MAX_TRANSACTIONS = 8, 10


class ChainError(Exception):
    pass


def _topic(wallet: str) -> str:
    return "0x" + wallet[2:].lower().rjust(64, "0")


async def _rpc(http: httpx.AsyncClient, method: str, params: list):
    problem = None
    for url in RPCS:
        try:
            response = await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            response.raise_for_status()
            body = response.json()
            if "result" in body:
                return body["result"]
            problem = str(body.get("error"))[:200]
        except (httpx.HTTPError, ValueError) as error:
            problem = repr(error)
    raise ChainError(f"No public RPC answered {method}: {problem}")


async def latest_block(http: httpx.AsyncClient) -> int:
    return int(await _rpc(http, "eth_blockNumber", []), 16)


async def pool_events(http: httpx.AsyncClient, wallet: str, from_block: int) -> list[dict]:
    """The wallet's supply, borrow, repay and withdraw events on Aave and Spark, oldest first.

    The wallet is the third topic of all four events (`onBehalfOf` or `user`).
    """
    logs = await _rpc(http, "eth_getLogs", [{
        "address": list(POOLS), "fromBlock": hex(from_block), "toBlock": "latest",
        "topics": [list(EVENTS), None, _topic(wallet)]}])
    events = []
    for log in logs:
        kind, word = EVENTS[log["topics"][0]]
        data = log["data"][2:]
        events.append({
            "block": int(log["blockNumber"], 16), "log": int(log["logIndex"], 16), "t": int(log["blockTimestamp"], 16),
            "tx": log["transactionHash"], "kind": kind, "platform": POOLS[log["address"].lower()],
            "token": "0x" + log["topics"][1][-40:], "raw": int(data[word * 64:(word + 1) * 64], 16),
        })
    return sorted(events, key=lambda event: (event["block"], event["log"]))


def position_call(wallet: str) -> dict:
    return {"to": AAVE_POOL, "data": "0xbf92857c" + _topic(wallet)[2:]}


def decode_position(output: str, *, exact_scale=False) -> dict:
    if not isinstance(output, str) or not output.startswith("0x") or len(output) != 386:
        raise ValueError("Expected six ABI words from Aave getUserAccountData")
    words = bytes.fromhex(output[2:])
    if len(words) != 192:
        raise ValueError("Expected six ABI words from Aave getUserAccountData")
    collateral, debt, available, threshold, ltv, health = (
        int.from_bytes(words[i:i + 32], "big") for i in range(0, 192, 32)
    )
    return {
        # Keep legacy replay rounding by default. Integer division rounds only once.
        "collateral_usd": collateral / (10**8 if exact_scale else 1e8),
        "debt_usd": debt / (10**8 if exact_scale else 1e8),
        "available_borrow_usd": available / (10**8 if exact_scale else 1e8),
        "liquidation_threshold_pct": threshold / 100,
        "max_ltv_pct": ltv / 100,
        "health_factor": None if health == NO_DEBT else health / (10**18 if exact_scale else 1e18),
    }


async def position(http: httpx.AsyncClient, wallet: str, block: str = "latest") -> dict:
    """The wallet's Aave V3 account data, from Pool.getUserAccountData. USD values use Aave's price oracle.

    `block` (hex) reads the state at the end of a past block instead of now.
    """
    return decode_position(await _rpc(http, "eth_call", [position_call(wallet), block]))


async def token(http: httpx.AsyncClient, address: str) -> dict:
    response = await http.get(f"{BLOCKSCOUT}/tokens/{address}")
    response.raise_for_status()
    data = response.json()
    return {"symbol": data["symbol"], "decimals": int(data["decimals"])}


async def _blockscout(http: httpx.AsyncClient, path: str, **params) -> dict:
    response = await http.get(f"{BLOCKSCOUT}/addresses/{path}", params=params or None)
    response.raise_for_status()
    return response.json()


async def overview(http: httpx.AsyncClient, wallet: str) -> dict:
    """ETH balance, valued token holdings and the latest transactions. Prices are Blockscout's.

    A token is valued only when its market cap is at least MIN_MARKET_CAP: wallets
    are full of airdropped tokens whose quoted price nobody could sell at.
    """
    info, held, sent = await asyncio.gather(_blockscout(http, wallet),
                                            _blockscout(http, f"{wallet}/tokens", type="ERC-20"),
                                            _blockscout(http, f"{wallet}/transactions"))
    eth = int(info["coin_balance"] or 0) / 1e18
    eth_price = float(info["exchange_rate"]) if info["exchange_rate"] else None

    tokens = []
    for item in held["items"]:
        meta = item["token"]
        if meta["exchange_rate"] and float(meta["circulating_market_cap"] or 0) >= MIN_MARKET_CAP:
            amount = int(item["value"]) / 10 ** int(meta["decimals"])
            usd = amount * float(meta["exchange_rate"])
            if usd >= MIN_HOLDING_USD:
                tokens.append({"symbol": meta["symbol"], "amount": amount, "usd": usd,
                               "contract": meta.get("address_hash") or meta.get("address")})
    tokens.sort(key=lambda held_token: -held_token["usd"])

    transactions = []
    for tx in sent["items"]:
        outgoing = tx["from"]["hash"].lower() == wallet.lower()
        if not outgoing and int(tx["value"]) == 0:
            continue  # zero-value transactions sent to the wallet are spam
        other = tx["from"] if not outgoing else tx["to"] or {"hash": None, "name": "contract creation"}
        transactions.append({
            "t": int(datetime.fromisoformat(tx["timestamp"].replace("Z", "+00:00")).timestamp()), "tx": tx["hash"],
            "direction": "out" if outgoing else "in", "counterparty": other["hash"], "counterparty_name": other["name"],
            "eth": int(tx["value"]) / 1e18, "method": tx["method"],
        })
    return {
        "eth": eth,
        "eth_price": eth_price,
        "eth_usd": None if eth_price is None else eth * eth_price,
        "tokens_usd": sum(held_token["usd"] for held_token in tokens),
        "tokens": tokens[:MAX_TOKENS],
        "tokens_not_valued": len(held["items"]) - len(tokens),
        "tokens_truncated": held["next_page_params"] is not None,   # only the first page of 50 was read
        "transactions": transactions[:MAX_TRANSACTIONS],
        "label": _party(info),
    }


ZERO = "0x0000000000000000000000000000000000000000"
# Blockscout names deposit tokens "Aave v3 WETH" (aEthWETH, symbol AWETH) and "Spark WETH" (spWETH).
DEPOSITS = {"Aave v3 ": ("A", "Aave"), "Spark ": ("sp", "Spark")}  # name prefix: (symbol prefix, platform)


def _time(stamp: str) -> int:
    return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())


EXCHANGE_TAGS = {"exchange", "hot-wallet", "cold-wallet", "deposit-address"}  # Blockscout's generic tag slugs


def _party(address: dict | None) -> dict:
    """An address with Blockscout's contract name, the project it belongs to (e.g. Uniswap) and its kind, when known.

    The kind comes from public labels only: `exchange` (tagged as an exchange wallet or deposit address),
    `protocol` (a named contract or one tagged with its project), `labelled` (a plain address with a name
    tag), `contract` (an unnamed contract) or `address` (a plain address nobody has labelled).
    """
    if not address:
        return {"hash": None, "name": "contract creation", "entity": None, "kind": "contract", "ens": None}
    tags = (address.get("metadata") or {}).get("tags") or []
    entity = next((tag["meta"]["main_entity"] for tag in tags if (tag.get("meta") or {}).get("main_entity")), None)
    named = next((tag["name"] for tag in tags if tag.get("tagType") == "name"), None)
    name = address.get("name") or named
    # An account that delegates to code (EIP-7702) is still a plain address with a key holder.
    contract = bool(address.get("is_contract")) and address.get("proxy_type") != "eip7702"
    if {tag.get("slug") for tag in tags if tag.get("tagType") == "generic"} & EXCHANGE_TAGS:
        kind = "exchange"
    elif contract:
        kind = "protocol" if name or entity else "contract"
    else:
        kind = "labelled" if name or entity else "address"
    return {"hash": address["hash"], "name": name, "entity": entity, "kind": kind, "ens": address.get("ens_domain_name")}


async def _pages(http: httpx.AsyncClient, path: str, pages: int, **params) -> tuple[list[dict], bool]:
    """Up to `pages` pages of a Blockscout list; the flag says whether older items were left unread."""
    items, more = [], False
    for _ in range(pages):
        body = await _blockscout(http, path, **params)
        items += body["items"]
        more = body["next_page_params"] is not None
        if not more:
            break
        params = {**params, **body["next_page_params"]}
    return items, more


async def activity(http: httpx.AsyncClient, wallet: str, transfer_pages: int = 2) -> dict:
    """Every token and ETH movement in the wallet's latest transactions, for decoding what each one did.

    `flows` are signed amounts (negative = left the wallet) with the other party. Unpriced tokens are
    dropped (airdrop spam and address poisoning), as are mints and burns (Aave's own deposit and debt
    tokens, which the pool events already describe). A deposit token sent away is kept, with `deposit`
    naming its platform: withdrawing ETH through Aave's gateway works that way. `since` is the oldest time that
    all three sources cover, so a transaction older than it may be missing some of its movements.
    """
    (transfers, more_t), (internal, more_i), (txs, more_x) = await asyncio.gather(
        _pages(http, f"{wallet}/token-transfers", transfer_pages, type="ERC-20"),
        _pages(http, f"{wallet}/internal-transactions", 1),
        _pages(http, f"{wallet}/transactions", 1))
    me, flows, meta = wallet.lower(), [], {}

    def flow(item, sender, receiver, asset, amount, deposit=None, price=None):
        out = sender["hash"].lower() == me
        flows.append({"tx": item.get("transaction_hash") or item.get("hash"), "t": _time(item["timestamp"]),
                      "asset": asset, "amount": -amount if out else amount, "deposit": deposit,
                      "price": price,  # USD per unit; None for ETH (priced by the caller) and unpriced tokens
                      "party": _party(receiver if out else sender)})

    for item in transfers:
        token, value = item["token"], int(item["total"]["value"] or 0)
        ends = (item["from"]["hash"].lower(), item["to"]["hash"].lower())
        if not value or ZERO in ends or me not in ends or ends[0] == ends[1]:
            continue
        name, symbol = token.get("name") or "", token.get("symbol") or ""
        prefix = next((p for p, (start, _) in DEPOSITS.items()
                       if name.startswith(p) and symbol.startswith(start) and "Debt" not in name), None)
        priced = token.get("exchange_rate") and float(token.get("circulating_market_cap") or 0) >= MIN_MARKET_CAP
        if prefix or priced:
            flow(item, item["from"], item["to"], name.removeprefix(prefix) if prefix else symbol,
                 value / 10 ** int(token["decimals"]), DEPOSITS[prefix][1] if prefix else None,
                 float(token["exchange_rate"]) if token.get("exchange_rate") else None)
    for item in internal:
        value = int(item["value"] or 0)
        if value and item["success"] and item["to"] and me in (item["from"]["hash"].lower(), item["to"]["hash"].lower()):
            flow(item, item["from"], item["to"], "ETH", value / 1e18)
    for tx in txs:
        if tx.get("status") != "ok":
            continue  # a failed transaction moved nothing
        meta[tx["hash"]] = {"to": _party(tx["to"]), "method": tx["method"], "sent": tx["from"]["hash"].lower() == me}
        if int(tx["value"] or 0) and tx["to"]:
            flow(tx, tx["from"], tx["to"], "ETH", int(tx["value"]) / 1e18)
    oldest = [min((_time(i["timestamp"]) for i in items), default=0)
              for items, more in ((transfers, more_t), (internal, more_i), (txs, more_x)) if more]
    return {"flows": flows, "transactions": meta, "since": max(oldest, default=0)}


async def sends(http: httpx.AsyncClient, wallet: str, token_address: str) -> list[dict]:
    """The wallet's latest outgoing transfers of one token, newest first (one page, at most 50)."""
    response = await http.get(f"{BLOCKSCOUT}/addresses/{wallet}/token-transfers",
                              params={"type": "ERC-20", "filter": "from", "token": token_address})
    response.raise_for_status()
    return [{
        "block": item["block_number"], "log": item["log_index"],
        "t": int(datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00")).timestamp()),
        "tx": item["transaction_hash"], "kind": "send", "token": token_address, "raw": int(item["total"]["value"]),
        "to": item["to"]["hash"], "to_name": item["to"]["name"],
    } for item in response.json()["items"]
        if item["type"] == "token_transfer" and int(item["total"]["value"]) > 0]  # zero transfers are address poisoning
