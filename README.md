# Sigma Channel Watch

This repo automates the "standard deviation channel" strategy from a Revelio Trading video. It runs for free on GitHub Actions and works like this:

- **Watchlist:** primary listings only, from the TradingView screener, refreshed weekly:
  - US stocks with a market cap of at least $50B,
  - Indian stocks (NSE, or BSE if that is the main listing) of at least ₹20,000 crore. REITs and infrastructure trusts are left out,
  - plus your own tickers, including Bitcoin (`BTC-USD`).
- **Indicator:** a 2,500-day (about 10-year) linear-regression channel on daily closes, with ±σ lines. It matches TradingView's *Standard Deviation Channel*. It was checked against the video's trades: MSFT crossed −3σ on 2026-03-27 and reached the regression line on 2026-08-03, and META crossed −4σ in June 2022.
- **Buy zone:** the top 10 by market cap in each market enter at **−3σ**, every other stock at **−4σ**.
- **Excluded stocks:**
  - fewer than 2,500 daily bars of history,
  - the channel is flat or slopes down,
  - the buy line is below zero,
  - Yahoo's price history disagrees with TradingView's by more than 20% over that window. Yahoo misses some Indian bonus issues and demergers, which would otherwise look like a crash and a false buy signal.
- **Take profit:** a stock you hold touches the **regression line**.
- **Re-check reminder:** every 90 days per holding, re-run the fundamental check. Failing it is the only reason to sell at a loss.

A scan runs **every 10 minutes during NSE hours (09:15–15:30 IST) and NYSE hours**, and Bitcoin **every hour** the rest of the time, weekends included. It publishes the dashboard to GitHub Pages and sends alerts **only when something changes**, by email, Telegram and WhatsApp.

Everything is free:
- GitHub Actions (unlimited minutes on public repos) and GitHub Pages
- Yahoo Finance data through `yfinance`
- the TradingView screener API
- Gmail SMTP
- the Telegram Bot API
- CallMeBot

## Setup

### 1. Turn on GitHub Pages
Do this after the first workflow run has created the `gh-pages` branch:
1. Open **Settings → Pages**.
2. Under **Source**, choose *Deploy from a branch*.
3. Pick **gh-pages** and **/(root)**.

The dashboard is then at `https://<your-user>.github.io/stock-channel-alerts/`.

### 2. Add secrets
Go to **Settings → Secrets and variables → Actions → New repository secret**. Every channel is optional, so set up whichever ones you want.

