"""Read Aave account data at the execution boundary before a specific transaction.

Geth's TraceCall with txIndex uses the target block's context and StateAtTransaction,
which starts from the parent state, applies pre-block operations, and replays transactions
up to (excluding) the supplied zero-based index:
https://github.com/ethereum/go-ethereum/blob/v1.16.7/eth/tracers/api.go#L891-L907
https://github.com/ethereum/go-ethereum/blob/v1.16.7/eth/state_accessor.go#L223-L264
"""
import re

import httpx
from eth_utils import function_signature_to_4byte_selector

from . import onchain

EXACT = "exact"
UNAVAILABLE = "unavailable"
LEGACY = "legacy"
_OUT_OF_RANGE_INDEX = 2**31 - 1
_HASH = re.compile(r"0x[0-9a-fA-F]{64}")
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
_QUANTITY = re.compile(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)")


def status(observation: dict) -> str:
    """Unmarked stored observations contain previous-block (legacy) state."""
    return observation.get("pre_state_status", LEGACY)


def unavailable(reason: str) -> dict:
    return {"pre_state": None, "pre_state_status": UNAVAILABLE, "pre_state_error": reason}


class _Unavailable(Exception):
    pass


class _RPCError(_Unavailable):
    def __init__(self, method: str, error: dict):
        # Keep only the integer error code and a capability flag. Provider messages can echo secrets.
        code = error.get("code")
        super().__init__(f"{method} failed" + (f" (RPC {code})" if type(code) is int else ""))
        message = error.get("message", "")
        prefix = f"transaction index {_OUT_OF_RANGE_INDEX} out of range for block "
        block_hash = message.removeprefix(prefix) if isinstance(message, str) and message.startswith(prefix) else ""
        self.out_of_range_block = block_hash.lower() if _HASH.fullmatch(block_hash) else None
        self.unsupported = code in (-32601, -32602)


class Archive:
    """An Ethereum archive Geth endpoint exposing transaction-indexed debug_traceCall."""

    def __init__(self, http: httpx.AsyncClient, url: str, *, chain_id: int = 1, pool: str = onchain.AAVE_POOL):
        self._http = http
        self._url = url
        self._chain_id = chain_id
        self._pool = pool
        self._price_oracles = {}
        self._prices = {}
        self._verified = False
        self._unsupported_reason: str | None = None

    async def _rpc(self, method: str, params: list):
        try:
            response = await self._http.post(self._url, timeout=40, json={
                "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
            })
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPStatusError as error:
            raise _Unavailable(f"{method} failed (HTTP {error.response.status_code})") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            raise _Unavailable(f"{method} did not return a usable response") from None
        if isinstance(body, dict):
            if isinstance(body.get("error"), dict):
                raise _RPCError(method, body["error"])
            if "result" in body:
                return body["result"]
        raise _Unavailable(f"{method} did not return an RPC result")

    async def value_event(self, event):
        """Attach an optional USD estimate using the Aave oracle at the event's parent block."""
        if not self._url or self._chain_id != 1 or event.get("kind") not in ("borrow", "repay", "supply"):
            return
        height = event["block"] - 1
        token = event["token"].lower()
        if height < 0 or not _ADDRESS.fullmatch(token):
            return

        async def word(address, signature, args=""):
            selector = function_signature_to_4byte_selector(signature).hex()
            result = await self._rpc("eth_call", [{"to": address, "data": "0x" + selector + args}, hex(height)])
            if not isinstance(result, str) or not _HASH.fullmatch(result):
                raise _Unavailable("Invalid historical price response")
            return int(result, 16)

        try:
            if height not in self._price_oracles:
                if await self._rpc("eth_chainId", []) != "0x1":
                    return
                provider = await word(self._pool, "ADDRESSES_PROVIDER()")
                oracle = await word(f"0x{provider:040x}", "getPriceOracle()")
                oracle = f"0x{oracle:040x}"
                if await word(oracle, "BASE_CURRENCY()") != 0:
                    return
                unit = await word(oracle, "BASE_CURRENCY_UNIT()")
                if unit == 0:
                    return
                self._price_oracles[height] = oracle, unit
            oracle, unit = self._price_oracles[height]
            if (height, token) not in self._prices:
                price = await word(oracle, "getAssetPrice(address)", token[2:].zfill(64))
                decimals = await word(token, "decimals()")
                if price == 0 or decimals > 255:
                    return
                self._prices[height, token] = price, decimals
            price, decimals = self._prices[height, token]
        except _Unavailable:
            return
        event.update(amount_usd=(event["raw"] * price) / (10**decimals * unit),
                     price_block=height, price_oracle=oracle)


    async def _trace(self, call: dict, block_hash: str, index: int):
        return await self._rpc("debug_traceCall", [call, block_hash, {
            "txIndex": hex(index), "tracer": "callTracer", "tracerConfig": {"onlyTopCall": True}, "timeout": "30s",
        }])

    async def _verify_cursor(self, call: dict, block_hash: str):
        # A server that silently ignores txIndex could return future/end-of-block state.
        try:
            await self._trace(call, block_hash, _OUT_OF_RANGE_INDEX)
        except _RPCError as error:
            if error.out_of_range_block == block_hash.lower():
                self._verified = True
                return
            if error.unsupported:
                self._unsupported_reason = str(error)
            raise
        self._unsupported_reason = "debug_traceCall did not reject an out-of-range transaction index"
        raise _Unavailable(self._unsupported_reason)

    async def position(self, account: str, tx_hash: str, block: int) -> dict:
        if not self._url:
            return unavailable("AAVE_PRESTATE_RPC_URL is unset")
        if self._unsupported_reason:
            return unavailable(self._unsupported_reason)
        if not _ADDRESS.fullmatch(account) or not _HASH.fullmatch(tx_hash):
            return unavailable("Invalid account address or transaction hash")
        try:
            if not self._verified and await self._rpc("eth_chainId", []) != hex(self._chain_id):
                self._unsupported_reason = f"Archive RPC does not match chain {self._chain_id}"
                raise _Unavailable(self._unsupported_reason)
            receipt = await self._rpc("eth_getTransactionReceipt", [tx_hash])
            if not isinstance(receipt, dict) or (
                str(receipt.get("transactionHash")).lower() != tx_hash.lower()
                or receipt.get("blockNumber") != hex(block)
                or receipt.get("status") != "0x1"
            ):
                raise _Unavailable("No successful receipt for the target transaction at the sampled block")
            block_hash = str(receipt.get("blockHash"))
            index_field = str(receipt.get("transactionIndex"))
            if not _HASH.fullmatch(block_hash) or not _QUANTITY.fullmatch(index_field):
                raise _Unavailable("Target receipt has no usable block hash or transaction index")
            index = int(index_field, 16)
            if index >= _OUT_OF_RANGE_INDEX:
                raise _Unavailable("Target receipt has an out-of-range transaction index")

            call = onchain.position_call(account)
            call["to"] = self._pool
            if not self._verified:
                await self._verify_cursor(call, block_hash)
            trace = await self._trace(call, block_hash, index)
            if not isinstance(trace, dict) or trace.get("error"):
                raise _Unavailable("Aave getUserAccountData trace did not succeed")
            try:
                position = onchain.decode_position(trace.get("output"))
            except ValueError:
                raise _Unavailable("Aave getUserAccountData returned invalid ABI output") from None
        except _Unavailable as error:
            return unavailable(str(error))

        return {"pre_state": position, "pre_state_status": EXACT, "pre_state_error": None,
                "pre_state_block_hash": block_hash, "pre_state_tx_index": index}
