"""Offline checks of the channel math, rules, alert dedupe and health checks.  Run:  python -m tests.test_engine"""
import copy
import datetime as dt
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import yaml

from engine import channel, health, markets, portfolio, prices, relay, rules, run, universe
from engine.run import ROOT

CFG = yaml.safe_load((ROOT / "config.yml").read_text())
L = CFG["length"]
TODAY = dt.date(2026, 11, 20)


def series(last_z: float, n=L, slope=0.05, noise=5.0, seed=1, window=None):
    """n closes on a noisy trend, with the last close placed at `last_z` sigma of the `window` channel."""
    rng = np.random.default_rng(seed)
    x = np.arange(n)
    y = 100 + slope * x + rng.normal(0, noise, n)
    w = window or min(n, L)
    ch = channel.compute(y, w)
    y[-1] = ch.reg + last_z * ch.sigma
    return y


def stock(t="TEST", tier="other", mine=False):
    return {"ticker": t, "market": markets.market_of(t), "tv_symbol": f"NASDAQ:{t}", "name": t, "exchange": "NASDAQ",
            "market_cap": 1e11, "rank": 1 if tier == "top" else 50, "tier": tier, "mine": mine}


def cls(s, y):
    return rules.classify(s, y, CFG)


def test_channel_matches_numpy():
    y = series(-2.0)
    ch = channel.compute(y, L)
    b, a = np.polyfit(np.arange(L), y[-L:], 1)
    fit = a + b * np.arange(L)
    z = (y[-1] - fit[-1]) / np.std(y[-L:] - fit)
    assert abs(ch.reg - fit[-1]) < 1e-6 and abs(ch.z - z) < 1e-9


def test_main_window_rules():
    assert cls(stock(), np.ones(100))["status"] == "EXCLUDED"
    assert cls(stock(), series(-4.5))["status"] == "BUY"
    assert cls(stock(), series(-3.7))["status"] == "NEAR"
    assert cls(stock(), series(-3.2))["status"] == "NEUTRAL"
    assert cls(stock(tier="top"), series(-3.2))["status"] == "BUY"
    down = cls(stock(), series(-4.5, slope=-0.01))
    assert down["status"] == "EXCLUDED" and "flat" in down["reason"]
    neg = cls(stock(), series(-1, slope=0.002, noise=40))
    assert neg["status"] == "EXCLUDED" and "below zero" in neg["reason"], neg


def test_short_history_fallback():
    # 6 years of data: a watchlist stock is excluded, your ticker falls back to the 5y window
    y = series(-1.0, n=6 * 252, window=5 * 252)
    w = cls(stock(), y)
    assert w["status"] == "EXCLUDED" and w["main_window"] is None and not w["alerts_on"]
    assert set(w["windows"]) == {"5", "3", "1"}  # shorter windows still computed for viewing
    m = cls(stock(mine=True), y)
    assert m["main_window"] == "5" and m["short_channel"] and m["alerts_on"]
    assert m["buy_levels"] == [-3.0, -4.0]
    tiny = cls(stock(mine=True), series(0, n=100, window=100))
    assert tiny["main_window"] is None and "1 year" in tiny["reason"]


def test_any_window_two_levels_and_rearm():
    s = stock("MINE", mine=True)
    deep = cls(s, series(-4.5))  # -4.5σ on the 10y window
    ev, st = run.find_events(CFG, [deep], {"MINE": deep}, [], {}, TODAY)
    assert len(ev) == 1 and ev[0]["kind"] == "BUY"
    keys = {(h["window"], h["level"]) for h in ev[0]["hits"]}
    assert ("10", -3.0) in keys and ("10", -4.0) in keys  # both levels on the 10y window
    ev, st = run.find_events(CFG, [deep], {"MINE": deep}, [], st, TODAY)
    assert ev == []  # no repeat while still in the zone
    mid = copy.deepcopy(deep)
    mid["windows"]["10"]["z"] = -3.6  # above -4 but not by 0.5σ: -4 stays latched
    ev, st = run.find_events(CFG, [mid], {"MINE": mid}, [], st, TODAY)
    assert ev == [] and "MINE|10|-4" in st["hits"]
    up = copy.deepcopy(deep)
    up["windows"]["10"]["z"] = -3.4  # 0.6σ above -4: re-armed; still below -3: stays latched
    ev, st = run.find_events(CFG, [up], {"MINE": up}, [], st, TODAY)
    assert "MINE|10|-4" not in st["hits"] and "MINE|10|-3" in st["hits"]
    ev, st = run.find_events(CFG, [deep], {"MINE": deep}, [], st, TODAY)
    assert [(h["window"], h["level"]) for h in ev[0]["hits"]] == [("10", -4.0)]


