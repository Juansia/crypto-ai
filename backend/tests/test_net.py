import asyncio

import httpx
import pytest

from app import net


class Flaky(httpx.AsyncBaseTransport):
    """Fails to connect `failures` times, then answers 200."""

    def __init__(self, failures: int, error=httpx.ConnectError):
        self.failures, self.calls, self.error = failures, 0, error

    async def handle_async_request(self, request):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error("dropped", request=request)
        return httpx.Response(200, json={"ok": True})


def get(transport):
    async def run():
        async with httpx.AsyncClient(transport=transport) as http:
            return await http.post("https://example.test/", json={"a": 1})
    return asyncio.run(run())


def test_a_connection_that_failed_to_open_is_tried_again():
    inner = Flaky(failures=2)
    assert get(net.RetryConnect(inner, attempts=4, wait=0)).status_code == 200 and inner.calls == 3


def test_it_gives_up_after_the_last_attempt():
    inner = Flaky(failures=9)
    with pytest.raises(httpx.ConnectError):
        get(net.RetryConnect(inner, attempts=3, wait=0))
    assert inner.calls == 3


def test_other_errors_are_not_retried():
    inner = Flaky(failures=1, error=httpx.ReadTimeout)   # the request may have reached the server
    with pytest.raises(httpx.ReadTimeout):
        get(net.RetryConnect(inner, attempts=4, wait=0))
    assert inner.calls == 1


def test_the_client_uses_the_proxy_from_the_environment(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")
    pool = net.client()._transport.inner._pool
    assert type(pool).__name__ == "AsyncHTTPProxy"
    monkeypatch.delenv("HTTPS_PROXY")
    monkeypatch.delenv("https_proxy", raising=False)
    assert type(net.client()._transport.inner._pool).__name__ == "AsyncConnectionPool"
