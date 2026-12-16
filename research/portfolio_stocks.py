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
strategies with EQUAL first, then with SPY. Writes research/portfolio_stocks.csv.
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
    return {"us": us, "eu": eu}, spy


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


def run(data: dict[str, pd.DataFrame], spy: pd.Series) -> pd.DataFrame:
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
        ws = weights_at(i, close, sma, mom, vol, bool(mkt.iloc[i]))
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
        if len(data) < 40:
            continue
        df = run(data, spy)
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