def test_excluded_window_never_alerts():
    r = cls(stock(), series(-4.5, slope=-0.01))  # downward channel
    ev, _ = run.find_events(CFG, [r], {"TEST": r}, [], {}, TODAY)
    assert all(h["window"] != "10" for e in ev for h in e["hits"])


def test_take_profit_and_recheck():
    hold = [{"ticker": "AAA", "entry": float(series(0.1)[-1]) * 0.8, "date": dt.date(2026, 7, 1)}]
    at_reg = cls(stock("AAA"), series(0.1))
    ev, st = run.find_events(CFG, [at_reg], {"AAA": at_reg}, hold, {}, TODAY)
    assert sorted(e["kind"] for e in ev) == ["RECHECK", "TAKE_PROFIT"]
    ev, st = run.find_events(CFG, [at_reg], {"AAA": at_reg}, hold, st, TODAY)
    assert ev == []
    loss = [{**hold[0], "entry": at_reg["price"] * 1.1, "date": None}]  # above the line but below cost: no alert
    assert run.find_events(CFG, [at_reg], {"AAA": at_reg}, loss, {}, TODAY)[0] == []
    msgs = run.compose([{"kind": "TAKE_PROFIT", "row": at_reg, "holding": hold[0]}], "https://x")
    assert "TAKE PROFIT AAA" in msgs["short"]


# ---------------------------------------------------------------- health
def _health_fixture(tmp: Path, *, stale=False, nan=False, few=False, lose_chart=False, stale_india=False):
    days = pd.bdate_range(end="2026-11-20", periods=L + 10)
    msft = pd.Series(series(-1.0, n=L + 10), index=days)
    rows = []
    n = 150 if few else 220
    for i in range(n):
        y = series(-1.0, seed=i)
        r = cls(stock(f"T{i}"), y)
        r["last_date"] = "2026-11-17" if stale else "2026-11-20"
        rows.append(r)
    for i in range(320):
        r = cls(stock(f"I{i}.NS"), series(-1.0, seed=i))
        r["last_date"] = "2026-11-19" if stale_india else "2026-11-20"
        rows.append(r)
    for t in CFG["my_tickers"]:
        r = cls(stock(t, mine=True), series(-1.0))
        r["last_date"] = "2026-11-17" if stale else "2026-11-20"
        r["rank"] = None
        rows.append(r)
    if nan:
        rows[0]["windows"]["10"]["z"] = float("nan")
    (tmp / "charts").mkdir(exist_ok=True)
    for r in rows[1:] if lose_chart else rows:
        (tmp / "charts" / f"{r['ticker']}.json").write_text("{}")
    return rows, pd.DataFrame({"MSFT": msft})


def _checks(tmp, **kw):
    rows, closes = _health_fixture(tmp, **kw)
    now = dt.datetime(2026, 11, 20, 20, tzinfo=dt.timezone.utc)
    hl = health.run_checks(CFG, rows, closes, {"fetched_at": now.timestamp()}, CFG["my_tickers"],
                           tmp, now, markets.states(CFG, now), [], ["telegram"])
    return {c["id"]: c["status"] for c in hl["checks"]}


def test_health_checks():
    with tempfile.TemporaryDirectory() as d:
        clean = _checks(Path(d))
        # synthetic MSFT cannot reproduce the video's trade, so "known" fails on fake data by design
        assert all(v == "ok" for k, v in clean.items() if k != "known"), clean
    with tempfile.TemporaryDirectory() as d:
        st = _checks(Path(d), stale=True)
        assert st["fresh"] == "fail" and st["prices"] == "fail"
    with tempfile.TemporaryDirectory() as d:
        assert _checks(Path(d), stale_india=True)["fresh"] == "fail"  # current US prices do not hide it
    with tempfile.TemporaryDirectory() as d:
        assert _checks(Path(d), nan=True)["math"] == "fail"
    with tempfile.TemporaryDirectory() as d:
        assert _checks(Path(d), few=True)["count"] == "fail"
    with tempfile.TemporaryDirectory() as d:
        assert _checks(Path(d), lose_chart=True)["charts"] == "fail"


