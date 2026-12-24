# Handover for Claude sessions

Owner: Aleksandrs (Tallinn, Estonia). Not a programmer, but analytical and fluent with Excel. Explain changes in plain
words, give click-by-click steps for anything he has to do in GitHub or Cloudflare, and never ask him to edit code.
No em dashes in text written for him (use commas or parentheses).

This repo holds two independent tools. Ask which one is meant if it is unclear, and never change the other one by accident.

| Tool | Folders and workflows | Docs |
|---|---|---|
| Trading signal bot (crypto and stocks) | `scanner/`, `worker/`, `research/`, `data/`, `scan.yml`, `deploy.yml`, `research*.yml`, `universe.yml`, `diagnose.yml` | `README.md`, `MAINTENANCE.md` |
| **Odds watch** (sports betting value bets and arbitrage) | `odds/`, `odds-worker/`, `tests/test_odds.py`, `tests/odds_fixture.json`, `odds-scan.yml`, `odds-deploy.yml` | `odds/README.md` |

The trading bot section comes first, then Odds watch.

# Trading signal bot

Read `MAINTENANCE.md` (how it works, upkeep) and `research/RESULTS.md` (what was tested and why the rules are what they
are) before changing anything. A signal and paper-trading bot. Since 6 Dec 2026 it can copy chosen paper trades to Kraken Futures (`scanner/live.py`,
config `live`), with a small REAL test account (50 EUR, his decision on 6 Dec 2026; Kraken has no public demo since July 2026).
Nothing trades until the `KRAKEN_KEY` / `KRAKEN_SECRET` secrets exist; see MAINTENANCE.md "Kraken copying".

## How it runs
- **Scanner** (`scanner/scan.py`) in GitHub Actions (`scan.yml`), started every 15 minutes by the dashboard Worker's
  cron through the GitHub API (`GH_DISPATCH_TOKEN`); hourly GitHub schedule as fallback. Scores about 170 crypto
  pairs and about 700 US and European stocks on 1h, 4h and 1d, gathers market context (`scanner/context.py`), runs
  the paper accounts (`scanner/paper.py`), reads Telegram (`scanner/tg_signals.py`) and posts everything to the dashboard.
- **Dashboard** (`worker/`, Cloudflare Worker `bot-crst`, KV) at `https://bot-crst.ahorsun.workers.dev`, password
  `DASH_PASSWORD`. Paper state is in KV key `paper`; the scanner reads it via `/api/paper` and posts back to `/api/ingest`
  with `INGEST_TOKEN`. Also: real-position tracking checked every minute, Telegram alerts for every paper trade, a
  weekly report (Sundays 17:00 UTC) and a warning if no scan arrives for 3 hours.
- **Research** (`research/`) re-runs monthly (1st of the month); `pause_stale_rules()` pauses a paper rule whose kind
  of trade no longer shows a profit.
- `diagnose.yml` (run by hand) prints all paper trades to its log; use it to investigate results. Repo and logs are
  PUBLIC: never print Telegram post text or secrets in logs (counts only).

## Paper accounts (all rules in `scanner/config.json`)
1. **Stocks (200-day trend)**: buy after 2 daily closes above the 200-day SIMPLE average, sell after 2 closes below.
   US risk 0.75% per trade, Europe 0.5%, no leverage. Reset by Aleksandrs on 23 Nov 2026 after the fix below.
   On 25 Nov: 18 open trades, equity 1,017. Expect about 1 winner in 4.
2. **Crypto (bot rule + Telegram)**, one account, two sources, dashboard shows results by source:
   - Bot rule (experiment): daily volatility breakout on the top 80 coins, only while Bitcoin is higher than 30 days
     ago (`btc_30d_up`). That gate has been False since mid-November, so no rule trades; this is intended.
   - Telegram feed: the owner's two channels by the same author, read as ONE feed (a coin posted in both opens one
     trade): `-1001299359703` "Miloslavski" and `-1002106711314` "📈". Private, so read through a separate reader
     account (Telethon; secrets `TG_API_ID`, `TG_API_HASH`, `TG_SESSION`) that Aleksandrs set up on a spare SIM.
     Trades: entry in zone or limit order (24 h), 1% risk to the posted stop (5% default), equal part off at each
     target, stop to entry after target 1, 7-day limit, "close" posts honoured.

