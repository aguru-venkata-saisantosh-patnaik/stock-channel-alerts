"""Your holdings (portfolio.yml): value, gain, weights, drift from your targets, and what needs a review.

Everything is arithmetic on your own numbers and rules. Values are in rupees at today's USD/INR rate.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from pathlib import Path

import yaml

from . import markets

CURRENCY = {"US": "USD", "IN": "INR", "CRYPTO": "USD", "GOLD": "INR"}
CLASSES = {"US": "US stocks", "IN": "Indian stocks", "CRYPTO": "Crypto", "GOLD": "Gold"}
GOLD = "GOLD-24K"  # physical gold, in grams; not an exchange ticker


def _number(x, name: str, positive: bool = True) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or (x <= 0 if positive else x < 0):
        raise ValueError(f"{name} must be a {'positive ' if positive else ''}number, not {x!r}")
    return float(x)


def _date(x) -> dt.date | None:
    return x if x is None or isinstance(x, dt.date) else dt.date.fromisoformat(str(x))


def _currency(h: dict) -> str:
    own = CURRENCY[_market(markets.normalize(h["ticker"]))]
    c = h.get("buy_currency") or own
    if c not in ("INR", "USD"):
        raise ValueError(f"buy_currency must be INR or USD, not {c!r}")
    return c


def _market(ticker: str) -> str:
    return "GOLD" if ticker == GOLD else markets.market_of(ticker)


def set_entries(pf: dict, usd_inr: float | None) -> None:
    """`entry` = the average buy price in the currency the holding is quoted in (None if unknown)."""
    for h in pf["holdings"]:
        quoted, price = CURRENCY[_market(h["ticker"])], h["buy_price"]
        if price is not None and h["buy_currency"] != quoted:
            price = None if not usd_inr else price / usd_inr if quoted == "USD" else price * usd_inr
        h["entry"] = price


def gold_row(inr_per_gram: float) -> dict:
    """Stands in for a scanned stock: gold coins have a price but no channel."""
    return {"ticker": GOLD, "name": "Gold (24K coins, grams)", "market": "GOLD", "price": round(inr_per_gram, 2),
            "status": "NEUTRAL", "reason": "", "kind": "GOLD"}


def tickers(pf: dict) -> list[str]:
    """Holdings to scan like any stock."""
    return [h["ticker"] for h in pf["holdings"] if h["ticker"] != GOLD]


def _anniversary(started: dt.date, n: int) -> dt.date:
    try:
        return started.replace(year=started.year + n)
    except ValueError:  # 29 February
        return started.replace(year=started.year + n, day=28)


def accrue(balance: float, interest: float, since: dt.date, started: dt.date, rate: float, on: dt.date) -> tuple[float, float]:
    """(balance, interest not yet added) on a date, from their values on `since`.

    Simple interest within a loan year; on each anniversary of `started` the interest joins the balance,
    so 100,000 at 8% is 108,000 after one year and 116,640 after two.
    """
    n = 0
    while _anniversary(started, n + 1) <= since:
        n += 1
    while True:
        begin, end = _anniversary(started, n), _anniversary(started, n + 1)
        until = min(on, end)
        interest += balance * rate * (until - since).days / (end - begin).days
        if on < end:
            return balance, interest
        balance, interest, since, n = balance + interest, 0.0, end, n + 1


def _loan(l: dict) -> dict:
    borrowed, started = _number(l["borrowed"], "borrowed"), _date(l["started"])
    if started is None:
        raise ValueError("started must be a date")
    as_of = _date(l.get("as_of")) or started
    if as_of < started:
        raise ValueError("as_of is before started")
    return {"name": str(l["name"]), "borrowed": borrowed, "started": started, "as_of": as_of,
            "rate_pct": _number(l["rate_pct"], "rate_pct", positive=False),
            "balance": _number(l.get("balance", borrowed), "balance"),
            "interest": _number(l.get("interest", 0), "interest", positive=False)}


def loan_rows(loans: list[dict], today: dt.date) -> list[dict]:
    rows = []
    for l in loans:
        rate = l["rate_pct"] / 100
        balance, interest = accrue(l["balance"], l["interest"], l["as_of"], l["started"], rate, max(today, l["as_of"]))
        n = 1
        while _anniversary(l["started"], n) <= today:
            n += 1
        rows.append({"name": l["name"], "borrowed_inr": round(l["borrowed"], 2), "rate_pct": l["rate_pct"],
                     "interest_inr": round(balance + interest - l["borrowed"], 2), "owed_inr": round(balance + interest, 2),
                     "per_year_inr": round(balance * rate, 2), "year_end": _anniversary(l["started"], n).isoformat()})
    return sorted(rows, key=lambda r: -r["owed_inr"])


def load(path: Path) -> dict:
    """portfolio.yml, checked. A bad line is left out and reported in `problems` instead of stopping the scan."""
    out = {"cash": {}, "gold_money": 0.0, "band": 5.0, "holdings": [], "loans": [], "problems": []}
    try:
        raw = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
        out["cash"] = {c: _number(v, f"cash {c}", positive=False) for c, v in (raw.get("cash") or {}).items()}
        out["gold_money"] = _number(raw.get("gold_money", 0), "gold_money", positive=False)
        out["band"] = _number(raw.get("rebalance_band_pct", 5), "rebalance_band_pct")
        if unknown := set(out["cash"]) - {"INR", "USD"}:
            raise ValueError(f"cash must be in INR or USD, not {', '.join(sorted(unknown))}")
    except (yaml.YAMLError, ValueError, AttributeError) as e:
        return {**out, "cash": {}, "gold_money": 0.0, "problems": [f"portfolio.yml: {e}"]}
    for h in raw.get("holdings") or []:
        try:
            out["holdings"].append({
                "ticker": markets.normalize(h["ticker"]),
                "qty": _number(h["qty"], "qty"),
                "buy_price": None if h.get("buy_price") is None else _number(h["buy_price"], "buy_price"),
                "buy_currency": _currency(h),
                "class": h.get("class"),
                "date": _date(h.get("date")),
                "target_qty": None if h.get("target_qty") is None else _number(h["target_qty"], "target_qty"),
                "target_by": _date(h.get("target_by")),
                "target_pct": None if h.get("target_pct") is None else _number(h["target_pct"], "target_pct", positive=False),
            })
        except KeyError as e:
            out["problems"].append(f"{h}: {e.args[0]} is missing")
        except (ValueError, TypeError) as e:
            out["problems"].append(f"{h}: {e}")
    for l in raw.get("loans") or []:
        try:
            out["loans"].append(_loan(l))
        except KeyError as e:
            out["problems"].append(f"{l}: {e.args[0]} is missing")
        except (ValueError, TypeError) as e:
            out["problems"].append(f"{l}: {e}")
    twice = [t for t, n in Counter(h["ticker"] for h in out["holdings"]).items() if n > 1]
    if twice:  # alerts and weights are per ticker
        out["problems"].append(f"listed more than once, combine into one line: {', '.join(twice)}")
        out["holdings"] = [h for h in out["holdings"] if h["ticker"] not in twice]
    if (total := sum(h["target_pct"] or 0 for h in out["holdings"])) > 100.01:
        out["problems"].append(f"target weights add up to {total:g}%, more than 100%")
    return out


def is_empty(pf: dict) -> bool:
    return not pf["holdings"] and not any(pf["cash"].values()) and not pf["gold_money"]


def take_profit(row: dict, h: dict) -> bool:
    """At or above the regression line and in profit: the strategy never sells at a loss because of price."""
    return (row.get("reg") is not None and row["price"] >= row["reg"] and not row.get("bad_history")
            and h["entry"] is not None and row["price"] > h["entry"])


def review_flags(row: dict, h: dict, today: dt.date, recheck_days: int) -> list[str]:
    """Reasons to look at a holding again, from the strategy's own rules."""
    flags = []
    if take_profit(row, h):
        flags.append("Reached the take-profit line")
    if row.get("bad_history") or row.get("slope_pct_per_year", 1) <= 0:  # a buy line below zero only matters for buying
        flags.append(row["reason"])
    if h["date"] and (days := (today - h["date"]).days) >= recheck_days and days % recheck_days < 7:
        flags.append(f"Fundamental re-check due (held {days} days)")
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
        items.append((h, row, h["qty"] * row["price"] * rate, h["qty"] * h["entry"] * rate if h["entry"] else None))
    cash = sum(v * fx[c] for c, v in pf["cash"].items())
    invested = sum(i[2] for i in items)
    known = [i for i in items if i[3] is not None]  # gain needs a buy price
    cost, gain = sum(i[3] for i in known), sum(i[2] - i[3] for i in known)
    total = invested + cash + pf["gold_money"]
    classes = Counter({"Cash": cash, "Money for gold": pf["gold_money"]})
    rows = []
    for h, row, value, _ in items:
        weight = 100 * value / total
        classes[h["class"] or CLASSES[row["market"]]] += value
        out = {
            "ticker": h["ticker"], "name": row["name"], "market": row["market"], "price": row["price"],
            "qty": h["qty"], "buy_price": h["buy_price"], "buy_currency": h["buy_currency"],
            "date": h["date"].isoformat() if h["date"] else None,
            "value_inr": round(value, 2), "gain_pct": round((row["price"] / h["entry"] - 1) * 100, 2) if h["entry"] else None,
            "weight_pct": round(weight, 2), "target_pct": h["target_pct"], "target_qty": h["target_qty"],
            "target_by": h["target_by"].isoformat() if h["target_by"] else None,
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
    loans = loan_rows(pf["loans"], today)
    owed = sum(l["owed_inr"] for l in loans)
    investing = total - pf["gold_money"] - sum(i[2] for i in items if i[0]["ticker"] == GOLD)
    for l in loans:  # everyone's part of the investments, in proportion to what they are owed
        l["share_inr"] = round(investing * l["owed_inr"] / owed, 2)
        l["to_pay_inr"] = round(l["owed_inr"] - l["share_inr"], 2)
    return {
        "usd_inr": round(usd_inr, 4), "band_pct": pf["band"], "total_inr": round(total, 2), "cash_inr": round(cash, 2),
        "invested_inr": round(invested, 2), "gain_inr": round(gain, 2),
        "gain_pct": round(gain / cost * 100, 2) if cost else None,
        "no_buy_price": [i[0]["ticker"] for i in items if i[3] is None],
        "classes": [{"name": c, "value_inr": round(v, 2), "pct": round(100 * v / total, 2)} for c, v in classes.most_common() if v],
        "loans": loans, "owed_inr": round(owed, 2), "net_inr": round(total - owed, 2),
        "investing_inr": round(investing, 2), "to_pay_inr": round(owed - investing, 2),  # without gold coins and gold money
        "gold_money_inr": round(pf["gold_money"], 2),
        "holdings": rows, "problems": problems,
    }