def test_portfolio():
    def load(text):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "p.yml").write_text(text)
            return portfolio.load(Path(d) / "p.yml")

    pf = load("""
cash: {INR: 10000, USD: 100}
rebalance_band_pct: 5
holdings:
  - {ticker: reliance.ns, qty: 10, buy_price: 800, date: 2026-08-20, target_pct: 10}
  - {ticker: MSFT, qty: 2, buy_price: 300, target_pct: 60}
  - {ticker: BTC-USD, qty: 0.001, buy_price: 5000000, buy_currency: INR}
  - {ticker: GOLD-24K, qty: 2, target_qty: 5, target_by: 2027-12-31}
  - {ticker: OLD, qty: -1, buy_price: 5}
  - {ticker: NOPRICE, qty: 1, buy_price: 5}
""")
    assert [h["ticker"] for h in pf["holdings"]] == ["RELIANCE.NS", "MSFT", "BTC-USD", "GOLD-24K", "NOPRICE"]
    assert portfolio.tickers(pf) == ["RELIANCE.NS", "MSFT", "BTC-USD", "NOPRICE"]  # gold is not scanned
    assert len(pf["problems"]) == 1 and "qty" in pf["problems"][0]
    row = lambda t, price, **k: {"ticker": t, "market": markets.market_of(t), "price": price, "reg": 2000.0,
                                 "status": "NEUTRAL", "reason": "", "rank": 1, "name": t, **k}
    by = {"RELIANCE.NS": row("RELIANCE.NS", 1000.0), "MSFT": row("MSFT", 400.0, reg=390.0),
          "BTC-USD": row("BTC-USD", 40000.0, rank=None, mine=True), "GOLD-24K": portfolio.gold_row(3000.0)}
    portfolio.set_entries(pf, 100.0)
    s = portfolio.summarize(pf, by, 100.0, CFG, TODAY)
    # 10,000 + 80,000 + 4,000 + 6,000 of gold invested; 10,000 + 100 * 100 cash
    assert (s["invested_inr"], s["cash_inr"], s["total_inr"]) == (100000, 20000, 120000)
    assert s["gain_inr"] == (10000 - 8000) + (80000 - 60000) + (4000 - 5000)  # gold has no buy price
    assert s["investing_inr"] == 120000 - 6000  # everything except the coins
    assert s["no_buy_price"] == ["GOLD-24K"] and s["gain_pct"] == round(21000 / 73000 * 100, 2)
    assert {c["name"]: c["value_inr"] for c in s["classes"]} == \
        {"US stocks": 80000, "Cash": 20000, "Indian stocks": 10000, "Gold": 6000, "Crypto": 4000}
    r = {x["ticker"]: x for x in s["holdings"]}
    assert "trade_inr" not in r["RELIANCE.NS"] and abs(r["RELIANCE.NS"]["drift_pct"] + 1.67) < 0.01  # inside the band
    assert r["RELIANCE.NS"]["flags"] == ["Fundamental re-check due (held 92 days)"]
    assert (r["GOLD-24K"]["target_qty"], r["GOLD-24K"]["target_by"], r["MSFT"]["target_qty"]) == (5, "2027-12-31", None)
    m = r["MSFT"]  # 66.7% against a 60% target: trim 80,000 - 72,000
    assert abs(m["trade_inr"] + 8000) < 1 and abs(m["trade_qty"] - 0.2) < 1e-6
    assert m["flags"] == ["Reached the take-profit line"]
    assert r["BTC-USD"]["gain_pct"] == -20 and r["BTC-USD"]["buy_price"] == 5000000  # bought in rupees
    assert r["BTC-USD"]["target_pct"] is None and "drift_pct" not in r["BTC-USD"]
    assert any("NOPRICE" in p for p in s["problems"])
    assert portfolio.is_empty(load("cash: {INR: 0}\nholdings: []"))
    assert "more than once" in load("holdings: [{ticker: A, qty: 1, buy_price: 1}, {ticker: a, qty: 1, buy_price: 1}]")["problems"][0]
    assert load("holdings: [")["problems"]  # broken YAML is reported, not raised
    assert portfolio.load(ROOT / "portfolio.yml")["problems"] == []



