from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app.memory.store import ZSCORE_DAYS, Store
from app.models import Observation
from scripts import backfill as backfill_module
from scripts.backfill import backfill


def _obs(series_id: str, day: date, value: float) -> Observation:
    return Observation(series_id=series_id, date=day, value=value, source_url="https://example.com")


def _fakes(fred, eia=None, cot=None, psd=None):
    return (
        patch.object(backfill_module, "fetch_fred", AsyncMock(return_value=fred)),
        patch.object(backfill_module, "fetch_eia", AsyncMock(return_value=eia or {})),
        patch.object(backfill_module, "fetch_cot", AsyncMock(return_value=cot or {})),
        patch.object(backfill_module, "fetch_psd", AsyncMock(return_value=psd or {})),
    )


@pytest.mark.asyncio
async def test_backfill_twice_gives_the_same_rows_and_asks_for_the_long_window(tmp_path):
    store = Store(tmp_path / "h.sqlite")
    fred = {"WALCL": [_obs("WALCL", date(2001, 1, 3) + timedelta(weeks=i), 100 + i) for i in range(50)]}
    eia = {"WCESTUS1": [_obs("WCESTUS1", date(2026, 12, 18), 420.0)]}
    f, e, c, p = _fakes(fred, eia)
    with f as fetch_fred, e as fetch_eia, c as fetch_cot, p as fetch_psd:
        first = await backfill(store, years=25)
        count = store.count_observations()
        second = await backfill(store, years=25)

    assert count == 51 and store.count_observations() == 51
    assert first["FRED"] == {"series": 1, "readings": 50, "changed": 50, "first": date(2001, 1, 3)}
    assert second["FRED"]["changed"] == 0 and second["EIA"]["changed"] == 0
    assert first["COT"]["series"] == 0
    assert fetch_fred.call_args.kwargs == {"days": 25 * 366}
    assert fetch_eia.call_args.kwargs == {"weeks": 25 * 53}
    assert fetch_cot.call_args.kwargs == {"weeks": 25 * 53}
    assert fetch_psd.call_args.kwargs == {"years": 25}
    store.close()


@pytest.mark.asyncio
async def test_a_failing_source_is_reported_by_type_and_the_rest_still_load(tmp_path):
    store = Store(tmp_path / "h.sqlite")
    f, e, c, p = _fakes({"WALCL": [_obs("WALCL", date(2026, 12, 23), 1.0)]})
    with f, e as fetch_eia, c, p:
        fetch_eia.side_effect = RuntimeError("https://api.example/?api_key=SECRET")
        summary = await backfill(store, years=1)
    assert summary["EIA"]["error"] == "RuntimeError" and "SECRET" not in str(summary)
    assert store.count_observations() == 1
    store.close()


def test_zscore_ignores_history_older_than_the_window(tmp_path):
    """Decades of backfill must not change how unusual today's move looks."""
    latest = date(2026, 12, 23)
    recent = [_obs("X", latest - timedelta(weeks=i), 100 + (20 - i) + (0.5 if i % 2 else 0)) for i in range(20)]
    crisis = [_obs("X", latest - timedelta(days=ZSCORE_DAYS + 30 + 7 * i), 100 + (500 if i % 2 else -500))
              for i in range(40)]

    alone = Store(tmp_path / "a.sqlite")
    alone.add_observations(recent)
    backfilled = Store(tmp_path / "b.sqlite")
    backfilled.add_observations(recent + crisis)

    a, b = alone.delta("X"), backfilled.delta("X")
    assert a.zscore is not None and a.zscore == pytest.approx(b.zscore)
    assert a.change == b.change and b.history == 60
    assert len(backfilled.history("X", since=latest - timedelta(weeks=3))) == 4
    alone.close()
    backfilled.close()


def test_snapshot_is_checked_and_old_copies_are_pruned(tmp_path):
    import sqlite3

    from scripts.snapshot import snapshot

    store = Store()
    store.add_observations([_obs("WALCL", date(2026, 12, 23), 1.0)])
    store.close()
    folder = tmp_path / "snapshots"
    for day in ("2026-12-26", "2026-12-27", "2026-12-28", "2026-12-29"):
        made = snapshot(folder, keep=3, today=day)
    assert sorted(p.name for p in folder.iterdir()) == [
        "history-2026-12-27.sqlite", "history-2026-12-28.sqlite", "history-2026-12-29.sqlite"
    ]
    copy = sqlite3.connect(made)
    assert copy.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
    assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    copy.close()
