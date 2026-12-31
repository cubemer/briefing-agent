"""The landing page, the login form and the brief as a page."""
from __future__ import annotations

from html import escape

from app.web.layout import SIGN_OUT, link, page

REPO_URL = "https://github.com/cubemer/briefing-agent"
SECTION_LABELS = {"NUMBERS": "Numbers", "PAPERWORK": "Paperwork", "RUN NOTES": "Run notes"}


def render_landing() -> str:
    rows = [
        ("Case study", "/case-study/", "how it was built"),
        ("Sign in", "/login", "the brief and its sources"),
        ("Source code", REPO_URL, "github.com"),
    ]
    body = (
        "<p>A research agent that reads the numbers and paperwork money leaves behind, "
        "then says at 5am Denver time what moved.</p>"
        '<div class="list">'
        + "".join(
            f'<a class="row" href="{escape(href, quote=True)}"><span class="num">({n:02d})</span>'
            f'<em>{escape(label)}</em><span class="meta">{escape(meta)}</span></a>'
            for n, (label, href, meta) in enumerate(rows, 1)
        )
        + "</div>"
    )
    return page("Morning brief", "Brief", body)


def render_login(next_path: str, error: str = "") -> str:
    body = (
        '<form method="post" action="/login">'
        f'<input type="hidden" name="next" value="{escape(next_path, quote=True)}">'
        '<label class="field"><span>Password</span>'
        '<input type="password" name="password" autocomplete="current-password" required autofocus></label>'
        '<button class="go" type="submit">Sign in</button>'
        + (f'<p class="error" role="alert">{escape(error)}</p>' if error else "")
        + "</form>"
    )
    return page("Sign in", "Sign in", body, keyboard=True)


def _bullet(text: str) -> str:
    """One brief line as a row: the headline in italics, the rest beneath it."""
    head, sep, rest = text.partition(" — ")
    if not sep:
        head, sep, rest = text.partition(": ")
    if not sep:
        return f'<div class="row stack"><em>{escape(text)}</em></div>'
    return f'<div class="row stack"><em>{escape(head)}</em><span class="more">{escape(rest)}</span></div>'


def brief_body(text: str) -> str:
    """Turn the plain-text brief (as sent to Telegram) into page markup."""
    out: list[str] = []
    in_list = False

    def close() -> None:
        nonlocal in_list
        if in_list:
            out.append("</div>")
            in_list = False

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line == "---" or line.startswith("Sources:") or "BRIEF —" in line:
            continue
        if line in SECTION_LABELS:
            close()
            out.append(f"<h2>{SECTION_LABELS[line]}</h2>")
        elif line.startswith("• "):
            if not in_list:
                out.append('<div class="list">')
                in_list = True
            out.append(_bullet(line[2:]))
        else:
            close()
            out.append(f"<p>{escape(line)}</p>")
    close()
    return "".join(out) or '<p class="empty">This brief is empty.</p>'


def render_brief(day: str, text: str, earlier: str | None, later: str | None) -> str:
    nav = (
        link("Earlier", f"/brief/{earlier}" if earlier else None)
        + link("Later", f"/brief/{later}" if later else None)
        + link("Sources", f"/refs/{day}")
        + SIGN_OUT
    )
    return page(f"Brief, {day}", "Brief", brief_body(text), right=day, nav=nav)


def render_no_brief() -> str:
    body = '<p class="empty">No brief has been saved yet. The next one arrives at 5am Denver time.</p>'
    return page("Brief", "Brief", body, nav=SIGN_OUT)