def test_loans():
    d = dt.date
    one_lakh = lambda on: round(sum(portfolio.accrue(100000, 0, d(2026, 1, 1), d(2026, 1, 1), 0.08, on)), 2)
    assert [one_lakh(d(y, 1, 1)) for y in (2027, 2028, 2029)] == [108000, 116640, 125971.2]  # compounds at each year end
    assert one_lakh(d(2026, 7, 2)) == round(100000 + 8000 * 182 / 365, 2)  # simple within the year
    # stopping at a date in between and going on gives the same result
    b, i = portfolio.accrue(100000, 0, d(2026, 1, 1), d(2026, 1, 1), 0.08, d(2027, 5, 5))
    assert abs(sum(portfolio.accrue(b, i, d(2027, 5, 5), d(2026, 1, 1), 0.08, d(2028, 9, 9))) - one_lakh(d(2028, 9, 9))) < 0.01
    with tempfile.TemporaryDirectory() as t:
        f = Path(t) / "p.yml"
        f.write_text("""
cash: {INR: 50000}
gold_money: 7000
loans:
  - {name: A, borrowed: 1000, started: 2025-01-01, rate_pct: 10}
  - {name: B, borrowed: 5000, started: 2026-01-01, rate_pct: 8, as_of: 2026-02-01, balance: 5000, interest: 25}
  - {name: C, borrowed: 100, rate_pct: 8}
""")
        pf = portfolio.load(f)
    assert len(pf["loans"]) == 2 and "started is missing" in pf["problems"][0]
    s = portfolio.summarize(pf, {}, 100.0, CFG, d(2026, 2, 1))
    b, a = s["loans"]  # largest first
    assert (b["owed_inr"], b["interest_inr"], b["per_year_inr"], b["year_end"]) == (5025, 25, 400, "2027-01-01")
    assert a["owed_inr"] == round(1100 + 110 * 31 / 365, 2) and a["borrowed_inr"] == 1000 and a["year_end"] == "2027-01-01"
    assert (s["cash_inr"], s["gold_money_inr"], s["total_inr"]) == (50000, 7000, 57000)  # kept apart, both owned
    assert {c["name"]: c["value_inr"] for c in s["classes"]} == {"Cash": 50000, "Money for gold": 7000}
    assert s["net_inr"] == round(57000 - s["owed_inr"], 2)
    assert s["investing_inr"] == 50000 and s["to_pay_inr"] == round(s["owed_inr"] - 50000, 2)  # money for gold does not repay loans
    assert abs(sum(l["share_inr"] for l in s["loans"]) - 50000) < 0.02 and abs(b["share_inr"] / b["owed_inr"] - a["share_inr"] / a["owed_inr"]) < 1e-4



