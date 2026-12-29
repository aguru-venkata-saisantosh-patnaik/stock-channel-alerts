"""The stock markets being scanned (config.yml `markets`), their trading hours and ticker formats."""
from __future__ import annotations

import datetime as dt

import pandas as pd

INDIA_SUFFIXES = (".NS", ".BO")  # Yahoo's suffixes for NSE and BSE listings


def market_of(ticker: str) -> str:
    t = ticker.upper()
    return "IN" if t.endswith(INDIA_SUFFIXES) else "CRYPTO" if t.endswith("-USD") else "US"


def normalize(ticker: str) -> str:
    """A ticker as typed in config.yml or HOLDINGS_JSON -> Yahoo symbol (BRK.B -> BRK-B, RELIANCE.NS stays)."""
    t = str(ticker).strip().upper()
    return t if t.endswith(INDIA_SUFFIXES) else t.replace(".", "-").replace("/", "-")


def yahoo_symbol(tv_name: str, exchange: str, market: str) -> str:
    """TradingView screener name -> Yahoo symbol."""
    if market == "IN":  # BAJAJ_AUTO -> BAJAJ-AUTO.NS; REITs carry a .RR series code
        return tv_name.removesuffix(".RR").replace("_", "-") + (".BO" if exchange == "BSE" else ".NS")
    return normalize(tv_name)


def tv_symbol(ticker: str) -> str:
    """Yahoo symbol -> TradingView symbol, for tickers that did not come from the screener."""
    if market_of(ticker) == "IN":
        base, suffix = ticker.rsplit(".", 1)
        return ("BSE:" if suffix == "BO" else "NSE:") + base.replace("-", "_")
    if market_of(ticker) == "CRYPTO":
        return "BITSTAMP:" + ticker.replace("-", "")
    return ticker


def always_open(mcfg: dict) -> bool:
    return mcfg["calendar"] == "24/7"


def _schedule(calendar: str, start: dt.date, end: dt.date) -> pd.DataFrame:
    import pandas_market_calendars as mcal

    return mcal.get_calendar(calendar).schedule(start_date=start, end_date=end)


def state(mcfg: dict, post_close_minutes: float, now: dt.datetime) -> dict:
    """One market right now.

    scan      scan it now? (while it is open and shortly after the close)
    status    open | just closed | closed
    session   date of the latest session that has started
    expect    the session prices should have reached: `session`, or the one before it during the
              first `open_grace_minutes`, because Yahoo can take a while to show the day's first bar
    """
    grace = dt.timedelta(minutes=mcfg.get("open_grace_minutes", 0))
    if always_open(mcfg):  # a session is one UTC day
        return {"scan": True, "status": "open", "session": now.date().isoformat(), "expect": (now - grace).date().isoformat()}
    sched = _schedule(mcfg["calendar"], now.date() - dt.timedelta(days=15), now.date())
    sched = sched[sched["market_open"] <= pd.Timestamp(now)]
    if sched.empty:
        return {"scan": False, "status": "closed", "session": "", "expect": ""}
    days = [d.date().isoformat() for d in sched.index]
    o, c = sched.iloc[-1]["market_open"].to_pydatetime(), sched.iloc[-1]["market_close"].to_pydatetime()
    status = "open" if now <= c else "just closed" if now <= c + dt.timedelta(minutes=post_close_minutes) else "closed"
    early = now < o + grace
    return {"scan": status != "closed", "status": status, "session": days[-1],
            "expect": days[-2] if early and len(days) > 1 else days[-1]}


def states(cfg: dict, now: dt.datetime) -> dict[str, dict]:
    return {code: {"name": m["name"], **state(m, cfg["post_close_minutes"], now)} for code, m in cfg["markets"].items()}


def next_open(cfg: dict, now: dt.datetime) -> dt.datetime | None:
    """The earliest upcoming open across the markets that close."""
    opens = []
    for m in cfg["markets"].values():
        if always_open(m):
            continue
        sched = _schedule(m["calendar"], now.date(), now.date() + dt.timedelta(days=10))
        opens += [ts.to_pydatetime() for ts in sched["market_open"] if ts > pd.Timestamp(now)][:1]
    return min(opens, default=None)
