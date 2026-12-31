"""Local history: one SQLite file holding every number and filing the agent has seen.

Changes and z-scores are computed here in Python, never by the model.
Each thread gets its own connection, so the run (in worker threads) and the web
pages can use the same file at once. WAL mode lets readers carry on during a write.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel

from app.config import settings
from app.models import Filing, InsiderBuy, Observation, Reference

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    series_id  TEXT NOT NULL,
    date       TEXT NOT NULL,
    value      REAL NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (series_id, date)
);
CREATE TABLE IF NOT EXISTS filings (
    accession TEXT PRIMARY KEY,
    form      TEXT NOT NULL,
    filer     TEXT NOT NULL,
    cik       TEXT NOT NULL,
    filed     TEXT NOT NULL,
    url       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS insider_buys (
    accession TEXT NOT NULL,
    issuer    TEXT NOT NULL,
    ticker    TEXT NOT NULL,
    insider   TEXT NOT NULL,
    role      TEXT NOT NULL,
    date      TEXT NOT NULL,
    shares    REAL NOT NULL,
    price     REAL NOT NULL,
    url       TEXT NOT NULL,
    PRIMARY KEY (accession, date, shares, price)
);
CREATE TABLE IF NOT EXISTS briefs (
    day     TEXT PRIMARY KEY,
    body    TEXT NOT NULL,
    refs    TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS picks (
    day       TEXT NOT NULL,
    series_id TEXT NOT NULL,
    PRIMARY KEY (day, series_id)
);
"""

BUSY_SECONDS = 5  # how long a reader or writer waits for the other before giving up

MIN_HISTORY = 8  # fewer past changes than this and a z-score means nothing
# A change is judged against the changes of the last 400 days, however much history is on
# file. Without this, backfilled decades (2008, 2020) would flatten every z-score.
ZSCORE_DAYS = 400


class Delta(BaseModel):
    """The newest reading of a series against its own history."""

    series_id: str
    date: date
    value: float
    prior: float | None = None
    change: float | None = None
    pct_change: float | None = None
    zscore: float | None = None  # how unusual this change is against earlier changes
    history: int = 0  # readings on file
    source_url: str = ""


