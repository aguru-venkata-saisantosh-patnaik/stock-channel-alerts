"""Watchlists: each market's primary listings with market cap >= min_market_cap (TradingView screener, free)."""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

from . import markets

PERF_COLUMNS = {1: "Perf.Y", 3: "Perf.3Y", 5: "Perf.5Y", 10: "Perf.10Y"}  # TradingView's own returns
SCAN_URL = "https://scanner.tradingview.com/{screener}/scan"


def _query(screener: str, min_market_cap: float) -> dict:
    """The screener request: primary listings (common/preferred stock, ADRs) above the cap."""
    def expr(left, op, right):
        return {"expression": {"left": left, "operation": op, "right": right}}

    def all_of(*xs):
        return {"operation": {"operator": "and", "operands": list(xs)}}

    return {
        "markets": [screener],
        "symbols": {},
        "options": {"lang": "en"},
        "columns": ["name", "description", "exchange", "market_cap_basic", "type", *PERF_COLUMNS.values()],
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


def _is_trust(market: str, name: str, description: str) -> bool:
    """Indian REITs and infrastructure trusts: units, not stocks, and Yahoo has no data for some."""
    return market == "IN" and (name.endswith(".RR") or "trust" in description.lower().split())


def fetch(market: str, mcfg: dict, top_n: int) -> dict:
    r = requests.post(SCAN_URL.format(screener=mcfg["screener"]), timeout=30,
                      json=_query(mcfg["screener"], mcfg["min_market_cap"]),
                      headers={"accept": "application/json", "user-agent": "sigma-channel-watch/1.0"})
    r.raise_for_status()
    data = r.json().get("data") or []
    cols = ["ticker", "name", "description", "exchange", "market_cap_basic", "type", *(f"perf{y}" for y in PERF_COLUMNS)]
    import pandas as pd

    df = pd.DataFrame(([row["s"], *row["d"]] for row in data), columns=cols)
    if df is None or len(df) < 20:
        raise RuntimeError(f"screener returned only {0 if df is None else len(df)} stocks")
    df = df[[not _is_trust(market, n, d or "") for n, d in zip(df["name"], df["description"])]]
    stocks = []
    for rank, row in enumerate(df.itertuples(index=False), start=1):
        stocks.append(
            {
                "ticker": markets.yahoo_symbol(row.name, row.exchange, market),
                "tv_symbol": row.ticker,  # e.g. NASDAQ:MSFT
                "name": row.description,
                "exchange": row.exchange,
                "market_cap": float(row.market_cap_basic),
                "rank": rank,
                "tier": "top" if rank <= top_n else "other",
                "tv_perf": {str(y): round(v, 2) for y in PERF_COLUMNS if pd.notna(v := getattr(row, f"perf{y}"))},
            }
        )
    return {"fetched_at": time.time(), "min_market_cap": mcfg["min_market_cap"], "stocks": stocks}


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


def with_my_tickers(uni: dict, my_tickers: list[str], names_cache: Path,
                    held: list[str] = ()) -> list[dict]:
    """The watchlists plus your own tickers (flagged `mine`) and your holdings (flagged `held`)."""
    mine = [markets.normalize(t) for t in my_tickers]
    stocks = [dict(s, mine=s["ticker"] in mine) for s in uni["stocks"]]
    have = {s["ticker"] for s in stocks}
    extra = [t for t in dict.fromkeys([*mine, *held]) if t not in have]
    names = _names(extra, names_cache)
    for t in extra:
        n = names.get(t, {})
        stocks.append(
            {
                "ticker": t,
                "tv_symbol": markets.tv_symbol(t),
                "name": n.get("name", t),
                "exchange": n.get("exchange", ""),
                "kind": n.get("kind", ""),
                "market_cap": None,
                "rank": None,
                "tier": "other",
                "mine": t in mine,
            }
        )
    for s in stocks:
        s["held"] = s["ticker"] in held
        s["market"] = markets.market_of(s["ticker"])
    return stocks


def _load_one(path: Path, market: str, mcfg: dict, top_n: int, max_age_days: float) -> dict:
    if path.exists():
        cached = json.loads(path.read_text())
        # a list made for another cap is out of date (lists saved before the cap was recorded are kept)
        same_cap = cached.get("min_market_cap", mcfg["min_market_cap"]) == mcfg["min_market_cap"]
        if same_cap and time.time() - cached.get("fetched_at", 0) < max_age_days * 86400:
            return cached
    try:
        fresh = fetch(market, mcfg, top_n)
    except Exception:
        if path.exists():  # screener down: keep the last good list
            return json.loads(path.read_text())
        raise
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fresh, indent=1))
    return fresh


def cache_file(market: str) -> str:
    return "universe.json" if market == "US" else f"universe_{market.lower()}.json"


def load_or_refresh(out: Path, cfg: dict, refresh: set[str] = frozenset()) -> dict:
    """Every market's watchlist in one list (markets in `refresh` are fetched again now). A market whose screener fails with nothing cached is
    left out, so the others keep running (the health check then reports it)."""
    lists, errors = {}, []
    for market, mcfg in cfg["markets"].items():
        if "screener" not in mcfg:
            continue
        try:
            max_age = 0 if market in refresh else cfg["universe_max_age_days"]
            lists[market] = _load_one(out / cache_file(market), market, mcfg, cfg["top_n"], max_age)
        except Exception as e:
            errors.append(e)
            print(f"universe: {market} watchlist unavailable: {type(e).__name__}: {e}")
    if not lists:
        raise errors[0]
    fetched = {market: u["fetched_at"] for market, u in lists.items()}
    return {"fetched_at": min(fetched.values()), "fetched": fetched, "stocks": [s for u in lists.values() for s in u["stocks"]]}
