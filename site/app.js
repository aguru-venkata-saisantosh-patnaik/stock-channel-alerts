/* Sigma Channel Watch: renders signals.json. Shared by the GitHub Pages site and the Claude artifact.
   SigmaApp.start({ load, loadChart, refreshMs, staleCheck, noChartText, budgetStore })
     load():          Promise<signals.json>
     loadChart(t):    Promise<{d: [days since epoch], c: [closes]} | null>
     budgetStore():   Promise<private document holding the budget> (artifact only)
     staleCheck:      true → health bar shows "last scan N min ago" and flags missed scans */
(function () {
  "use strict";
  const $ = id => document.getElementById(id);
  const GAUGE_MIN = -5, GAUGE_MAX = 3;
  const FILTERS = [
    ["ACTIONABLE", "Buy + near"], ["MINE", "Mine"], ["BUY", "Buy"], ["NEAR", "Near"],
    ["NEUTRAL", "Waiting"], ["EXCLUDED", "Excluded"], ["ALL", "All"],
  ];
  const WINDOWS = [["main", "Main"], ["10", "10y"], ["7", "7y"], ["5", "5y"], ["3", "3y"], ["1", "1y"]];
  const MARKETS = [["ALL", "All"], ["US", "US"], ["IN", "India"], ["CRYPTO", "Crypto"]];
  // regular trading hours, minutes after midnight in the exchange's own time zone
  const HOURS = { US: ["America/New_York", 9 * 60 + 30, 16 * 60], IN: ["Asia/Kolkata", 9 * 60 + 15, 15 * 60 + 30] };
  const STATUS_LABEL = { BUY: "Buy zone", NEAR: "Near", NEUTRAL: "Waiting", EXCLUDED: "Excluded" };
  const ORDER = { BUY: 0, NEAR: 1, NEUTRAL: 2, EXCLUDED: 3 };

  let opts, data = null, filter = "ACTIONABLE", query = "", sortKey = null, sortDir = 1;
  let win = "main", market = "ALL", page = "signals", selected = null, chart = null, chartReq = 0, chartData = null;
  try {
    win = localStorage.getItem("sigma.win") || "main";
    const m = localStorage.getItem("sigma.market");
    if (MARKETS.some(([k]) => k === m)) market = m;
    const pg = localStorage.getItem("sigma.page");
    if (pg === "portfolio" || pg === "budget") page = pg;
  } catch (e) { /* storage blocked */ }

  const india = r => r.market === "IN";
  const inRupees = r => india(r) || r.market === "GOLD";
  const money = (v, r) => v == null ? "—" : (inRupees(r) ? "₹" : "$") +
    Number(v).toLocaleString(inRupees(r) ? "en-IN" : undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const pct = v => v == null ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(1) + "%";
  const sig = v => v == null ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(2) + "σ";
  const lvl = v => (v > 0 ? "+" : "−") + Math.abs(v) + "σ";
  const crores = v => "₹" + (v / 1e7 >= 1e5 ? (v / 1e12).toFixed(2) + " lakh Cr" : Math.round(v / 1e7).toLocaleString("en-IN") + " Cr");
  const bigMoney = (v, r) => v == null ? "—" : india(r) ? crores(v) : v >= 1e12 ? "$" + (v / 1e12).toFixed(2) + "T" : "$" + (v / 1e9).toFixed(0) + "B";
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const tvUrl = r => "https://www.tradingview.com/chart/?symbol=" + encodeURIComponent(r.tv_symbol || r.ticker);
  const symbol = t => esc(t.replace(/\.(NS|BO)$/, ""));  // Yahoo's suffix is shown as an exchange tag instead
  const exTag = r => india(r) ? ` <span class="ex">${r.ticker.endsWith(".BO") ? "BSE" : "NSE"}</span>` : "";
  const inMarket = r => market === "ALL" || r.market === market;
  const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const gx = z => ((Math.max(GAUGE_MIN, Math.min(GAUGE_MAX, z)) - GAUGE_MIN) / (GAUGE_MAX - GAUGE_MIN)) * 100;
  const winBars = (y, r) => data.markets[r.market].windows[y];

  /* Same math as engine/channel.py: least-squares line over the last n closes,
     sigma = population standard deviation of the residuals. */
  function channel(c, n) {
    if (!c || c.length < n || n < 2) return null;
    const y = c.slice(c.length - n);
    const xm = (n - 1) / 2;
    let ym = 0; for (const v of y) ym += v; ym /= n;
    let sxy = 0, sxx = 0;
    for (let i = 0; i < n; i++) { sxy += (i - xm) * (y[i] - ym); sxx += (i - xm) * (i - xm); }
    const slope = sxy / sxx, intercept = ym - slope * xm;
    let ss = 0;
    for (let i = 0; i < n; i++) { const r = y[i] - (intercept + slope * i); ss += r * r; }
    const sigma = Math.sqrt(ss / n);
    const reg = intercept + slope * (n - 1);
    return { slope, intercept, sigma, reg, z: sigma > 0 ? (y[n - 1] - reg) / sigma : 0, n };
  }

  /* A row as seen through the selected lookback window. */
  function view(r) {
    if (win === "main") return r;
    const w = r.windows && r.windows[win];
    if (!w) return Object.assign({}, r, {
      status: "EXCLUDED", reason: `Less than ${win} year${win === "1" ? "" : "s"} of history`,
      z: null, buy_line: null, dist_to_buy_pct: null, upside_to_reg_pct: null, reg: null, hit_levels: [],
    });
    return Object.assign({}, r, w);
  }
  const winLabel = r => win !== "main" ? `${win}y` : (r.main_window ? `${r.main_window}y` : "—");

  function gauge(v) {
    if (v.z == null) return '<span class="zval">—</span>';
    const buy = gx(v.buy_sigma);
    return `<div class="gcell"><div class="gauge" aria-hidden="true">
      <div class="track"></div><div class="zone" style="left:0;width:${buy}%"></div>
      <div class="tick" style="left:${gx(-4)}%"></div><div class="tick" style="left:${gx(-3)}%"></div>
      <div class="tick reg" style="left:${gx(0)}%"></div>
      <div class="pt ${v.status}" style="left:${gx(v.z)}%"></div></div>
      <span class="zval">${sig(v.z)}</span></div>`;
  }

  function statusPill(v) {
    if (v.status === "EXCLUDED") return `<span class="pill EXCLUDED">Excluded</span><div class="why">${esc(v.reason)}</div>`;
    let label = STATUS_LABEL[v.status];
    if (v.status === "BUY" && v.hit_levels && v.hit_levels.length) label = "Buy " + lvl(Math.min(...v.hit_levels));
    return `<span class="pill ${v.status}">${label}</span>`;
  }

  function tierLabel(r) {
    const badge = r.short_channel ? ` <span class="badge">${esc(r.main_window)}y channel</span>` : "";
    if (r.mine) return `<span class="tier mine">Yours · ${r.buy_levels.map(lvl).join(" & ")}</span>${badge}`;
    return r.tier === "top" ? `<span class="tier top">Top 10 · −3σ</span>` : `<span class="tier">Other · −4σ</span>`;
  }

  /* ---------- health bar ---------- */
  function marketOpen(code, d) {
    const [timeZone, from, to] = HOURS[code];
    const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
      timeZone, weekday: "short", hour: "numeric", minute: "numeric", hourCycle: "h23",
    }).formatToParts(d).map(x => [x.type, x.value]));
    const mins = +p.hour * 60 + +p.minute;
    return !["Sat", "Sun"].includes(p.weekday) && mins >= from && mins <= to;
  }

  function renderHealth() {
    const h = data.health || { status: "warn", checks: [] };
    const now = new Date();
    const age = Math.round((now - new Date(data.generated_at)) / 60000);
    let status = h.status;
    const extra = [];
    if (opts.staleCheck) {
      const trading = Object.keys(HOURS).some(code => marketOpen(code, now));
      if (trading && age > 60) { status = "fail"; extra.push(`No scan for ${age} minutes during market hours. GitHub may have skipped runs (check the Actions tab), or today is a market holiday.`); }
      else if (trading && age > 25) { if (status === "ok") status = "warn"; extra.push(`Last scan ${age} minutes ago; scans should run every 10 minutes.`); }
      else if (!trading && age > 150) { if (status === "ok") status = "warn"; extra.push(`Last scan ${Math.round(age / 60)} hours ago; crypto should be scanned every hour.`); }
    }
    const bad = h.checks.filter(c => c.status !== "ok");
    const word = { ok: "All checks pass", warn: "Needs attention", fail: "Problem detected" }[status];
    const ageText = opts.staleCheck
      ? (age < 1 ? "Last scan just now" : `Last scan ${age < 120 ? age + " min" : Math.round(age / 60) + " h"} ago`)
      : `Data from ${new Date(data.generated_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })} (daily copy)`;
    const el = $("health");
    el.className = "health " + status;
    el.innerHTML = `
      <details>
        <summary><span class="hdot ${status}"></span><b>${word}</b><span class="hage">${esc(ageText)}</span>
          ${bad.length || extra.length ? `<span class="hmsg">${esc([...extra, ...bad.map(c => c.label + ": " + c.detail)][0])}</span>` : ""}
          <span class="hmore">Details</span></summary>
        <ul class="hlist">
          ${extra.map(t => `<li class="fail"><span class="hdot fail"></span>${esc(t)}</li>`).join("")}
          ${h.checks.map(c => `<li class="${c.status}"><span class="hdot ${c.status}"></span><b>${esc(c.label)}</b> ${esc(c.detail)}</li>`).join("")}
        </ul>
      </details>`;
  }

  /* ---------- portfolio ---------- */
  function renderViews() {
    $("app").dataset.view = page;
    $("views").innerHTML = [["signals", "Signals"], ["portfolio", "Portfolio"], ["budget", "Budget"]].map(([k, label]) =>
      `<button type="button" class="seg" data-v="${k}" aria-pressed="${k === page}">${label}</button>`).join("");
    $("views").querySelectorAll(".seg").forEach(b => b.onclick = () => {
      page = b.dataset.v;
      try { localStorage.setItem("sigma.page", page); } catch (e) { /* storage blocked */ }
      renderViews(); renderHidden();
      const top = page === "portfolio" && topHolding();
      if (top) select(top.ticker, false);
    });
  }

  /* The largest holding that has a chart. */
  const topHolding = () => ((data.portfolio || {}).holdings || []).find(h => data.stocks.some(s => s.ticker === h.ticker));

  /* The chart has no place on the Budget page, or on a Portfolio page without holdings. */
  const renderHidden = () => {
    const empty = page === "budget" || (page === "portfolio" && !(data.portfolio && data.portfolio.holdings.length));
    $("detail").hidden = $("lookback").hidden = empty;
  };

  const rupees = v => (v < 0 ? "−" : "") + "₹" + Math.abs(Math.round(v)).toLocaleString("en-IN");
  const count = q => Number(q).toLocaleString("en-IN", { maximumFractionDigits: 6 });
  const points = v => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(1);
  const dir = v => v > 0 ? "up" : v < 0 ? "dn" : "";

  /* What it takes to get back to the target weight, once the drift is outside the band. */
  function tradeCell(h, r) {
    if (h.target_qty != null) {
      const left = Number((h.target_qty - h.qty).toFixed(6)), u = r.market === "GOLD" ? " g" : "";
      return (left > 0 ? `<span class="act">${count(left)}${u} to go</span>` : "Reached") +
        `<span class="sub2">target ${count(h.target_qty)}${u}${h.target_by ? " by " + esc(h.target_by) : ""}</span>`;
    }
    if (h.target_pct == null) return `<span class="sub2">no target set</span>`;
    if (h.trade_inr == null) return "Within band";
    const digits = r.market === "CRYPTO" ? 6 : 0, q = Number(h.trade_qty.toFixed(digits));
    const unit = r.market === "CRYPTO" ? "" : r.market === "GOLD" ? " g" : q === 1 ? " share" : " shares";
    return `<span class="act">${h.trade_inr > 0 ? "Add" : "Trim"} ${rupees(Math.abs(h.trade_inr))}</span>` +
      `<span class="sub2">${q ? "about " + count(q) + unit : "less than one share"}</span>`;
  }

  function renderPortfolio() {
    const p = data.portfolio, el = $("portfolio");
    if (!p) {
      el.innerHTML = `<div class="list"><div class="empty"><b>No holdings yet.</b><br>
        Send Claude your list (stock, quantity, average buy price, buy date), or add lines like this to <b>portfolio.yml</b>:
        <pre>holdings:\n  - {ticker: RELIANCE.NS, qty: 10, buy_price: 1200, date: 2026-10-07, target_pct: 15}</pre></div></div>`;
      return;
    }
    const off = p.holdings.filter(h => h.trade_inr != null).length;
    const review = p.holdings.filter(h => h.flags.length).length;
    const targets = p.holdings.some(h => h.target_pct != null);
    const perYear = p.loans.reduce((s, l) => s + l.per_year_inr, 0);
    const tiles = [
      ["Total value", rupees(p.total_inr), "", `Includes ${rupees(p.cash_inr)} cash` + (p.gold_money_inr ? ` and ${rupees(p.gold_money_inr)} kept for gold` : "")],
      ...(p.loans.length ? [
        ["Loans owed", rupees(p.owed_inr), "", `Interest adds about ${rupees(perYear)} a year`],
        [p.to_pay_inr > 0 ? "Still to pay back" : "Ahead of your loans", rupees(Math.abs(p.to_pay_inr)), p.to_pay_inr > 0 ? "dn" : "up", `Loans owed minus your ${rupees(p.investing_inr)} in stocks, funds, Bitcoin and cash. Gold is yours, so it is not used`],
        ["Left after loans, with gold", rupees(p.net_inr), dir(p.net_inr), "Total value minus loans owed"],
      ] : []),
      ["Gain", rupees(p.gain_inr), dir(p.gain_inr), p.gain_pct == null ? "No buy prices" : `${pct(p.gain_pct)} on what you paid` + (p.no_buy_price.length ? ", without " + p.no_buy_price.map(t => t === "GOLD-24K" ? "gold" : t).join(", ") : "")],
      ...(targets ? [["To rebalance", off, "", `More than ${p.band_pct} points from target`]] : []),
      ["To review", review, "", "Flagged by your strategy rules"],
    ];
    const body = p.holdings.map(h => {
      const r = data.stocks.find(s => s.ticker === h.ticker) || h;  // gold coins are not a scanned stock
      const ch = h.ticker === "GOLD-24K" && data.stocks.find(s => s.ticker === "GLD") || r;  // coins have no channel; the fund follows the same metal, in dollars
      const buy = h.buy_price == null ? "buy price?" : "at " + money(h.buy_price, { market: h.buy_currency === "INR" ? "IN" : "US" });
      return `<tr data-t="${esc(h.ticker)}" tabindex="0" class="${selected === h.ticker ? "sel" : ""}">
        <td><span class="tk">${symbol(h.ticker)}</span>${exTag(r)}<span class="nm">${esc(r.name)}</span></td>
        <td class="num hide-s">${count(h.qty)}<span class="sub2">${buy}</span></td>
        <td class="num hide-s">${money(r.price, r)}<br><span class="chg ${dir(r.change_pct)}">${pct(r.change_pct)}</span></td>
        <td class="num">${rupees(h.value_inr)}<br><span class="chg ${dir(h.gain_pct)}">${pct(h.gain_pct)}</span></td>
        <td class="num">${h.weight_pct.toFixed(1)}%${h.target_pct == null ? "" : `<span class="sub2">target ${h.target_pct}% (${points(h.drift_pct)})</span>`}</td>
        <td>${tradeCell(h, r)}</td>
        <td class="num">${sig(ch.z)}<span class="sub2">${ch !== r ? "GLD gold fund" : r.main_window ? r.main_window + "y channel" : r === h ? "no channel" : "under 1 year"}</span></td>
        <td class="flags">${h.flags.map(f => `<span>${esc(f)}</span>`).join("") || "—"}</td>
      </tr>`;
    }).join("");
    const sum = k => rupees(p.loans.reduce((s, l) => s + l[k], 0));
    const loans = !p.loans.length ? "" : `
      <div class="list"><div class="table-scroll"><table class="loans">
        <thead><tr><th>Lender</th><th class="num">Owed today</th><th class="num">Their share of investments</th><th class="num">Still to pay back</th><th class="num">Borrowed</th><th class="num">Interest so far</th>
          <th class="num">Interest a year</th><th class="num">Next year end</th></tr></thead>
        <tbody>${p.loans.map(l => `<tr><td><span class="tk">${esc(l.name)}</span><span class="nm">${l.rate_pct}% a year</span></td>
          <td class="num">${rupees(l.owed_inr)}</td><td class="num">${rupees(l.share_inr)}</td><td class="num">${rupees(l.to_pay_inr)}</td><td class="num">${rupees(l.borrowed_inr)}</td><td class="num">${rupees(l.interest_inr)}</td>
          <td class="num">${rupees(l.per_year_inr)}</td><td class="num">${esc(l.year_end)}</td></tr>`).join("")}
          <tr class="total"><td>Total</td><td class="num">${sum("owed_inr")}</td><td class="num">${sum("share_inr")}</td><td class="num">${sum("to_pay_inr")}</td><td class="num">${sum("borrowed_inr")}</td><td class="num">${sum("interest_inr")}</td><td class="num">${sum("per_year_inr")}</td><td></td></tr></tbody></table></div></div>
      <p class="chart-note">Your stocks, funds, Bitcoin and cash are shared among the lenders by how much each is owed; what their share does not cover is still to pay back. Gold coins and money for gold are left out. Loan interest is simple within a year and joins the balance at each loan's year end.</p>`;
    el.innerHTML = `
      <div class="summary ${p.loans.length ? "six" : ""}">${tiles.map(([k, v, cls, help]) =>
        `<div class="stat"><span class="k">${k}</span><span class="v ${cls}">${v}</span><span class="h">${esc(help)}</span></div>`).join("")}</div>
      <dl class="facts mix">${p.classes.map(c => fact(esc(c.name), `${c.pct.toFixed(1)}%<span class="sub2">${rupees(c.value_inr)}</span>`)).join("")}</dl>
      <div class="list"><div class="table-scroll"><table>
        <thead><tr><th>Holding</th><th class="num hide-s">Quantity</th><th class="num hide-s">Price</th><th class="num">Value</th>
          <th class="num">Weight</th><th>Back to target</th><th class="num">Channel</th><th>Review</th></tr></thead>
        <tbody>${body || `<tr><td colspan="8" class="empty">Only cash so far.</td></tr>`}</tbody></table></div></div>
      <p class="chart-note">Values in rupees at ${money(p.usd_inr, { market: "IN" })} per dollar; gains leave out dividends, tax and fees, and for dollar holdings currency moves too. Gold uses the MCX 1-gram price, without GST or making charges.
        "Back to target" is arithmetic from the target weights you set, not a recommendation.</p>${loans}`;
    el.querySelectorAll("tr[data-t]").forEach(tr => {
      tr.onclick = () => select(tr.dataset.t, true);
      tr.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(tr.dataset.t, true); } };
    });
  }

  /* ---------- budget ----------
     Private: the page holds no figures. They live in the artifact's own database (opts.budgetStore), which only its owner can read.
     { year, income: [{name, v[12]}], spending: [...], repay: [{name, to, v[12]}], gold: v[12] in grams, done: v[12] }
     repay.to: "portfolio" (goes back into investments), a lender's name, or "" */
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const zeros = () => Array(12).fill(0);
  const totals = rows => MON.map((_, i) => rows.reduce((s, r) => s + (r.v[i] || 0), 0));
  const running = v => { let s = 0; return v.map(x => s += x); };

  /* Month-by-month result of a budget, from today's portfolio and loans. Prices are held flat.
     A month marked done, or already over, is taken to be in the portfolio's figures. */
  function budgetPlan(b, p, today) {
    const now = Date.parse(today.slice(0, 10));
    const ends = MON.map((_, i) => Date.UTC(b.year, i + 1, 0));
    const past = ends.map(e => e < now), done = MON.map((_, i) => past[i] || !!(b.done || [])[i]);
    const income = totals(b.income), spending = totals(b.spending), repay = totals(b.repay);
    const free = income.map((x, i) => x - spending[i]), left = free.map((x, i) => x - repay[i]), leftSoFar = running(left);
    const paidTo = to => totals(b.repay.filter(r => r.to === to));
    const warnings = [];
    const pay = (s, amount, who, i) => {
      if (amount > s.bal + s.int + 1) warnings.push(`${who}: the ${MON[i]} repayment is more than what is owed by then.`);
      s.bal -= amount;
      if (s.bal < 0) { s.int = Math.max(0, s.int + s.bal); s.bal = 0; }
    };

    const loans = zeros();
    for (const l of p.loans) {
      const rate = l.rate_pct / 100, bal = rate ? l.per_year_inr / rate : l.owed_inr;
      const s = { bal, int: l.owed_inr - bal, at: now, end: Date.parse(l.year_end) }, paid = paidTo(l.name);
      const accrue = to => {  // simple within a loan year, joins the balance at its end (as engine/portfolio.py)
        for (;;) {
          const e = new Date(s.end), begin = Date.UTC(e.getUTCFullYear() - 1, e.getUTCMonth(), e.getUTCDate());
          const until = Math.min(to, s.end);
          s.int += s.bal * rate * (until - s.at) / (s.end - begin); s.at = until;
          if (to < s.end) return;
          s.bal += s.int; s.int = 0; s.end = Date.UTC(e.getUTCFullYear() + 1, e.getUTCMonth(), e.getUTCDate());
        }
      };
      ends.forEach((e, i) => {
        if (past[i]) return;
        accrue(e);
        if (!done[i]) pay(s, paid[i], l.name, i);
        loans[i] += s.bal + s.int;
      });
    }

    // What salary adds waits as cash. Gold is paid from the money kept for it first, then from that cash.
    const coins = p.holdings.find(h => h.ticker === "GOLD-24K") || { qty: 0, price: 0 };
    let inv = p.investing_inr, ready = p.cash_inr, grams = coins.qty, goldMoney = p.gold_money_inr, fromSalary = 0;
    const back = paidTo("portfolio"), lenders = totals(b.repay.filter(r => p.loans.some(l => l.name === r.to)));
    const invest = zeros(), gold = zeros(), goldPaid = zeros(), cash = zeros();
    MON.forEach((_, i) => {
      if (!done[i]) {
        const g = b.gold[i] || 0, cost = g * coins.price, kept = Math.min(goldMoney, cost);
        goldMoney -= kept; goldPaid[i] = cost - kept; grams += g;
        const added = back[i] + left[i] - goldPaid[i];
        inv += added; ready += added;
        fromSalary += back[i] + left[i] + lenders[i];
      }
      invest[i] = inv; cash[i] = ready; gold[i] = grams;
    });
    const toPay = loans.map((x, i) => x - invest[i]), even = toPay.findIndex((x, i) => !past[i] && x <= 0);
    cash.forEach((x, i) => { if (x < 0 && !(cash[i - 1] < 0)) warnings.push(`Cash runs out in ${MON[i]}: you would be ${rupees(-x)} short.`); });
    leftSoFar.forEach((x, i) => { if (x < 0 && !(leftSoFar[i - 1] < 0)) warnings.push(`Money runs short in ${MON[i]}: by then you would have planned ${rupees(-x)} more than came in.`); });
    return { past, done, income, spending, free, repay, left, leftSoFar, loans, invest, cash, gold, goldPaid, toPay, even, fromSalary, needed: fromSalary + toPay[11], monthsLeft: done.filter(d => !d).length, goldPrice: coins.price, goldTarget: coins.target_qty, warnings };
  }

  let budget = null, budgetDoc = null, budgetState = "", undo = [], saveTimer = 0, saving = false, dirty = false, cell = null;
  const canon = o => JSON.stringify(o, (k, v) => v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).sort()) : v);
  const clone = o => JSON.parse(JSON.stringify(o));

  async function openBudget() {
    if (!opts.budgetStore) return;
    budgetState = "loading"; renderBudget();
    budgetDoc = await opts.budgetStore().catch(() => null);
    if (!budgetDoc) { budgetState = "unavailable"; renderBudget(); return; }
    const timer = setTimeout(() => { if (budgetState === "loading") { budgetState = "slow"; renderBudget(); } }, 10000);
    budgetDoc.onSnapshot(snap => {
      if (snap.metadata.fromCache || dirty || saving) return;
      clearTimeout(timer);
      const next = snap.exists ? clone(snap.data()) : null;
      if (budgetState === "ready" && canon(next) === canon(budget)) return;
      budget = next; budgetState = "ready"; undo = []; renderBudget();
    }, () => { clearTimeout(timer); budgetState = "unavailable"; renderBudget(); });
  }

  const saveNote = (text, bad) => { const el = $("b-save"); if (el) { el.textContent = text; el.classList.toggle("err", !!bad); } };
  async function saveBudget() {
    clearTimeout(saveTimer);
    if (saving || !dirty) return;
    saving = true; dirty = false; saveNote("Saving…");
    try {
      await budgetDoc.set(clone(budget));
      saving = false;
      if (dirty) saveBudget(); else saveNote("Saved");
    } catch (e) {
      saving = false; dirty = true;
      saveNote("Not saved. It is retried on your next change.", true);
    }
  }
  /* Every edit goes through here, so it can be undone and is saved once typing pauses. */
  function edit(change, redraw) {
    undo.push(clone(budget)); if (undo.length > 50) undo.shift();
    change(budget);
    dirty = true; saveNote("Saving…");
    clearTimeout(saveTimer); saveTimer = setTimeout(saveBudget, 800);
    if (redraw) renderBudget(); else recalcBudget();
  }

  const plain = v => v ? Math.round(v * 100) / 100 : 0;
  const shown = v => v ? Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 }) : "–";
  const readNumber = s => { const t = s.replace(/[₹,\s]/g, "").replace(/^[–-]$/, ""); return t === "" ? 0 : /^-?\d*\.?\d+$/.test(t) ? Number(t) : null; };
  const listOf = (b, k) => k === "gold" ? b.gold : b[k.split(".")[0]][+k.split(".")[1]].v;
  const CALC = [  // key, label, kind: sum = add up the year, end = value at year end
    ["free", "Free cash", "sum"], ["repay", "Total repayments", "sum"], ["left", "Left for investing", "sum"], ["leftSoFar", "Left so far", "end"],
    ["loans", "Owed to your lenders", "end"], ["invest", "Stocks, funds, Bitcoin, cash", "end"],
    ["toPay", "Still to pay back", "end"], ["cash", "Cash ready for gold and stocks", "end"], ["goldPaid", "Paid from your cash", "sum"], ["gold", "Gold you hold (g)", "end"],
  ];

  function recalcBudget() {
    const plan = budgetPlan(budget, data.portfolio, data.generated_at), last = 11;
    const put = (id, v, signed) => { const el = $(id); if (!el) return; el.textContent = v; el.classList.toggle("dn", !!signed); };
    const sum = v => v.reduce((a, x) => a + x, 0);
    for (const [k, , kind] of [["income", "", "sum"], ["spending", "", "sum"], ...CALC]) {
      const fmt = k === "gold" ? count : k === "toPay" ? v => v > 0 ? rupees(v) : "Ahead " + rupees(-v) : rupees;
      const projected = ["loans", "invest", "cash", "toPay", "gold", "goldPaid"].includes(k), red = v => k !== "toPay" && v < -0.5;
      plan[k].forEach((v, i) => put(`b-${k}-${i}`, projected && plan.past[i] ? "—" : fmt(v), red(v) && !(projected && plan.past[i])));
      const t = kind === "sum" ? sum(plan[k]) : plan[k][last];
      put(`b-${k}-t`, fmt(t), red(t));
    }
    for (const s of ["income", "spending", "repay"]) budget[s].forEach((r, i) => put(`b-row-${s}.${i}`, rupees(sum(r.v))));
    put("b-row-gold", count(sum(budget.gold)));
    const tiles = [
      ["Cash ready for gold and stocks", rupees(plan.cash[last]), dir(plan.cash[last]), `In Dec ${budget.year}, if you buy only the gold planned below. Today ${rupees(data.portfolio.cash_inr)}`],
      ["From salary to investments and lenders", rupees(plan.fromSalary), "", "What your plan puts back, repays and leaves over"],
      ["Needed to break even", rupees(Math.max(0, plan.needed)), "", `By Dec ${budget.year}, from salary` + (plan.needed > 0 && plan.monthsLeft ? `: about ${rupees(plan.needed / plan.monthsLeft)} a month` : "") + ". Covers interest and gold paid from your cash"],
      ["Owed to your lenders", rupees(plan.loans[last]), "", `In Dec ${budget.year}, with interest. Today ${rupees(data.portfolio.owed_inr)}`],
      [plan.toPay[last] > 0 ? "Still to pay back" : "Ahead of your loans", rupees(Math.abs(plan.toPay[last])), plan.toPay[last] > 0 ? "dn" : "up",
        `In Dec ${budget.year}, if prices do not move. Today ${rupees(data.portfolio.to_pay_inr)}` + (plan.even >= 0 ? `. Break-even in ${MON[plan.even]}` : "")],
      ["Gold", count(plan.gold[last]) + " g", "", `In Dec ${budget.year}` + (plan.goldTarget ? `. Target ${count(plan.goldTarget)} g` + (plan.goldTarget > plan.gold[last] ? `: ${count(plan.goldTarget - plan.gold[last])} g waiting for a good price` : "") : "")],
    ];
    $("b-tiles").innerHTML = tiles.map(([k, v, cls, help]) => `<div class="stat"><span class="k">${esc(k)}</span><span class="v ${cls}">${v}</span><span class="h">${esc(help)}</span></div>`).join("");
    $("b-warn").innerHTML = plan.warnings.map(w => `<p class="reason">${esc(w)}</p>`).join("");
    $("b-undo").disabled = !undo.length;
  }

  function renderBudget() {
    const el = $("budget");
    const say = html => { el.innerHTML = `<div class="list"><div class="empty">${html}</div></div>`; };
    if (!opts.budgetStore) return say(`<b>Your budget is kept private.</b><br>This site is public, so your salary and spending are not here. Open the
      <a href="https://claude.ai/artifact/FsKgNRnpBnxHpoDboAXfds" target="_blank" rel="noopener">Claude artifact</a> and choose Budget to see and edit them.`);
    if (budgetState === "unavailable") return say("<b>The budget could not be opened.</b><br>Check that you are signed in to Claude, then reload the page.");
    if (budgetState === "slow") return say("<b>Still trying to reach your budget.</b><br>It opens here as soon as it answers.");
    if (budgetState !== "ready") return say("Opening your budget…");
    if (!data.portfolio) return say("The budget needs the portfolio's figures, which are missing from this scan.");
    if (!budget) {
      say(`<b>No budget saved yet.</b><br><button type="button" class="btn" id="b-new">Start an empty one</button>`);
      $("b-new").onclick = () => {
        budget = { year: new Date().getFullYear(), income: [{ name: "Salary", v: zeros() }], spending: [{ name: "Rent", v: zeros() }], repay: [], gold: zeros(), done: zeros() };
        dirty = true; renderBudget(); saveBudget();
      };
      return;
    }
    const b = budget, plan = budgetPlan(b, data.portfolio, data.generated_at);
    const inputs = (key, v, label) => v.map((x, i) => `<td class="num"><input inputmode="decimal" data-k="${key}" data-i="${i}" value="${shown(x)}" aria-label="${esc(label)}, ${MON[i]}"></td>`).join("");
    const row = (s, r, i) => `<tr><th scope="row"><span class="b-name"><input class="b-text" data-name="${s}.${i}" value="${esc(r.name)}" aria-label="Name of this line">
      <button type="button" class="b-x" data-del="${s}.${i}" aria-label="Remove ${esc(r.name)}" title="Remove this line">×</button></span></th>${inputs(`${s}.${i}`, r.v, r.name)}<td class="num tot" id="b-row-${s}.${i}"></td></tr>`;
    const calc = k => `<tr class="calc"><th scope="row">${k === "income" ? "Total money in" : k === "spending" ? "Total spending" : CALC.find(c => c[0] === k)[1]}</th>${MON.map((_, i) => `<td class="num" id="b-${k}-${i}"></td>`).join("")}<td class="num tot" id="b-${k}-t"></td></tr>`;
    const group = (title, add) => `<tr class="group"><th scope="row">${title}</th><td colspan="13">${add || ""}</td></tr>`;
    const lenders = data.portfolio.loans.map(l => `<option value="${esc(l.name)}">${esc(l.name)}</option>`).join("");
    el.innerHTML = `
      <div class="summary six" id="b-tiles"></div>
      <div id="b-warn"></div>
      <div class="b-bar"><button type="button" class="btn ghost" id="b-copy">Copy amount to later months</button>
        <button type="button" class="btn ghost" id="b-undo">Undo</button><span id="b-save" class="lb-help" aria-live="polite">Saved</span></div>
      <div class="list"><div class="table-scroll"><table class="b-table">
        <thead><tr><th>${b.year}, in rupees</th>${MON.map((m, i) => `<th class="num">${m}<label class="b-done"><input type="checkbox" data-done="${i}" ${plan.done[i] ? "checked" : ""} ${plan.past[i] ? "disabled" : ""}> done</label></th>`).join("")}<th class="num">Year</th></tr></thead>
        <tbody>
          ${group("Money in", `<button type="button" class="b-add" data-add="income">+ Add a line</button>`)}${b.income.map((r, i) => row("income", r, i)).join("")}${calc("income")}
          ${group("Spending", `<button type="button" class="b-add" data-add="spending">+ Add a line</button>`)}${b.spending.map((r, i) => row("spending", r, i)).join("")}${calc("spending")}${calc("free")}
          ${group("Repayments", `<select id="b-to" aria-label="Add a repayment"><option value="">+ Add a repayment to…</option>${lenders}<option value="portfolio">Back into the portfolio</option></select>`)}
          ${b.repay.map((r, i) => row("repay", r, i)).join("")}${calc("repay")}${calc("left")}${calc("leftSoFar")}
          ${group("Gold")}<tr><th scope="row">Gold to buy (g)</th>${inputs("gold", b.gold, "Gold to buy in grams")}<td class="num tot" id="b-row-gold"></td></tr>${calc("goldPaid")}${calc("gold")}
          ${group("At the end of each month")}${calc("cash")}${calc("invest")}${calc("loans")}${calc("toPay")}
        </tbody></table></div></div>
      <p class="chart-note">Tap an amount to change it; totals and loans follow, and it saves by itself. Tick "done" once a month's money is in your portfolio figures, so it is not counted twice.
        Repayments are taken at the end of the month. Stock, Bitcoin and gold prices are held at today's level: this is arithmetic, not a forecast. Gold is priced at today's ${rupees(plan.goldPrice)} a gram, before GST and making charges. It is paid from your money for gold first, then from your cash. What you put back and what is left over waits as cash until you buy something. "Still to pay back" is what you owe your lenders minus your stocks, funds, Bitcoin and cash.
        Only you can see this tab.</p>`;
    recalcBudget();

    el.querySelectorAll("input[data-k]").forEach(x => {
      const get = () => listOf(budget, x.dataset.k)[+x.dataset.i];
      x.onfocus = () => { cell = { k: x.dataset.k, i: +x.dataset.i }; x.value = plain(get()) || ""; x.select(); };
      x.onblur = () => { x.value = shown(get()); };
      x.onchange = () => {
        cell = { k: x.dataset.k, i: +x.dataset.i };
        const v = readNumber(x.value);
        if (v == null) { saveNote("That is not a number, so it was not changed.", true); return; }
        if (v !== get()) edit(bb => { listOf(bb, x.dataset.k)[+x.dataset.i] = v; });
      };
      x.onkeydown = e => { if (e.key === "Enter") x.blur(); };
    });
    el.querySelectorAll("[data-name]").forEach(x => x.onchange = () => { const [s, i] = x.dataset.name.split("."); edit(bb => { bb[s][+i].name = x.value.trim() || "Unnamed"; }); });
    el.querySelectorAll("[data-del]").forEach(x => x.onclick = () => { const [s, i] = x.dataset.del.split("."); cell = null; edit(bb => { bb[s].splice(+i, 1); }, true); saveNote("Line removed. Undo brings it back."); });
    el.querySelectorAll("[data-add]").forEach(x => x.onclick = () => edit(bb => { bb[x.dataset.add].push({ name: "New line", v: zeros() }); }, true));
    el.querySelectorAll("[data-done]").forEach(x => x.onchange = () => edit(bb => { bb.done[+x.dataset.done] = x.checked ? 1 : 0; }));
    $("b-to").onchange = e => { const to = e.target.value, name = e.target.selectedOptions[0].textContent; if (to) edit(bb => { bb.repay.push({ name: to === "portfolio" ? name : "Repay " + name, to, v: zeros() }); }, true); };
    $("b-copy").onclick = () => {
      if (!cell) { saveNote("Tap an amount first, then copy it."); return; }
      const { k, i } = cell;
      edit(bb => { const v = listOf(bb, k); for (let j = i + 1; j < 12; j++) v[j] = v[i]; }, true);
    };
    $("b-undo").onclick = () => { if (!undo.length) return; budget = undo.pop(); cell = null; dirty = true; renderBudget(); saveNote("Saving…"); saveBudget(); };
  }

  /* ---------- page ---------- */
  function renderMeta() {
    $("meta").innerHTML =
      Object.values(data.markets).map(m =>
        `<div><span class="dot ${m.status === "open" ? "open" : ""}"></span>${esc(m.name)} <b>${esc(m.status)}</b> · prices of ${esc(m.last_bar_date)}</div>`).join("") +
      `<div>Last scan <b>${new Date(data.generated_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</b></div>`;
  }

  function renderSummary() {
    const c = { BUY: 0, NEAR: 0, NEUTRAL: 0, EXCLUDED: 0 };
    data.stocks.filter(inMarket).forEach(r => { c[view(r).status]++; });
    const tiles = [
      ["BUY", "buy", "Buy zone", "At or below a buy line"],
      ["NEAR", "near", "Near", `Within ${data.config.near_sigma}σ of the buy line`],
      ["NEUTRAL", "", "Waiting", "Valid channel, not cheap yet"],
      ["EXCLUDED", "off", "Excluded", "Fails a channel rule"],
    ];
    $("summary").innerHTML = tiles.map(([k, cls, label, help]) =>
      `<button type="button" class="stat ${cls}" data-f="${k}"><span class="k">${label} · ${win === "main" ? "main" : win + "y"}</span><span class="v">${c[k]}</span><span class="h">${help}</span></button>`
    ).join("");
    $("summary").querySelectorAll(".stat").forEach(b => b.onclick = () => { filter = b.dataset.f; renderChips(); renderRows(); });
  }

  function renderMarket() {
    const count = k => data.stocks.filter(r => k === "ALL" || r.market === k).length;
    $("market").innerHTML = `<span class="lb-label">Market</span>` + MARKETS.map(([k, label]) =>
      `<button type="button" class="seg" data-m="${k}" aria-pressed="${k === market}">${label} <span class="n">${count(k)}</span></button>`).join("");
    $("market").querySelectorAll(".seg").forEach(b => b.onclick = () => {
      market = b.dataset.m;
      try { localStorage.setItem("sigma.market", market); } catch (e) { /* storage blocked */ }
      renderMarket(); renderSummary(); renderRows();
      if (!data.stocks.some(r => r.ticker === selected && inMarket(r))) select(firstPick(), false);
    });
  }

  /* The stock closest to (or deepest in) its buy zone in the chosen market. */
  const firstPick = () => {
    const rows = data.stocks.filter(inMarket);
    return (rows.find(s => s.z != null && s.status !== "EXCLUDED") || rows[0] || {}).ticker;
  };

  function renderLookback() {
    $("lookback").innerHTML = `<span class="lb-label">Channel lookback</span>` + WINDOWS.map(([k, label]) =>
      `<button type="button" class="seg" data-w="${k}" aria-pressed="${k === win}">${label}</button>`).join("") +
      `<span class="lb-help">${win === "main" ? "Main = 10 years, or the longest your ticker has" : "Showing every stock on its " + win + "-year channel"}</span>`;
    $("lookback").querySelectorAll(".seg").forEach(b => b.onclick = () => {
      win = b.dataset.w;
      try { localStorage.setItem("sigma.win", win); } catch (e) { /* storage blocked */ }
      renderLookback(); renderSummary(); renderRows();
      if (selected) renderDetail(selected), drawChart();
    });
  }

  function renderChips() {
    $("chips").innerHTML = FILTERS.map(([k, label]) =>
      `<button type="button" role="tab" class="chip" data-f="${k}" aria-selected="${k === filter}">${label}</button>`).join("");
    $("chips").querySelectorAll(".chip").forEach(b => b.onclick = () => { filter = b.dataset.f; renderChips(); renderRows(); });
  }

  function visibleRows() {
    let rows = data.stocks.filter(inMarket).map(r => [r, view(r)]).filter(([r, v]) =>
      filter === "ALL" ? true : filter === "MINE" ? r.mine :
      filter === "ACTIONABLE" ? (v.status === "BUY" || v.status === "NEAR") : v.status === filter);
    if (query) {
      const q = query.toLowerCase();
      rows = rows.filter(([r]) => r.ticker.toLowerCase().includes(q) || (r.name || "").toLowerCase().includes(q));
    }
    if (sortKey) {
      rows.sort(([, a], [, b]) => {
        const va = a[sortKey], vb = b[sortKey];
        if (va == null && vb == null) return 0;
        if (va == null) return 1;
        if (vb == null) return -1;
        if (sortKey === "status") return (ORDER[va] - ORDER[vb]) * sortDir;
        return (typeof va === "string" ? va.localeCompare(vb) : va - vb) * sortDir;
      });
    } else {
      const gap = v => v.z == null ? 99 : v.z - v.buy_sigma;
      rows.sort(([, a], [, b]) => (ORDER[a.status] - ORDER[b.status]) || (gap(a) - gap(b)));
    }
    return rows;
  }

  function renderRows() {
    const rows = visibleRows();
    if (!rows.length) {
      const msg = filter === "ACTIONABLE"
        ? `No stock is in or near its buy zone on the ${win === "main" ? "main" : win + "-year"} channel. Cash is a position too.`
        : "No stocks match this filter.";
      $("rows").innerHTML = `<tr><td colspan="8" class="empty">${msg}</td></tr>`;
      return;
    }
    $("rows").innerHTML = rows.map(([r, v]) => `
      <tr data-t="${esc(r.ticker)}" tabindex="0" class="${selected === r.ticker ? "sel" : ""}">
        <td><span class="tk">${symbol(r.ticker)}</span>${exTag(r)}<span class="nm">${esc(r.name)}</span></td>
        <td class="hide-s">${tierLabel(r)}</td>
        <td class="num">${money(r.price, r)}<br><span class="chg ${r.change_pct > 0 ? "up" : r.change_pct < 0 ? "dn" : ""}">${pct(r.change_pct)}</span></td>
        <td>${gauge(v)}</td>
        <td class="num hide-s">${money(v.buy_line, r)}</td>
        <td class="num">${v.status === "BUY" ? "in zone" : pct(v.dist_to_buy_pct == null ? null : -v.dist_to_buy_pct)}</td>
        <td class="num hide-s">${pct(v.upside_to_reg_pct)}</td>
        <td>${statusPill(v)}</td>
      </tr>`).join("");
    $("rows").querySelectorAll("tr[data-t]").forEach(tr => {
      tr.onclick = () => select(tr.dataset.t, true);
      tr.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(tr.dataset.t, true); } };
    });
  }

  const fact = (label, value) => `<div><dt>${label}</dt><dd>${value}</dd></div>`;

  function renderDetail(ticker) {
    const r = data.stocks.find(s => s.ticker === ticker);
    if (!r) return;
    const v = view(r);
    $("d-ticker").innerHTML = `${symbol(r.ticker)}${exTag(r)} ${statusPill(v).replace(/<div class="why">.*<\/div>/, "")}`;
    $("d-name").innerHTML = esc(`${r.name}${r.market_cap ? " · " + bigMoney(r.market_cap, r) : ""}${r.rank ? " · #" + r.rank + (india(r) ? " in India" : " in the US") + " by market cap" : ""}`)
      + (r.mine ? ` · <span class="tier mine">your ticker</span>` : "");
    $("tv-link").href = tvUrl(r);
    const levels = r.buy_levels || [v.buy_sigma];
    $("facts").innerHTML = v.z == null ? "" :
      fact("Channel", `${winLabel(r)}${r.short_channel && win === "main" ? " (short)" : ""}`) +
      fact("Price", money(r.price, r)) +
      fact("Position", sig(v.z)) +
      levels.map(l => fact(`Buy line ${lvl(l)}`, money(v.buy_lines ? v.buy_lines[String(l)] : v.buy_line, r))).join("") +
      fact("Target (regression)", money(v.reg, r)) +
      fact("Upside to target", pct(v.upside_to_reg_pct)) +
      fact("Trend growth / yr", pct(v.slope_pct_per_year));
    const old = $("detail").querySelector(".reason");
    if (old) old.remove();
    if (v.status === "EXCLUDED") $("facts").insertAdjacentHTML("afterend", `<p class="reason">Excluded on the ${winLabel(r)} channel: ${esc(v.reason)}</p>`);
  }

  async function select(ticker, scroll) {
    if (!data.stocks.some(s => s.ticker === ticker)) return;
    selected = ticker;
    document.querySelectorAll("#rows tr, #portfolio tr[data-t]").forEach(tr => tr.classList.toggle("sel", tr.dataset.t === ticker));
    renderDetail(ticker);
    if (scroll) $("detail").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
    const req = ++chartReq;
    const c = await opts.loadChart(ticker).catch(() => null);
    if (req !== chartReq) return;
    chartData = c;
    drawChart();
  }

  function drawChart() {
    const el = $("chart");
    if (chart) { chart.remove(); chart = null; }
    el.innerHTML = "";
    const c = chartData;
    const r = data.stocks.find(s => s.ticker === selected);
    if (!window.LightweightCharts) { el.innerHTML = `<div class="empty">The chart library did not load.</div>`; return; }
    if (!c || !r) { el.innerHTML = `<div class="empty">${esc(opts.noChartText || "No chart data for this ticker.")}</div>`; return; }

    chart = LightweightCharts.createChart(el, {
      autoSize: true,
      layout: { background: { type: "solid", color: css("--panel") }, textColor: css("--muted"), fontFamily: css("--f-mono") },
      grid: { vertLines: { color: css("--gauge") }, horzLines: { color: css("--gauge") } },
      rightPriceScale: { borderColor: css("--line") },
      timeScale: { borderColor: css("--line") },
      crosshair: { mode: 0 },
    });
    const yw = win === "main" ? r.main_window : win;
    const n = yw ? winBars(yw, r) : null;
    const ch = n ? channel(c.c, n) : null;
    if (ch) {
      const start = c.c.length - n;
      const line = (k, color, style, width) => {
        const s = chart.addLineSeries({ color, lineWidth: width || 1, lineStyle: style, priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false });
        const pts = [];
        for (let i = 0; i < n; i++) pts.push({ time: c.d[start + i] * 86400, value: +(ch.intercept + ch.slope * i + k * ch.sigma).toFixed(2) });
        s.setData(pts);
      };
      line(2, css("--off"), 2); line(1, css("--off"), 2);
      line(0, css("--accent"), 0, 2);
      line(-3, css("--near"), 2); line(-4, css("--buy"), 2);
    }
    const price = chart.addLineSeries({ color: css("--fg"), lineWidth: 1.5, priceLineVisible: false });
    price.setData(c.d.map((d, i) => ({ time: d * 86400, value: c.c[i] })));
    if (ch && win !== "main" && +win < 10) {
      // focus on the window, with a little history before it
      const from = c.d[Math.max(0, c.c.length - Math.round(n * 1.25))] * 86400;
      chart.timeScale().setVisibleRange({ from, to: c.d[c.d.length - 1] * 86400 });
    } else chart.timeScale().fitContent();
    $("chart-note").textContent = ch ? "" :
      yw ? `Not enough history for a ${yw}-year channel yet: price only.` : "Not enough history for any channel yet: price only.";
  }

  async function copyPrompt() {
    const r = data && data.stocks.find(s => s.ticker === selected);
    if (!r) return;
    const text = (r.market === "CRYPTO" ? data.crypto_prompt_template : data.prompt_template).replace(/\{name\}/g, r.name).replace(/\{ticker\}/g, r.ticker);
    const t = $("toast");
    try {
      await navigator.clipboard.writeText(text);
      t.textContent = `Prompt for ${r.ticker} copied. Paste it into an AI assistant with web search turned on.`;
    } catch {
      t.textContent = "Copying is blocked here. Select the prompt below and copy it manually.";
      const pre = document.createElement("pre");
      pre.style.cssText = "white-space:pre-wrap;font-size:12px;margin:0";
      pre.textContent = text;
      t.after(pre);
    }
    t.hidden = false;
    setTimeout(() => { t.hidden = true; }, 6000);
  }

  async function refresh(first) {
    try {
      data = await opts.load();
    } catch (e) {
      if (first) $("meta").innerHTML = `<span class="err">Could not load the scan (${esc(e.message)}). It appears after the first scheduled run.</span>`;
      return;
    }
    if (!data || !data.stocks) return;
    renderHealth(); renderMeta(); renderViews(); renderHidden(); renderPortfolio(); if (first) { renderBudget(); openBudget(); } renderMarket(); renderLookback(); renderSummary(); renderChips(); renderRows();
    const keep = selected && data.stocks.some(s => s.ticker === selected);
    const held = page === "portfolio" && topHolding();
    const pick = keep ? selected : held ? held.ticker : firstPick();
    if (pick) select(pick, false);
  }

  function start(o) {
    opts = o;
    $("copy-prompt").onclick = copyPrompt;
    $("search").oninput = e => { query = e.target.value.trim(); renderRows(); };
    document.querySelectorAll("th[data-k]").forEach(th => {
      th.tabIndex = 0;
      const go = () => {
        const k = th.dataset.k;
        sortDir = sortKey === k ? -sortDir : 1; sortKey = k;
        document.querySelectorAll("th").forEach(x => x.removeAttribute("aria-sort"));
        th.setAttribute("aria-sort", sortDir > 0 ? "ascending" : "descending");
        renderRows();
      };
      th.onclick = go;
      th.onkeydown = e => { if (e.key === "Enter") go(); };
    });
    const redraw = () => { if (selected && chartData) drawChart(); };
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", redraw);
    new MutationObserver(redraw).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    document.addEventListener("visibilitychange", () => { if (document.hidden) saveBudget(); });
    refresh(true);
    if (o.refreshMs) setInterval(() => refresh(false), o.refreshMs);
    if (o.staleCheck) setInterval(() => data && renderHealth(), 60000);
  }

  window.SigmaApp = { start, refresh: () => opts && refresh(false), channel, budgetPlan };
})();
