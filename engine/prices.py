"""Daily closes from Yahoo Finance (free, via yfinance), with a local cache.

Close prices are split-adjusted but not dividend-adjusted, which is what a TradingView
chart shows by default. The full history is downloaded once per day; every other run
only fetches the last few days (today's bar holds the live price during the session).
"""
from __future__ import annotations

import datetime as dt
import time
from pathlib import Path

import pandas as pd
import yfinance as yf


def _download(tickers: list[str], period: str | None, attempts: int = 3, **span) -> pd.DataFrame:
    last_err: Exception | None = None
    for attempt in range(attempts):
        try:
            raw = yf.download(
                tickers,
                period=period,
                **span,
                interval="1d",
                auto_adjust=False,
                progress=False,
                group_by="ticker",
                threads=True,
            )
            if raw is None or raw.empty:
                raise RuntimeError("Yahoo returned no data")
            if isinstance(raw.columns, pd.MultiIndex):
                closes = raw.xs("Close", axis=1, level=1)
            else:  # single ticker
                closes = raw[["Close"]].rename(columns={"Close": tickers[0]})
            closes.index = pd.to_datetime(closes.index).tz_localize(None).normalize()
            return closes.sort_index()
        except Exception as e:  # rate limit / network
            last_err = e
            if attempt + 1 < attempts:
                time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"price download failed: {last_err}")


def recent_holes(closes: pd.DataFrame, tickers: list[str], n: int = 10) -> dict[str, int]:
    """Bars missing per ticker over the last `n` sessions (only tickers with at least one hole).

    A session counts as real when at least 90% of tickers have a close for it; a ticker
    with history before it but no close on it is missing that bar.
    """
    cols = [t for t in tickers if t in closes.columns]
    if closes.empty or not cols:
        return {}
    recent = closes[cols].iloc[-n:]
    sessions = recent.index[recent.notna().mean(axis=1) >= 0.9]
    out = {}
    for t in cols:
        first = closes[t].first_valid_index()
        if first is None:
            continue
        k = int(closes.loc[[d for d in sessions if d > first], t].isna().sum())
        if k:
            out[t] = k
    return out


def _heal_laggards(closes: pd.DataFrame, tickers: list[str], full_period: str, max_n: int = 25) -> pd.DataFrame:
    """Re-fetch, one by one, tickers with holes in the last ~2 weeks of sessions."""
    if closes.empty:
        return closes

    def holes(t):
        return recent_holes(closes, tickers).get(t, 0)

    lag = list(recent_holes(closes, tickers))
    for t in lag[:max_n]:
        start = (closes.index[-10] - pd.Timedelta(days=7)).date().isoformat()
        end = (closes.index[-1] + pd.Timedelta(days=1)).date().isoformat()
        tries = [("1mo", {}), (None, {"start": start, "end": end}), (full_period, {})]
        for period, span in tries:
            try:
                fresh = _download([t], period, attempts=1, **span)
            except Exception:
                continue
            closes = fresh.reindex(columns=[t]).combine_first(closes)
            if not holes(t):
                break
        print(f"prices: re-fetched {t} on its own ({'fixed' if not holes(t) else f'{holes(t)} bars still missing'})")
    return closes


def load(tickers: list[str], cache_path: Path, full_period: str = "12y") -> pd.DataFrame:
    """Wide DataFrame: index = date, columns = tickers, values = close."""
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    stamp = cache_path.with_suffix(".day")
    cached = None
    if cache_path.exists() and stamp.exists() and stamp.read_text().strip() == today:
        cached = pd.read_parquet(cache_path)

    missing = [t for t in tickers if cached is None or t not in cached.columns]
    if cached is None:
        closes = _download(tickers, full_period)
    else:
        closes = cached
        if missing:
            closes = closes.combine_first(_download(missing, full_period))
    # Always overlay the last few days: Yahoo sometimes serves a stale copy of the long
    # history for a ticker while the short request is current.
    closes = _download(tickers, "5d").combine_first(closes)  # newest values win
    closes = _heal_laggards(closes, tickers, full_period)

    closes = closes.reindex(columns=sorted(set(closes.columns) | set(tickers)))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    closes.to_parquet(cache_path)
    if cached is None:
        stamp.write_text(today)
    return closes
