"""Build the wallet payload: overview, recent Aave actions, the Aave position, borrow intents, the alert,
and what each recent transaction did and why."""
import asyncio
import time
from datetime import datetime, timezone

from . import onchain
from .assets import related_markets
from .engines import actions as tx_actions, flows, intent
from .facts import _cached, _round

WALLET_TTL = 300             # seconds a lookup is reused
TOKEN_TTL = 30 * 86_400      # a token's symbol and decimals do not change
MAX_EVENTS = 200             # most recent pool events kept, so a trading bot cannot flood the page
MAX_BORROWED = 3             # borrowed assets whose outgoing transfers are fetched
MAX_TRANSACTIONS = 25        # latest decoded transactions returned


async def _fetch(http, redis, address: str) -> dict:
    now = int(time.time())
    start = await onchain.latest_block(http) - onchain.LOOKBACK_BLOCKS
    events, position, overview, activity = await asyncio.gather(
        onchain.pool_events(http, address, start), onchain.position(http, address), onchain.overview(http, address),
        onchain.activity(http, address))
    events = events[-MAX_EVENTS:]

    # Where did borrowed assets go? Transfers inside a pool transaction are already explained by its event.
    borrowed = [e["token"] for e in reversed(events) if e["kind"] == "borrow" and e["platform"] == "Aave"]
    pages = await asyncio.gather(*(onchain.sends(http, address, token)
                                   for token in list(dict.fromkeys(borrowed))[:MAX_BORROWED]))
    pool_txs = {e["tx"] for e in events}
    since = events[0]["block"] if events else 0
    events += [dict(s, platform=None, lender=onchain.LENDERS.get(s["to"].lower()))
               for page in pages for s in page if s["block"] >= since and s["tx"] not in pool_txs]
    events.sort(key=lambda e: (e["block"], e["log"]))

    tokens = list({e["token"] for e in events})
    metas = dict(zip(tokens, await asyncio.gather(*(
        _cached(redis, f"token:{token}", TOKEN_TTL, lambda token=token: onchain.token(http, token))
        for token in tokens))))
    actions = [{"t": e["t"], "tx": e["tx"], "kind": e["kind"], "platform": e["platform"],
                "asset": metas[e["token"]]["symbol"], "amount": e["raw"] / 10 ** metas[e["token"]]["decimals"],
                **({"to": e["to"], "to_name": e["to_name"], "lender": e["lender"]} if e["kind"] == "send" else {})}
               for e in events]
    borrows = intent.classify(actions)
    pool = [action for action in actions if action["kind"] != "send"]
    transactions = tx_actions.explain(
        tx_actions.decode(activity["flows"], pool, activity["transactions"], activity["since"]), borrows)
    return _round({
        "address": address,
        "as_of": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
        "window_days": round(onchain.LOOKBACK_BLOCKS * 12 / 86_400),
        "overview": overview,
        "markets": sorted(set(related_markets(tokens + [t.get("contract") for t in overview["tokens"]]))
                          | ({"ETH"} if overview["eth"] > 0 else set())),
        "position": position,
        "alert": intent.alert(position["health_factor"], borrows, now),
        "borrows": borrows,
        "actions": actions,
        "transactions": transactions[-MAX_TRANSACTIONS:],
        "transactions_since": activity["since"],
        "flow_graph": flows.graph(activity["flows"], overview["eth_price"]),
    })


async def build(http, redis, address: str) -> dict:
    return await _cached(redis, f"wallet:v2:{address.lower()}", WALLET_TTL, lambda: _fetch(http, redis, address))
