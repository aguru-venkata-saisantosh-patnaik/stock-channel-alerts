"""Daily closes from Yahoo Finance (free, via yfinance), with a local cache.

Close prices are split-adjusted but not dividend-adjusted, which is what a TradingView
chart shows by default. Each market's full history is downloaded once per session; every other run
only fetches the last few days (today's bar holds the live price during the session).
"""
from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

import requests

from . import markets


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

    Each market is judged on its own calendar: a session counts as real when at least 90% of
    that market's tickers have a close for it; a ticker with history before it but no close
    on it is missing that bar.
    """
    out = {}
    by_market: dict[str, list[str]] = {}
    for t in tickers:
        if t in closes.columns:
            by_market.setdefault(markets.market_of(t), []).append(t)
    for cols in by_market.values():
        recent = closes[cols].dropna(how="all").iloc[-n:]
        sessions = recent.index[recent.notna().mean(axis=1) >= 0.9]
        for t in cols:
            first = closes[t].first_valid_index()
            if first is None:
                continue
            k = int(recent.loc[sessions[sessions > first], t].isna().sum())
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


def _read_stamp(path: Path) -> dict[str, str]:
    try:
        stamp = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return stamp if isinstance(stamp, dict) else {}


def load(tickers: list[str], cache_path: Path, sessions: dict[str, str], live: list[str],
         full_period: str = "12y") -> pd.DataFrame:
    """Wide DataFrame: index = date, columns = tickers, values = close.

    sessions   latest session per market. A market's full history is downloaded again on the first
               scan of each session, after the open, because that is when Yahoo has adjusted it for
               splits taking effect that day.
    live       tickers whose market is trading now: their last few days are fetched on every scan.
    """
    stamp_path = cache_path.with_suffix(".day")  # {market: session its full history was downloaded for}
    stamp = _read_stamp(stamp_path) if cache_path.exists() else {}
    cached = pd.read_parquet(cache_path) if stamp else pd.DataFrame()
    full = [t for t in tickers if t not in cached.columns
            or stamp.get(markets.market_of(t)) != sessions[markets.market_of(t)]]
    keep = cached[[t for t in tickers if t not in set(full)]] if stamp else cached
    closes = pd.concat([keep, _download(full, full_period)], axis=1).sort_index() if full else keep

    # Always overlay the last few days: Yahoo sometimes serves a stale copy of the long
    # history for a ticker while the short request is current.
    update = sorted(set(full) | set(live)) or tickers
    closes = _download(update, "5d").combine_first(closes)  # newest values win
    closes = _heal_laggards(closes, update, full_period)

    closes = closes.reindex(columns=sorted(set(closes.columns) | set(tickers)))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    closes.to_parquet(cache_path)
    stamp_path.write_text(json.dumps({**stamp, **{markets.market_of(t): sessions[markets.market_of(t)] for t in tickers}}))
    return closes


def usd_inr(last: float | None) -> float | None:
    """Rupees per dollar; `last` (the last known rate) if Yahoo has none right now."""
    try:
        return float(_download(["INR=X"], "5d", attempts=2)["INR=X"].dropna().iloc[-1])
    except Exception as e:
        print(f"prices: USD/INR unavailable ({type(e).__name__}), using the last rate {last}")
        return last


def gold_inr_per_gram(last: float | None) -> float | None:
    """Indian 24K gold: MCX's 1-gram contract (999 purity, import duty included, GST not); `last` if unavailable."""
    try:
        r = requests.post("https://scanner.tradingview.com/futures/scan", timeout=30,
                          json={"symbols": {"tickers": ["MCX:GOLDPETAL1!"]}, "columns": ["close"]},
                          headers={"accept": "application/json", "user-agent": "sigma-channel-watch/1.0"})
        r.raise_for_status()
        return float(r.json()["data"][0]["d"][0])
    except Exception as e:
        print(f"prices: gold price unavailable ({type(e).__name__}), using the last one {last}")
        return last


def bad_years(series: pd.Series, tv_perf: dict, as_of: dt.date, tolerance: float = 0.20) -> list[int]:
    """Lookbacks (years) over which Yahoo's return disagrees with TradingView's.

    Yahoo sometimes misses a bonus issue or demerger, mostly on Indian stocks: its history then
    shows a crash that never happened, which would look like a buy signal. `as_of` is the day
    `tv_perf` (percent returns) was fetched.
    """
    s = series[series.index <= pd.Timestamp(as_of)]
    out = []
    for years, perf in tv_perf.items():
        past = s[s.index <= pd.Timestamp(as_of) - pd.DateOffset(years=int(years))]
        if past.empty or perf <= -100:
            continue
        ratio = (s.iloc[-1] / past.iloc[-1]) / (1 + perf / 100)
        if max(ratio, 1 / ratio) > 1 + tolerance:
            out.append(int(years))
    return sorted(out)


def fresh_drops(closes: pd.DataFrame, tickers: list[str], since: dt.date, drop: float = 0.20) -> list[str]:
    """Tickers that fell by `drop` or more in one day after `since`: a crash, or a new unadjusted split."""
    out = []
    for t in tickers:
        if t in closes.columns:
            ch = closes[t].dropna().iloc[-10:].pct_change()
            if (ch[ch.index > pd.Timestamp(since)] <= -drop).any():
                out.append(t)
    return out
