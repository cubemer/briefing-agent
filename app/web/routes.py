"""Web routes: a public landing page and login, private brief and Sources pages."""
from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.delivery.refs_page import render_refs
from app.memory.store import Store
from app.web import auth
from app.web.pages import render_brief, render_landing, render_login, render_no_brief

router = APIRouter()
private = [Depends(auth.require_login)]

MAX_FORM_BYTES = 4096


def parse_day(day: str | None) -> str | None:
    """A real calendar date in YYYY-MM-DD form, or a 404."""
    if day is None:
        return None
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=404, detail="No brief for that day") from None
    return day


def _load(day: str | None):
    """(brief, every brief day newest first). Runs in a worker thread: these routes are sync."""
    store = Store()
    try:
        return store.get_brief(day), store.brief_days()
    finally:
        store.close()


@router.get("/", response_class=HTMLResponse)
def landing() -> str:
    return render_landing()


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = ""):
    if not auth.configured():
        raise HTTPException(status_code=503, detail="Login is not set up")
    if auth.read_session(request.cookies.get(auth.COOKIE)) is not None:
        return RedirectResponse(auth.safe_next(next), status_code=303)
    return HTMLResponse(render_login(auth.safe_next(next)), headers={"Cache-Control": "no-store"})


@router.post("/login")
async def login(request: Request):
    if not auth.configured():
        raise HTTPException(status_code=503, detail="Login is not set up")
    address = auth.client_address(request)
    raw = await request.body()
    if len(raw) > MAX_FORM_BYTES:
        raise HTTPException(status_code=413, detail="Too large")
    form = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
    password = (form.get("password") or [""])[0]
    target = auth.safe_next((form.get("next") or [""])[0])

    if auth.lockout.locked(address):
        page = render_login(target, "Too many attempts. Try again later.")
        return HTMLResponse(page, status_code=429, headers={"Cache-Control": "no-store"})
    if not await auth.check_password(password):
        auth.lockout.record_failure(address)
        page = render_login(target, "That password is not right.")
        return HTMLResponse(page, status_code=401, headers={"Cache-Control": "no-store"})

    response = RedirectResponse(target, status_code=303)
    auth.set_session_cookie(response)
    return response


@router.post("/logout")
def logout():
    response = RedirectResponse("/", status_code=303)
    auth.clear_session_cookie(response)
    return response


@router.get("/brief", response_class=HTMLResponse, dependencies=private)
@router.get("/brief/{day}", response_class=HTMLResponse, dependencies=private)
def brief(day: str | None = None) -> str:
    day = parse_day(day)
    found, days = _load(day)
    if found is None:
        if day is None:
            return render_no_brief()
        raise HTTPException(status_code=404, detail="No brief for that day")
    shown = found[0]
    at = days.index(shown)  # days are newest first
    later = days[at - 1] if at > 0 else None
    earlier = days[at + 1] if at + 1 < len(days) else None
    return render_brief(shown, found[1], earlier, later)


@router.get("/refs", response_class=HTMLResponse, dependencies=private)
@router.get("/refs/{day}", response_class=HTMLResponse, dependencies=private)
def references(day: str | None = None) -> str:
    """The sources behind one day's brief (the newest when no day is given)."""
    found, _ = _load(parse_day(day))
    if found is None:
        raise HTTPException(status_code=404, detail="No brief for that day")
    return render_refs(found[0], found[2])


def login_redirect(next_path: str) -> RedirectResponse:
    return RedirectResponse(f"/login?next={quote(next_path, safe='/')}", status_code=303)
