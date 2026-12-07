"""Copy chosen paper trades to Kraken Futures. Kraken retired its public demo on 14 July 2026, so this runs on
the real account; Aleksandrs chose a 50 EUR test (6 Dec 2026). scale "auto" = live equity / paper balance.

How it works, once per scan, after the paper account has been updated:
  1. A live trade whose paper trade has closed (or whose position is gone on Kraken) is closed:
     its leftover orders are cancelled and any remaining position is closed at market.
  2. If the paper stop has moved (stop to entry after target 1), the stop order on Kraken is replaced.
  3. A NEW paper trade (opened in the last `max_age_minutes`) from a source in `sources` is copied:
     market order, then a stop order and one take-profit order per target, all kept ON the exchange,
     so they work even when the bot is not running.
Only one live trade per coin at a time (Kraken nets positions per coin). Safety: a daily loss limit
stops new trades, the trade is skipped if the price moved more than `max_slip_pct` from the paper
entry, and a trade whose stop order fails is closed at once.

The state lives in account["live"]. Logs show counts and coins only, never keys.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
import os
import time
import urllib.parse
from datetime import UTC, datetime

import requests

URLS = {"demo": "https://demo-futures.kraken.com", "real": "https://futures.kraken.com"}
PREFIX = "/derivatives/api/v3"


class Kraken:
    def __init__(self, mode: str, key: str, secret: str):
        self.base = URLS[mode]
        self.key, self.secret = key, secret
        self._nonce = int(time.time() * 1000)

    def _sign(self, path: str, data: str, nonce: str) -> str:
        endpoint = path[len("/derivatives"):] if path.startswith("/derivatives") else path
        digest = hashlib.sha256((data + nonce + endpoint).encode()).digest()
        mac = hmac.new(base64.b64decode(self.secret), digest, hashlib.sha512).digest()
        return base64.b64encode(mac).decode()

    def call(self, method: str, name: str, params: dict | None = None, private: bool = True) -> dict:
        path = f"{PREFIX}/{name}"
        data = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
        headers = {}
        if private:
            self._nonce = max(self._nonce + 1, int(time.time() * 1000))
            nonce = str(self._nonce)
            headers = {"APIKey": self.key, "Nonce": nonce, "Authent": self._sign(path, data, nonce)}
        url = self.base + path + (f"?{data}" if data else "")
        r = requests.request(method, url, headers=headers, timeout=20)
        js = r.json()
        if js.get("result") != "success":
            raise RuntimeError(f"Kraken {name}: {js.get('error') or js.get('errors') or r.status_code}")
        return js

    # ---- reading
    def instruments(self) -> dict:
        out = {}
        for i in self.call("GET", "instruments", private=False).get("instruments", []):
            if i.get("tradeable", True):
                out[i["symbol"].upper()] = i
        return out

    def prices(self) -> dict:
        return {t["symbol"].upper(): float(t.get("markPrice") or t.get("last") or 0)
                for t in self.call("GET", "tickers", private=False).get("tickers", []) if t.get("symbol")}

    def orderbook(self, symbol: str) -> dict:
        return self.call("GET", "orderbook", {"symbol": symbol}, private=False).get("orderBook", {})

    def positions(self) -> dict:
        """symbol -> signed size (+ long, - short)."""
        out = {}
        for p in self.call("GET", "openpositions").get("openPositions", []):
            out[p["symbol"].upper()] = float(p["size"]) * (1 if p["side"] == "long" else -1)
        return out

    def orders(self) -> list[dict]:
        return self.call("GET", "openorders").get("openOrders", [])

    def equity(self) -> float | None:
        acc = self.call("GET", "accounts").get("accounts", {})
        flex = acc.get("flex") or {}
        for k in ("portfolioValue", "marginEquity", "balanceValue"):
            if flex.get(k) is not None:
                return float(flex[k])
        return None

    # ---- acting
    def send(self, **p) -> dict:
        if "reduceOnly" in p:
            p["reduceOnly"] = "true" if p["reduceOnly"] else "false"
        st = self.call("POST", "sendorder", p).get("sendStatus", {})
        if st.get("status") not in ("placed", "filled", "partiallyFilled"):
            raise RuntimeError(f"order refused: {st.get('status')}")
        return st

    def cancel(self, order_id: str) -> None:
        self.call("POST", "cancelorder", {"order_id": order_id})


def client_from_env(mode: str) -> Kraken | None:
    key = os.environ.get("KRAKEN_DEMO_KEY" if mode == "demo" else "KRAKEN_KEY", "")
    secret = os.environ.get("KRAKEN_DEMO_SECRET" if mode == "demo" else "KRAKEN_SECRET", "")
    return Kraken(mode, key, secret) if key and secret else None


def contract(symbol: str) -> str:
    """BTCUSDT -> PF_XBTUSD, SOLUSDT -> PF_SOLUSD (Kraken's perpetual futures)."""
    base = symbol.upper().removesuffix("USDT").removesuffix("USD")
    return f"PF_{'XBT' if base == 'BTC' else base}USD"


def _round(x: float, step_decimals) -> float:
    d = int(step_decimals or 0)
    f = 10 ** d
    return math.floor(x * f) / f


def _tick(price: float, tick: float | None) -> float:
    t = float(tick or 0)
    return round(round(price / t) * t, 10) if t > 0 else price


def telegram(text: str) -> None:
    tok, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          data={"chat_id": chat, "text": text}, timeout=15)
        except Exception:
            pass


