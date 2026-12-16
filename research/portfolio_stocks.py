#!/usr/bin/env python3
"""
Research round 5 (16 Dec 2026): ideas from "151 Trading Strategies" (Kakushadze & Serur, 2018) that our research
had not tested yet, as monthly long-only stock portfolios.

  SPY          buy and hold the S&P 500 (the index fund to beat)
  EQUAL        every stock in our list, equal weights (same survivorship bias as the strategies below)
  TREND200     every stock above its 200-day average (the paper account's rule as a portfolio)       [book 3.11]
  MOM          30 stocks with the best 12-month return, skipping the last month                      [book 3.1]
  MOM_MKT      MOM, but cash while SPY is below its 200-day average ("dual momentum")                [book 4.1.2]
  MOM_200      MOM, only among stocks above their own 200-day average                                [book 4.1.1]
  MOM_MKT_200  both filters
  MOM_INVVOL   MOM with weights 1/volatility                                                         [book 3.1, 10.4]
  LOWVOL       30 stocks with the lowest 6-month volatility                                          [book 3.4]
  TREND200_MKT TREND200, cash while SPY is below its 200-day average

Monthly rebalance at month end, trades at that day's close, 0.05% cost per side on what changes, cash earns 0.
Three periods by time: A (oldest 50%), B (next 25%), C (latest 25%, the holdout).
Caveat: the stock list is today's liquid names, so every stock strategy is flattered against SPY; compare the
strategies with EQUAL first, then with SPY. First run (16 Dec): US momentum showed +54% a year, which is that bias
(today's list holds the stocks that became big by rising). So a third market, "us_sp500_pit", only lets a strategy
pick stocks that were in the S&P 500 on that day (membership rebuilt from Wikipedia's dated list of changes). Stocks
that were taken over or delisted often have no Yahoo prices and drop out, so some bias remains. Writes research/portfolio_stocks.csv.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scanner"))
OUT = Path(__file__).resolve().parent
FEE = 0.0005
TOP = 30


def load(demo: bool) -> tuple[dict[str, pd.DataFrame], pd.Series]:
    if demo:
        rng = np.random.default_rng(5)
        idx = pd.bdate_range("2016-01-01", periods=2600)
        px = {f"S{i}": pd.DataFrame({"close": 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, len(idx))))}, index=idx)
              for i in range(120)}
        spy = pd.Series(300 * np.exp(np.cumsum(rng.normal(0.0004, 0.011, len(idx)))), index=idx)
        return {"us": px}, spy
    import scan
    names = scan.load_stock_universe()
    data = scan.yahoo_batch(list(names), "10y", "1d")
    spy = scan.yahoo_batch(["SPY"], "10y", "1d")["SPY"]["close"]
    us = {t: d for t, d in data.items() if "." not in t}
    eu = {t: d for t, d in data.items() if "." in t}
    out = {"us": us, "eu": eu}
    try:                                            # point-in-time S&P 500 (less survivorship bias)
        hist = sp500_history()
        oldest = pd.Timestamp.now() - pd.DateOffset(years=10)
        ever = set().union(*hist[hist.index >= oldest - pd.DateOffset(days=40)])
        pit = scan.yahoo_batch(sorted(ever), "10y", "1d")
        missing = len(ever) - len(pit)
        print(f"S&P 500 point in time: {len(ever)} tickers were members in the last 10 years, "
              f"{len(pit)} with prices ({missing} without, mostly taken over or delisted)", flush=True)
        out["us_sp500_pit"] = (pit, lambda day: members_from_history(day, hist))
    except Exception as e:
        print(f"Point-in-time S&P 500 skipped: {type(e).__name__}: {e}", flush=True)
    return out, spy


def sp500_membership() -> tuple[set[str], list[tuple[pd.Timestamp, set[str], set[str]]]]:
    """Today's S&P 500 and its dated changes (added, removed) from Wikipedia, newest first."""
    import io
    import urllib.request
    req = urllib.request.Request("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                                 headers={"User-Agent": "Mozilla/5.0 research"})
    html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
    tables = pd.read_html(io.StringIO(html))
    fix = lambda t: str(t).strip().replace(".", "-")
    flat = lambda cols: [" ".join(str(x) for x in c if "Unnamed" not in str(x)).strip() if isinstance(c, tuple)
                         else str(c) for c in cols]
    for t in tables:
        t.columns = flat(t.columns)
    print("Wikipedia tables:", [list(t.columns)[:6] for t in tables[:4]], flush=True)
    cur = next(t for t in tables if any(c.strip() in ("Symbol", "Ticker", "Ticker symbol") for c in t.columns))
    sym = next(c for c in cur.columns if c.strip() in ("Symbol", "Ticker", "Ticker symbol"))
    now = {fix(t) for t in cur[sym]}
    ch = next(t for t in tables if any("Added" in c for c in t.columns) and any("Removed" in c for c in t.columns))
    date_col = next(c for c in ch.columns if "Date" in c or "date" in c)
    pick = lambda word: next((c for c in ch.columns if word in c and ("Ticker" in c or "Symbol" in c)),
                             next(c for c in ch.columns if word in c))
    add_col, rem_col = pick("Added"), pick("Removed")
    print(f"S&P 500 now: {len(now)} members; changes table columns: {list(ch.columns)}", flush=True)
    events: dict[pd.Timestamp, tuple[set, set]] = {}
    for _, r in ch.iterrows():
        d = pd.to_datetime(r[date_col], errors="coerce")
        if pd.isna(d):
            continue
        a, b = events.setdefault(d.normalize(), (set(), set()))
        if isinstance(r[add_col], str) and r[add_col].strip():
            a.add(fix(r[add_col]))
        if isinstance(r[rem_col], str) and r[rem_col].strip():
            b.add(fix(r[rem_col]))
    return now, sorted(((d, a, b) for d, (a, b) in events.items()), key=lambda x: x[0], reverse=True)


def sp500_history() -> pd.Series:
    """date -> set of members, from the open dataset github.com/fja05680/sp500 (all dates since 1996)."""
    import io
    import json as _json
    import urllib.parse
    import urllib.request
    get = lambda url: urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research"}),
                                             timeout=60).read()
    files = _json.loads(get("https://api.github.com/repos/fja05680/sp500/contents"))
    names = sorted(f["name"] for f in files if f["name"].startswith("S&P 500 Historical Components")
                   and f["name"].endswith(".csv"))
    name = max(names, key=lambda n: pd.to_datetime(n[n.rfind("(") + 1:n.rfind(")")], errors="coerce"))
    raw = get("https://raw.githubusercontent.com/fja05680/sp500/master/" + urllib.parse.quote(name))
    df = pd.read_csv(io.BytesIO(raw))
    df["date"] = pd.to_datetime(df["date"])
    hist = pd.Series({d: {t.strip().replace(".", "-") for t in str(x).split(",")} for d, x in zip(df["date"], df["tickers"])})
    print(f"S&P 500 history: {name}, {len(hist)} dates from {hist.index.min().date()} to {hist.index.max().date()}",
          flush=True)
    return hist.sort_index()


