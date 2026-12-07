# Handover notes: how this bot works and how to keep it running

Written 15 Nov 2026 for whoever maintains this next (a person or another AI model). Read this first.

## What it is
A signal and paper-trading bot. It never places real trades.
- **Scanner** (`scanner/`, Python, GitHub Actions): every 15 minutes scores about 170 crypto pairs and 700 stocks,
  gathers market context, runs the paper accounts, and posts the result to the dashboard.
- **Dashboard** (`worker/`, Cloudflare Worker + KV): shows signals, context, paper accounts and the owner's real
  positions; checks real positions every minute; sends Telegram messages; starts each scan on GitHub.
- **Research** (`research/`): backtests that decide which rules the paper accounts may trade. Findings: `research/RESULTS.md`.

## The findings that drive everything (do not skip)
1. No tested rule predicts crypto. Short timeframes lose to fees. Daily trend rules made money until 2022, about zero since.
2. On stocks, entry signals do not beat random entries. Profit comes from being invested in stocks that are in an
   uptrend. The best consistent rule is the 200-day trend (buy on a close above the 200-day average, sell on a close below).
3. Market context (Fear & Greed, S&P 500, VIX, dollar, yields, stablecoins) did not help reliably. One exception:
   crypto breakouts opened while Bitcoin was lower than 30 days earlier lost in every period.
4. Partial profit-taking and tight targets made results worse. Short selling lost.

If someone proposes a new rule, the bar is: test it in `research/` on a bias-free universe, choose on the older
data, judge on the latest quarter, compare with **random entries using the same exit**, and measure profit **per day
held**. Rules that only beat zero in a rising market are not an edge. Two earlier "winners" died on exactly these checks.

