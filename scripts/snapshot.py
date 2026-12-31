"""Nightly copy of the history database, checked before it is kept.

    python scripts/snapshot.py [--keep 14]

Writes DATA_DIR/snapshots/history-YYYY-MM-DD.sqlite through SQLite's backup API,
opens the copy and runs an integrity check, then removes all but the newest copies.
A copy that fails the check is deleted and the run exits 1.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402
from app.memory.store import Store  # noqa: E402


def snapshot(folder: Path, keep: int = 14, today: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    day = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    final = folder / f"history-{day}.sqlite"
    partial = folder / f".history-{day}.partial"
    partial.unlink(missing_ok=True)

    store = Store()
    try:
        store.snapshot(partial)
    finally:
        store.close()

    copy = sqlite3.connect(partial)
    try:
        copy.execute("PRAGMA journal_mode=DELETE")  # one plain file, safe to copy anywhere
        verdict = copy.execute("PRAGMA integrity_check").fetchone()[0]
        rows = copy.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    finally:
        copy.close()
    if verdict != "ok":
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"snapshot failed its integrity check: {verdict}")

    partial.replace(final)
    for old in sorted(folder.glob("history-*.sqlite"), reverse=True)[keep:]:
        old.unlink()
    print(f"{final.name}: {rows} readings, integrity ok")
    return final


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", type=int, default=14)
    args = parser.parse_args()
    snapshot(Path(settings.data_dir) / "snapshots", args.keep)
