"""Offline tests for scanner/live.py with a pretend Kraken (no network)."""
import base64
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scanner"))
import live  # noqa: E402
import paper  # noqa: E402

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
CFG = {"enabled": True, "mode": "demo", "sources": ["Telegram: IZ signals bot 4h"], "scale": 1.0,
       "max_slip_pct": 0.5, "max_age_minutes": 30, "max_open": 5, "max_daily_loss_pct": 5}


class Fake:
    def __init__(self, price=100.0, equity=10000.0, fail_stop=False):
        self.price, self.eq, self.fail_stop = price, equity, fail_stop
        self.pos, self.open_orders, self.sent, self.cancelled = {}, [], [], []

    def instruments(self):
        return {"PF_SOLUSD": {"tickSize": 0.001, "contractValueTradePrecision": 2},
                "PF_XBTUSD": {"tickSize": 1, "contractValueTradePrecision": 4}}

    def prices(self):
        return {"PF_SOLUSD": self.price, "PF_XBTUSD": 50000.0}

    def positions(self):
        return dict(self.pos)

    def orders(self):
        return list(self.open_orders)

    def equity(self):
        return self.eq

    def send(self, **p):
        if p["orderType"] == "stp" and self.fail_stop:
            raise RuntimeError("order refused: invalidPrice")
        self.sent.append(p)
        oid = f"o{len(self.sent)}"
        sign = 1 if p["side"] == "buy" else -1
        if p["orderType"] == "mkt":
            self.pos[p["symbol"]] = round(self.pos.get(p["symbol"], 0) + sign * p["size"], 10)
            if self.pos[p["symbol"]] == 0:
                del self.pos[p["symbol"]]
        else:
            self.open_orders.append({"order_id": oid, "cliOrdId": p["cliOrdId"], "orderType": p["orderType"],
                                     "symbol": p["symbol"]})
        return {"status": "placed", "order_id": oid}

    def cancel(self, oid):
        self.cancelled.append(oid)
        self.open_orders = [o for o in self.open_orders if o["order_id"] != oid]


def trade(**kw):
    tr = {"id": "abc12345", "symbol": "SOLUSDT", "side": "short", "tf": "tg", "rule": "IZ signals bot 4h post 7",
          "opened": (NOW - timedelta(minutes=5)).isoformat(), "entry": 100.2, "stop": 102.0,
          "targets": [98.0, 96.0, 94.0], "tp_hit": 0, "notional": 300.0}
    tr.update(kw)
    return tr


def run(acc, k, **cfg):
    return live.sync(acc, {**CFG, **cfg}, k, paper.source_of, now=NOW, notify=lambda t: None)


def test_contract_names():
    assert live.contract("BTCUSDT") == "PF_XBTUSD" and live.contract("SOLUSDT") == "PF_SOLUSD"


def test_open_with_stop_and_targets():
    k, acc = Fake(), {"open": [trade()]}
    line = run(acc, k)
    kinds = [(p["orderType"], p["side"]) for p in k.sent]
    assert kinds[0] == ("mkt", "sell") and kinds[1] == ("stp", "buy"), kinds
    assert [p["orderType"] for p in k.sent[2:]] == ["take_profit"] * 3
    assert abs(sum(p["size"] for p in k.sent[2:]) - 3.0) < 1e-9          # 300 USD / 100 = 3 SOL
    assert all(p.get("reduceOnly") for p in k.sent[1:])
    assert k.pos["PF_SOLUSD"] == -3.0 and "1 opened" in line
    run(acc, k)                                                           # nothing new the second time
    assert len(k.sent) == 5


def test_skips():
    k = Fake(price=101.5)                                                 # 1.3% away from paper entry
    acc = {"open": [trade()]}
    assert "price moved away" in run(acc, k) and not k.sent
    k = Fake()
    acc = {"open": [trade(rule="IZ signals bot 1h post 3")]}              # source not chosen
    run(acc, k)
    assert not k.sent
    acc = {"open": [trade(opened=(NOW - timedelta(hours=2)).isoformat())]}  # too old
    run(acc, k)
    assert not k.sent
    acc = {"open": [trade(pending=True)]}                                 # limit order not filled yet
    run(acc, k)
    assert not k.sent


def test_stop_failure_closes_position():
    k, acc = Fake(fail_stop=True), {"open": [trade()]}
    run(acc, k)
    assert k.pos == {} and not acc["live"]["trades"]


