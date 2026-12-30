"""Self-checks run after every scan. Results go to signals.json (health bar) and alerts."""
from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

import pandas as pd

from . import channel, prices

RANK = {"ok": 0, "warn": 1, "fail": 2}


def _check(cid: str, label: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": label, "status": status, "detail": detail}


def known_answer(closes: pd.DataFrame, length: int) -> tuple[str, str]:
    """MSFT must still show the video's trade: below -3σ on 2026-03-27, at/above the regression line on 2026-08-03."""
    if "MSFT" not in closes:
        return "fail", "MSFT prices are missing"
    s = closes["MSFT"].dropna()
    out = []
    for day, want in (("2026-03-27", "below"), ("2026-08-03", "above")):
        part = s[s.index <= pd.Timestamp(day)]
        ch = channel.compute(part.values, length)
        if ch is None:
            return "fail", f"not enough MSFT history before {day}"
        ok = ch.z <= -3 if want == "below" else ch.z >= 0
        out.append((ok, f"{day} {ch.z:+.2f}σ"))
    if all(ok for ok, _ in out):
        return "ok", "MSFT reproduces the video's trade (" + ", ".join(t for _, t in out) + ")"
    return "fail", "MSFT no longer matches the video's trade (" + ", ".join(t for _, t in out) + "). Data or math changed"


def gap_check(holes: dict[str, int], h: dict) -> dict:
    """A lone day Yahoo never recorded moves a channel by about 0.03 sigma at most, and no retry can
    bring it back, so it is only listed. Several days in one ticker, or gaps in many, are a warning."""
    label = "Recent price history"
    if not holes:
        return _check("gaps", label, "ok", "every ticker has all of its last 10 sessions")
    worst = sorted(holes.items(), key=lambda x: (-x[1], x[0]))
    names = ", ".join(f"{t} ({k})" for t, k in worst[:8]) + ("…" if len(worst) > 8 else "")
    small = worst[0][1] <= h["gap_ok_bars"] and len(holes) <= h["gap_ok_tickers"]
    return _check(
        "gaps", label, "ok" if small else "warn",
        f"missing bars in the last 10 sessions: {names}; "
        + ("too few to matter for the channels, " if small else "") + "retried on every scan",
    )


def run_checks(cfg, rows, closes, uni, my_tickers, out: Path, now: dt.datetime, states: dict,
               send_failures: list[str], channels: list[str], portfolio_problems: list[str] = ()) -> dict:
    """`states` = markets.states(): the session each market's prices should have reached."""
    h = cfg["health"]
    checks = []
    by_market = {m: [r for r in rows if r["market"] == m] for m in states}

    # 1. freshness: each market's newest bar should be its current/last trading session
    newest = {m: max((r.get("last_date", "") for r in rs), default="") for m, rs in by_market.items()}
    checks.append(_check(
        "fresh", "Price data is fresh",
        "ok" if all(newest[m] >= s["expect"] for m, s in states.items()) else "fail",
        "; ".join(f"{s['name']} newest bar {newest[m] or 'none'}, expected {s['expect']}" for m, s in states.items()),
    ))

    # 2. enough stocks + all of your tickers present
    n_watch = {m: sum(1 for r in rs if r.get("rank")) for m, rs in by_market.items()}
    least = {m: cfg["markets"][m]["min_stocks"] for m in states if "min_stocks" in cfg["markets"][m]}
    have = {r["ticker"] for r in rows if r.get("bars", 0) > 0}
    missing_mine = [t for t in my_tickers if t not in have]
    bad = missing_mine or any(n_watch[m] < k for m, k in least.items())
    checks.append(_check(
        "count", "Enough stocks scanned", "fail" if bad else "ok",
        ", ".join(f"{n_watch[m]} {states[m]['name']} stocks (minimum {k})" for m, k in least.items())
        + (f"; missing your tickers: {', '.join(missing_mine)}" if missing_mine else f"; all {len(my_tickers)} of your tickers present"),
    ))

    # 3. per-ticker price coverage for the session
    behind = {m: [r["ticker"] for r in rs if r.get("last_date", "") < states[m]["expect"]] for m, rs in by_market.items()}
    stale = [t for ts in behind.values() for t in ts]
    pct = max((100 * len(behind[m]) / max(1, len(rs)) for m, rs in by_market.items()), default=0)
    checks.append(_check(
        "prices", "Prices downloaded",
        "ok" if pct == 0 else "warn" if pct <= h["max_missing_pct"] else "fail",
        f"{len(stale)} of {len(rows)} tickers without their latest session's price"
        + (f" ({', '.join(stale[:8])}{'…' if len(stale) > 8 else ''})" if stale else ""),
    ))

    # 3b. holes in the last two weeks (Yahoo sometimes leaves out a few bars for one ticker)
    holes = prices.recent_holes(closes, list(closes.columns))
    checks.append(gap_check(holes, h))

    # 4. channel math sane
    broken = []
    for r in rows:
        for w, v in r.get("windows", {}).items():
            vals = (v.get("z"), v.get("reg"), v.get("sigma"))
            if any(x is None or not math.isfinite(x) for x in vals) or (v.get("sigma") or 0) <= 0:
                broken.append(f"{r['ticker']} {w}y")
    checks.append(_check(
        "math", "Channel math sane", "fail" if broken else "ok",
        f"{len(broken)} broken channel(s): {', '.join(broken[:6])}" if broken else "all channels finite with σ > 0",
    ))

    # 5. known answer from the video
    st, detail = known_answer(closes, cfg["length"])
    checks.append(_check("known", "Known answer still right", st, detail))

    # 6. chart files written
    expected = {r["ticker"] for r in rows if r.get("bars", 0) >= 20}
    files = {p.stem for p in (out / "charts").glob("*.json")}
    lost = sorted(expected - files)
    checks.append(_check(
        "charts", "Charts written", "fail" if lost else "ok",
        f"missing {len(lost)}: {', '.join(lost[:8])}" if lost else f"{len(files)} chart files",
    ))

    # 7. alert channels
    if send_failures:
        checks.append(_check("alerts", "Alert channels", "fail", "; ".join(send_failures)))
    elif not channels:
        checks.append(_check("alerts", "Alert channels", "warn", "no alert channel is configured"))
    else:
        checks.append(_check("alerts", "Alert channels", "ok", "configured: " + ", ".join(channels)))

    # 8. watchlist freshness
    age = max(0.0, (now.timestamp() - uni.get("fetched_at", 0)) / 86400)
    checks.append(_check(
        "universe", "Watchlist fresh",
        "ok" if age <= cfg["universe_max_age_days"] + 1 else "warn" if age <= h["universe_fail_days"] else "fail",
        f"screener list is {age:.1f} days old",
    ))

    # 9. portfolio.yml
    if portfolio_problems:
        checks.append(_check("portfolio", "Portfolio file", "fail", "; ".join(portfolio_problems)))

    worst = max(checks, key=lambda c: RANK[c["status"]])["status"]
    return {"status": worst, "checked_at": now.isoformat(timespec="seconds"), "checks": checks}