def test_budget_plan():
    """The Budget tab's loan and investment figures (site/app.js), on made-up numbers."""
    if not shutil.which("node"):
        return
    d = dt.date
    v = lambda **k: [k.get(m, 0) for m in "jan feb mar apr may jun jul aug sep oct nov dec".split()]
    budget = {"year": 2027, "income": [{"name": "Pay", "v": [100] * 12}], "spending": [{"name": "Rent", "v": v(jan=150, feb=50)}],
              "repay": [{"name": "Back", "to": "portfolio", "v": v(mar=40)}, {"name": "A", "to": "A", "v": v(jun=300)}],
              "gold": v(feb=8, dec=8), "done": v(jan=1)}
    loan = {"name": "A", "borrowed": 1000.0, "started": d(2026, 5, 10), "as_of": d(2026, 5, 10), "rate_pct": 8, "balance": 1000.0, "interest": 0.0}
    p = {"investing_inr": 3000, "cash_inr": 100, "gold_money_inr": 500, "loans": portfolio.loan_rows([loan], d(2026, 12, 29)),
         "holdings": [{"ticker": "GOLD-24K", "qty": 28, "price": 60, "target_qty": 44}]}
    js = "global.window={};require(process.argv[1]);const[b,p]=JSON.parse(require('fs').readFileSync(0));console.log(JSON.stringify(window.SigmaApp.budgetPlan(b,p,'2026-12-29T10:00:00Z')))"

    def plan(b):
        return json.loads(subprocess.run(["node", "-e", js, str(ROOT / "site/app.js")], input=json.dumps([b, p]), capture_output=True, text=True, check=True).stdout)
    r = plan(budget)
    assert r["left"][:3] == [-50, 50, 60] and r["left"][5] == -200 and r["leftSoFar"][0] == -50
    assert any("runs short in Jan" in w for w in r["warnings"])
    on = lambda day: portfolio.accrue(1000, 0, d(2026, 5, 10), d(2026, 5, 10), 0.08, day)
    assert abs(r["loans"][3] - sum(on(d(2027, 4, 30)))) < 0.02 and abs(r["loans"][4] - sum(on(d(2027, 5, 31)))) < 0.02  # across a year end
    b, i = on(d(2027, 6, 30))
    assert abs(r["loans"][11] - sum(portfolio.accrue(b - 300, i, d(2027, 6, 30), d(2026, 5, 10), 0.08, d(2027, 12, 31)))) < 0.02
    assert r["invest"][0] == 3000 and r["invest"][2] == 3000 + 50 + 60 + 40  # January is done; what is left plus what is put back
    assert (r["gold"][0], r["gold"][1], r["gold"][11]) == (28, 36, 44)
    assert r["goldPaid"][1] == 0 and r["goldPaid"][11] == 960 - 500  # 480 each; the money kept for gold goes first
    assert abs(r["toPay"][11] - (r["loans"][11] - r["invest"][11])) < 0.01
    assert r["cash"][0] == 100 and r["cash"][11] == 100 + (r["leftSoFar"][11] + 50) + 40 - 460  # January is done
    assert not any("Cash runs out" in w for w in r["warnings"])
    assert "Cash runs out in Mar: you would be ₹210 short." in plan({**budget, "gold": v(feb=8, mar=8)})["warnings"]
    more = copy.deepcopy(budget)  # putting in exactly what is "needed" breaks even
    more["income"].append({"name": "Extra", "v": v(dec=r["needed"] - r["fromSalary"])})
    assert abs(plan(more)["toPay"][11]) < 0.01


def test_recent_holes():
    days = pd.bdate_range(end="2026-11-20", periods=60)
    c = pd.DataFrame({f"T{i}": np.arange(60.0) + 1 for i in range(20)}, index=days)
    c["NEW"] = np.nan
    c.loc[days[-3:], "NEW"] = 5.0  # listed 3 days ago: not a hole
    assert prices.recent_holes(c, list(c.columns)) == {}
    c.loc[days[-5:-1], "T3"] = np.nan  # four bars missing mid-week, newest present
    assert prices.recent_holes(c, list(c.columns)) == {"T3": 4}
    for i in range(20):  # a second market with its own holiday
        c[f"I{i}.NS"] = np.arange(60.0) + 1
    c.loc[days[-3], [f"I{i}.NS" for i in range(20)]] = np.nan
    assert prices.recent_holes(c, list(c.columns)) == {"T3": 4}
    c.loc[days[-2], "I7.NS"] = np.nan
    assert prices.recent_holes(c, list(c.columns)) == {"T3": 4, "I7.NS": 1}


def test_gap_check():
    h = {"gap_ok_bars": 1, "gap_ok_tickers": 5}
    status = lambda holes: health.gap_check(holes, h)["status"]
    assert status({}) == "ok" and status({"TECH.NS": 1}) == "ok"
    assert "TECH.NS (1)" in health.gap_check({"TECH.NS": 1}, h)["detail"]  # still listed
    assert status({"SNDK": 2}) == "warn"
    assert status({f"T{i}": 1 for i in range(5)}) == "ok" and status({f"T{i}": 1 for i in range(6)}) == "warn"