def test_stop_moves_and_close():
    k, acc = Fake(), {"open": [trade()]}
    run(acc, k)
    acc["open"][0]["stop"] = 100.2                                        # paper moved stop to entry
    assert "1 stop(s) moved" in run(acc, k)
    assert k.sent[-1]["orderType"] == "stp" and k.sent[-1]["stopPrice"] == 100.2
    assert len([o for o in k.open_orders if o["orderType"] == "stp"]) == 1
    acc["open"] = []                                                      # paper trade closed
    assert "1 closed" in run(acc, k)
    assert k.pos == {} and k.open_orders == [] and len(acc["live"]["closed"]) == 1


def test_closed_on_exchange():
    k, acc = Fake(), {"open": [trade()]}
    run(acc, k)
    k.pos = {}                                                            # stop hit on Kraken
    run(acc, k)
    assert not acc["live"]["trades"] and k.open_orders == []
    assert not any(p["orderType"] == "mkt" for p in k.sent[5:])           # nothing to close


def test_daily_loss_limit():
    k, acc = Fake(), {"open": [trade(id="first")]}
    run(acc, k)                                                           # one trade opened today
    acc["open"] = []
    k.eq = 9400                                                           # -6% after trading today
    run(acc, k)
    n = len(k.sent)
    acc["open"] = [trade()]
    assert "paused" in run(acc, k, max_daily_loss_pct=5) and len(k.sent) == n


def test_auto_scale():
    k, acc = Fake(equity=58.0), {"open": [trade()], "balance": 1000.0}  # 58 USD live vs 1,000 paper
    run(acc, k, scale="auto")
    assert abs(k.sent[0]["size"] - 0.17) < 1e-9
    k, acc = Fake(equity=58.0), {"open": [trade()], "balance": 1000.0}
    run(acc, k, scale="auto", risk_mult=2)
    assert abs(k.sent[0]["size"] - 0.34) < 1e-9                          # 300 USD x 0.058 / 100


def test_leverage_limit_and_refusal():
    k, acc = Fake(equity=100.0), {"open": [trade(notional=300.0)]}       # 3x the account
    assert "leverage limit" in run(acc, k) and not k.sent
    class Refuse(Fake):
        def send(self, **p):
            raise RuntimeError("order refused: insufficientAvailableFunds")
    k, acc = Refuse(), {"open": [trade()]}
    assert "refused" in run(acc, k) and not acc["live"]["trades"]


def test_book_snapshot():
    bids = [[99.9, 10], [99.6, 10], [98.0, 100]]          # 98 is outside 0.5% of the mid
    asks = [[100.1, 5], [100.4, 5], [102.0, 100]]
    snap = live.book_snapshot(bids, asks, "short")
    assert snap["bid_usd"] == round(99.9 * 10 + 99.6 * 10) and snap["ask_usd"] == round(100.1 * 5 + 100.4 * 5)
    assert snap["imb"] > 0 and snap["agree"] == -snap["imb"]   # buyers heavier: disagrees with a short
    class Book(Fake):
        def orderbook(self, sym):
            return {"bids": bids, "asks": asks}
    acc = {"open": [trade(), trade(id="old", opened=(NOW - timedelta(hours=3)).isoformat())]}
    assert live.record_books(acc, Book(), now=NOW) == 1
    assert acc["open"][0]["book"]["agree"] < 0 and "book" not in acc["open"][1]


def test_transfer_is_not_a_loss():
    k, acc = Fake(equity=30.0), {"open": []}
    run(acc, k)
    k.eq = 25.0                                                           # money moved out, no trade today
    acc["open"] = [trade(notional=20.0)]
    run(acc, k)
    assert not acc["live"].get("halted") and k.sent                       # still trades
    k.eq = 22.0                                                           # a real loss after trading: halt
    acc["open"] = []
    run(acc, k)
    assert acc["live"]["halted"]


def test_signature_shape():
    k = live.Kraken("demo", "key", base64.b64encode(b"secret").decode())
    a = k._sign("/derivatives/api/v3/sendorder", "symbol=PF_XBTUSD", "1")
    b = k._sign("/api/v3/sendorder", "symbol=PF_XBTUSD", "1")
    assert a == b and len(base64.b64decode(a)) == 64


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
            n += 1
    print(f"{n} tests passed")