## How the author posts signals (solved 25 Nov 2026)
His signals are **screenshots of his own open position** in an exchange app (coin, Short/Long, leverage, Entry Price,
Mark Price, Est. Liq. Price, "TP/SL Entire position: 71.000/--"), with a short caption such as "присоединяйтесь"
("join in"). Text-only posts are commentary. The reader downloads pictures of NEW posts, reads them with RapidOCR
(`scanner/ocr.py`, pip `rapidocr-onnxruntime`) and `parse_position_screenshot` turns them into a signal that is joined
at the live price (`market: True`). No stop in his screenshots usually, so the 5% default stop applies.
Check after the next posts: the scan log line "(N new pictures read), M look like trade signals", and on the dashboard
the "Telegram signals seen" and "Posts the bot could not read" lists. If his app shows a closed-position screenshot,
`parse_position_screenshot` treats "Closed"/"Close price" without "Mark Price" as a close instruction; confirm with a
real example when one appears. Never commit his screenshots or their text to this public repo.

**First live results (23 Nov to 1 Dec 2026):** 9 trades copied from his posts, 3 won, -33.6 USD (-3.4%), sum -3.39R.
He flipped long/short on ZEC seven times in four days. Causes found: (1) his screenshots usually show a position
already in profit, so joining at the live price meant chasing a move that was over (fixed: join only within 0.5% of
his entry, otherwise a 24 h limit order at his entry); (2) a "Close Short" screenshot closed our LONG on the same coin
(fixed: closes match the side); (3) his calls play out within minutes, while the bot reads every 15 minutes, so speed
is a hard limit of this setup; (4) he posts his wins, so his claimed results are not a fair record. Judge the feed
after 30+ copied trades; if it still loses, tell Aleksandrs plainly.

## Learning which sources to trust (added 2 Dec 2026)
The crypto account has `"adaptive": true`: `paper.source_table()` scores every source (each Telegram channel,
"Telegram: <name>", and each bot rule) from its closed trades and scales its risk per trade. Nothing changes before 20
closed trades; then multiplier = 1 + 4 x (sum of R / (n + 20)), between 0.25x and 2x; paused after 30+ trades if that
shrunk average is -0.15 or worse. The dashboard shows "Stake now" per source; Telegram announces status changes.
Aleksandrs asked for a bot that keeps learning; this is the deliberate, slow form of it.
Since 22 Dec 2026 longs and shorts of each source also have their own record (`source · long/short` in `sources`,
`paper.stake_entry`): once a direction has 20 closed trades, its own record sets its stake; a paused source restarts
only a direction whose own average is positive. Reason: IZ 1h longs -7.8R vs shorts -1.6R; channel shorts positive,
longs losing. Planned next (Notion, after more data): when to trust a source (market regime), then a trade filter
model once there are 200+ closed trades, switched on only if it wins on trades it was not trained on. Do not replace it with
fast-adapting models that chase recent results. Third source added: @IZ_signals_bot (a bot chat, read by @username).

**@IZ_signals_bot answers on request.** It shows buttons (BTC / ETH / SOL, 15m / 1h / 4h, the selected timeframe
marked "• 1h •") and replies with a message "🟢 ЛОНГ · SOLUSDT · 1h / Вход / Стоп / TP1-3 / Сейчас". `Reader.request()`
presses the buttons: 1h every hour, 4h every 4 hours (config `request`), 15m skipped on Aleksandrs's choice. Its
answers are split into two sources, "IZ signals bot 1h" and "IZ signals bot 4h" (`split_by_timeframe`), each with its own
record and stake. Channels of one author share a `group` (Miloslavski + 📈), so one coin opens one trade there; other
sources may hold the same coin at the same time.