def members_from_history(day: pd.Timestamp, hist: pd.Series) -> set[str]:
    k = hist.index.searchsorted(day, side="right") - 1
    return hist.iloc[max(k, 0)]


def members_on(date: pd.Timestamp, now: set[str], events) -> set[str]:
    """Walk back from today: undo every change made after `date`."""
    m = set(now)
    for d, added, removed in events:
        if d <= date:
            break
        m -= added
        m |= removed
    return m


def weights_at(i: int, close: pd.DataFrame, sma: pd.DataFrame, mom: pd.DataFrame, vol: pd.DataFrame,
               mkt_up: bool) -> dict[str, pd.Series]:
    c, s, m, v = close.iloc[i], sma.iloc[i], mom.iloc[i], vol.iloc[i]
    ok = c.notna() & s.notna() & m.notna() & v.notna()
    above = ok & (c > s)
    out = {}

    def eq(mask: pd.Series) -> pd.Series:
        n = int(mask.sum())
        return mask.astype(float) / n if n else mask.astype(float) * 0

    def top(score: pd.Series, mask: pd.Series, k: int = TOP, largest: bool = True) -> pd.Series:
        sc = score[mask]
        pick = sc.nlargest(k).index if largest else sc.nsmallest(k).index
        return eq(pd.Series(c.index.isin(pick), index=c.index))

    out["EQUAL"] = eq(ok)
    out["TREND200"] = eq(above)
    out["TREND200_MKT"] = out["TREND200"] if mkt_up else out["TREND200"] * 0
    out["MOM"] = top(m, ok)
    out["MOM_MKT"] = out["MOM"] if mkt_up else out["MOM"] * 0
    out["MOM_200"] = top(m, above)
    out["MOM_MKT_200"] = out["MOM_200"] if mkt_up else out["MOM_200"] * 0
    w = out["MOM"] / v.where(out["MOM"] > 0)
    out["MOM_INVVOL"] = (w / w.sum()).fillna(0) if w.sum() > 0 else out["MOM"]
    out["LOWVOL"] = top(v, ok, largest=False)
    return out


