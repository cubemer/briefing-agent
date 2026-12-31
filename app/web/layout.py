"""The shared page shell. Index style: off-white page, charcoal grotesk, hairlines, no boxes.

The document never scrolls; #scroll is the only scroller, and nothing is position:fixed.
"""
from __future__ import annotations

from html import escape

CSS = """
:root{--bg:#fdfcfa;--text:#343a40;--active:#000;--inactive:#6f513e;--hairline:rgba(198,190,174,.5);
--pad:16px;--head:56px;--side-l:max(var(--pad),env(safe-area-inset-left));--side-r:max(var(--pad),env(safe-area-inset-right))}
@media (min-width:770px){:root{--pad:29px;--head:80px}}
*{box-sizing:border-box;margin:0;padding:0;border-radius:0}
html{height:100%;overflow:hidden;overscroll-behavior:none;background:var(--bg);-webkit-text-size-adjust:100%}
body{height:100dvh;overflow:hidden;overscroll-behavior:none;display:flex;flex-direction:column;color:var(--text);
font:500 1.03rem/1.35 "Neue Haas Grotesk Display Pro","Helvetica Neue",Helvetica,Arial,sans-serif;letter-spacing:.04em;
-webkit-tap-highlight-color:transparent}
a{color:inherit;text-decoration:none}
a,button,label{touch-action:manipulation}
a:focus-visible,button:focus-visible,input:focus-visible{outline:1px solid var(--text);outline-offset:4px}
header{flex-shrink:0;height:calc(var(--head) + env(safe-area-inset-top));
padding:env(safe-area-inset-top) var(--side-r) 0 var(--side-l);display:flex;align-items:center;
justify-content:space-between;gap:12px}
h1{font-size:28px;font-weight:500;line-height:1;text-transform:uppercase;white-space:nowrap}
.date{text-transform:uppercase;font-size:16px}
nav{flex-shrink:0;display:flex;flex-wrap:wrap;align-items:center;gap:4px 22px;min-height:44px;
padding:0 var(--side-r) 0 var(--side-l);border-bottom:1px solid var(--hairline);text-transform:uppercase;font-size:14px}
nav a,nav button,nav span{display:inline-flex;align-items:center;min-height:44px;color:var(--inactive);
transition:color .25s ease-out}
nav .on{color:var(--active)}
nav .off{color:var(--hairline)}
nav form{margin-left:auto}
button{font:inherit;letter-spacing:inherit;text-transform:inherit;color:inherit;background:none;border:0;cursor:pointer}
#scroll{flex:1;min-height:0;overflow-y:auto;overscroll-behavior:contain;
padding:8px var(--side-r) calc(24px + env(safe-area-inset-bottom)) var(--side-l)}
h2{font-size:inherit;font-weight:500;text-transform:uppercase;padding:28px 0 12px}
p{max-width:62ch;padding:10px 0}
.list{border-top:1px solid var(--hairline)}
.row{display:flex;align-items:baseline;gap:14px;width:100%;min-height:44px;padding:18px 0;
border-bottom:1px solid var(--hairline);color:var(--inactive);transition:color .25s ease-out}
.row em{font-style:italic;font-size:1.3rem;line-height:1.25;min-width:0;overflow-wrap:anywhere}
.row .meta{margin-left:auto;text-align:right;white-space:nowrap}
.row .more{min-width:0;overflow-wrap:anywhere}
div.row{color:var(--text)}
.row.stack{display:block}
.row.stack em{display:block;padding-bottom:6px}
.num{font-size:12px}
.empty{padding:18px 0}
.field{display:block;max-width:420px;padding-top:18px}
.field span{display:block;text-transform:uppercase;font-size:14px;color:var(--inactive)}
.field input{width:100%;min-height:44px;font:inherit;font-size:16px;letter-spacing:.04em;color:var(--active);
background:none;border:0;border-bottom:1px solid var(--text);outline-offset:6px}
.go{display:inline-flex;align-items:center;min-height:44px;margin-top:14px;text-transform:uppercase;color:var(--active)}
.error{color:var(--active);padding:18px 0 0}
@media (max-width:769px){a.row{display:grid;grid-template-columns:auto minmax(0,1fr);column-gap:14px;row-gap:4px}
a.row .meta{grid-column:2;margin-left:0;text-align:left}}
@media (min-width:770px){.date{font-size:18px}}
@media (hover:hover) and (pointer:fine){a.row:hover,nav a:hover,nav button:hover{color:var(--hairline)}}
@media (prefers-reduced-motion:reduce){.row,nav a,nav button,nav span{transition:none}}
"""


def link(label: str, href: str | None, on: bool = False) -> str:
    """A nav entry: a link, or greyed text when there is nowhere to go."""
    if href is None:
        return f'<span class="off">{escape(label)}</span>'
    cls = ' class="on" aria-current="page"' if on else ""
    return f'<a href="{escape(href, quote=True)}"{cls}>{escape(label)}</a>'


SIGN_OUT = '<form method="post" action="/logout"><button type="submit">Sign out</button></form>'


def page(title: str, heading: str, body: str, right: str = "", nav: str = "", keyboard: bool = False) -> str:
    """A complete HTML document. `body` and `nav` are trusted markup; the rest is escaped."""
    viewport = "width=device-width, initial-scale=1, viewport-fit=cover"
    if keyboard:  # a form field: let the layout shrink when the keyboard opens
        viewport += ", interactive-widget=resizes-content"
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="{viewport}">'
        '<meta name="theme-color" content="#fdfcfa"><meta name="robots" content="noindex">'
        f'<title>{escape(title)}</title><link rel="icon" href="data:,">'
        f"<style>{CSS}</style></head><body>"
        f'<header><h1>{escape(heading)}</h1><span class="date">{escape(right)}</span></header>'
        + (f"<nav>{nav}</nav>" if nav else "")
        + f'<main id="scroll">{body}</main></body></html>'
    )
