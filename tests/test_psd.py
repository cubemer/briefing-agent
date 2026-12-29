from datetime import date

import pytest

from app.sources.psd import fetch_psd, link_years, parse_psd


def row(country, attribute, value, year="2026"):
    return {
        "commodityCode": "2222000", "countryCode": country, "marketYear": year,
        "calendarYear": "2026", "month": "12", "attributeId": attribute, "unitId": 8, "value": value,
    }


def test_parse_keeps_world_figures_and_named_country_figures_only():
    rows = [
        row("00", 176, 124059.0),   # world ending stocks: kept
        row("00", 4, 146844.0),     # area harvested: not tracked
        row("CH", 57, 112000.0),    # China imports: kept
        row("CH", 28, 21000.0),     # China production: not tracked
        row("AG", 176, 336.0),      # a country we do not follow
        {"countryCode": "00"},      # malformed
    ]
    out = parse_psd("soybeans", rows)
    assert set(out) == {"PSD:soybeans:world:ending_stocks", "PSD:soybeans:china:imports"}
    day, value, release = out["PSD:soybeans:world:ending_stocks"]
    assert (day, value) == (date(2026, 1, 1), 124059.0)
    assert release == "market year 2026/27, USDA estimate of 2026-12"


def test_link_years_orders_oldest_first_and_sets_prior():
    points = {"PSD:soybeans:world:ending_stocks": [
        (date(2026, 1, 1), 124059.0, "b"), (date(2025, 1, 1), 125110.0, "a"),
    ]}
    obs = link_years(points)["PSD:soybeans:world:ending_stocks"]
    assert [o.value for o in obs] == [125110.0, 124059.0]
    assert obs[0].prior is None
    assert obs[1].change == pytest.approx(-1051.0)


@pytest.mark.asyncio
async def test_psd_without_a_key_makes_no_request():
    assert await fetch_psd(api_key="") == {}