def run(data: dict[str, pd.DataFrame], spy: pd.Series, member=None) -> pd.DataFrame:
    close = pd.DataFrame({t: d["close"] for t, d in data.items()})
    close.index = pd.to_datetime(close.index).tz_localize(None).normalize()
    close = close[~close.index.duplicated()].sort_index()
    spy = spy.copy()
    spy.index = pd.to_datetime(spy.index).tz_localize(None).normalize()
    spy = spy[~spy.index.duplicated()].reindex(close.index).ffill()
    close = close.ffill(limit=5)
    ret = close.pct_change().fillna(0.0)
    sma = close.rolling(200, min_periods=200).mean()
    mom = close.shift(21) / close.shift(252) - 1                    # 12-month return, skip the last month
    vol = ret.rolling(126, min_periods=100).std()
    mkt = spy > spy.rolling(200, min_periods=200).mean()
    ends = close.groupby(close.index.to_period("M")).apply(lambda x: x.index[-1]).values
    start = close.index[260]
    ends = [d for d in ends if d >= start]
    pos = {d: close.index.get_loc(d) for d in ends}
    names = ["EQUAL", "TREND200", "TREND200_MKT", "MOM", "MOM_MKT", "MOM_200", "MOM_MKT_200", "MOM_INVVOL", "LOWVOL"]
    daily = {n: pd.Series(0.0, index=close.index) for n in names}
    held = {n: pd.Series(0.0, index=close.columns) for n in names}
    for k, d in enumerate(ends[:-1]):
        i, j = pos[d], pos[ends[k + 1]]
        cl = close
        if member is not None:                      # only stocks that were in the index on that day
            allowed = member(close.index[i])
            cl = close.copy()
            cl.iloc[i] = close.iloc[i].where(close.columns.isin(list(allowed)))
        ws = weights_at(i, cl, sma, mom, vol, bool(mkt.iloc[i]))
        for n in names:
            w = ws[n].fillna(0)
            cost = (w - held[n]).abs().sum() * FEE
            seg = ret.iloc[i + 1:j + 1]
            value = (1 + seg).cumprod()                             # buy and hold within the month
            port = (value * w).sum(axis=1) + (1 - w.sum())
            r = port / port.shift(1, fill_value=1.0) - 1
            r.iloc[0] -= cost
            daily[n].iloc[i + 1:j + 1] = r.values
            last = value.iloc[-1] * w
            held[n] = last / max(port.iloc[-1], 1e-12)
    daily["SPY"] = spy.pct_change().fillna(0.0)
    first = pos[ends[0]] + 1
    df = pd.DataFrame(daily).iloc[first:pos[ends[-1]] + 1]
    return df


def stats(r: pd.Series) -> dict:
    if len(r) < 20:
        return {}
    eq = (1 + r).cumprod()
    years = len(r) / 252
    cagr = eq.iloc[-1] ** (1 / years) - 1
    vol = r.std() * np.sqrt(252)
    dd = (eq / eq.cummax() - 1).min()
    return {"cagr_pct": round(cagr * 100, 1), "vol_pct": round(vol * 100, 1), "maxdd_pct": round(dd * 100, 1),
            "ret_per_risk": round(cagr / vol, 2) if vol else 0}


def main() -> None:
    demo = "--demo" in sys.argv
    markets, spy = load(demo)
    rows = []
    for mk, data in markets.items():
        member = None
        if isinstance(data, tuple):
            data, member = data
        if len(data) < 40:
            continue
        df = run(data, spy, member)
        n = len(df)
        cuts = {"A": df.iloc[: n // 2], "B": df.iloc[n // 2: 3 * n // 4], "C": df.iloc[3 * n // 4:], "ALL": df}
        for strat in df.columns:
            row = {"market": mk, "strategy": strat}
            for seg, part in cuts.items():
                for key, val in stats(part[strat]).items():
                    row[f"{seg}_{key}"] = val
                row[f"{seg}_from"] = str(part.index[0].date())
            rows.append(row)
        print(f"{mk}: {len(data)} stocks, {df.index[0].date()} to {df.index[-1].date()}", flush=True)
    tab = pd.DataFrame(rows)
    tab.to_csv(OUT / ("portfolio_stocks_demo.csv" if demo else "portfolio_stocks.csv"), index=False)
    cols = ["market", "strategy"] + [f"{s}_{k}" for s in ("A", "B", "C", "ALL") for k in ("cagr_pct", "maxdd_pct")]
    print(tab[cols].to_string(index=False))


if __name__ == "__main__":
    main()
