"""Your holdings (portfolio.yml): value, gain, weights, drift from your targets, and what needs a review.

Everything is arithmetic on your own numbers and rules. Values are in rupees at today's USD/INR rate.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from pathlib import Path

import yaml

from . import markets

CURRENCY = {"US": "USD", "IN": "INR", "CRYPTO": "USD"}


def _number(x, name: str, positive: bool = True) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or (x <= 0 if positive else x < 0):
        raise ValueError(f"{name} must be a {'positive ' if positive else ''}number, not {x!r}")
    return float(x)


def _date(x) -> dt.date | None:
    return x if x is None or isinstance(x, dt.date) else dt.date.fromisoformat(str(x))


def load(path: Path) -> dict:
    """portfolio.yml, checked. A bad line is left out and reported in `problems` instead of stopping the scan."""
    out = {"cash": {}, "band": 5.0, "holdings": [], "problems": []}
    try:
        raw = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
        out["cash"] = {c: _number(v, f"cash {c}", positive=False) for c, v in (raw.get("cash") or {}).items()}
        out["band"] = _number(raw.get("rebalance_band_pct", 5), "rebalance_band_pct")
        if unknown := set(out["cash"]) - {"INR", "USD"}:
            raise ValueError(f"cash must be in INR or USD, not {', '.join(sorted(unknown))}")
    except (yaml.YAMLError, ValueError, AttributeError) as e:
        return {**out, "cash": {}, "problems": [f"portfolio.yml: {e}"]}
    for h in raw.get("holdings") or []:
        try:
            out["holdings"].append({
                "ticker": markets.normalize(h["ticker"]),
                "qty": _number(h["qty"], "qty"),
                "entry": _number(h["buy_price"], "buy_price"),
                "date": _date(h.get("date")),
                "target_pct": None if h.get("target_pct") is None else _number(h["target_pct"], "target_pct", positive=False),
            })
        except KeyError as e:
            out["problems"].append(f"{h}: {e.args[0]} is missing")
        except (ValueError, TypeError) as e:
            out["problems"].append(f"{h}: {e}")
    twice = [t for t, n in Counter(h["ticker"] for h in out["holdings"]).items() if n > 1]
    if twice:  # alerts and weights are per ticker
        out["problems"].append(f"listed more than once, combine into one line: {', '.join(twice)}")
        out["holdings"] = [h for h in out["holdings"] if h["ticker"] not in twice]
    if (total := sum(h["target_pct"] or 0 for h in out["holdings"])) > 100.01:
        out["problems"].append(f"target weights add up to {total:g}%, more than 100%")
    return out


def is_empty(pf: dict) -> bool:
    return not pf["holdings"] and not any(pf["cash"].values())


def review_flags(row: dict, h: dict, today: dt.date, recheck_days: int) -> list[str]:
    """Reasons to look at a holding again, from the strategy's own rules."""
    flags = []
    if row.get("reg") is not None and row["price"] >= row["reg"] and not row.get("bad_history"):
        flags.append("Reached the take-profit line")
    if row["status"] == "EXCLUDED":
        flags.append(row["reason"])
    if h["date"] and (days := (today - h["date"]).days) >= recheck_days and days % recheck_days < 7:
        flags.append(f"Fundamental re-check due (held {days} days)")
    if not row.get("rank") and not row.get("mine"):
        flags.append("No longer on the watchlist")
    return flags


def summarize(pf: dict, by_ticker: dict, usd_inr: float, cfg: dict, today: dt.date) -> dict:
    """The Portfolio tab's data. Holdings without a price are left out of the totals and reported."""
    fx = {"INR": 1.0, "USD": usd_inr}
    problems = list(pf["problems"])
    items = []
    for h in pf["holdings"]:
        row = by_ticker.get(h["ticker"])
        if not row or row.get("price") is None:
            problems.append(f"{h['ticker']}: no price found, check the ticker")
            continue
        rate = fx[CURRENCY[row["market"]]]
        items.append((h, row, h["qty"] * row["price"] * rate, h["qty"] * h["entry"] * rate))
    cash = sum(v * fx[c] for c, v in pf["cash"].items())
    invested, cost = sum(i[2] for i in items), sum(i[3] for i in items)
    total = invested + cash
    rows = []
    for h, row, value, _ in items:
        weight = 100 * value / total
        out = {
            "ticker": h["ticker"], "qty": h["qty"], "buy_price": h["entry"],
            "date": h["date"].isoformat() if h["date"] else None,
            "value_inr": round(value, 2), "gain_pct": round((row["price"] / h["entry"] - 1) * 100, 2),
            "weight_pct": round(weight, 2), "target_pct": h["target_pct"],
            "flags": review_flags(row, h, today, cfg["recheck_days"]),
        }
        if h["target_pct"] is not None:
            drift = weight - h["target_pct"]
            out["drift_pct"] = round(drift, 2)
            if abs(drift) >= pf["band"]:
                out["trade_inr"] = round(-drift / 100 * total, 2)  # positive = add, negative = trim
                out["trade_qty"] = round(abs(out["trade_inr"]) / value * h["qty"], 6)
        rows.append(out)
    rows.sort(key=lambda r: -r["value_inr"])
    return {
        "usd_inr": round(usd_inr, 4), "band_pct": pf["band"], "total_inr": round(total, 2), "cash_inr": round(cash, 2),
        "invested_inr": round(invested, 2), "gain_inr": round(invested - cost, 2),
        "gain_pct": round((invested / cost - 1) * 100, 2) if cost else None,
        "holdings": rows, "problems": problems,
    }