def sync(acc: dict, cfg: dict, client, source_of, now: datetime | None = None, notify=telegram) -> str:
    """Bring Kraken in line with the paper account. Returns one log line (counts only)."""
    now = now or datetime.now(UTC)
    mode = cfg.get("mode", "demo")
    who = "Kraken demo" if mode == "demo" else "Kraken REAL"
    live = acc.setdefault("live", {"trades": {}, "closed": [], "events": []})
    live["mode"] = mode
    tag = "[DEMO] " if mode == "demo" else ""

    def event(text: str) -> None:
        live["events"] = (live.get("events", []) + [{"time": now.isoformat(timespec="seconds"), "text": text}])[-40:]
        notify(f"{tag}Kraken: {text}")

    insts = client.instruments()
    pos = client.positions()
    orders = client.orders()
    by_tag: dict[str, list[dict]] = {}
    for o in orders:
        cid = str(o.get("cliOrdId") or "")
        if cid.startswith("b") and "-" in cid:
            by_tag.setdefault(cid.split("-")[0][1:], []).append(o)
    paper_open = {tr["id"]: tr for tr in acc.get("open", []) if not tr.get("pending")}
    closed_now = opened_now = moved = 0

    # 1-2: existing live trades
    for pid, lt in list(live["trades"].items()):
        tr = paper_open.get(pid)
        sign = 1 if lt["side"] == "long" else -1
        held = pos.get(lt["contract"], 0.0)
        if tr is None or held * sign <= 0:
            for o in by_tag.get(pid, []):
                try:
                    client.cancel(o["order_id"])
                except Exception:
                    pass
            if held * sign > 0:
                client.send(orderType="mkt", symbol=lt["contract"], side="sell" if sign == 1 else "buy",
                            size=abs(held), reduceOnly=True, cliOrdId=f"b{pid}-x{int(now.timestamp())}")
            why = "paper trade closed" if tr is None else "closed on Kraken by its stop or targets"
            live["closed"] = (live.get("closed", []) + [{**lt, "closed": now.isoformat(timespec="seconds"),
                                                         "why": why}])[-100:]
            del live["trades"][pid]
            live["skipped"] = (live.get("skipped", []) + [pid])[-200:]     # copy each paper trade only once
            closed_now += 1
            event(f"closed {lt['side']} {lt['contract']} ({why})")
            continue
        if abs(tr["stop"] - lt["stop"]) > 1e-12:
            inst = insts.get(lt["contract"], {})
            new_stop = _tick(tr["stop"], inst.get("tickSize"))
            n = lt.get("n", 0) + 1
            placed = client.send(orderType="stp", symbol=lt["contract"], side="sell" if sign == 1 else "buy",
                                 size=abs(held), stopPrice=new_stop, triggerSignal="last", reduceOnly=True,
                                 cliOrdId=f"b{pid}-s{n}")
            for o in by_tag.get(pid, []):
                if o.get("orderType") in ("stop", "stp") or "-s" in str(o.get("cliOrdId")):
                    try:
                        client.cancel(o["order_id"])
                    except Exception:
                        pass
            lt.update(stop=tr["stop"], n=n, stop_order=placed.get("order_id"))
            moved += 1
            event(f"moved stop on {lt['contract']} to {new_stop}")

    # daily loss limit: no new trades after losing max_daily_loss_pct of the day's starting equity
    eq = client.equity()
    day = now.strftime("%Y-%m-%d")
    if eq is not None:
        live["equity"] = round(eq, 2)
        if live.get("day") != day:
            live.update(day=day, day_start=eq, halted=False, opened_today=0)
        elif not live["trades"] and not live.get("opened_today"):
            # nothing traded yet today: any change in value is money moved in or out, not a trading loss
            live.update(day_start=eq, halted=False)
        limit = cfg.get("max_daily_loss_pct", 5)
        if not live.get("halted") and live.get("day_start") and eq < live["day_start"] * (1 - limit / 100):
            live["halted"] = True
            event(f"down more than {limit}% today, no new trades until tomorrow")

    # 3: copy new paper trades
    skipped = []
    if cfg.get("enabled") and not live.get("halted"):
        busy = {lt["contract"] for lt in live["trades"].values()}
        prices = client.prices()
        scale = cfg.get("scale", "auto")
        if scale == "auto":                      # same share of the account as the paper trade
            scale = (eq or 0) / acc["balance"] if acc.get("balance") else 0
        scale = float(scale) * float(cfg.get("risk_mult", 1.0))
        for pid, tr in paper_open.items():
            if pid in live["trades"] or pid in live.setdefault("skipped", []):
                continue
            if source_of(tr) not in cfg.get("sources", []):
                continue
            age = (now - datetime.fromisoformat(tr["opened"].replace("Z", "+00:00"))).total_seconds() / 60
            if age > cfg.get("max_age_minutes", 30):
                continue
            sym = contract(tr["symbol"])
            sign = 1 if tr["side"] == "long" else -1
            why = None
            inst = insts.get(sym)
            price = prices.get(sym, 0)
            if inst is None or not price:
                why = "coin not traded on Kraken"
            elif sym in busy or pos.get(sym, 0) != 0:
                why = "already holding this coin on Kraken"
            elif abs(price / tr["entry"] - 1) * 100 > cfg.get("max_slip_pct", 0.5):
                why = "price moved away from the paper entry"
            elif len(live["trades"]) >= cfg.get("max_open", 5):
                why = "too many live trades open"
            size = _round(tr["notional"] * scale / price, inst.get("contractValueTradePrecision")) if inst else 0
            if why is None and size <= 0:
                why = "trade too small for Kraken"
            if why:
                live["skipped"] = (live["skipped"] + [pid])[-200:]
                skipped.append(f"{tr['symbol']}: {why}")
                if why == "trade too small for Kraken":
                    event(f"missed {tr['side']} {sym}: {why} (needs a bigger account)")
                continue
            exposure = sum(lt["size"] * prices.get(lt["contract"], lt["entry"]) for lt in live["trades"].values())
            if eq and exposure + size * price > eq * cfg.get("max_leverage", 1.8):
                live["skipped"] = (live["skipped"] + [pid])[-200:]
                skipped.append(f"{tr['symbol']}: would exceed the leverage limit")
                event(f"missed {tr['side']} {sym}: not enough funds (open trades already use the limit)")
                continue
            side, back = ("buy", "sell") if sign == 1 else ("sell", "buy")
            try:
                entry = client.send(orderType="mkt", symbol=sym, side=side, size=size, cliOrdId=f"b{pid}-e")
            except Exception as e:                   # refused (funds, leverage cap): skip this trade only
                live["skipped"] = (live["skipped"] + [pid])[-200:]
                skipped.append(f"{tr['symbol']}: Kraken refused the order ({str(e)[:60]})")
                event(f"missed {tr['side']} {sym}: Kraken refused the order ({str(e)[:60]})")
                continue
            try:
                st = client.send(orderType="stp", symbol=sym, side=back, size=size,
                                 stopPrice=_tick(tr["stop"], inst.get("tickSize")), triggerSignal="last",
                                 reduceOnly=True, cliOrdId=f"b{pid}-s0")
            except Exception as e:                   # never hold a position without a stop
                client.send(orderType="mkt", symbol=sym, side=back, size=size, reduceOnly=True,
                            cliOrdId=f"b{pid}-x0")
                event(f"could not place the stop for {sym}, closed it again ({e})")
                live["skipped"] = (live["skipped"] + [pid])[-200:]
                continue
            targets = [t for t in (tr.get("targets") or [])[tr.get("tp_hit", 0):] if (t - price) * sign > 0]
            parts, left = [], size
            for i in range(len(targets)):
                part = left if i == len(targets) - 1 else _round(size / len(targets), inst.get("contractValueTradePrecision"))
                if part > 0:
                    parts.append((targets[i], part))
                    left = round(left - part, 10)
            for i, (t, part) in enumerate(parts):
                try:
                    client.send(orderType="take_profit", symbol=sym, side=back, size=part,
                                stopPrice=_tick(t, inst.get("tickSize")), triggerSignal="last",
                                reduceOnly=True, cliOrdId=f"b{pid}-t{i}")
                except Exception:
                    pass                             # the stop and the paper close still protect it
            live["trades"][pid] = {"contract": sym, "side": tr["side"], "size": size, "entry": price,
                                   "stop": tr["stop"], "targets": [t for t, _ in parts], "source": source_of(tr),
                                   "opened": now.isoformat(timespec="seconds"), "n": 0,
                                   "entry_order": entry.get("order_id"), "stop_order": st.get("order_id")}
            busy.add(sym)
            opened_now += 1
            live["opened_today"] = live.get("opened_today", 0) + 1
            event(f"opened {tr['side']} {sym} size {size} near {price:g}, stop {tr['stop']:g}, "
                  f"{len(parts)} target(s) ({source_of(tr).removeprefix('Telegram: ')})")
    state = "on" if cfg.get("enabled") else "off"
    if live.get("halted"):
        state = "paused by the daily loss limit"
    line = (f"{who} ({state}): {opened_now} opened, {closed_now} closed, {moved} stop(s) moved, "
            f"{len(live['trades'])} open, {len(skipped)} skipped")
    if skipped:
        line += " [" + "; ".join(skipped[:5]) + "]"
    return line


