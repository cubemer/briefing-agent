"""Numbers and filings for the brief.

Everything here is fetched, stored and compared in Python. The model is handed the
finished lines and may quote them; it never produces a figure of its own.
"""
from __future__ import annotations

import logging
from datetime import date

from pydantic import BaseModel

from app.channels import EVIDENCE_LABEL, load_channels
from app.memory.store import Delta, Store
from app.models import Filing, InsiderBuy, Observation
from app.sources.cot import fetch_cot
from app.sources.edgar import FORM_13D, FORM_D, fetch_current, fetch_form4_buys
from app.sources.psd import fetch_psd
from app.sources.series import fetch_eia, fetch_fred

logger = logging.getLogger(__name__)

MAX_FIGURES = 6        # number lines in one brief
MAX_FILINGS = 5        # Schedule 13D lines in one brief
MAX_INSIDER_LINES = 3
MIN_INSIDER_DOLLARS = 100_000  # smaller open-market buys are left out as noise

# series ID -> (plain name, unit, what one step back means)
SERIES = {
    "WALCL": ("Fed balance sheet", "$ millions", "prior week"),
    "RRPONTSYD": ("Fed overnight reverse repo", "$ billions", "prior day"),
    "WTREGEN": ("Treasury cash balance at the Fed", "$ millions", "prior week"),
    "T10Y2Y": ("10-year minus 2-year Treasury yield", "percentage points", "prior day"),
    "BAMLH0A0HYM2": ("High yield bond spread", "percent", "prior day"),
    "DTWEXBGS": ("Broad dollar index", "index", "prior day"),
    "DCOILWTICO": ("WTI crude oil", "$ per barrel", "prior day"),
    "ICSA": ("Initial jobless claims", "claims", "prior week"),
    "CPIAUCSL": ("Consumer price index", "index", "prior month"),
    "UNRATE": ("Unemployment rate (U-3)", "percent", "prior month"),
    "U6RATE": ("Underemployment rate (U-6)", "percent", "prior month"),
    "IHLIDXUSTPSOFTDEVE": ("Indeed software job postings", "index, Feb 2020 = 100", "prior day"),
    "IHLIDXUSTPCONS": ("Indeed construction job postings", "index, Feb 2020 = 100", "prior day"),
    "IHLIDXUSTPELECENGI": ("Indeed electrical engineering job postings", "index, Feb 2020 = 100", "prior day"),
    "IHLIDXUSTPDRIV": ("Indeed driving job postings", "index, Feb 2020 = 100", "prior day"),
    "WCESTUS1": ("US crude oil stocks", "thousand barrels", "prior week"),
    "natgas_storage": ("US natural gas in storage", "billion cubic feet", "prior week"),
}
COT_UNIT = ("contracts", "prior week")
PSD_UNIT = ("thousand metric tons", "prior market year")


class Figure(BaseModel):
    """One series' newest reading, ready to print."""

    series_id: str
    label: str
    unit: str
    period: str
    channel: str = ""
    trust: str = ""     # the signal's typical delay and grade, from channels.yaml
    evidence: str = ""  # the grade alone, printed beside the reading's real age
    background: bool = False  # may add color, never carries a conclusion
    is_new: bool = False      # printed or was revised since the last run
    date: date
    value: float
    change: float | None = None
    pct_change: float | None = None
    zscore: float | None = None
    release: str | None = None
    source_url: str = ""


class Collected(BaseModel):
    figures: list[Figure] = []
    filing_lines: list[str] = []
    errors: list[str] = []


def describe(series_id: str) -> tuple[str, str, str, str] | None:
    """(label, unit, period, signal name in channels.yaml), or None for a series we cannot name."""
    if series_id in SERIES:
        return (*SERIES[series_id], series_id)
    parts = series_id.split(":")
    if parts[0] == "COT" and len(parts) == 3:
        market = parts[1].replace("_", " ").title()
        return (f"Large speculators' net position, {market} futures", *COT_UNIT, "cot")
    if parts[0] == "PSD" and len(parts) == 4:
        _, commodity, country, figure = parts
        place = {"us": "US", "world": "World"}.get(country, country.title())
        return (f"{place} {commodity[:-1]} {figure.replace('_', ' ')}", *PSD_UNIT, "psd")
    return None


def build_figure(delta: Delta, is_new: bool, release: str | None = None) -> Figure | None:
    known = describe(delta.series_id)
    if known is None:
        return None
    label, unit, period, signal_name = known
    signal = load_channels().signal(signal_name)
    return Figure(
        series_id=delta.series_id, label=label, unit=unit, period=period,
        channel=signal.channel if signal else "",
        trust=signal.trust() if signal else "",
        evidence=EVIDENCE_LABEL[signal.evidence] if signal else "",
        background=signal_name == "cot",
        is_new=is_new, date=delta.date, value=delta.value, change=delta.change,
        pct_change=delta.pct_change, zscore=delta.zscore, release=release,
        source_url=delta.source_url,
    )


