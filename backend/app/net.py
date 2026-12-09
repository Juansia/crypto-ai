"""The shared HTTP client, with retries for connections that fail to open.

On this machine all traffic goes through a local proxy (HTTPS_PROXY), which drops some new
connections, more often when many start at once. A connection that never opened sent nothing,
so trying it again after a short wait is safe; any other error is raised as before.
"""
import asyncio
import os

import httpx

ATTEMPTS = 4      # tries per request that cannot connect
WAIT = 0.5        # seconds before the second try, growing by the same step each time
DROPPED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError)


class RetryConnect(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, attempts: int = ATTEMPTS, wait: float = WAIT):
        self.inner, self.attempts, self.wait = inner, attempts, wait

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        for attempt in range(1, self.attempts + 1):
            try:
                return await self.inner.handle_async_request(request)
            except DROPPED:
                if attempt == self.attempts:
                    raise
                await asyncio.sleep(self.wait * attempt)

    async def aclose(self) -> None:
        await self.inner.aclose()


def client(timeout: float = 30) -> httpx.AsyncClient:
    # Passing a transport turns off httpx's own proxy lookup, so the proxy is read here instead.
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None
    return httpx.AsyncClient(timeout=timeout, transport=RetryConnect(httpx.AsyncHTTPTransport(proxy=proxy)))