class Store:
    def __init__(self, path: str | Path | None = None):
        if path is None:
            Path(settings.data_dir).mkdir(parents=True, exist_ok=True)
            path = Path(settings.data_dir) / "history.sqlite"
        self.path = str(path)
        self._local = threading.local()
        self._open: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self._db.executescript(SCHEMA)

    @property
    def _db(self) -> sqlite3.Connection:
        """This thread's connection, opened on first use."""
        db = getattr(self._local, "db", None)
        if db is None:
            # check_same_thread is off only so close() can reach every connection;
            # each one is still used by the single thread that opened it
            db = sqlite3.connect(self.path, timeout=BUSY_SECONDS, check_same_thread=False)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(f"PRAGMA busy_timeout={BUSY_SECONDS * 1000}")
            self._local.db = db
            with self._lock:
                self._open.append(db)
        return db

    def close(self) -> None:
        with self._lock:
            for db in self._open:
                db.close()
            self._open.clear()
        self._local = threading.local()

    def add_observations(self, observations: list[Observation]) -> int:
        """Insert or revise readings. Returns how many rows are new or changed."""
        before = self._db.total_changes
        self._db.executemany(
            """INSERT INTO observations (series_id, date, value, source_url) VALUES (?, ?, ?, ?)
               ON CONFLICT (series_id, date) DO UPDATE
               SET value = excluded.value, source_url = excluded.source_url
               WHERE value != excluded.value""",
            [(o.series_id, o.date.isoformat(), o.value, o.source_url) for o in observations],
        )
        self._db.commit()
        return self._db.total_changes - before

    def history(self, series_id: str, since: date | None = None) -> list[tuple[date, float]]:
        rows = self._db.execute(
            "SELECT date, value FROM observations WHERE series_id = ? AND date >= ? ORDER BY date",
            (series_id, since.isoformat() if since else ""),
        ).fetchall()
        return [(date.fromisoformat(d), v) for d, v in rows]

    def latest(self) -> dict[str, tuple[str, float]]:
        """Each series' newest (date, value). Compare before and after a run to see what printed."""
        rows = self._db.execute(
            """SELECT o.series_id, o.date, o.value FROM observations o
               JOIN (SELECT series_id, MAX(date) AS d FROM observations GROUP BY series_id) m
               ON o.series_id = m.series_id AND o.date = m.d"""
        ).fetchall()
        return {sid: (day, value) for sid, day, value in rows}

    def count_observations(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]

    def series_ids(self) -> list[str]:
        return [r[0] for r in self._db.execute("SELECT DISTINCT series_id FROM observations ORDER BY 1")]

    def delta(self, series_id: str) -> Delta | None:
        rows = self._db.execute(
            "SELECT date, value, source_url FROM observations WHERE series_id = ? ORDER BY date",
            (series_id,),
        ).fetchall()
        if not rows:
            return None
        values = [r[1] for r in rows]
        day, value, url = rows[-1]
        out = Delta(
            series_id=series_id, date=date.fromisoformat(day), value=value,
            history=len(rows), source_url=url,
        )
        if len(values) < 2:
            return out
        out.prior = values[-2]
        out.change = value - out.prior
        if out.prior != 0:
            out.pct_change = out.change / abs(out.prior) * 100
        since = (out.date - timedelta(days=ZSCORE_DAYS)).isoformat()
        recent = [r[1] for r in rows if r[0] >= since]
        changes = [b - a for a, b in zip(recent, recent[1:])]
        earlier = changes[:-1]
        if len(earlier) >= MIN_HISTORY:
            spread = statistics.pstdev(earlier)
            if spread > 0:
                out.zscore = (changes[-1] - statistics.fmean(earlier)) / spread
        return out

    def deltas(self) -> list[Delta]:
        return [d for s in self.series_ids() if (d := self.delta(s))]

    def add_filings(self, filings: list[Filing]) -> list[Filing]:
        """Store filings and return only the ones not seen before."""
        new: list[Filing] = []
        for f in filings:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO filings VALUES (?, ?, ?, ?, ?, ?)",
                (f.accession, f.form, f.filer, f.cik, f.filed.isoformat(), f.url),
            )
            if cur.rowcount:
                new.append(f)
        self._db.commit()
        return new

    def add_insider_buys(self, buys: list[InsiderBuy]) -> list[InsiderBuy]:
        new: list[InsiderBuy] = []
        for b in buys:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO insider_buys VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (b.accession, b.issuer, b.ticker, b.insider, b.role, b.date.isoformat(),
                 b.shares, b.price, b.url),
            )
            if cur.rowcount:
                new.append(b)
        self._db.commit()
        return new

    def save_brief(self, day: str, body: str, refs: list[Reference]) -> None:
        """Keep a sent brief and its sources. A second run on the same day replaces the first."""
        self._db.execute(
            "INSERT OR REPLACE INTO briefs VALUES (?, ?, ?, ?)",
            (day, body, json.dumps([r.model_dump() for r in refs]),
             datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        self._db.commit()

    def get_brief(self, day: str | None = None) -> tuple[str, str, list[Reference]] | None:
        """(day, body, references) for one day, or for the newest brief when day is None."""
        query = "SELECT day, body, refs FROM briefs "
        row = (
            self._db.execute(query + "WHERE day = ?", (day,)).fetchone()
            if day
            else self._db.execute(query + "ORDER BY day DESC LIMIT 1").fetchone()
        )
        if row is None:
            return None
        return row[0], row[1], [Reference(**r) for r in json.loads(row[2])]

    def brief_days(self) -> list[str]:
        """Every day with a saved brief, newest first."""
        return [r[0] for r in self._db.execute("SELECT day FROM briefs ORDER BY day DESC")]

    def save_picks(self, day: str, series_ids: list[str]) -> None:
        """Which series made the day's brief. A second run on the same day replaces the first."""
        self._db.execute("DELETE FROM picks WHERE day = ?", (day,))
        self._db.executemany(
            "INSERT OR IGNORE INTO picks VALUES (?, ?)", [(day, s) for s in series_ids]
        )
        self._db.commit()

    def picks(self, day: str | None = None, series_id: str | None = None) -> list[tuple[str, str]]:
        """(day, series_id) rows, filtered by either, newest day first."""
        rows = self._db.execute(
            """SELECT day, series_id FROM picks
               WHERE (?1 IS NULL OR day = ?1) AND (?2 IS NULL OR series_id = ?2)
               ORDER BY day DESC, series_id""",
            (day, series_id),
        ).fetchall()
        return [(d, s) for d, s in rows]

    def snapshot(self, dest: str | Path) -> None:
        """A consistent copy of the database, safe to take while it is in use."""
        target = sqlite3.connect(str(dest))
        try:
            self._db.backup(target)
        finally:
            target.close()