def pick_figures(figures: list[Figure], limit: int = MAX_FIGURES) -> list[Figure]:
    """New readings only, most unusual first. Background series are never picked."""
    fresh = [f for f in figures if f.is_new and not f.background]
    fresh.sort(key=lambda f: abs(f.zscore) if f.zscore is not None else -1.0, reverse=True)
    return fresh[:limit]


def _num(x: float, signed: bool = False) -> str:
    spec = ",.0f" if abs(x) >= 1000 else ",.2f"
    return format(x, ("+" if signed else "") + spec)


def age(day: date, today: date | None = None) -> str:
    """How old a reading or filing really is, counted from its own date."""
    days = ((today or date.today()) - day).days
    if days <= 0:
        return "today"
    return "1 day old" if days == 1 else f"{days} days old"


def _tag(when: str, evidence: str) -> str:
    return f"[{when}; {evidence}]" if evidence else f"[{when}]"


def figure_line(f: Figure, link: bool = True, today: date | None = None) -> str:
    text = f"• {f.label} ({f.series_id}): {_num(f.value)} {f.unit}"
    if f.change is not None:
        text += f", {_num(f.change, signed=True)} vs {f.period}"
    if f.zscore is not None:
        text += f", z {f.zscore:+.1f}"
    # A release label (a market year, say) already says what period the figure covers
    when = f.release or f"reading of {f.date.isoformat()}, {age(f.date, today)}"
    text += " " + _tag(when, f.evidence)
    return f"{text} → {f.source_url}" if link and f.source_url else text


def filing_lines(
    filings_13d: list[Filing], buys: list[InsiderBuy], today: date | None = None
) -> list[str]:
    """Lines for new Schedule 13D filings and insider buying, naming companies only."""
    config = load_channels()
    lines: list[str] = []
    signal = config.signal("sc_13d")
    grade = EVIDENCE_LABEL[signal.evidence] if signal else ""
    for f in filings_13d[:MAX_FILINGS]:
        when = f"filed {f.filed.isoformat()}, {age(f.filed, today)}"
        lines.append(f"• Schedule 13D on {f.filer} {_tag(when, grade)} → {f.url}")
    by_issuer: dict[tuple[str, str], list[InsiderBuy]] = {}
    for b in buys:
        by_issuer.setdefault((b.ticker, b.issuer), []).append(b)
    totals = sorted(
        ((sum(b.dollars for b in group), key, group) for key, group in by_issuer.items()),
        key=lambda item: item[0], reverse=True,
    )
    signal = config.signal("form_4")
    grade = EVIDENCE_LABEL[signal.evidence] if signal else ""
    for dollars, (ticker, issuer), group in totals[:MAX_INSIDER_LINES]:
        if dollars < MIN_INSIDER_DOLLARS:
            break
        insiders = len({b.insider for b in group})
        who = "1 insider" if insiders == 1 else f"{insiders} insiders"
        latest = max(b.date for b in group)
        when = f"latest buy {latest.isoformat()}, {age(latest, today)}"
        lines.append(
            f"• Insider buying at {issuer} ({ticker}): {who} bought ${dollars:,.0f} "
            f"on the open market {_tag(when, grade)} → {group[0].url}"
        )
    return lines


async def collect_figures(store: Store | None = None) -> Collected:
    """Fetch every number and filing source, store the results, and say what is new."""
    errors: list[str] = []

    async def safe(name: str, coro, empty):
        try:
            return await coro
        except Exception as e:
            logger.error("%s failed: %s", name, type(e).__name__)
            errors.append(f"{name} error: {type(e).__name__}")
            return empty

    # One source at a time: run together they starved the 256 MB Fly machine
    # (first live run, 2026-12-29: minutes of connect timeouts, health check failing).
    fred = await safe("FRED", fetch_fred(), {})
    eia = await safe("EIA", fetch_eia(), {})
    cot = await safe("COT", fetch_cot(), {})
    psd = await safe("PSD", fetch_psd(), {})
    new_13d = await safe("Schedule 13D", fetch_current(FORM_13D), [])
    form_d = await safe("Form D", fetch_current(FORM_D), [])
    buys = await safe("Form 4", fetch_form4_buys(), [])
    series: dict[str, list[Observation]] = {**fred, **eia, **cot, **psd}

    own_store = store is None
    store = store or Store()
    try:
        before = store.latest()
        store.add_observations([o for obs in series.values() for o in obs])
        after = store.latest()
        figures = []
        for sid, obs in series.items():
            delta = store.delta(sid)
            if delta is None:
                continue
            figure = build_figure(delta, is_new=before.get(sid) != after.get(sid), release=obs[-1].release)
            if figure:
                figures.append(figure)
        fresh_13d = store.add_filings(new_13d)
        store.add_filings(form_d)  # kept on file; not printed yet
        fresh_buys = store.add_insider_buys(buys)
    finally:
        if own_store:
            store.close()
    return Collected(
        figures=figures, filing_lines=filing_lines(fresh_13d, fresh_buys), errors=errors
    )
