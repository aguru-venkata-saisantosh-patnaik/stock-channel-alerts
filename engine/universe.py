"""Watchlist: US primary listings with market cap >= min_market_cap (TradingView screener, free)."""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

SCAN_URL = "https://scanner.tradingview.com/america/scan"


def yahoo_symbol(tv_name: str) -> str:
    # TradingView uses BRK.A, Yahoo uses BRK-A
    return tv_name.replace(".", "-").replace("/", "-")


def _query(min_market_cap: float) -> dict:
    """The screener request: US primary listings (common/preferred stock, ADRs) above the cap."""
    def expr(left, op, right):
        return {"expression": {"left": left, "operation": op, "right": right}}

    def all_of(*xs):
        return {"operation": {"operator": "and", "operands": list(xs)}}

    return {
        "markets": ["america"],
        "symbols": {},
        "options": {"lang": "en"},
        "columns": ["name", "description", "exchange", "market_cap_basic", "type"],
        "filter": [
            {"left": "market_cap_basic", "operation": "egreater", "right": float(min_market_cap)},
            {"left": "is_primary", "operation": "equal", "right": True},
            {"left": "type", "operation": "in_range", "right": ["stock", "dr"]},
        ],
        # TradingView's own "stocks" scope: common, preferred, depositary receipts; no pre-IPO
        "filter2": {"operator": "and", "operands": [
            {"operation": {"operator": "or", "operands": [
                all_of(expr("type", "equal", "stock"), expr("typespecs", "has", ["common"])),
                all_of(expr("type", "equal", "stock"), expr("typespecs", "has", ["preferred"])),
                all_of(expr("type", "equal", "dr")),
                all_of(expr("type", "equal", "fund"), expr("typespecs", "has_none_of", ["etf", "mutual", "closedend"])),
            ]}},
            expr("typespecs", "has_none_of", ["pre-ipo"]),
        ]},
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc", "nullsFirst": False},
        "range": [0, 2000],
    }


def fetch(min_market_cap: float, top_n: int) -> dict:
    r = requests.post(SCAN_URL, json=_query(min_market_cap), timeout=30,
                      headers={"accept": "application/json", "user-agent": "sigma-channel-watch/1.0"})
    r.raise_for_status()
    data = r.json().get("data") or []
    cols = ["ticker", "name", "description", "exchange", "market_cap_basic", "type"]
    import pandas as pd

    df = pd.DataFrame(([row["s"], *row["d"]] for row in data), columns=cols)
    if df is None or len(df) < 20:
        raise RuntimeError(f"screener returned only {0 if df is None else len(df)} stocks")
    stocks = []
    for rank, row in enumerate(df.itertuples(index=False), start=1):
        stocks.append(
            {
                "ticker": yahoo_symbol(row.name),
                "tv_symbol": row.ticker,  # e.g. NASDAQ:MSFT
                "name": row.description,
                "exchange": row.exchange,
                "market_cap": float(row.market_cap_basic),
                "rank": rank,
                "tier": "top" if rank <= top_n else "other",
            }
        )
    return {"fetched_at": time.time(), "stocks": stocks}


def _names(tickers: list[str], cache_path: Path) -> dict:
    """Display names for your own tickers (yfinance), cached so it runs once per ticker."""
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    missing = [t for t in tickers if t not in cache]
    if missing:
        import yfinance as yf

        for t in missing:
            try:
                info = yf.Ticker(t).get_info()
                cache[t] = {
                    "name": info.get("longName") or info.get("shortName") or t,
                    "kind": info.get("quoteType") or "",
                    "exchange": info.get("exchange") or "",
                }
            except Exception:
                continue  # try again next run
        cache_path.write_text(json.dumps(cache, indent=1))
    return cache


def with_my_tickers(uni: dict, my_tickers: list[str], names_cache: Path) -> list[dict]:
    """The watchlist plus your own tickers, each of yours flagged `mine`."""
    mine = [yahoo_symbol(t.upper()) for t in my_tickers]
    stocks = [dict(s, mine=s["ticker"] in mine) for s in uni["stocks"]]
    have = {s["ticker"] for s in stocks}
    names = _names([t for t in mine if t not in have], names_cache)
    for t in mine:
        if t in have:
            continue
        n = names.get(t, {})
        stocks.append(
            {
                "ticker": t,
                "tv_symbol": t,
                "name": n.get("name", t),
                "exchange": n.get("exchange", ""),
                "kind": n.get("kind", ""),
                "market_cap": None,
                "rank": None,
                "tier": "other",
                "mine": True,
            }
        )
    return stocks


def load_or_refresh(path: Path, min_market_cap: float, top_n: int, max_age_days: float) -> dict:
    if path.exists():
        cached = json.loads(path.read_text())
        if time.time() - cached.get("fetched_at", 0) < max_age_days * 86400:
            return cached
    try:
        fresh = fetch(min_market_cap, top_n)
    except Exception:
        if path.exists():  # screener down: keep the last good list
            return json.loads(path.read_text())
        raise
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fresh, indent=1))
    return fresh