def test_tickers_and_rupees():
    assert markets.normalize("brk.b") == "BRK-B" and markets.normalize("reliance.ns") == "RELIANCE.NS"
    assert markets.yahoo_symbol("BAJAJ_AUTO", "NSE", "IN") == "BAJAJ-AUTO.NS"
    assert markets.yahoo_symbol("NSE", "BSE", "IN") == "NSE.BO"
    assert markets.yahoo_symbol("BRK.B", "NYSE", "US") == "BRK-B"
    assert markets.tv_symbol("BAJAJ-AUTO.NS") == "NSE:BAJAJ_AUTO" and markets.tv_symbol("QQQ") == "QQQ"
    assert markets.normalize("btc-usd") == "BTC-USD" and markets.market_of("BTC-USD") == "CRYPTO"
    assert markets.tv_symbol("BTC-USD") == "BITSTAMP:BTCUSD" and "bankruptcy risk to check" in run.prompt.build("Bitcoin", "BTC-USD")
    assert [run.fmt_money(x, "IN") for x in (99.5, 1234, 130450, 12345678.9)] == \
        ["₹99.50", "₹1,234.00", "₹1,30,450.00", "₹1,23,45,678.90"]
    assert run.fmt_money(1234567.891) == "$1,234,567.89"
    assert run.tv_link({"tv_symbol": "NSE:M&M"}).endswith("symbol=NSE:M%26M")
    assert universe._is_trust("IN", "NHIT", "National Highways Infra Trust Units") and not universe._is_trust("US", "X", "Trust")


def test_unadjusted_history_is_excluded():
    day = dt.date(2026, 11, 20)
    s = pd.Series(np.linspace(100, 300, 3000), index=pd.bdate_range(end=day, periods=3000))
    past = lambda y: s[s.index <= pd.Timestamp(day) - pd.DateOffset(years=y)].iloc[-1]
    tv = {str(y): (300 / past(y) - 1) * 100 for y in (1, 3, 5, 10)}
    assert prices.bad_years(s, tv, day) == []
    cut = s.copy()
    cut[cut.index < pd.Timestamp("2024-06-03")] *= 4  # a 4-for-1 split Yahoo missed, between 1 and 3 years ago
    assert prices.bad_years(cut, tv, day) == [3, 5, 10]
    assert [y for y in (10, 7, 5, 3, 1) if rules.history_problem(y, [3, 5, 10])] == [10, 7, 5, 3]
    assert [y for y in (10, 7, 5, 3, 1) if rules.history_problem(y, [10])] == [10, 7]
    r = rules.classify(stock("X.NS"), series(-4.5), CFG, [10])
    assert r["status"] == "EXCLUDED" and "TradingView" in r["reason"]
    ev, _ = run.find_events(CFG, [r], {"X.NS": r}, [], {}, TODAY)
    assert all(h["window"] not in ("10", "7") for e in ev for h in e["hits"])
    drop = pd.DataFrame({"X.NS": [100, 101, 60.0]}, index=pd.bdate_range(end=day, periods=3))
    assert prices.fresh_drops(drop, ["X.NS"], dt.date(2026, 11, 19)) == ["X.NS"]
    assert prices.fresh_drops(drop, ["X.NS"], day) == []


def test_health_alert_dedupe_and_all_clear():
    bad = {"status": "fail", "checks": [{"id": "fresh", "label": "Price data is fresh", "status": "fail", "detail": "x"}]}
    good = {"status": "ok", "checks": [{"id": "fresh", "label": "Price data is fresh", "status": "ok", "detail": "y"}]}
    st = run.health_alerts(bad, {}, "2026-11-20", "", dry=True)
    assert st["health_alerted"] == {"fresh": "2026-11-20"} and st["health_bad"]
    st2 = run.health_alerts(bad, st, "2026-11-20", "", dry=True)
    assert st2["health_alerted"] == st["health_alerted"]  # not re-sent the same day
    st3 = run.health_alerts(good, st2, "2026-11-20", "", dry=True)
    assert st3["health_alerted"] == {} and not st3["health_bad"]


def test_relay_plan():
    CFG = {**globals()["CFG"], "markets": {k: v for k, v in globals()["CFG"]["markets"].items() if k != "CRYPTO"}}
    utc = dt.timezone.utc
    at = lambda *a: dt.datetime(*a, tzinfo=utc)
    assert relay.plan(CFG, at(2026, 12, 3, 16, 0)) == ("scan", 0)        # Thursday, market open
    assert relay.plan(CFG, at(2026, 12, 3, 21, 20))[0] == "scan"         # just after the close
    assert relay.plan(CFG, at(2026, 12, 4, 4, 0)) == ("scan", 0)          # Friday 09:30 in Mumbai: NSE open
    a, s = relay.plan(CFG, at(2026, 12, 4, 12, 0))                        # between the NSE close and NYSE open
    assert a == "wait" and abs(s - (2.5 * 3600 + 30)) < 5                # until 14:30 UTC
    a, s = relay.plan(CFG, at(2026, 12, 3, 22, 0))                        # Thursday night: NSE opens 03:45 UTC
    assert a == "wait" and abs(s - (5.75 * 3600 + 30)) < 5
    assert relay.plan(CFG, at(2026, 12, 4, 22, 0))[0] == "stop"           # Friday evening: weekend
    assert relay.plan(CFG, at(2026, 12, 6, 10, 0))[0] == "wait"           # Sunday: Monday NSE open 17.75h away
    assert relay.plan(CFG, at(2026, 11, 26, 5, 0)) == ("scan", 0)         # Thanksgiving: NYSE closed, NSE open


