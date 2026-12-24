"""Checks the odds maths. Run:  python tests/test_odds.py"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "odds"))
import engine as E  # noqa: E402

CFG = json.loads((ROOT / "odds" / "config.json").read_text())
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=E.UTC)
T = E.iso(NOW - timedelta(minutes=3))
OLD = E.iso(NOW - timedelta(hours=2))


def book(key, prices, updated=T, lay=None):
    markets = [{"key": "h2h", "last_update": updated, "outcomes": [{"name": n, "price": p} for n, p in prices.items()]}]
    if lay:
        markets.append({"key": "h2h_lay", "last_update": updated, "outcomes": [{"name": n, "price": p} for n, p in lay.items()]})
    return {"key": key, "title": key, "markets": markets}


def event(*books, hours=5, eid="e1"):
    return {"id": eid, "sport_key": "soccer_epl", "sport_title": "EPL", "home_team": "Arsenal", "away_team": "Chelsea",
            "commence_time": E.iso(NOW + timedelta(hours=hours)), "bookmakers": list(books)}


PIN = {"Arsenal": 2.00, "Draw": 3.50, "Chelsea": 3.80}          # 4.9% margin
close = lambda a, b, tol=1e-6: abs(a - b) < tol                  # noqa: E731


def test_devig():
    p = E.devig_power([1.95, 1.95])
    assert close(p[0], 0.5) and close(sum(p), 1)
    p = E.devig_power([1.25, 6.5, 11.0])
    assert close(sum(p), 1)
    flat = [(1 / o) / sum(1 / x for x in [1.25, 6.5, 11.0]) for o in [1.25, 6.5, 11.0]]
    assert p[2] < flat[2] and p[0] > flat[0], "power method takes more margin off the long shot"
    assert close(sum(E.devig_power([2.1, 2.1])), 1), "prices with no margin are just normalised"


def test_value():
    fair_home = E.devig_power(list(PIN.values()))[0]
    assert 0.47 < fair_home < 0.49
    row, values, arbs = E.analyse(event(book("pinnacle", PIN), book("coolbet", {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5})), CFG, NOW, 1000)
    assert len(values) == 1 and values[0]["outcome"] == "Arsenal" and values[0]["book"] == "coolbet"
    v = values[0]
    assert close(v["edge"], 2.20 * fair_home - 1, 1e-3) and 0.03 < v["edge"] < 0.08
    # quarter Kelly: 1000 * 0.25 * edge / (odds - 1), under the 2% cap
    assert close(v["stake"], round(1000 * 0.25 * (2.20 * fair_home - 1) / 1.20, 2), 0.011) and v["stake"] <= 20
    home = row["markets"][0]["outcomes"][0]
    assert home["name"] == "Arsenal" and close(home["value_from"], round(1.03 / fair_home, 2))
    assert [o["name"] for o in row["markets"][0]["outcomes"]] == ["Arsenal", "Draw", "Chelsea"]
    assert not arbs


def test_no_false_value():
    soft = {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5}
    none = lambda *b, **k: E.analyse(event(*b, **k), CFG, NOW, 1000)[1] == []   # noqa: E731
    assert none(book("pinnacle", PIN), book("coolbet", soft, updated=OLD)), "stale bookmaker price"
    assert none(book("pinnacle", PIN, updated=OLD), book("coolbet", soft)), "stale sharp price"
    assert none(book("coolbet", soft)), "no sharp price at all"
    assert none(book("pinnacle", PIN), book("coolbet", {**soft, "Arsenal": 2.06})), "edge under 3%"
    assert none(book("pinnacle", PIN), book("coolbet", {**soft, "Arsenal": 3.00})), "too good to be true"
    assert none(book("pinnacle", PIN), book("coolbet", soft), hours=0.1), "about to start"
    assert none(book("pinnacle", PIN), book("unibet", soft)), "a bookmaker that is not mine"
    assert none(book("pinnacle", {"Arsenal": 1.7, "Draw": 3.0, "Chelsea": 3.2}), book("coolbet", soft)), "sharp margin too wide to trust"
    # the exchange says Arsenal is 2.24/2.26: 2.20 at Coolbet is not value there, so no alert
    bf = book("betfair_ex_eu", {"Arsenal": 2.24, "Draw": 3.4, "Chelsea": 3.6}, lay={"Arsenal": 2.26, "Draw": 3.45, "Chelsea": 3.65})
    assert none(book("pinnacle", PIN), bf, book("coolbet", soft)), "exchange disagrees"


def test_exchange_fallback_and_confirm():
    bf = book("betfair_ex_eu", {"Arsenal": 2.06, "Draw": 3.65, "Chelsea": 4.0}, lay={"Arsenal": 2.08, "Draw": 3.7, "Chelsea": 4.1})
    soft = book("coolbet", {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5})
    _, values, _ = E.analyse(event(bf, soft), CFG, NOW, 1000)
    assert len(values) == 1 and values[0]["source"] == "betfair_ex_eu" and not values[0]["confirmed"]
    _, values, _ = E.analyse(event(book("pinnacle", PIN), bf, soft), CFG, NOW, 1000)
    assert len(values) == 1 and values[0]["source"] == "pinnacle + betfair_ex_eu" and values[0]["confirmed"]
    pin_p = E.devig_power(list(PIN.values()))[0]
    mid = [(1 / b + 1 / l) / 2 for b, l in [(2.06, 2.08), (3.65, 3.7), (4.0, 4.1)]]
    bf_p = mid[0] / sum(mid)
    assert close(values[0]["prob"], round((pin_p + bf_p) / 2, 4), 2e-4), "fair price is the average of both references"
    wide = book("betfair_ex_eu", {"Arsenal": 1.9, "Draw": 3.0, "Chelsea": 3.5}, lay={"Arsenal": 2.3, "Draw": 4.2, "Chelsea": 4.6})
    assert E.analyse(event(wide, soft), CFG, NOW, 1000)[1] == [], "thin exchange market is ignored"


def test_arb():
    a = book("coolbet", {"Arsenal": 2.30, "Draw": 3.2, "Chelsea": 3.3})
    b = book("betsson", {"Arsenal": 1.95, "Draw": 3.9, "Chelsea": 4.4})
    _, _, arbs = E.analyse(event(a, b), CFG, NOW, 1000)
    inv = 1 / 2.30 + 1 / 3.9 + 1 / 4.4
    assert len(arbs) == 1 and close(arbs[0]["profit"], 1 / inv - 1, 1e-4)
    legs = arbs[0]["legs"]
    assert close(sum(l["share"] for l in legs), 1, 1e-3)
    returns = [l["share"] * l["odds"] for l in legs]
    assert max(returns) - min(returns) < 1e-3 and min(returns) > 1, "every outcome pays the same, above the stake"
    _, _, none = E.analyse(event(a, book("betsson", {"Arsenal": 2.25, "Draw": 3.3, "Chelsea": 3.4})), CFG, NOW, 1000)
    assert none == []
    _, _, one = E.analyse(event(book("coolbet", {"Arsenal": 3.2, "Draw": 3.9, "Chelsea": 4.4})), CFG, NOW, 1000)
    assert one == [], "one bookmaker alone is a pricing mistake, not an arb"


def test_paper():
    paper = E.new_paper(CFG, NOW)
    ev = event(book("pinnacle", PIN), book("coolbet", {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5}))
    row, values, _ = E.analyse(ev, CFG, NOW, paper["bankroll"])
    arb = {"kind": "arb", "key": "e1|h2h|arb", "event": "e1", "market": "h2h"}
    assert len(E.paper_place(paper, [arb] + values)) == 1 and E.paper_place(paper, values) == [], "never the same bet twice"
    bet = paper["open"][0]
    stake = bet["stake"]
    # the sharp line moves towards the bet: closing line value goes up
    later = NOW + timedelta(hours=2)
    moved = event(book("pinnacle", {"Arsenal": 1.90, "Draw": 3.6, "Chelsea": 4.2}, updated=E.iso(later)))
    E.paper_update_close(paper, [E.analyse(moved, CFG, later, 1000)[0]], later)
    assert bet["clv"] > 0.08
    score = lambda h, a, done=True: [{"id": "e1", "completed": done, "home_team": "Arsenal", "away_team": "Chelsea",   # noqa: E731
                                      "scores": [{"name": "Arsenal", "score": str(h)}, {"name": "Chelsea", "score": str(a)}]}]
    end = NOW + timedelta(hours=8)
    assert E.paper_settle(paper, score(1, 0, done=False), end) == [], "not finished yet"
    done = E.paper_settle(paper, score(2, 1), end)
    assert done[0]["result"] == "win" and close(done[0]["pnl"], round(stake * 1.2, 2)) and close(paper["bankroll"], 1000 + done[0]["pnl"])
    s = E.paper_summary(paper)
    assert s["won"] == 1 and s["open"] == 0 and close(s["roi"], 1.2, 1e-3) and s["beat_close"] == 1
    assert E.result_of({"market": "h2h", "outcome": "Arsenal"}, score(1, 1)[0]) == "lose"
    assert E.result_of({"market": "h2h", "outcome": "Draw"}, score(1, 1)[0]) == "win"
    assert E.result_of({"market": "totals 2.5", "outcome": "Over"}, score(2, 1)[0]) == "win"
    assert E.result_of({"market": "totals 2.5", "outcome": "Under"}, score(2, 1)[0]) == "lose"
    assert E.result_of({"market": "totals 3", "outcome": "Over"}, score(2, 1)[0]) == "void"
    # a game with no result is voided after 4 days, stake returned
    p2 = E.new_paper(CFG, NOW)
    E.paper_place(p2, values)
    assert E.paper_settle(p2, [], NOW + timedelta(days=2)) == []
    v = E.paper_settle(p2, [], NOW + timedelta(days=5))
    assert v[0]["result"] == "void" and p2["bankroll"] == 1000


def soft_books(n, home=2.0, draw=3.4, away=3.6, updated=T):
    return [book(f"soft{i}", {"Arsenal": home, "Draw": draw, "Chelsea": away}, updated=updated) for i in range(n)]


def test_consensus_fallback():
    mine = book("coolbet", {"Arsenal": 2.25, "Draw": 3.3, "Chelsea": 3.5})
    _, values, _ = E.analyse(event(mine, *soft_books(8)), CFG, NOW, 1000)
    p = E.devig_power([2.0, 3.4, 3.6])[0]
    assert len(values) == 1 and not values[0]["sharp"] and values[0]["source"] == "consensus of 8 bookmakers"
    assert close(values[0]["prob"], round(p, 4), 1e-4) and values[0]["edge"] >= CFG["min_edge_consensus"]
    full = E.kelly_stake(2.25, p, 1000, CFG)
    assert close(values[0]["stake"], E.kelly_stake(2.25, p, 500, CFG)) and values[0]["stake"] < full, "half stake without a sharp price"
    small = book("coolbet", {"Arsenal": 2.15, "Draw": 3.3, "Chelsea": 3.5})          # +4%: enough with Pinnacle, not without
    assert E.analyse(event(small, *soft_books(8)), CFG, NOW, 1000)[1] == []
    assert E.analyse(event(mine, *soft_books(5)), CFG, NOW, 1000)[1] == [], "too few bookmakers for a consensus"
    assert E.analyse(event(mine, *soft_books(8, updated=OLD)), CFG, NOW, 1000)[1] == [], "stale consensus"
    # with a sharp price the consensus is not used: soft books lagging behind Pinnacle is the value itself
    _, v, _ = E.analyse(event(book("pinnacle", PIN), mine, *soft_books(8, home=2.3)), CFG, NOW, 1000)
    assert len(v) == 1 and v[0]["sharp"] and v[0]["source"] == "pinnacle"


def test_rank_and_links():
    mine = book("coolbet", {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5})
    mine["markets"][0]["outcomes"][0]["link"] = "https://coolbet.example/arsenal"
    rows = soft_books(5, home=2.1) + [book("soft9", {"Arsenal": 2.25, "Draw": 3.3, "Chelsea": 3.5})]
    _, v, _ = E.analyse(event(book("pinnacle", PIN), mine, *rows), CFG, NOW, 1000)
    assert v[0]["rank"] == 2 and v[0]["books_n"] == 8 and v[0]["link"] == "https://coolbet.example/arsenal"
    a = book("coolbet", {"Arsenal": 2.30, "Draw": 3.2, "Chelsea": 3.3})
    a["link"] = "https://coolbet.example/game"
    _, _, arbs = E.analyse(event(a, book("betsson", {"Arsenal": 1.95, "Draw": 3.9, "Chelsea": 4.4})), CFG, NOW, 1000)
    assert arbs[0]["legs"][0]["link"] == "https://coolbet.example/game" and arbs[0]["legs"][1]["link"] is None


def test_market_shape_and_trend():
    # hockey: the sharp price is 2-way (overtime included), one bookmaker quotes 3-way regulation time
    two = {"Arsenal": 1.80, "Chelsea": 2.10}
    three = book("coolbet", {"Arsenal": 2.40, "Draw": 4.0, "Chelsea": 2.9})
    others = [book(f"s{i}", {"Arsenal": 1.75, "Chelsea": 2.0}) for i in range(8)]
    _, v, a = E.analyse(event(book("pinnacle", two), three, book("betsson", {"Arsenal": 1.7, "Chelsea": 2.0}), *others), CFG, NOW, 1000)
    assert v == [] and a == [], "a 3-way price is never compared with a 2-way fair price"
    ev = event(book("pinnacle", PIN), book("coolbet", {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5}))
    row, values, _ = E.analyse(ev, CFG, NOW, 1000)
    older = json.loads(json.dumps(row))
    older["markets"][0]["outcomes"][0]["fair"] = 2.20                       # was longer: shortened towards the bet
    E.add_trend(values, [row], [older])
    assert values[0]["trend"] == "toward" and values[0]["prev_fair"] == 2.20
    older["markets"][0]["outcomes"][0]["fair"] = 1.95
    E.add_trend(values, [row], [older])
    assert values[0]["trend"] == "away"
    E.add_trend(values, [row], [])
    assert values[0]["trend"] is None


def test_no_scores_league():
    paper = E.new_paper(CFG, NOW)
    ev = event(book("pinnacle", {"Arsenal": 2.00, "Chelsea": 1.86}), book("coolbet", {"Arsenal": 2.20, "Chelsea": 1.70}))
    ev["sport_key"] = "icehockey_liiga"
    E.paper_place(paper, E.analyse(ev, CFG, NOW, 1000)[1])
    assert E.paper_settle(paper, [], NOW + timedelta(hours=8), CFG["no_scores"]) == [], "not before the game ends"
    done = E.paper_settle(paper, [], NOW + timedelta(hours=36), CFG["no_scores"])
    assert done[0]["result"] == "unscored" and paper["bankroll"] == 1000 and paper["open"] == []
    s = E.paper_summary(paper)
    assert s["staked"] == 0 and s["roi"] is None and s["bets"] == 1, "kept in the test, no profit or loss"
    key = done[0]["key"]
    assert E.apply_manual(paper, {"other": "win"}) == []
    stake = done[0]["stake"]
    E.apply_manual(paper, {key: "win"})
    assert done[0]["result"] == "win" and close(paper["bankroll"], 1000 + round(stake * 1.2, 2))
    assert E.apply_manual(paper, {key: "lose"}) == [], "a result is applied once only"
    assert E.paper_summary(paper)["won"] == 1


def test_hockey_draw_and_measured_clv():
    ev = event(book("pinnacle", {"Arsenal": 1.80, "Chelsea": 2.10}),
               book("coolbet", {"Arsenal": 2.30, "Draw": 4.2, "Chelsea": 2.9}),
               book("betsson", {"Arsenal": 2.00, "Chelsea": 2.10}))
    ev["sport_key"] = "icehockey_nhl"
    row, v, _ = E.analyse(ev, CFG, NOW, 1000)
    assert [o["name"] for o in row["markets"][0]["outcomes"]] == ["Arsenal", "Chelsea"], "60-minute prices left out"
    assert [x["book"] for x in v] == ["betsson"]
    paper = E.new_paper(CFG, NOW)
    paper["settled"].append({"outcome": "Draw", "sport": "icehockey_nhl", "result": "lose", "pnl": -2.0, "stake": 2.0})
    paper["bankroll"] = 998.0
    assert len(E.void_hockey_draws(paper)) == 1 and paper["bankroll"] == 1000 and E.void_hockey_draws(paper) == []
    paper["settled"].append({"outcome": "Chelsea", "sport": "icehockey_liiga", "result": "win", "pnl": 6.0, "stake": 2.0,
                             "sharp": False, "placed": "2026-11-25T10:00:00Z", "manual": True})
    paper["settled"].append({"outcome": "Chelsea", "sport": "icehockey_nhl", "result": "win", "pnl": 6.0, "stake": 2.0,
                             "sharp": True, "placed": "2026-11-25T10:00:00Z"})
    paper["bankroll"] = 1012.0
    assert len(E.void_hockey_draws(paper)) == 1 and paper["bankroll"] == 1006, "consensus 60-minute bet voided, sharp one kept"
    # closing line value counts only once a later scan saw the price
    p2 = E.new_paper(CFG, NOW)
    e2 = event(book("pinnacle", PIN), book("coolbet", {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5}))
    r2, vals, _ = E.analyse(e2, CFG, NOW, 1000)
    E.paper_place(p2, vals)
    E.paper_update_close(p2, [r2], NOW)
    assert not E.clv_measured(p2["open"][0]) and E.paper_summary(p2)["clv_measured"] == 0
    E.paper_update_close(p2, [r2], NOW + timedelta(minutes=60))
    assert E.clv_measured(p2["open"][0]) and E.paper_summary(p2)["clv_measured"] == 1


def test_liiga_results():
    paper = E.new_paper(CFG, NOW)
    ev = event(book("pinnacle", {"Arsenal": 2.00, "Chelsea": 1.86}), book("coolbet", {"Arsenal": 2.20, "Chelsea": 1.70}))
    ev.update(sport_key="icehockey_liiga", home_team="Oulun Kärpät", away_team="Vaasan Sport")
    for bm in ev["bookmakers"]:
        for o in bm["markets"][0]["outcomes"]:
            o["name"] = {"Arsenal": "Oulun Kärpät", "Chelsea": "Vaasan Sport"}[o["name"]]
    E.paper_place(paper, E.analyse(ev, CFG, NOW, 1000)[1])
    bet = paper["open"][0]
    assert bet["outcome"] == "Oulun Kärpät"
    game = lambda h, a, ended=True, hours=5: {"start": E.iso(NOW + timedelta(hours=hours)), "ended": ended,   # noqa: E731
                                              "finishedType": "ENDED_DURING_WINNING_SHOT_COMPETITION",
                                              "homeTeam": {"teamName": "Kärpät", "goals": h}, "awayTeam": {"teamName": "Sport", "goals": a}}
    later = NOW + timedelta(hours=9)
    assert E.liiga_scores([game(2, 2)], paper["open"]) == [], "still tied in the data: left for the dashboard"
    assert E.liiga_scores([game(3, 2, ended=False)], paper["open"]) == []
    assert E.liiga_scores([game(3, 2, hours=40)], paper["open"]) == [], "another day's game"
    assert E.liiga_scores([{**game(3, 2), "awayTeam": {"teamName": "Ilves", "goals": 2}}], paper["open"]) == []
    assert E.paper_settle(paper, [], later, CFG["no_scores"]) == [], "waits for a result before closing as unscored"
    done = E.paper_settle(paper, E.liiga_scores([game(3, 2)], paper["open"]), later, CFG["no_scores"])
    assert done[0]["result"] == "win" and paper["bankroll"] > 1000, "a shootout win counts"
    # a bet already closed as unscored still gets its result when it arrives
    p2 = E.new_paper(CFG, NOW)
    E.paper_place(p2, E.analyse(ev, CFG, NOW, 1000)[1])
    E.paper_settle(p2, [], NOW + timedelta(hours=40), CFG["no_scores"])
    assert p2["settled"][0]["result"] == "unscored"
    assert E.settle_unscored(p2, E.liiga_scores([game(1, 4)], p2["settled"]))[0]["result"] == "lose" and p2["bankroll"] < 1000
    assert E.result_of({"market": "h2h", "outcome": "A", "sport": "icehockey_nhl"},
                       {"home_team": "A", "away_team": "B", "scores": [{"name": "A", "score": "2"}, {"name": "B", "score": "2"}]}) is None


def test_budget():
    first = datetime(2026, 11, 1, 0, 0, tzinfo=E.UTC)
    assert close(E.days_to_reset(first, 1), 30) and close(E.days_to_reset(NOW, 1), 16.5)
    at = lambda h: E.iso(NOW + timedelta(hours=h))                                    # noqa: E731
    cands = [("epl", 5, at(2)), ("nba", 8, at(9)), ("nhl", 6, at(3)), ("liiga", 4, at(30)), ("cup", 0, ""), ("seriea", 3, at(1))]
    # free plan, fresh month: share ~1.3 per run, so up to 3 hot leagues, soonest game first
    assert E.plan_scan(cands, {}, NOW, 500, CFG) == ["seriea", "epl", "nhl"]
    # a league fetched 20 minutes ago is not hot again yet; leagues far from kick-off wait for a quiet run
    last = {"seriea": E.iso(NOW - timedelta(minutes=20))}
    assert E.plan_scan(cands, last, NOW, 500, CFG) == ["epl", "nhl"]
    quiet = [c for c in cands if c[0] in ("nba", "liiga")]
    assert E.plan_scan(quiet, {"liiga": E.iso(NOW - timedelta(hours=20))}, NOW, 500, CFG) == ["nba", "liiga"], "never fetched first; 20 idle hours saved enough for both"
    assert E.plan_scan(quiet, {"nba": E.iso(NOW - timedelta(hours=2)), "liiga": E.iso(NOW - timedelta(hours=5))}, NOW, 500, CFG) == [], \
        "nothing refreshed more than every 12 hours away from kick-off"
    # start of the month on the free plan: under one league per run, yet quiet leagues still get refreshed
    first_quiet = [("nba", 8, E.iso(first + timedelta(hours=9)))]
    assert E.plan_scan(first_quiet, {"x": E.iso(first - timedelta(minutes=30))}, first, 500, CFG) == [], "just fetched: wait"
    assert E.plan_scan(first_quiet, {"x": E.iso(first - timedelta(hours=3))}, first, 500, CFG) == ["nba"], "saved-up share"
    assert E.plan_scan(cands, {}, NOW, 0, CFG) == [] and E.plan_scan(cands, {}, NOW, 2, CFG) == [], "near zero: stop"
    assert len(E.plan_scan(cands, {}, NOW, 20000, CFG)) == 5, "paid plan: everything with games"
    # a month of hourly runs with games always about to start never spends more than it has
    remaining, t, scans = 500, first, 0
    while t < first + timedelta(days=30):
        n = len(E.plan_scan([(f"l{i}", 3, E.iso(t + timedelta(hours=1))) for i in range(10)], {}, t, remaining, CFG))
        remaining -= n
        scans += n
        t += timedelta(hours=1)
    assert remaining >= 0 and scans > 450, (remaining, scans)


def test_test_books():
    """Test-only bookmakers give paper bets but never alerts, arbitrage or price-table entries."""
    uni = book("unibet_se", {"Arsenal": 2.20, "Draw": 3.3, "Chelsea": 3.5})
    row, values, arbs = E.analyse(event(book("pinnacle", PIN), uni), CFG, NOW, 1000)
    assert len(values) == 1 and values[0]["book"] == "unibet_se" and values[0]["test"]
    assert all("unibet_se" not in o["prices"] for m in row["markets"] for o in m["outcomes"]), "not in the price table"
    assert arbs == []
    paper = E.new_paper(CFG, NOW)
    assert E.paper_place(paper, values)[0].get("test")
    cool = book("coolbet", {"Arsenal": 2.18, "Draw": 3.3, "Chelsea": 3.5})
    _, values, _ = E.analyse(event(book("pinnacle", PIN), cool, uni), CFG, NOW, 1000)
    placed = E.paper_place(E.new_paper(CFG, NOW), values)
    assert len(placed) == 1 and placed[0]["book"] == "coolbet", "a real bookmaker comes first for the same outcome"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok ", t.__name__)
    print(f"{len(tests)} tests passed")
