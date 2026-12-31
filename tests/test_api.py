"""Tests for the FastAPI endpoints."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

import app.main as main_module
from app.main import RunStatus, app
from tests.conftest import RUN


@pytest.fixture(autouse=True)
def reset_run_state():
    """Reset global run state before and after each test."""
    main_module._run_state.update({
        "status": RunStatus.IDLE,
        "started_at": None,
        "finished_at": None,
        "bullets": 0,
        "errors": [],
    })
    yield
    main_module._run_state.update({
        "status": RunStatus.IDLE,
        "started_at": None,
        "finished_at": None,
        "bullets": 0,
        "errors": [],
    })


@pytest.mark.asyncio
async def test_health_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_run_returns_accepted():
    mock_result = {
        "stories": [],
        "filtered_stories": [],
        "summaries": [],
        "synthesis": "",
        "final_brief": "",
        "retry_count": 0,
        "expanded_queries": [],
        "errors": [],
        "route": "",
    }

    with patch.object(main_module, "briefing_graph") as mock_graph:
        mock_graph.ainvoke = AsyncMock(return_value=mock_result)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/run", headers=RUN)

        assert resp.status_code == 200
        assert resp.json()["status"] == "accepted"

        # Let the background task complete
        await asyncio.sleep(0.1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "client_host,headers",
    [
        ("172.16.5.2", RUN),
        ("172.16.5.2", {**RUN, "X-Forwarded-For": "127.0.0.1"}),
        ("127.0.0.1", {**RUN, "Fly-Client-IP": "203.0.113.7"}),
        ("127.0.0.1", {**RUN, "X-Real-IP": "203.0.113.7"}),
        ("127.0.0.1", {**RUN, "X-Forwarded-For": "203.0.113.7"}),
        ("127.0.0.1", {}),
        ("127.0.0.1", {"X-Run-Token": "wrong"}),
    ],
    ids=[
        "outside address", "forged forwarded header", "through the fly proxy",
        "through nginx", "forwarded by a proxy", "no token", "wrong token",
    ],
)
@pytest.mark.parametrize("method,path", [("POST", "/run"), ("GET", "/status")])
async def test_run_and_status_refuse_outside_requests(client_host, headers, method, path):
    with patch.object(main_module, "briefing_graph") as mock_graph:
        mock_graph.ainvoke = AsyncMock()
        transport = ASGITransport(app=app, client=(client_host, 5000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.request(method, path, headers=headers)
        await asyncio.sleep(0)

    assert resp.status_code == 403
    mock_graph.ainvoke.assert_not_called()
    assert main_module._run_state["status"] == RunStatus.IDLE


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", [("POST", "/run"), ("GET", "/status")])
async def test_run_and_status_are_closed_when_no_token_is_set(monkeypatch, method, path):
    monkeypatch.setattr("app.config.settings.run_token", "")
    with patch.object(main_module, "briefing_graph") as mock_graph:
        mock_graph.ainvoke = AsyncMock()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.request(method, path, headers={"X-Run-Token": ""})
        await asyncio.sleep(0)

    assert resp.status_code == 503
    mock_graph.ainvoke.assert_not_called()


@pytest.mark.asyncio
async def test_heartbeat_is_pinged_only_after_a_delivered_brief(monkeypatch):
    monkeypatch.setattr("app.config.settings.heartbeat_url", "https://beat.example/abc")
    pings: list[str] = []

    class FakeClient:
        def __init__(self, **_): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
        async def get(self, url):
            pings.append(url)
            raise main_module.httpx.ConnectError("down")  # a failed ping must not fail the run

    monkeypatch.setattr(main_module.httpx, "AsyncClient", FakeClient)
    with patch.object(main_module, "briefing_graph") as mock_graph:
        mock_graph.ainvoke = AsyncMock(return_value={"final_brief": "", "summaries": [], "errors": []})
        await main_module._run_pipeline()
        assert pings == [] and main_module._run_state["status"] == RunStatus.EMPTY

        mock_graph.ainvoke = AsyncMock(return_value={"final_brief": "text", "summaries": [], "errors": []})
        await main_module._run_pipeline()
    assert pings == ["https://beat.example/abc"]
    assert main_module._run_state["status"] == RunStatus.DELIVERED


@pytest.mark.asyncio
async def test_run_rejects_duplicate():
    main_module._run_state["status"] = RunStatus.RUNNING
    main_module._run_state["started_at"] = 1000.0

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/run", headers=RUN)

    assert resp.status_code == 200
    assert resp.json()["status"] == "already_running"


@pytest.mark.asyncio
async def test_status_while_idle():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/status", headers=RUN)

    assert resp.status_code == 200
    assert resp.json()["status"] == "idle"


@pytest.mark.asyncio
async def test_status_after_completion():
    mock_result = {
        "stories": [],
        "filtered_stories": [],
        "summaries": [{"headline": "News", "context": "ctx", "url": "https://x.com", "topic": "ai_ml"}],
        "synthesis": "Summary",
        "final_brief": "formatted brief",
        "retry_count": 0,
        "expanded_queries": [],
        "errors": [],
        "route": "continue",
    }

    with patch.object(main_module, "briefing_graph") as mock_graph:
        mock_graph.ainvoke = AsyncMock(return_value=mock_result)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post("/run", headers=RUN)
            await asyncio.sleep(0.2)
            resp = await client.get("/status", headers=RUN)

    data = resp.json()
    assert data["status"] == "delivered"
    assert data["bullets"] == 1
    assert "duration_seconds" in data


@pytest.mark.asyncio
async def test_status_after_failure():
    with (
        patch.object(main_module, "briefing_graph") as mock_graph,
        patch.object(main_module, "send_failure_alert", new_callable=AsyncMock),
    ):
        mock_graph.ainvoke = AsyncMock(side_effect=RuntimeError("Pipeline exploded"))

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post("/run", headers=RUN)
            await asyncio.sleep(0.2)
            resp = await client.get("/status", headers=RUN)

    data = resp.json()
    assert data["status"] == "failed"
    assert "Pipeline exploded" in data["errors"][0]
