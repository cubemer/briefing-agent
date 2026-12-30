"""Failed requests must not write a key to the logs."""

import logging

import httpx
import pytest

from app.delivery import telegram
from app.sources import newsapi

SECRET = "123456:not-a-real-key"


def refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(401, request=request)


def drop(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"cannot reach {request.url}", request=request)


@pytest.fixture
def requests_to(monkeypatch):
    """Send every httpx request to `handler` and record it."""
    real = httpx.AsyncClient

    def install(handler):
        seen = []

        def record(request):
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **kw: real(transport=httpx.MockTransport(record), **kw),
        )
        return seen

    return install


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [refuse, drop])
async def test_newsapi_failure_keeps_the_key_out_of_the_logs(requests_to, caplog, handler):
    caplog.set_level(logging.WARNING)
    seen = requests_to(handler)

    assert await newsapi.fetch_newsapi(queries=["soybeans"], api_key=SECRET) == []

    assert seen[0].headers["X-Api-Key"] == SECRET
    assert SECRET not in str(seen[0].url)
    assert "NewsAPI request failed" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("handler,reason", [(refuse, "HTTP 401"), (drop, "ConnectError")])
async def test_telegram_failure_keeps_the_token_out_of_the_logs(requests_to, caplog, handler, reason):
    caplog.set_level(logging.WARNING)
    requests_to(handler)

    assert await telegram.send_brief("hello", SECRET, "1") is False

    assert reason in caplog.text
    assert SECRET not in caplog.text
