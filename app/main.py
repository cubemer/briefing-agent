import asyncio
import hmac
import logging
import time
from enum import Enum

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request

from app.agent.graph import briefing_graph
from app.agent.nodes import BriefingState
from app.config import settings
from app.delivery.telegram import send_failure_alert
from app.web.auth import LoginRequired
from app.web.routes import login_redirect, router as web_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
# httpx logs every request URL at INFO, and some URLs carry an API key
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# No generated API docs: they would list the routes to anyone who asked
app = FastAPI(title="Morning Brief Agent", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(web_router)


@app.exception_handler(LoginRequired)
async def _to_login(request: Request, exc: LoginRequired):
    return login_redirect(exc.next_path)


class RunStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    DELIVERED = "delivered"
    EMPTY = "empty"
    FAILED = "failed"


_run_state: dict = {
    "status": RunStatus.IDLE,
    "started_at": None,
    "finished_at": None,
    "bullets": 0,
    "errors": [],
}


async def _run_pipeline():
    global _run_state
    _run_state = {
        "status": RunStatus.RUNNING,
        "started_at": time.time(),
        "finished_at": None,
        "bullets": 0,
        "errors": [],
    }

    initial_state: BriefingState = {
        "stories": [],
        "filtered_stories": [],
        "summaries": [],
        "synthesis": "",
        "final_brief": "",
        "retry_count": 0,
        "expanded_queries": [],
        "errors": [],
        "route": "",
        "figures": [],
        "filing_lines": [],
        "filing_refs": [],
        "deltas_done": False,
    }

    try:
        result = await briefing_graph.ainvoke(initial_state)
        delivered = bool(result.get("final_brief"))
        _run_state.update({
            "status": RunStatus.DELIVERED if delivered else RunStatus.EMPTY,
            "finished_at": time.time(),
            "bullets": len(result.get("summaries", [])),
            "errors": result.get("errors", []),
        })
        if delivered:
            await _heartbeat()
    except Exception as e:
        logger.exception("Pipeline failed")
        await send_failure_alert(
            str(e), settings.telegram_bot_token, settings.telegram_chat_id
        )
        _run_state.update({
            "status": RunStatus.FAILED,
            "finished_at": time.time(),
            "errors": [str(e)],
        })


@app.get("/health")
async def health():
    return {"status": "ok"}


async def _heartbeat() -> None:
    """Tell the outside monitor that today's brief went out. Never fails the run."""
    if not settings.heartbeat_url:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            (await client.get(settings.heartbeat_url)).raise_for_status()
    except httpx.HTTPError as e:
        # The URL is the monitor's only credential, so log the error's type and nothing else
        logger.error("Heartbeat ping failed: %s", type(e).__name__)


FORWARDED = ("fly-client-ip", "x-real-ip", "x-forwarded-for", "cf-connecting-ip")


def run_guard(request: Request) -> None:
    """Refuse everyone but this machine's own timer: a run spends API credits and messages Telegram.

    Three layers. With no RUN_TOKEN set the routes are closed. The caller must be on
    loopback and must not have come through a proxy (nginx and Fly both add a header;
    behind nginx every visitor would otherwise look local). And the token must match.
    """
    if not settings.run_token:
        raise HTTPException(status_code=503, detail="Runs are not set up")
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1") or any(h in request.headers for h in FORWARDED):
        raise HTTPException(status_code=403, detail="Runs can only be started from this machine")
    given = request.headers.get("x-run-token", "")
    if not hmac.compare_digest(given.encode(), settings.run_token.encode()):
        raise HTTPException(status_code=403, detail="Runs can only be started from this machine")


@app.post("/run", dependencies=[Depends(run_guard)])
async def run_brief():
    if _run_state["status"] == RunStatus.RUNNING:
        elapsed = time.time() - (_run_state["started_at"] or time.time())
        return {"status": "already_running", "elapsed_seconds": round(elapsed)}

    asyncio.create_task(_run_pipeline())
    return {"status": "accepted", "message": "Pipeline started. GET /status to check progress."}


@app.get("/status", dependencies=[Depends(run_guard)])
async def get_status():
    result = {**_run_state, "status": _run_state["status"].value}
    if _run_state["started_at"] and _run_state["finished_at"]:
        result["duration_seconds"] = round(_run_state["finished_at"] - _run_state["started_at"], 1)
    elif _run_state["started_at"]:
        result["elapsed_seconds"] = round(time.time() - _run_state["started_at"], 1)
    return result
