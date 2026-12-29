"""Decides what a long-running scan job does next (GitHub's own schedule is too unreliable).

One GitHub Actions run scans every `interval` minutes for up to a few hours, then starts the
next run itself, so scans keep coming every 10 minutes through the trading day of every market (NYSE and NSE).

    python -m engine.relay            -> prints one of:  scan | wait <seconds> | stop

* scan      a market is open (or just closed): scan now
* wait N    every market is closed but the next session opens within `max_gap_hours`: sleep N s
* stop      the next session is further away (weekend, long holiday): end the relay;
            the cron schedule in the workflow starts a new one before the next session
"""
from __future__ import annotations

import datetime as dt
import sys

import yaml

from . import markets
from .run import ROOT


def plan(cfg: dict, now: dt.datetime) -> tuple[str, int]:
    r = cfg.get("relay", {})
    if any(s["scan"] for s in markets.states(cfg, now).values()):
        return "scan", 0
    nxt = markets.next_open(cfg, now)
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
