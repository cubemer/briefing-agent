"""The references page: every source behind one day's brief, in one place.

The brief itself carries no links except the one to this page.
"""
from __future__ import annotations

from html import escape
from urllib.parse import urlparse

from app.models import Reference
from app.web.layout import SIGN_OUT, link, page

SECTIONS = ("Stories", "Numbers", "Paperwork")


def _host(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _row(n: int, ref: Reference) -> str:
    name = f"<em>{escape(ref.label)}</em>"
    number = f'<span class="num">({n:02d})</span>'
    if urlparse(ref.url).scheme not in ("http", "https"):
        return f'<div class="row">{number}{name}</div>'  # never emit a non-web link
    return (
        f'<a class="row" href="{escape(ref.url, quote=True)}" rel="noopener noreferrer">'
        f'{number}{name}<span class="meta">{escape(_host(ref.url))}</span></a>'
    )


def render_refs(day: str, refs: list[Reference]) -> str:
    """A complete HTML page listing the day's references, grouped by section."""
    parts: list[str] = []
    n = 0
    for section in SECTIONS:
        rows = [r for r in refs if r.section == section]
        if not rows:
            continue
        parts.append(f"<h2>{escape(section)}</h2><div class=\"list\">")
        for ref in rows:
            n += 1
            parts.append(_row(n, ref))
        parts.append("</div>")
    body = "".join(parts) or '<p class="empty">No references were recorded for this brief.</p>'
    nav = link("Brief", f"/brief/{day}") + link("Sources", f"/refs/{day}", on=True) + SIGN_OUT
    return page(f"Brief sources, {day}", "Sources", body, right=day, nav=nav)
