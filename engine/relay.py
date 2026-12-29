"""Decides what a long-running scan job does next (GitHub's own schedule is too unreliable).

One GitHub Actions run scans every `interval` minutes for up to a few hours, then starts the
next run itself, so scans keep coming every 10 minutes through the trading day of every market (NYSE and NSE).

    python -m engine.relay            -> prints one of:  scan | wait <seconds> | stop

* scan      a stock market is open (or just closed): scan now. When none is, 24/7 markets
            (crypto) are still scanned once every `scan_every_minutes`
* wait N    every market is closed but the next session opens within `max_gap_hours`: sleep N s
* stop      (only without a 24/7 market) the next session is further away (weekend, long holiday): end the relay;
            the cron schedule in the workflow starts a new one before the next session
"""
from __future__ import annotations

import datetime as dt
import sys

import yaml

from . import markets
from .run import ROOT


SCAN_SLOT = 600  # seconds: the workflow's INTERVAL_MINUTES


def plan(cfg: dict, now: dt.datetime) -> tuple[str, int]:
    r = cfg.get("relay", {})
    nonstop = [m for m in cfg["markets"].values() if markets.always_open(m)]
    states = markets.states(cfg, now)
    if any(s["scan"] for code, s in states.items() if cfg["markets"][code] not in nonstop):
        return "scan", 0
    nxt = markets.next_open(cfg, now)
    if nonstop:
        every = min(m["scan_every_minutes"] for m in nonstop) * 60
        into = (now.hour * 3600 + now.minute * 60 + now.second) % every
        if into < SCAN_SLOT:  # the loop looks again after 10 minutes, so each slot is scanned once
            return "scan", 0
        gap = int((nxt - now).total_seconds()) + 30 if nxt else every
        return "wait", min(every - into + 5, gap)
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
