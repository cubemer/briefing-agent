"""CFTC Commitments of Traders, legacy futures-only report.

Background only: the brief may use it for color, never as the basis of a conclusion.
"""
from __future__ import annotations

import logging
from datetime import date

import httpx

from app.models import Observation

logger = logging.getLogger(__name__)

COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
SOURCE_URL = "https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm"

# short name -> CFTC contract market code
MARKETS = {
    "SOYBEANS": "005602",
    "CORN": "002602",
    "WTI_CRUDE": "067651",
    "GOLD": "088691",
    "UST_10Y": "043602",
    "SP500_EMINI": "13874A",
}


def parse_cot(market: str, rows: list[dict]) -> list[Observation]:
    """Net position of large speculators (non-commercial long minus short), oldest first."""
    points: list[tuple[date, float]] = []
    for row in rows:
        try:
            day = date.fromisoformat(row["report_date_as_yyyy_mm_dd"][:10])
            net = float(row["noncomm_positions_long_all"]) - float(row["noncomm_positions_short_all"])
        except (KeyError, TypeError, ValueError):
            continue
        points.append((day, net))
    points.sort()
    return [
        Observation(
            series_id=f"COT:{market}:spec_net",
            date=day,
            value=net,
            prior=points[i - 1][1] if i else None,
            source_url=SOURCE_URL,
        )
        for i, (day, net) in enumerate(points)
    ]


async def fetch_cot(
    markets: dict[str, str] | None = None, weeks: int = 60
) -> dict[str, list[Observation]]:
    out: dict[str, list[Observation]] = {}
    async with httpx.AsyncClient(timeout=30) as client:
        for market, code in (markets or MARKETS).items():
            try:
                r = await client.get(
                    COT_URL,
                    params={
                        "cftc_contract_market_code": code,
                        "$order": "report_date_as_yyyy_mm_dd DESC",
                        "$limit": weeks,
                    },
                )
                r.raise_for_status()
                obs = parse_cot(market, r.json())
            except Exception as e:
                logger.error("COT fetch failed for %s: %s", market, type(e).__name__)
                continue
            if obs:
                out[obs[0].series_id] = obs
    return out
