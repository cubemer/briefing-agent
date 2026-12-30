"""The references page: every source behind one day's brief, in one place.

The brief itself carries no links except the one to this page. Index style:
off-white page, charcoal grotesk, hairlines, no boxes. The document never
scrolls; #scroll is the only scroller.
"""
from __future__ import annotations

from html import escape
from urllib.parse import urlparse

from app.models import Reference

SECTIONS = ("Stories", "Numbers", "Paperwork")

_CSS = """
:root{--bg:#fdfcfa;--text:#343a40;--active:#000;--inactive:#6f513e;--hairline:rgba(198,190,174,.5);
--pad:16px;--head:56px;--side-l:max(var(--pad),env(safe-area-inset-left));--side-r:max(var(--pad),env(safe-area-inset-right))}
@media (min-width:770px){:root{--pad:29px;--head:80px}}
*{box-sizing:border-box;margin:0;padding:0;border-radius:0}
html{height:100%;overflow:hidden;overscroll-behavior:none;background:var(--bg);-webkit-text-size-adjust:100%}
body{height:100dvh;overflow:hidden;overscroll-behavior:none;display:flex;flex-direction:column;color:var(--text);
font:500 1.03rem/1.35 "Neue Haas Grotesk Display Pro","Helvetica Neue",Helvetica,Arial,sans-serif;letter-spacing:.04em;
-webkit-tap-highlight-color:transparent}
a{color:inherit;text-decoration:none}
a:focus-visible{outline:1px solid var(--text);outline-offset:4px}
header{flex-shrink:0;height:calc(var(--head) + env(safe-area-inset-top));
padding:env(safe-area-inset-top) var(--side-r) 0 var(--side-l);display:flex;align-items:center;
justify-content:space-between;gap:12px}
h1{font-size:28px;font-weight:500;line-height:1;text-transform:uppercase;white-space:nowrap}
.date{text-transform:uppercase;font-size:16px}
#scroll{flex:1;min-height:0;overflow-y:auto;overscroll-behavior:contain;
padding:8px var(--side-r) calc(24px + env(safe-area-inset-bottom)) var(--side-l)}
h2{font-size:inherit;font-weight:500;text-transform:uppercase;padding:28px 0 12px}
.list{border-top:1px solid var(--hairline)}
.row{display:flex;align-items:baseline;gap:14px;width:100%;min-height:44px;padding:18px 0;
border-bottom:1px solid var(--hairline);color:var(--inactive);transition:color .25s ease-out}
.row em{font-style:italic;font-size:1.3rem;line-height:1.25;min-width:0;overflow-wrap:anywhere}
.row .meta{margin-left:auto;text-align:right;white-space:nowrap}
.num{font-size:12px}
.empty{padding:18px 0}
@media (max-width:769px){.row{display:grid;grid-template-columns:auto minmax(0,1fr);column-gap:14px;row-gap:4px}
.row .meta{grid-column:2;margin-left:0;text-align:left}}
@media (min-width:770px){.date{font-size:18px}}
@media (hover:hover) and (pointer:fine){.row:hover{color:var(--hairline)}}
@media (prefers-reduced-motion:reduce){.row{transition:none}}
"""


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
    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1, viewport-fit=cover\">"
        "<meta name=\"theme-color\" content=\"#fdfcfa\"><meta name=\"robots\" content=\"noindex\">"
        f"<title>Brief sources, {escape(day)}</title><link rel=\"icon\" href=\"data:,\">"
        f"<style>{_CSS}</style></head><body>"
        f"<header><h1>Sources</h1><span class=\"date\">{escape(day)}</span></header>"
        f"<main id=\"scroll\">{body}</main></body></html>"
    )
