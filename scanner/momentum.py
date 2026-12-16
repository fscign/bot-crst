"""Paper account "Stocks (momentum, top 30)": an idea from "151 Trading Strategies" (Kakushadze & Serur, 3.1),
added 16 Dec 2026 after research round 5 (research/RESULTS.md).

Once a month it ranks the S&P 500 members by their 12-month return, skipping the most recent month, and holds
the 30 best in equal amounts. A stock that drops out of the top 30 is sold at the next monthly re-pick; a new one
is bought for an equal share of the account. No stops: the monthly re-pick is the exit. Fees 0.05% per side.
It also records the S&P 500 (SPY) since the account started, so the dashboard shows "this account vs the index".

The trades use the same fields as paper.py, so the dashboard, Telegram notes and the weekly report show them.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pandas as pd

import paper

LOOKBACK, SKIP = 252, 21
RULE = "Momentum: S&P 500 top 30 by 12-month return (re-picked monthly)"


def sp500_members() -> dict[str, str]:
    """Today's S&P 500 from Wikipedia: ticker -> company name."""
    import io
    import urllib.request
    req = urllib.request.Request("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                                 headers={"User-Agent": "Mozilla/5.0 signal-bot"})
    html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
    for t in pd.read_html(io.StringIO(html)):
        cols = [str(c) for c in t.columns]
        if "Symbol" in cols and "Security" in cols:
            return {str(s).strip().replace(".", "-"): str(n) for s, n in zip(t["Symbol"], t["Security"])}
    raise ValueError("S&P 500 table not found")


def scores(closes: dict[str, pd.Series]) -> pd.Series:
    """12-month return skipping the last month, from completed daily closes."""
    out = {}
    for tkr, c in closes.items():
        c = c.dropna()
        if len(c) > LOOKBACK + 1:
            out[tkr] = float(c.iloc[-1 - SKIP] / c.iloc[-1 - LOOKBACK] - 1)
    return pd.Series(out, dtype=float).sort_values(ascending=False)


def _settings(cfg: dict) -> dict:
    return {"keep_closed": 300, "start_balance": cfg.get("start_balance", 1000), **cfg}


def run(state: dict | None, cfg: dict, closes: dict[str, pd.Series], names: dict[str, str], spy: pd.Series | None,
        t: datetime | None = None) -> dict:
    """closes: completed daily closes per ticker (S&P 500 members). Re-picks once per calendar month."""
    t = t or datetime.now(UTC)
    s = _settings(cfg)
    if not state or "balance" not in state or state.get("version") != paper.VERSION:
        state = paper.fresh_state(s, (state or {}).get("epoch"))
    fee = float(cfg.get("fee_pct", 0.05))
    last = {k: float(v.dropna().iloc[-1]) for k, v in closes.items() if len(v.dropna())}
    for tr in state["open"]:                                   # mark open positions at the latest close
        if tr["symbol"] in last:
            tr["last"] = last[tr["symbol"]]
            tr["checked"] = paper.now_iso(t)
    month = t.strftime("%Y-%m")
    picked = []
    if state.get("month") != month and len(closes) >= 2 * int(cfg.get("top", 30)):
        ranks = scores(closes)
        top = list(ranks.index[: int(cfg.get("top", 30))])
        if len(top) >= int(cfg.get("top", 30)):
            keep = set(top)
            for tr in list(state["open"]):                     # sell what left the top list
                if tr["symbol"] not in keep:
                    paper.settle(state, tr, tr["last"], "left the top 30 at the monthly re-pick", t, s)
                    state["open"].remove(tr)
            held = {tr["symbol"] for tr in state["open"]}
            equity = paper.equity_of(state)
            share = equity / len(top)
            for tkr in top:
                if tkr in held or tkr not in last:
                    continue
                price = last[tkr]
                tr = {
                    "id": uuid.uuid4().hex[:8], "symbol": tkr, "name": names.get(tkr, tkr), "kind": "stock",
                    "tf": "1d", "side": "long", "rule": RULE, "mode": "hold", "label": "MOMENTUM",
                    "score": round(ranks[tkr] * 100, 1), "opened": paper.now_iso(t), "checked": paper.now_iso(t),
                    "entry": price, "last": price, "notional": round(share, 2), "size0": round(share, 2),
                    "margin": round(share, 2), "lev": 1, "risk": round(share * 0.10, 2), "atr": 0,
                    "fee_pct": fee, "stop0": 0, "stop": 0, "target": None, "partial_at": None, "banked": 0.0,
                    "best": price, "trail_atr": 0, "flip_exit": False, "exit_setup": None,
                    "entry_bar": "", "until": "", "mom_12m_pct": round(ranks[tkr] * 100, 1),
                }
                state["open"].append(tr)
                picked.append(tkr)
            state["month"] = month
            state["last_repick"] = paper.now_iso(t)
            state["top_now"] = [[k, round(ranks[k] * 100, 1)] for k in top]
    for tr in state["open"]:
        tr["upnl"] = round(paper.unrealized(tr), 2)
    equity = round(paper.equity_of(state), 2)
    st = state["stats"]
    st["peak"] = max(st["peak"], equity)
    st["max_dd_pct"] = round(max(st["max_dd_pct"], (1 - equity / st["peak"]) * 100), 2)
    if spy is not None and len(spy.dropna()):
        b = state.setdefault("benchmark", {"name": "S&P 500 (SPY)", "start_price": float(spy.dropna().iloc[-1]),
                                           "start": paper.now_iso(t)})
        b["now_price"] = float(spy.dropna().iloc[-1])
        b["pct"] = round((b["now_price"] / b["start_price"] - 1) * 100, 2)
    state.update(equity=equity, updated=paper.now_iso(t), title=cfg.get("title", "Stocks (momentum, top 30)"))
    state["curve"] = (state["curve"] + [[paper.now_iso(t)[:16], equity]])[-700:]
    acc_pct = round((equity / state["start"] - 1) * 100, 2)
    bench = state.get("benchmark", {})
    state["rules_text"] = [
        cfg.get("intro", ""),
        f"Re-picks on the first scan of each month; last re-pick {state.get('last_repick', 'not yet')[:10]}.",
        "No stop losses: a stock is sold only when it falls out of the top 30. Fees 0.05% per side. "
        "1R in the results = a 10% move of the position.",
        f"Since the start: this account {acc_pct:+.2f}%, S&P 500 {bench.get('pct', 0):+.2f}%.",
    ]
    print(f"Paper test [{state['title']}]: {'re-picked, ' + str(len(picked)) + ' bought, ' if picked else ''}"
          f"open {len(state['open'])}, equity {equity:.2f} ({acc_pct:+.2f}%), "
          f"S&P 500 since start {bench.get('pct', 0):+.2f}%")
    return state


def add_benchmark(state: dict, spy: pd.Series | None) -> None:
    """S&P 500 since an account's start, for the other stock account too (start = its 'started' time)."""
    if not state or spy is None or not len(spy.dropna()):
        return
    s = spy.dropna()
    start = pd.Timestamp(state.get("started", "")[:10]) if state.get("started") else s.index[-1]
    idx = s.index.tz_localize(None) if s.index.tz is not None else s.index
    before = s[idx <= start]
    base = float(before.iloc[-1]) if len(before) else float(s.iloc[0])
    eq = state.get("equity") or paper.equity_of(state)
    state["benchmark"] = {"name": "S&P 500 (SPY)", "start_price": base, "now_price": float(s.iloc[-1]),
                          "pct": round((float(s.iloc[-1]) / base - 1) * 100, 2)}
    line = (f"Since the start: this account {(eq / state['start'] - 1) * 100:+.2f}%, "
            f"S&P 500 {state['benchmark']['pct']:+.2f}%.")
    state["rules_text"] = [x for x in state.get("rules_text", []) if not str(x).startswith("Since the start:")] + [line]
