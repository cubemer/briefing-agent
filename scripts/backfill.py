"""Fill the history store with past readings of every series the brief follows.

    python scripts/backfill.py            # 25 years
    python scripts/backfill.py --years 40

Safe to run again: a reading already on file is left alone, a revised one is updated.
Needs the same settings as the app (EIA_API_KEY, USDA_FAS_API_KEY, DATA_DIR). A source
without its key is skipped and named in the summary.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.memory.store import Store  # noqa: E402
from app.sources.cot import fetch_cot  # noqa: E402
from app.sources.psd import fetch_psd  # noqa: E402
from app.sources.series import fetch_eia, fetch_fred  # noqa: E402

MAX_WEEKS = 5000  # the most rows EIA and the CFTC return in one request


async def backfill(store: Store, years: int = 25) -> dict[str, dict]:
    """Fetch each source's history and store it. Returns a summary per source."""
    weeks = min(years * 53, MAX_WEEKS)
    sources = {
        "FRED": lambda: fetch_fred(days=years * 366),
        "EIA": lambda: fetch_eia(weeks=weeks),
        "COT": lambda: fetch_cot(weeks=weeks),
        "PSD": lambda: fetch_psd(years=years),
    }
    summary: dict[str, dict] = {}
    for name, fetch in sources.items():  # one at a time, as in the daily run
        try:
            series = await fetch()
        except Exception as e:  # request URLs can carry a key: report the type only
            summary[name] = {"series": 0, "readings": 0, "changed": 0, "error": type(e).__name__}
            continue
        readings = [o for obs in series.values() for o in obs]
        changed = await asyncio.to_thread(store.add_observations, readings)
        summary[name] = {
            "series": len(series), "readings": len(readings), "changed": changed,
            "first": min((o.date for o in readings), default=None),
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--years", type=int, default=25)
    args = parser.parse_args()

    store = Store()
    try:
        summary = asyncio.run(backfill(store, args.years))
        total = store.count_observations()
    finally:
        store.close()
    for name, row in summary.items():
        if row.get("error"):
            print(f"{name}: failed ({row['error']})")
        elif not row["series"]:
            print(f"{name}: nothing returned (missing key, or the source is down)")
        else:
            print(f"{name}: {row['series']} series, {row['readings']} readings back to "
                  f"{row['first']}, {row['changed']} new or revised")
    print(f"On file now: {total} readings")
    return 0 if all(r["series"] for r in summary.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
