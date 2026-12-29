import sqlite3
from datetime import date, timedelta

import pytest

from app.memory.store import Store
from app.models import Filing, InsiderBuy, Observation


def _obs(values, series="X"):
    start = date(2026, 1, 1)
    return [
        Observation(series_id=series, date=start + timedelta(days=7 * i), value=v)
        for i, v in enumerate(values)
    ]


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "h.sqlite")
    yield s
    s.close()


def test_add_is_idempotent_and_counts_revisions(store):
    assert store.add_observations(_obs([1, 2, 3])) == 3
    assert store.add_observations(_obs([1, 2, 3])) == 0
    assert store.add_observations(_obs([1, 2, 4])) == 1
    assert store.history("X")[-1][1] == 4


def test_delta_with_one_reading_has_no_change(store):
    store.add_observations(_obs([5]))
    d = store.delta("X")
    assert d.value == 5 and d.change is None and d.zscore is None and d.history == 1


def test_delta_unknown_series_is_none(store):
    assert store.delta("NOPE") is None


def test_zscore_needs_enough_history(store):
    store.add_observations(_obs([1, 2, 3, 4]))
    d = store.delta("X")
    assert d.change == 1 and d.pct_change == pytest.approx(100 / 3) and d.zscore is None


def test_zscore_flags_an_unusual_move(store):
    # nine changes alternating +1/-1, then a jump of +10
    values = [10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 21]
    store.add_observations(_obs(values))
    d = store.delta("X")
    assert d.change == 10
    assert d.zscore > 5


def test_flat_history_gives_no_zscore_or_pct_from_zero(store):
    store.add_observations(_obs([0] * 12 + [3]))
    d = store.delta("X")
    assert d.zscore is None and d.pct_change is None and d.change == 3


def test_filings_and_buys_return_only_new(store):
    f = Filing(accession="a-1", form="SCHEDULE 13D", filer="Fund LP", cik="1",
               filed=date(2026, 12, 28), url="https://sec.gov/x")
    assert store.add_filings([f]) == [f]
    assert store.add_filings([f]) == []
    b = InsiderBuy(accession="a-2", issuer="Acme", ticker="ACME", insider="Doe Jane", role="CEO",
                   date=date(2026, 12, 24), shares=1000, price=12.5, url="https://sec.gov/y")
    assert store.add_insider_buys([b, b]) == [b]
    assert b.dollars == 12500


def test_snapshot_is_a_readable_copy(store, tmp_path):
    store.add_observations(_obs([1, 2, 3]))
    store.snapshot(tmp_path / "snap.sqlite")
    copy = sqlite3.connect(tmp_path / "snap.sqlite")
    assert copy.execute("SELECT count(*) FROM observations").fetchone()[0] == 3
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