3. **Stocks (momentum, top 30)** (added 16 Dec 2026, `scanner/momentum.py`, config `paper.momentum`, state in
   `accounts.momentum`): once a month, hold the 30 S&P 500 stocks with the best 12-month return skipping the last
   month, equal amounts, no stops, sold when they leave the top 30. From research round 5 ("151 Trading Strategies"
   3.1). Both stock accounts show "Since the start: this account x%, S&P 500 y%" (`benchmark`). Judge after 6+ months.
   Decided 16 Dec 2026: if it is ahead of the S&P 500 after about 6 months, copy it to Kraken **xStocks** (tokenized US
   stocks, tradable through Kraken's SPOT API; needs a second, spot-only key). Aleksandrs will add money for it.

**Order book experiment (7 Dec 2026):** every new crypto paper trade stores a Kraken order book snapshot (`book`,
`agree`); no trading effect. Judge after 50+ closed trades via the BOOK lines of "Diagnose paper test".

## Lessons that must not be lost
- Missing price data (16 Dec 2026): EVAA is not on Binance, so `bars_since` returned nothing and the 5% stop of a
  Miloslavski long was never checked; it closed at the 7-day limit at -98% (-190.88 USD, -19.6R), most of the crypto
  account's loss. Fixed: KuCoin 5m candles as fallback (`kucoin_bars`), and without any bars the stop is checked on
  the live price. Never assume a coin's data source; a trade must always be able to see its stop.
- Live bug (Nov 2026): the 200-day EXPONENTIAL average depended on how much history Yahoo returned, so it flipped
  between scans and created ~20 fake trades. Daily rules must use stable inputs and decide once per daily bar
  (`entry_bar`, `last_exit_bar` in `paper.py`). Never sell on the purchase bar or rebuy on the sale bar.
- Test new rules in `research/`: choose on older data, judge on the latest quarter, compare with random entries using
  the same exit, measure profit per day held. Two earlier "winners" failed exactly these checks. No rule predicts crypto.
- Stock tests on today's stock list are badly flattered (survivorship): momentum showed +54% a year on it and +14% on
  the point-in-time S&P 500 (round 5, `research/portfolio_stocks.py`). Test stock portfolios on `us_sp500_pit`.
- Aleksandrs wants a profitable, smart bot; be honest that nothing here has been shown to beat an index fund.

## Working on it
- `python tests/test_paper.py`, `test_tg.py`, `test_live.py` and `test_momentum.py` after every change (no network).
- `python scanner/scan.py --demo` runs offline on random data. `cd worker && npx wrangler dev --local` (needs
  `worker/.dev.vars` with `INGEST_TOKEN` and `DASH_PASSWORD`) serves the dashboard locally. Delete `data/paper.json`,
  `data/latest.json` and `.wrangler` afterwards.
- Push to `main`; the dashboard deploys itself (`deploy.yml`). To test a scan: run "Scan markets" and read its log.

# Odds watch

## Odds watch: what it is

It compares bookmaker prices and alerts on Telegram when a bookmaker Aleksandrs can use in Estonia pays more than the
fair price. It gives information only and never places bets. It does not predict results: the edge comes from
(1) knowing the fair price from sharp markets, (2) catching slow bookmakers before they correct, (3) measuring honestly
with a paper test. Keep it that way; do not add "AI prediction" features that claim to beat the market.

## How it runs

- **Scanner** (`odds/scan.py`, maths in `odds/engine.py`, settings in `odds/config.json`) runs in GitHub Actions
  (`odds-scan.yml`). It fetches The Odds API (`regions=eu`, about 20 bookmakers, 1 credit per league per market),
  analyses, sends Telegram, and posts the state to the dashboard.
- **Dashboard** (`odds-worker/`, Cloudflare Worker `bot-odds`, KV namespace `bot-odds-data`) at
  `https://bot-odds.<cloudflare-subdomain>.workers.dev`, password `DASH_PASSWORD` (same as the trading dashboard).
  It stores the state in KV and serves `/api/state`. Deployed by `odds-deploy.yml` on every push touching `odds-worker/`.
- **Hourly timer**: the Worker's Cloudflare cron (`17 * * * *`) starts `odds-scan.yml` through the GitHub API with the
  secret `GH_DISPATCH_TOKEN` (shared with the trading bot). GitHub's own schedule is only a fallback and skips itself
  if a scan ran in the last 40 minutes (`SKIP_IF_RECENT`). Reason: GitHub ran only 19 of ~144 scheduled runs in a week.
- **State** lives only in Cloudflare KV (key `state`; results entered by hand in key `manual`). The scanner loads it from
  `/api/state` with `INGEST_TOKEN` and posts it back to `/api/ingest`. `odds/state.json` exists only for offline runs.
- The scanner finds the dashboard address itself from `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` when
  `ODDS_DOMAIN` is a workers.dev address.

Secrets used: `ODDS_API_KEY`, `INGEST_TOKEN`, `DASH_PASSWORD`, `TG_TOKEN`, `TG_CHAT`, `CLOUDFLARE_API_TOKEN`,
`CLOUDFLARE_ACCOUNT_ID`, `GH_DISPATCH_TOKEN`. Variable or secret: `ODDS_DOMAIN`.

## The method (engine.py)

- **Fair price**: Pinnacle with margin removed by the power method, and the Betfair Exchange / Matchbook midpoint when
  the back/lay spread is under 5%. With several references the fair probability is their average, and a value bet must
  also be positive against each reference alone.
- **Fallback**: no sharp price, then the median de-vigged price of at least 6 other bookmakers. Stricter: 6% minimum
  edge instead of 3%, half stake. Alerts say so.
- **Value bet**: one of `my_books` (Coolbet, Betsson as proxy for Betsafe.ee)
  pays 3% to 15% above fair, odds 1.30 to 6.00, both prices refreshed in the last 20 minutes, game at least 10 minutes away.
  Above 15% is treated as a stale or wrong price and dropped.
- **Test-only bookmakers** (`test_books`, now `unibet_se`, added 24 Dec 2026 at his request): their value bets become
  paper bets (flag `test`) but never Telegram alerts, dashboard alerts, arbitrage or the price table. Reason: after
  Unibet left `my_books` on 7 Dec, alerts nearly stopped (43 of the first 47 paper bets were Unibet), so the method had
  no data. When a real bookmaker and a test one qualify on the same outcome, the real one gets the paper bet.
  Judge the method on all bets, but judge "can I bet this" on `my_books` only.
- **Arbitrage**: best prices across `my_books` (at least two different bookmakers) return more than the stake.
- A bookmaker quoting a different set of outcomes (3-way vs 2-way, common in hockey) is never compared.
- Outside football, any price list with a "Draw" is a 60-minute (regulation time) market and is ignored: results come
  with overtime included, so such bets cannot be settled. Found 2 Dec 2026: Unibet and Coolbet quote NHL and Liiga
  that way; 2 NHL draw bets, 2 NHL team bets and all 4 Liiga bets placed before the fix were voided
  (`void_hockey_draws`). Liiga now only gets alerts where a bookmaker quotes the overtime-included price.
- Alerts carry: rank among all bookmakers in the feed, deep link when available, and the fair-price trend since the last
  scan ("toward" the bet = the bookmaker has not followed a sharp move yet, the strongest kind).
- **Scheduling** (`plan_scan`): credits are spread over the days to the monthly reset (The Odds API resets on the 1st).
  Leagues with a game in the next 4 hours ("hot") come first and may use up to 3x a run's share; others refresh about
  every 12 hours; unspent share of quiet hours carries over. It cannot overspend: it recalculates from the real balance.
- **Closing line value** counts only when a scan after the alert saw the closing price (`close_seen`, `clv_measured`);
  otherwise it would just repeat the alert's own edge. The log prints the full report every scan (`print_paper_report`):
  read it there, the dashboard is behind a password.
- **Paper test**: every value alert becomes a paper bet (1,000 EUR start, quarter Kelly, max 2% per bet), judged first
  by closing line value (alerted price vs last fair price before kick-off), then by profit after a few hundred bets.
  The dashboard "What is working" table splits results by bookmaker, league, edge size, price source and trend.
- **Settling** uses the scores endpoint (2 credits per league per day, only when needed). `icehockey_liiga` has no
  results in the odds feed (`no_scores`): results come free from liiga.fi (`liiga_games` in scan.py, `liiga_scores` in
  engine.py; final score incl. overtime and shootout, teams matched by name and start time). A bet still without a
  result 30 hours after the start closes as "unscored" and Aleksandrs can enter it on the dashboard (Won / Lost / Void);
  a late liiga.fi result still settles it (`settle_unscored`). A tied final score outside football is never settled.

## Coverage

24 leagues in `odds/config.json`: top 5 European football leagues, Champions/Europa/Conference League, Nations League,
Eredivisie, Portugal, Turkey, Belgium, Scotland, English Championship, FA Cup, Copa del Rey, Coppa Italia, DFB-Pokal,
NBA, EuroLeague, NHL, Liiga, SHL. Not in the feed at all: national basketball leagues (ACB, Lega, BBL, VTB, Latvian-Estonian),
KHL, DEL, Swiss and Czech hockey. Bookmakers licensed in Estonia but not in the feed (checked by hand against the
"Value from" column): Olybet, Optibet, Bet365, Paf, Tonybet.

## Decisions Aleksandrs made

- Alerts: value bets, arbitrage and a best-price table.
- Bookmakers he has or will open: Coolbet, Olybet, Betsafe, Optibet. Unibet (`unibet_se`, the Swedish site) was the
  main alert source at first, but on 7 Dec 2026 a side-by-side check showed unibet.ee pays far less (payout about 93.5%
  vs about 97.5% on unibet.se, draws and underdogs 5 to 15% lower), so it was removed from `my_books` at his request.
  Same check (Serie A, 3 games): Coolbet ~96.3%, Olybet ~96.2%, Optibet ~94.6%, Betsafe ~94.3%, Unibet.ee ~93.5%.
  Never use one country's site of a bookmaker as a proxy for another's without checking prices side by side.
- Free data plan (500 credits a month) to start; he is open to the 30 USD plan (20,000 credits) if the paper test
  shows value. Upgrade steps are in `odds/README.md`.
- Sports chosen by default when he did not pick: football, basketball, hockey. Tennis left out.

## Open points

- First check (2 Dec 2026): 39 paper bets, closing price seen for 24, average CLV +4.8%, 75% beat the close. Promising
  but small; Coolbet alone is weak so far (2 measured, both negative).

- Judge the alerts by average closing line value after about 100 paper bets before suggesting real money or the paid plan.
- `GH_DISPATCH_TOKEN` expires on the date set when it was created; when it does, both tools stop starting on time.
- On the free plan many good prices are missed because they last minutes; the paid plan is the main upgrade.

## Working on it

- Run `python tests/test_odds.py` after every change (14 tests, no network) and
  `python odds/scan.py --offline tests/odds_fixture.json` for a dry run that uses no credits; delete `odds/state.json` after.
- The dashboard page is plain JS built by wrangler, which wraps functions in `__name()`; the page defines `__name`, keep it.
- Push to `main`; the dashboard deploys by itself. To test a scan, run the "Odds scan" workflow and read its log.
- The trading bot commits to `main` often: fetch and rebase before pushing.
