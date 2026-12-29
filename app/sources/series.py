"""Numeric series. Every figure in the brief starts life as an Observation from here."""
from __future__ import annotations

import asyncio
import csv
import io
import logging
from datetime import date, timedelta

import httpx

from app.channels import load_channels
from app.config import settings
from app.models import Observation

logger = logging.getLogger(__name__)

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
FRED_CONCURRENCY = 4  # FRED stalls on bursts; 15 at once all timed out in the live check

EIA_SERIES_URL = "https://api.eia.gov/v2/seriesid/{}"
# signal name in channels.yaml -> EIA series ID
EIA_SERIES = {
    "WCESTUS1": "PET.WCESTUS1.W",  # US crude stocks excluding SPR, thousand barrels, weekly
    "natgas_storage": "NG.NW2_EPG0_SWO_R48_BCF.W",  # Lower 48 working gas, Bcf, weekly
}

# Upper-case signal names are series IDs. These ones are not published on FRED.
NOT_ON_FRED = {"WCESTUS1"}


def fred_series_ids() -> list[str]:
    return [
        s.name
        for s in load_channels().signals()
        if s.name.isupper() and s.name not in NOT_ON_FRED
    ]


def parse_fred_csv(series_id: str, text: str) -> list[Observation]:
    """Rows of (date, value), oldest first. FRED writes a missing value as '.'; those are skipped."""
    rows: list[tuple[date, float]] = []
    reader = csv.reader(io.StringIO(text))
    next(reader, None)  # header
    for row in reader:
        if len(row) < 2:
            continue
        try:
            rows.append((date.fromisoformat(row[0]), float(row[1])))
        except ValueError:
            continue
    return [
        Observation(
            series_id=series_id,
            date=day,
            value=value,
            prior=rows[i - 1][1] if i else None,
            source_url=f"https://fred.stlouisfed.org/series/{series_id}",
        )
        for i, (day, value) in enumerate(rows)
    ]


async def fetch_fred_series(
    client: httpx.AsyncClient, series_id: str, since: date
) -> list[Observation]:
    r = await client.get(FRED_CSV, params={"id": series_id, "cosd": since.isoformat()})
    r.raise_for_status()
    return parse_fred_csv(series_id, r.text)


async def fetch_fred(
    series_ids: list[str] | None = None, days: int = 400
) -> dict[str, list[Observation]]:
    """History for each series, oldest first. A series that fails is logged and left out."""
    ids = series_ids if series_ids is not None else fred_series_ids()
    since = date.today() - timedelta(days=days)
    limit = asyncio.Semaphore(FRED_CONCURRENCY)

    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:

        async def one(series_id: str) -> tuple[str, list[Observation]]:
            try:
                async with limit:
                    return series_id, await fetch_fred_series(client, series_id, since)
            except Exception as e:
                logger.error("FRED fetch failed for %s: %s", series_id, type(e).__name__)
                return series_id, []

        results = await asyncio.gather(*map(one, ids))
    return {series_id: obs for series_id, obs in results if obs}


def parse_eia(name: str, payload: dict) -> list[Observation]:
    """EIA replies newest first; return oldest first with each prior linked."""
    rows: list[tuple[date, float]] = []
    for row in payload.get("response", {}).get("data", []):
        try:
            rows.append((date.fromisoformat(row["period"]), float(row["value"])))
        except (KeyError, TypeError, ValueError):
            continue
    rows.sort()
    return [
        Observation(
            series_id=name,
            date=day,
            value=value,
            prior=rows[i - 1][1] if i else None,
            source_url=f"https://www.eia.gov/opendata/browser/?seriesid={EIA_SERIES[name]}",
        )
        for i, (day, value) in enumerate(rows)
    ]


async def fetch_eia(
    names: list[str] | None = None, weeks: int = 60, api_key: str | None = None
) -> dict[str, list[Observation]]:
    """Weekly EIA series, oldest first. Returns nothing without a key."""
    key = api_key if api_key is not None else settings.eia_api_key
    if not key:
        logger.warning("EIA_API_KEY is not set; skipping EIA series")
        return {}
    out: dict[str, list[Observation]] = {}
    async with httpx.AsyncClient(timeout=30) as client:
        for name in names if names is not None else list(EIA_SERIES):
            try:
                r = await client.get(
                    EIA_SERIES_URL.format(EIA_SERIES[name]),
                    params={"api_key": key, "length": weeks},
                )
                r.raise_for_status()
                obs = parse_eia(name, r.json())
            except Exception as e:
                # The request URL carries the key, so log the error type only
                logger.error("EIA fetch failed for %s: %s", name, type(e).__name__)
                continue
            if obs:
                out[name] = obs
    return out