| Secret | How to get it |
|---|---|
| `GMAIL_USER` | Your Gmail address. |
| `GMAIL_APP_PASSWORD` | Turn on 2-Step Verification for your Google account, then go to https://myaccount.google.com/apppasswords and create one. The 16 letters go here. |
| `ALERT_EMAIL_TO` | Where to send alerts. Defaults to `GMAIL_USER`. |
| `TELEGRAM_BOT_TOKEN` | In Telegram, message **@BotFather**, send `/newbot`, and copy the token. |
| `TELEGRAM_CHAT_ID` | Send any message to your new bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id`. |
| `CALLMEBOT_PHONE` | Your WhatsApp number with country code, e.g. `+919876543210`. |
| `CALLMEBOT_APIKEY` | Add +34 644 66 32 62 to your contacts and send it *"I allow callmebot to send me messages"* on WhatsApp. The reply contains your API key. Instructions: https://www.callmebot.com/blog/free-api-whatsapp-messages/ |

### 3. Test
1. Open **Actions → scan → Run workflow**.
2. Tick **test_alerts** and run it.

You should get a test message on every channel you configured, and the dashboard updates.

## Run locally
```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
```
```bash
.venv/bin/python -m tests.test_engine
```
```bash
.venv/bin/python -m engine.run --out out --force --dry-run
```
```bash
cp site/* out/ && python3 -m http.server 8765 --directory out
```

## Settings
`config.yml` holds:
- the lookback windows (`windows_years`)
- the σ levels and the "near" band
- the markets, each with its market-cap minimum, and the top-N tier size
- the re-check interval
- **your own tickers** (`my_tickers`) and their alert levels (`my_buy_levels`)

To add or remove a ticker, edit `my_tickers` and push. Indian tickers need Yahoo's suffix: `RELIANCE.NS` for NSE, `.BO` for BSE. Crypto uses `BTC-USD`.

**Windows and alerts:**
- Every ticker is scanned on its 10, 7, 5, 3 and 1-year channels.
- A buy alert fires when the price is at or below a buy line on **any** of them.
- Alerts are tracked separately for each ticker, window and level, and re-arm after the price climbs 0.5σ back above that line.
- Watchlist stocks need 10 years of history to qualify, as in the video.
- Your tickers use the longest window they have data for.

**Portfolio:** `portfolio.yml` holds your cash and holdings (quantity, average buy price, buy date and an optional target weight). It is public, like the rest of this repo. It drives:
- the dashboard's **Portfolio** tab: value and gain in rupees, weights, drift from target, and the trade that would bring a holding back once it drifts more than `rebalance_band_pct` points,
- take-profit alerts and the 90-day re-check reminders,
- review flags: take-profit line reached, re-check due, channel no longer valid.

`cash` is money to invest; `gold_money` is kept for buying gold and shown separately. Loans go under `loans`: simple interest within a year, added to the balance at each loan's year end. The tab shows what is owed, what is left after the loans, and what is still to pay back: loans minus stocks, funds, crypto and cash, without gold coins or `gold_money`, in total and per lender (shared by what each is owed).

Physical gold is `GOLD-24K` with the quantity in grams, valued at MCX's 1-gram gold contract (no GST or making charges). `buy_currency: INR` is for a dollar-priced holding bought in rupees, such as Bitcoin.

A holding that is not on the watchlist is scanned anyway. A mistake in the file shows up as a failed health check.

**Budget:** a month-by-month plan (money in, spending, repayments, gold) that also works out what is owed and invested at the end of each month. It is only in the Claude artifact, stored in the artifact's own private database, never in this repo or on the public site.

**Crypto years:** Bitcoin trades every day, so its windows use 365 bars a year (10 years = 3,650 bars) instead of 252.

**Dashboard lookback buttons:** *Main · 10y · 7y · 5y · 3y · 1y*. They recalculate the lines and the table instantly in your browser.

## Is everything working?
- **Health bar at the top of the dashboard:**
  - Green means all checks pass.
  - Amber or red names the problem. Open **Details** for the full list: fresh prices, stock count, missing prices, missing bars in the last 10 sessions, channel math, the MSFT known answer, chart files, alert channels and screener age.
  - If Yahoo is missing a single day for a few stocks, the bar stays green and Details lists them. It turns amber when a stock misses 2 or more of its last 10 sessions, or when more than 5 stocks have a gap.
  - It turns red if no scan has run for 60 minutes during market hours.
- **Failure alerts:** any failing check sends one Telegram/email alert per day, and an "all clear" when it recovers.
- **Daily summary:** one message after each market's close (NSE and NYSE). **If it doesn't arrive, something is wrong.**
- **Fire drill:** run **Actions → scan → Run workflow** with `simulate = stale`. You should get a red health bar and one failure alert. The next normal run sends the all-clear.
- **GitHub emails:** keep the email for failed workflow runs turned on (GitHub → Settings → Notifications → Actions).

## Limits
- **How the 10-minute scans keep going:** GitHub's own schedule fires only about once a day, so one workflow run scans every 10 minutes for about 5 hours 20 minutes, then starts the next run itself (the "relay"). When no stock market is open it scans Bitcoin once an hour, so the relay runs around the clock, weekends included. If it ever stops, the cron schedule starts it again. (Without a 24/7 market in config.yml it would stop before breaks longer than `relay.max_gap_hours`.) In **Actions** you will usually see one run in progress and, near the end of it, the next one queued. A manual **Run workflow** joins the queue behind the running relay.
- Yahoo Finance and the TradingView screener are unofficial free sources and can change or rate-limit. If a scan fails, you get one alert per day.
- The Indian holiday calendar comes from `pandas_market_calendars`, which covers 2027. Update that package each December for the next year's NSE holidays.
- CallMeBot is a free relay for personal use. Telegram is the most reliable push channel.
- The fundamental check is not automated. Each BUY alert includes a ready-made prompt to paste into an AI assistant with web search turned on.

Educational tool for your own rules. Not financial advice.