## Telegram signals
`scanner/tg_signals.py` reads the channels listed in `scanner/config.json` (`telegram.channels`) at every scan and copies
their signals into the account named in `telegram.account` (the crypto account), all channels as one feed. Numeric
channel ids are private channels read through a reader account (Telethon, secrets `TG_API_ID`, `TG_API_HASH`,
`TG_SESSION`); names are public channels read from `https://t.me/s/<name>`. If Telegram logs the reader out, the scan
log says "TG_SESSION is no longer valid": make a new session string with `tools/make_tg_session.py`
(run on the owner's computer) and replace the secret. The dashboard lists recognised posts and the posts it could not read.

## Where things are set
- `scanner/config.json`: everything tunable. `paper.rules` (stock account), `paper.accounts.crypto` (experiment),
  `account` (sizes shown on signal cards), `universe`, `context_note`.
- `scanner/paper.py`: the paper engine (entries, sizing, exits, accounts). `tests/test_paper.py` checks its maths:
  run `python tests/test_paper.py` after any change.
- `scanner/scan.py`: data, scoring, setups (`setups()`), verdicts (`load_verdicts()`), the self-check (`pause_stale_rules()`).
- `scanner/context.py`: market context sources and flags.
- `worker/src/index.js` and `page.js`: dashboard backend and page.
- GitHub secrets: `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `DASH_PASSWORD`, `INGEST_TOKEN`, `TG_TOKEN`,
  `TG_CHAT`, `DASH_DOMAIN`, `GH_DISPATCH_TOKEN`.

## What runs by itself
| What | When | Where to look if it stops |
|---|---|---|
| Market scan | every 15 minutes (started by the dashboard) | Actions, "Scan markets" |
| Stock list refresh | nightly | Actions, "Update stock list" |
| Research re-run and rule self-check | 1st of each month | Actions, "Research backtest" |
| Weekly report | Sundays 17:00 UTC, Telegram | Cloudflare, Workers, bot-crst, Logs |
| Stalled-scan warning | Telegram, when no scan for 3 hours | usually an expired `GH_DISPATCH_TOKEN` |

## Routine upkeep
- **`GH_DISPATCH_TOKEN` expires.** Renew it on GitHub (fine-grained token, this repo only, Actions: read and write),
  update the secret, run "Deploy dashboard". Until then scans fall back to once an hour.
- **GitHub disables schedules after 60 days without repo activity** on public repos. The nightly stock-list commit
  normally keeps it active.
- **Testing changes:** `python scanner/scan.py --demo` runs offline on random data and writes `data/latest.json` and
  `data/paper.json`. `cd worker && npx wrangler dev --local` serves the dashboard locally (needs `.dev.vars` with
  `INGEST_TOKEN` and `DASH_PASSWORD`).
- **Changing paper rules does not reset the accounts.** Open trades keep the parameters they were opened with.
  "Reset the test" on the dashboard clears everything.

## Kraken copying (added 6 Dec 2026)
`scanner/live.py` copies chosen paper trades of the crypto account to Kraken Futures (config `live`). Kraken retired its public demo
(demo-futures.kraken.com) on 14 July 2026, so Aleksandrs chose a small REAL test: 50 EUR in a separate derivatives
wallet, `mode: real`, `scale: auto` (live value / paper balance) x `risk_mult` 2 (his choice, 7 Dec), max 3x leverage, 8% daily loss limit, secrets `KRAKEN_KEY` / `KRAKEN_SECRET`. Each scan:
closes live trades whose paper trade closed, moves the stop when the paper stop moves, and copies NEW paper trades
(under 30 minutes old, price within 0.5% of the paper entry) from the sources listed in `live.sources`, with the stop
and one take-profit per target placed on the exchange. One live trade per coin. A failed stop order closes the trade
at once; a 5% daily loss stops new trades. Events go to Telegram ("[DEMO] Kraken: ...") and `account.live`.
Check the connection with the "Kraken check" workflow. Real money needs `mode: real`, the `KRAKEN_KEY` /
`KRAKEN_SECRET` secrets (trade permission only, never withdrawal) and Aleksandrs's explicit decision; set `scale` to
live capital / paper equity. Why Kraken: under MiCA (July 2026) Binance left the EU and only a few venues may offer
crypto futures (needed for shorts) to EU retail; Kraken is one. Bybit EU is spot only.

Daily loss limit lesson (7 Dec 2026): the limit compared the account value with the day's start, so money moved
OUT of the derivatives wallet (Aleksandrs bought GRAM) looked like an 8% loss and paused copying all day; 3 trades were
missed. Fix: until the first live trade of the day, the start value follows the account (`opened_today`).

## Order book experiment (added 7 Dec 2026)
Aleksandrs asked whether the bot reads buy and sell orders (the order book). It does not decide on it: research says
book imbalance predicts only seconds to minutes ahead, walls are often fake, and there is no free history to backtest.
Instead `live.record_books()` stores a Kraken Futures order book snapshot (buy vs sell USD within 0.5% and 1% of the
mid price, `agree` = imbalance in the trade's direction) on every new crypto paper trade, and the closed trade keeps it.
It changes no trade. "Diagnose paper test" prints lines "BOOK crypto: book agreed / neutral / disagreed" with average R.
Judge after 50+ closed trades with a snapshot; only if "agreed" clearly beats "disagreed" consider using it as a filter.

## Known limits
- Free data: stock prices are delayed about 15 minutes; Binance futures data (funding) is blocked from GitHub's servers.
- Daily rules must decide once per daily bar; the engine enforces this via the bar time (`entry_bar`, `last_exit_bar`). Use the simple 200-day average, not the exponential one: the exponential one depends on how much history was downloaded and flipped between scans in live use.
- A stock that drops out of the daily stock list while held is no longer scanned, so its "close below the 200-day
  average" exit cannot fire. Its safety stop and time limit still apply.
- Backtests ignore slippage and use today's liquid stocks (survivorship bias). Real results will be worse.
- Headline sentiment is word counting. An AI news reader was considered and not built (needs a paid API key,
  cannot be backtested).

## Before real money
Wait for at least 50 closed paper trades per account and compare the average result with the backtest expectation
in the weekly report. Nothing here has been shown to beat simply holding an index fund.
