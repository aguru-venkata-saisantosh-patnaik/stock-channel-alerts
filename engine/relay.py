"""Decides what a long-running scan job does next (GitHub's own schedule is too unreliable).

One GitHub Actions run scans every `interval` minutes for up to a few hours, then starts the
next run itself, so scans keep coming every 10 minutes through the trading day.

    python -m engine.relay            -> prints one of:  scan | wait <seconds> | stop

* scan      the market is open (or just closed): scan now
* wait N    the market is closed but the next session opens within `max_gap_hours`: sleep N s
* stop      the next session is further away (weekend, long holiday): end the relay;
            the cron schedule in the workflow starts a new one before the next session
"""
from __future__ import annotations

import datetime as dt
import sys

import pandas as pd
import yaml

from .run import ROOT, market_info


def next_open(now: dt.datetime) -> dt.datetime | None:
    import pandas_market_calendars as mcal

    sched = mcal.get_calendar("NYSE").schedule(start_date=now.date(), end_date=now.date() + dt.timedelta(days=10))
    later = sched[sched["market_open"] > pd.Timestamp(now)]
    return None if later.empty else later.iloc[0]["market_open"].to_pydatetime()


def plan(cfg: dict, now: dt.datetime) -> tuple[str, int]:
    r = cfg.get("relay", {})
    go, _, _ = market_info(cfg, now)
    if go:
        return "scan", 0
    nxt = next_open(now)
    if nxt is None:
        return "stop", 0
    gap = (nxt - now).total_seconds()
    if gap > r.get("max_gap_hours", 42) * 3600:
        return "stop", 0
    return "wait", int(gap) + 30  # wake just after the open


def main() -> int:
    cfg = yaml.safe_load((ROOT / "config.yml").read_text())
    now = dt.datetime.now(dt.timezone.utc)
    action, secs = plan(cfg, now)
    print(action if action != "wait" else f"wait {secs}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
