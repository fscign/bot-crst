"""Offline tests for the momentum paper account (no network)."""
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import momentum  # noqa: E402

CFG = {"title": "Stocks (momentum, top 30)", "top": 30, "start_balance": 1000, "fee_pct": 0.05, "intro": "x"}


def closes(n_stocks=60, days=300, seed=1, boost=None):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-09-01", periods=days)
    out = {}
    for i in range(n_stocks):
        drift = 0.002 if (boost and i in boost) else 0.0
        out[f"T{i}"] = pd.Series(100 * np.exp(np.cumsum(rng.normal(drift, 0.01, days))), index=idx)
    return out


def test_scores_skip_last_month():
    c = {"A": pd.Series(np.r_[np.full(260, 100.0), np.full(21, 50.0)]),      # fell only in the last month
         "B": pd.Series(np.r_[np.full(40, 100.0), np.full(241, 110.0)])}
    s = momentum.scores(c)
    assert abs(s["A"]) < 1e-9 and s["B"] > 0                                   # the last month is ignored


def test_monthly_repick():
    c = closes(boost=set(range(30)))
    spy = pd.Series(np.linspace(500, 520, 300), index=c["T0"].index)
    t1 = datetime(2026, 12, 16, tzinfo=UTC)
    st = momentum.run(None, CFG, c, {}, spy, t1)
    assert len(st["open"]) == 30 and abs(sum(tr["notional"] for tr in st["open"]) - 1000) < 1
    assert sum(1 for tr in st["open"] if int(tr["symbol"][1:]) < 30) >= 25     # mostly the boosted stocks
    st = momentum.run(st, CFG, c, {}, spy, t1.replace(day=20))                 # same month: no trades
    assert len(st["open"]) == 30 and not st["closed"]
    c2 = closes(seed=2, boost=set(range(30, 60)))                              # next month other stocks lead
    st = momentum.run(st, CFG, c2, {}, spy, datetime(2027, 1, 4, tzinfo=UTC))
    assert len(st["open"]) == 30 and len(st["closed"]) >= 20
    assert all(c["reason"].startswith("left the top 30") for c in st["closed"])
    assert "S&P 500" in st["rules_text"][-1] and st["benchmark"]["pct"] == 0.0


def test_benchmark_for_main_account():
    spy = pd.Series([100.0, 110.0], index=pd.to_datetime(["2026-11-20", "2026-12-15"]))
    st = {"started": "2026-11-23T07:00:00Z", "start": 1000, "balance": 1000, "open": [], "equity": 1065,
          "rules_text": ["a"]}
    momentum.add_benchmark(st, spy)
    assert st["benchmark"]["pct"] == 10.0 and st["rules_text"][-1].startswith("Since the start: this account +6.50%")


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
            n += 1
    print(f"{n} tests passed")
