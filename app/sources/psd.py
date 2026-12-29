"""USDA Foreign Agricultural Service PSD: world supply and demand by market year.

Each market year carries USDA's latest estimate, revised monthly with WASDE. One
series holds one figure across market years, so the change is this year's
forecast against last year's.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date

import httpx

from app.config import settings
from app.models import Observation

logger = logging.getLogger(__name__)

PSD_URL = "https://api.fas.usda.gov/api/psd/commodity/{code}/{scope}/year/{year}"
PSD_PAGE = "https://apps.fas.usda.gov/psdonline/app/index.html#/app/advQuery"
PSD_CONCURRENCY = 2

COMMODITIES = {"soybeans": "2222000"}
# attribute ID -> name; quantities are in thousand metric tons
ATTRIBUTES = {28: "production", 57: "imports", 88: "exports", 7: "crush", 176: "ending_stocks"}
WORLD = "00"
# (country code, figure) pairs worth a series of their own
COUNTRY_FIGURES = {("CH", "imports"), ("BR", "production"), ("BR", "exports"), ("US", "exports")}
COUNTRY_NAMES = {WORLD: "world", "CH": "china", "BR": "brazil", "US": "us"}
# One small request per place; "country/all" is 60 times the size for the same rows
SCOPES = ["world", *sorted({f"country/{country}" for country, _ in COUNTRY_FIGURES})]


def series_id(commodity: str, country: str, figure: str) -> str:
    return f"PSD:{commodity}:{COUNTRY_NAMES[country]}:{figure}"


def parse_psd(commodity: str, rows: list[dict]) -> dict[str, tuple[date, float, str]]:
    """One market year's rows -> series ID -> (date, value, release label)."""
    out: dict[str, tuple[date, float, str]] = {}
    for row in rows:
        try:
            figure = ATTRIBUTES.get(int(row["attributeId"]))
            country = row["countryCode"]
            year = int(row["marketYear"])
            value = float(row["value"])
            as_of = f"{int(row['calendarYear'])}-{int(row['month']):02d}"
        except (KeyError, TypeError, ValueError):
            continue
        if figure is None or country not in COUNTRY_NAMES:
            continue
        if country != WORLD and (country, figure) not in COUNTRY_FIGURES:
            continue
        release = f"market year {year}/{(year + 1) % 100:02d}, USDA estimate of {as_of}"
        out[series_id(commodity, country, figure)] = (date(year, 1, 1), value, release)
    return out


def link_years(points: dict[str, list[tuple[date, float, str]]]) -> dict[str, list[Observation]]:
    out: dict[str, list[Observation]] = {}
    for sid, rows in points.items():
        rows.sort()
        out[sid] = [
            Observation(
                series_id=sid,
                date=day,
                value=value,
                prior=rows[i - 1][1] if i else None,
                release=release,
                source_url=PSD_PAGE,
            )
            for i, (day, value, release) in enumerate(rows)
        ]
    return out


async def fetch_psd(
    years: int = 11, api_key: str | None = None, latest_year: int | None = None
) -> dict[str, list[Observation]]:
    """Market-year history for each PSD series, oldest first. Returns nothing without a key.

    Years USDA has not published yet come back empty and are left out.
    """
    key = api_key if api_key is not None else settings.usda_fas_api_key
    if not key:
        logger.warning("USDA_FAS_API_KEY is not set; skipping PSD")
        return {}
    last = latest_year if latest_year is not None else date.today().year + 1
    limit = asyncio.Semaphore(PSD_CONCURRENCY)
    points: dict[str, list[tuple[date, float, str]]] = {}

    async with httpx.AsyncClient(timeout=60, headers={"X-Api-Key": key}) as client:

        async def one(commodity: str, scope: str, year: int) -> None:
            url = PSD_URL.format(code=COMMODITIES[commodity], scope=scope, year=year)
            try:
                async with limit:
                    r = await client.get(url)
                r.raise_for_status()
                parsed = parse_psd(commodity, r.json())
            except Exception as e:
                logger.error("PSD fetch failed for %s %s %s: %s", commodity, scope, year, type(e).__name__)
                return
            for sid, point in parsed.items():
                points.setdefault(sid, []).append(point)

        await asyncio.gather(
            *(
                one(commodity, scope, year)
                for commodity in COMMODITIES
                for scope in SCOPES
                for year in range(last - years + 1, last + 1)
            )
        )
    return link_years(points)
