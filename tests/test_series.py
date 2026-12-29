from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.sources.series import fetch_fred, fred_series_ids, parse_fred_csv

CSV = "observation_date,T10Y2Y\n2026-12-22,0.41\n2026-12-23,.\n2026-12-24,0.45\n2026-12-28,0.38\n"


def test_parse_skips_missing_values_and_links_prior():
    obs = parse_fred_csv("T10Y2Y", CSV)
    assert [o.date for o in obs] == [date(2026, 12, 22), date(2026, 12, 24), date(2026, 12, 28)]
    assert obs[0].prior is None and obs[0].change is None
    assert obs[-1].prior == 0.45
    assert obs[-1].change == pytest.approx(-0.07)
    assert obs[-1].source_url == "https://fred.stlouisfed.org/series/T10Y2Y"


def test_pct_change_is_none_when_prior_is_zero():
    obs = parse_fred_csv("X", "observation_date,X\n2026-01-01,0\n2026-01-02,5\n")
    assert obs[1].pct_change is None


def test_parse_empty_or_header_only():
    assert parse_fred_csv("X", "") == []
    assert parse_fred_csv("X", "observation_date,X\n") == []


def test_series_ids_come_from_config_and_leave_out_eia():
    ids = fred_series_ids()
    assert "WALCL" in ids and "IHLIDXUSTPSOFTDEVE" in ids
    assert "WCESTUS1" not in ids
    assert all(i.isupper() for i in ids)


@pytest.mark.asyncio
async def test_fetch_leaves_out_a_series_that_fails():
    good = MagicMock(text=CSV, raise_for_status=MagicMock())
    client = MagicMock()
    client.get = AsyncMock(side_effect=[good, RuntimeError("boom")])
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)

    with patch("app.sources.series.httpx.AsyncClient", return_value=client):
        result = await fetch_fred(["T10Y2Y", "NOPE"])

    assert list(result) == ["T10Y2Y"]
    assert result["T10Y2Y"][-1].value == 0.38