def book_snapshot(bids: list, asks: list, side: str) -> dict | None:
    """Buy vs sell volume near the price. imb = (bids - asks) / (bids + asks) within 0.5% of the mid price;
    agree = imb in the trade's direction (+ means the book leans the same way as the trade)."""
    bids = sorted(((float(p), float(q)) for p, q in bids), reverse=True)
    asks = sorted((float(p), float(q)) for p, q in asks)
    if not bids or not asks:
        return None
    mid = (bids[0][0] + asks[0][0]) / 2
    out = {"spread_pct": round((asks[0][0] - bids[0][0]) / mid * 100, 4)}
    for band in (0.5, 1.0):
        b = sum(p * q for p, q in bids if p >= mid * (1 - band / 100))
        a = sum(p * q for p, q in asks if p <= mid * (1 + band / 100))
        key = "" if band == 0.5 else "_1pct"
        out["bid_usd" + key], out["ask_usd" + key] = round(b), round(a)
        out["imb" + key] = round((b - a) / (b + a), 3) if b + a else 0.0
    out["agree"] = round(out["imb"] * (1 if side == "long" else -1), 3)
    return out


def record_books(acc: dict, client, now: datetime | None = None, max_age_minutes: int = 30) -> int:
    """Experiment (7 Dec 2026, Aleksandrs's idea): store a Kraken order book snapshot on every new crypto
    paper trade. Changes no trade. Judge after 50+ closed trades: do trades the book agreed with do better?"""
    now = now or datetime.now(UTC)
    done = 0
    for tr in acc.get("open", []):
        if tr.get("pending") or tr.get("book") is not None:
            continue
        age = (now - datetime.fromisoformat(tr["opened"].replace("Z", "+00:00"))).total_seconds() / 60
        if age > max_age_minutes:
            continue
        try:
            ob = client.orderbook(contract(tr["symbol"]))
            snap = book_snapshot(ob.get("bids", []), ob.get("asks", []), tr["side"])
        except Exception:
            snap = None
        tr["book"] = snap or {}
        done += 1 if snap else 0
    return done
