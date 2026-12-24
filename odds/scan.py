"""Odds scanner: fetch prices, find value bets and arbitrage, alert on Telegram, update the dashboard.

Runs in GitHub Actions (see .github/workflows/odds-scan.yml).

Environment:
    ODDS_API_KEY   key from the-odds-api.com (required)
    ODDS_DOMAIN    your own address, e.g. odds.example.com (optional: without it the free workers.dev
                   address is looked up with CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID)
    INGEST_TOKEN   shared secret with the dashboard
    TG_TOKEN, TG_CHAT   Telegram alerts (optional)

Local dry run on saved data, no network and no credits:  python odds/scan.py --offline tests/odds_fixture.json
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).parent))
import engine as E  # noqa: E402

HERE = Path(__file__).parent
API = "https://api.the-odds-api.com/v4"
CFG = json.loads((HERE / "config.json").read_text())
LOCAL_STATE = HERE / "state.json"


class Api:
    def __init__(self, key):
        self.key, self.remaining, self.spent = key, None, 0

    def get(self, path, **params):
        # the API allows only a few requests per second: pace them, and wait and retry on 429
        for attempt in range(4):
            time.sleep(0.4)
            r = requests.get(f"{API}{path}", params={"apiKey": self.key, **params}, timeout=30)
            if r.status_code != 429:
                break
            time.sleep(2 * (attempt + 1))
        if "x-requests-remaining" in r.headers:
            self.remaining = int(float(r.headers["x-requests-remaining"]))
            self.spent += int(float(r.headers.get("x-requests-last", 0) or 0))
        if r.status_code != 200:
            raise RuntimeError(f"Odds API {path}: {r.status_code} {r.text[:200]}")
        return r.json()


def dash_url():
    """Your own domain if ODDS_DOMAIN is one, otherwise the free workers.dev address, asked from Cloudflare."""
    domain = os.environ.get("ODDS_DOMAIN", "").strip().removeprefix("https://").rstrip("/")
    if domain and not domain.endswith(".workers.dev"):
        return f"https://{domain}"
    token, account = os.environ.get("CLOUDFLARE_API_TOKEN"), os.environ.get("CLOUDFLARE_ACCOUNT_ID")
    if not token or not account:
        return f"https://{domain}" if domain else ""
    r = requests.get(f"https://api.cloudflare.com/client/v4/accounts/{account}/workers/subdomain",
                     headers={"authorization": f"Bearer {token}"}, timeout=20)
    r.raise_for_status()
    return f"https://bot-odds.{r.json()['result']['subdomain']}.workers.dev"


def load_state():
    dash, token = dash_url(), os.environ.get("INGEST_TOKEN", "")
    if dash and token:
        r = requests.get(f"{dash}/api/state", headers={"authorization": f"Bearer {token}"}, timeout=20)
        r.raise_for_status()
        return r.json() or {}
    return json.loads(LOCAL_STATE.read_text()) if LOCAL_STATE.exists() else {}


def save_state(state):
    dash, token = dash_url(), os.environ.get("INGEST_TOKEN", "")
    if dash and token:
        r = requests.post(f"{dash}/api/ingest", headers={"authorization": f"Bearer {token}"},
                          data=json.dumps(state), timeout=60)
        r.raise_for_status()
        print("dashboard updated")
    else:
        LOCAL_STATE.write_text(json.dumps(state, indent=1))
        print(f"state written to {LOCAL_STATE}")


def telegram(text):
    token, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT")
    if not token or not chat:
        print("--- telegram (not configured) ---\n" + text)
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "disable_web_page_preview": True}, timeout=20)
    except requests.RequestException as e:
        print("telegram failed", e)


def when(text):
    return E.parse_time(text).astimezone(ZoneInfo(CFG["timezone"])).strftime("%a %d %b %H:%M")


def until_start(text, now):
    mins = int((E.parse_time(text) - now).total_seconds() // 60)
    return f"starts in {mins} min" if mins < 120 else f"starts in {mins // 60} h"


def book_name(key):
    return CFG["my_books"].get(key) or CFG.get("test_books", {}).get(key, key)


def describe(a, now):
    head = f"{a['home']} v {a['away']}\n{a['league']}, {when(a['start'])}"
    market = "" if a["market"] == "h2h" else f" ({a['market']})"
    if a["kind"] == "value":
        note = CFG.get("book_notes", {}).get(a["book"])
        floor = (1 + (CFG["min_edge"] if a.get("sharp", True) else CFG["min_edge_consensus"])) / a["prob"]
        rank = ""
        if a.get("books_n"):
            rank = (f"\nBest price of {a['books_n']} bookmakers" if a["rank"] == 1
                    else f"\n{a['rank']}. best price of {a['books_n']} bookmakers")
        trend = {"toward": f"\nFair price shortened from {a.get('prev_fair') or 0:.2f} since the last scan: this bookmaker has not followed yet",
                 "away": f"\nFair price drifted out from {a.get('prev_fair') or 0:.2f} since the last scan: the gap is shrinking, be quick or skip"}.get(a.get("trend"), "")
        weak = "" if a.get("sharp", True) else "\nNo sharp price for this game: fair price from the market average, half stake"
        return (f"VALUE +{a['edge'] * 100:.1f}% at {book_name(a['book'])}\n{head} ({until_start(a['start'], now)})\n"
                f"Bet: {a['outcome']}{market} @ {a['odds']:.2f}  (still value above {floor:.2f})\n"
                f"Fair price {a['fair']:.2f} from {a['source']}{rank}{trend}{weak}\n"
                f"Paper stake: {a['stake']:.2f} {CFG['currency']}"
                + (f"\n{note}" if note else "") + (f"\n{a['link']}" if a.get("link") else ""))
    legs = "\n".join(f"  {l['outcome']} @ {l['odds']:.2f} at {book_name(l['book'])}: {l['share'] * 100:.1f}% of the stake"
                     + (f"\n    {l['link']}" if l.get("link") else "") for l in a["legs"])
    return f"ARBITRAGE +{a['profit'] * 100:.2f}%{market}\n{head} ({until_start(a['start'], now)})\n{legs}"


def print_fair_board(board, now):
    """Fair prices of the next 3 days in the log (public repo: prices only, nothing personal),
    so they can be read when the dashboard cannot be opened."""
    lines = []
    for league, b in board.items():
        for r in b.get("rows", []):
            start = E.parse_time(r["start"])
            if not now < start < now + timedelta(days=3):
                continue
            for m in r["markets"]:
                if not m.get("source"):
                    continue
                fair = " / ".join(f"{o['name']} {o['fair']:.2f}" for o in m["outcomes"] if o.get("fair"))
                lines.append(f"  {start.astimezone(ZoneInfo(CFG['timezone'])):%a %d %H:%M} {r['league'][:22]:22} "
                             f"{r['home']} v {r['away']} [{m['market']}] {fair} (scanned {b['scanned'][5:16]}Z)")
    print(f"fair prices, next 3 days ({len(lines)} markets):")
    for line in sorted(lines):
        print(line)


def print_paper_report(paper, summary):
    """Paper-test numbers in the log, so they can be read without the dashboard password."""
    print("paper test:", json.dumps(summary))
    every = paper["settled"] + paper["open"]
    groups = {"bookmaker": lambda b: b["book"], "league": lambda b: b["league"],
              "edge": lambda b: "3-5%" if b["edge"] < 0.05 else "5-8%" if b["edge"] < 0.08 else "8%+",
              "source": lambda b: "sharp" if b.get("sharp", True) else "consensus",
              "trend": lambda b: b.get("trend") or "first scan"}
    for name, key in groups.items():
        by = {}
        for b in every:
            by.setdefault(key(b), []).append(b)
        for k, bs in sorted(by.items(), key=lambda x: -len(x[1])):
            done = [b for b in bs if b.get("result") in ("win", "lose")]
            n = len(bs)
            bs = [b for b in bs if E.clv_measured(b) and not b.get("note")] or [{"clv": 0}]
            staked = sum(b["stake"] for b in done)
            pnl = sum(b["pnl"] for b in done)
            print(f"  {name:9} {k:28} bets {n:3}  avg CLV {sum(b['clv'] for b in bs) / len(bs) * 100:+6.2f}%  "
                  f"beat close {sum(b['clv'] > 0 for b in bs) / len(bs) * 100:4.0f}% (of {len(bs) if 'event' in bs[0] else 0} measured)  settled {len(done):3}  "
                  f"profit {pnl:+8.2f}  ROI {(pnl / staked * 100 if staked else 0):+6.1f}%")
    print("  bets:")
    for b in every:
        print(f"    {b['start'][:10]} {b['league'][:14]:14} {b['home'][:16]:16} v {b['away'][:16]:16} {b['outcome'][:16]:16} "
              f"{b['book']:9} @{b['odds']:5.2f} edge {b['edge'] * 100:4.1f}% clv {b['clv'] * 100:+5.1f}% "
              f"{b.get('result', 'open'):8} {b.get('pnl', 0):+7.2f} {'sharp' if b.get('sharp', True) else 'consensus'}"
              f"{'' if E.clv_measured(b) else ' close-not-seen'}")


def liiga_games(now):
    season = now.year + 1 if now.month >= 7 else now.year
    games = []
    for tournament in ("runkosarja", "playoffs"):
        r = requests.get("https://liiga.fi/api/v2/games", params={"tournament": tournament, "season": season}, timeout=60)
        if r.status_code == 200:
            games += r.json()
    return games


def run(now, fetch_sports, fetch_events, fetch_odds, fetch_scores, remaining_hint=None, api=None, fetch_liiga=liiga_games):
    state = load_state()
    recent = os.environ.get("SKIP_IF_RECENT")
    if recent and state.get("updated") and now - E.parse_time(state["updated"]) < timedelta(minutes=int(recent)):
        print(f"a scan ran at {state['updated']}, less than {recent} minutes ago: nothing to do")
        return state
    paper = state.get("paper") or E.new_paper(CFG, now)
    E.apply_manual(paper, state.get("manual") or {})
    for b in E.void_hockey_draws(paper):
        print(f"voided 60-minute bet: {b['home']} v {b['away']}, {b['outcome']}")
    board = state.get("board") or {}
    last_scan = state.get("last_scan") or {}
    seen = state.get("seen") or {}
    remaining = remaining_hint if remaining_hint is not None else (state.get("quota") or {}).get("remaining")
    if remaining is None:
        remaining = CFG["monthly_credits"]

    # 1. which leagues have games soon (these calls are free)
    active = fetch_sports()
    until = now + timedelta(hours=CFG["window_hours"])
    candidates = []
    for league in CFG["leagues"]:
        if active is not None and league not in active:
            continue
        games = [g for g in fetch_events(league, now, until) if E.parse_time(g["commence_time"]) > now]
        if games:
            candidates.append((league, len(games), min(g["commence_time"] for g in games)))
    if api and api.remaining is not None:
        remaining = api.remaining

    # 2. settle finished paper bets, at most once a day per league (2 credits each)
    settled = []
    if CFG["settle_results"]:
        today = E.iso(now)[:10]
        no_scores = set(CFG.get("no_scores", []))
        due = {b["sport"] for b in paper["open"] if now - E.parse_time(b["start"]) > timedelta(hours=4)} - no_scores
        checked = state.get("settle_checked") or {}
        for league in sorted(due):
            if checked.get(league) == today or remaining < 2:
                continue
            settled += E.paper_settle(paper, fetch_scores(league), now)
            checked[league] = today
            remaining = api.remaining if api and api.remaining is not None else remaining - 2
        state["settle_checked"] = checked
        # Liiga results come free from liiga.fi (the odds feed has none)
        own = []
        need = [b for b in paper["open"] + paper["settled"]
                if b["sport"] == "icehockey_liiga" and b.get("result", "open") in ("open", "unscored")
                and now - E.parse_time(b["start"]) > timedelta(hours=2, minutes=30)]
        if need:
            try:
                own = E.liiga_scores(fetch_liiga(now), need)
                print(f"liiga.fi: results found for {len(own)} of {len(need)} bet(s)")
            except Exception as e:  # noqa: BLE001  (a results site being down must not stop the scan)
                print("liiga.fi results not available:", e)
        settled += E.paper_settle(paper, own, now, no_scores)  # voids games that never got a result
        settled += E.settle_unscored(paper, own)

    # 3. fetch odds for as many leagues as the monthly credits allow
    cost = len(CFG["markets"]) * len(CFG["regions"].split(","))
    chosen = E.plan_scan(candidates, last_scan, now, remaining, CFG, cost)
    soon = [f"{c[0]} ({E.parse_time(c[2]).astimezone(ZoneInfo(CFG['timezone'])):%a %H:%M})" for c in candidates]
    print(f"credits left {remaining}; leagues with games in the next {CFG['window_hours']}h: {', '.join(soon) or 'none'}")
    print(f"fetching now: {chosen or 'none'}")
    fresh_alerts = []
    for league in chosen:
        events = fetch_odds(league, until)
        rows, alerts = [], []
        for ev in events:
            row, values, arbs = E.analyse(ev, CFG, now, paper["bankroll"])
            rows.append(row)
            alerts += values + arbs
        E.add_trend(alerts, rows, (board.get(league) or {}).get("rows", []))
        board[league] = {"scanned": E.iso(now), "rows": rows, "alerts": [a for a in alerts if not a.get("test")]}
        last_scan[league] = E.iso(now)
        fresh_alerts += alerts
        E.paper_update_close(paper, rows, now)
    if api and api.remaining is not None:
        remaining = api.remaining

    # 4. drop games that have started; keep each league's last table until it is scanned again
    for league in list(board):
        b = board[league]
        b["rows"] = [r for r in b["rows"] if E.parse_time(r["start"]) > now]
        b["alerts"] = [a for a in b["alerts"] if E.parse_time(a["start"]) > now]
        if not b["rows"]:
            del board[league]

    # 5. paper bets and Telegram for what is new
    placed = E.paper_place(paper, fresh_alerts)
    test_placed = sum(1 for b in placed if b.get("test"))
    new = [a for a in fresh_alerts if a["key"] not in seen and not a.get("test")]   # test-only books never alert
    for a in new:
        seen[a["key"]] = a["start"]
    seen = {k: v for k, v in seen.items() if E.parse_time(v) > now - timedelta(days=1)}
    if new:
        best = sorted(new, key=lambda a: -(a.get("edge") or a.get("profit")))[:8]
        more = f"\n\n(+{len(new) - 8} more on the dashboard)" if len(new) > 8 else ""
        telegram("\n\n".join(describe(a, now) for a in best) + more
                 + "\n\nPrices move fast: check the price is still there before betting.")
    graded = [b for b in settled if b["result"] != "unscored"]
    if graded:
        settled = graded
        lines = [f"{b['home']} v {b['away']}: {b['outcome']} @ {b['odds']:.2f} {b['result'].upper()} "
                 f"{b['pnl']:+.2f}" for b in settled[-8:]]
        telegram("Paper bets settled\n" + "\n".join(lines) + f"\nPaper bankroll: {paper['bankroll']:.2f} {CFG['currency']}")

    state.update(
        updated=E.iso(now), board=board, last_scan=last_scan, seen=seen, paper=paper,
        summary=E.paper_summary(paper),
        quota={"remaining": remaining, "monthly": CFG["monthly_credits"], "runs_per_day": CFG["runs_per_day"]},
        config={k: CFG[k] for k in ("currency", "timezone", "my_books", "test_books", "book_notes", "manual_books", "min_edge", "min_edge_consensus",
                                    "max_edge", "min_odds", "max_odds", "kelly_fraction", "max_stake_pct")},
        leagues_with_games=[c[0] for c in candidates], scanned_now=chosen,
    )
    save_state(state)
    print_paper_report(paper, state["summary"])
    print_fair_board(board, now)
    print(f"{len(fresh_alerts)} alert(s) in this scan, {len(new)} new, {len(placed)} paper bet(s) placed ({test_placed} test-only), {len(settled)} settled")
    return state


def main():
    now = datetime.now(E.UTC)
    if len(sys.argv) > 2 and sys.argv[1] == "--offline":
        fx = json.loads(Path(sys.argv[2]).read_text())
        now = E.parse_time(fx["now"])
        return run(now, lambda: None,
                   lambda league, a, b: [e for e in fx["odds"].get(league, [])],
                   lambda league, until: fx["odds"].get(league, []),
                   lambda league: fx.get("scores", {}).get(league, []),
                   remaining_hint=fx.get("remaining"), fetch_liiga=lambda now: fx.get("liiga", []))
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        sys.exit("ODDS_API_KEY is not set (add it as a repository secret, see odds/README.md)")
    api = Api(key)
    run(now,
        lambda: {s["key"] for s in api.get("/sports")},
        lambda league, a, b: api.get(f"/sports/{league}/events", commenceTimeFrom=E.iso(a), commenceTimeTo=E.iso(b)),
        # a whole region costs the same as a few named bookmakers, and the extra bookmakers
        # give the market consensus and the "best price of N" check for free
        lambda league, until: api.get(f"/sports/{league}/odds", regions=CFG["regions"], markets=",".join(CFG["markets"]),
                                      oddsFormat="decimal", commenceTimeTo=E.iso(until), includeLinks="true"),
        lambda league: api.get(f"/sports/{league}/scores", daysFrom=3),
        api=api)


if __name__ == "__main__":
    main()