def test_relay_plan_with_crypto():
    at = lambda *a: dt.datetime(*a, tzinfo=dt.timezone.utc)
    assert relay.plan(CFG, at(2026, 12, 3, 16, 25)) == ("scan", 0)        # stocks open: every 10 minutes
    assert relay.plan(CFG, at(2026, 12, 5, 10, 0, 5)) == ("scan", 0)      # Saturday, on the hour
    assert relay.plan(CFG, at(2026, 12, 5, 10, 10)) == ("wait", 50 * 60 + 5)  # then not again until the next hour
    assert relay.plan(CFG, at(2026, 12, 4, 14, 15)) == ("wait", 15 * 60 + 30)  # NYSE opens before the next hour


def test_bitcoin_uses_calendar_years():
    assert [rules.window_bars(y, CFG, "CRYPTO") for y in (10, 1)] == [3650, 365]
    assert [rules.window_bars(y, CFG, "US") for y in (10, 1)] == [2500, 252]
    r = cls(stock("BTC-USD", mine=True), series(-3.5, n=4000, window=3650))
    assert r["main_window"] == "10" and r["windows"]["10"]["bars"] == 3650 and r["buy_levels"] == [-3.0, -4.0]
    st = markets.states(CFG, dt.datetime(2026, 12, 6, 1, 0, tzinfo=dt.timezone.utc))["CRYPTO"]  # Sunday 01:00
    assert st["scan"] and st["session"] == "2026-12-06" and st["expect"] == "2026-12-05"


def test_full_history_is_refreshed_per_market_session():
    days = pd.bdate_range(end="2026-12-03", periods=30)
    calls = []

    def fake(tickers, period, attempts=3, **span):
        calls.append((sorted(tickers), period))
        return pd.DataFrame({t: np.arange(30.0) + 1 for t in tickers}, index=days)

    with tempfile.TemporaryDirectory() as d, mock.patch.object(prices, "_download", fake):
        cache = Path(d) / "prices.parquet"
        cache.with_suffix(".day").write_text("2026-12-02")  # the old stamp format is simply ignored
        go = lambda us, ind, live: (calls.clear(), prices.load(["A", "B.NS"], cache, {"US": us, "IN": ind}, live))[1]
        go("2026-12-02", "2026-12-03", ["B.NS"])
        assert calls == [(["A", "B.NS"], "12y"), (["A", "B.NS"], "5d")]
        go("2026-12-02", "2026-12-03", ["B.NS"])
        assert calls == [(["B.NS"], "5d")]  # only the open market
        c = go("2026-12-03", "2026-12-03", ["A"])  # the US opens: its history is downloaded again
        assert calls == [(["A"], "12y"), (["A"], "5d")] and list(c.columns) == ["A", "B.NS"]
        assert json.loads(cache.with_suffix(".day").read_text()) == {"US": "2026-12-03", "IN": "2026-12-03"}


def test_market_states():
    at = lambda *a: dt.datetime(*a, tzinfo=dt.timezone.utc)
    st = markets.states(CFG, at(2026, 12, 3, 3, 50))  # Thursday, 5 minutes after the NSE open
    assert st["IN"]["status"] == "open" and st["IN"]["session"] == "2026-12-03" and st["IN"]["expect"] == "2026-12-02"
    assert st["US"] == {"name": "NYSE", "scan": False, "status": "closed", "session": "2026-12-02", "expect": "2026-12-02"}
    assert markets.states(CFG, at(2026, 12, 3, 4, 30))["IN"]["expect"] == "2026-12-03"
    assert markets.states(CFG, at(2027, 1, 26, 5, 0))["IN"]["status"] == "closed"  # Republic Day


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
