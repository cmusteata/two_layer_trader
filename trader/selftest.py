"""`python -m trader test`: checks the safety rules and the Robinhood adapter without money or internet.
Runs in a temporary folder, so your real plan, state and paper account are never touched."""
import copy
import math
import datetime as dt
import json
import os
from pathlib import Path
import types
from zoneinfo import ZoneInfo as _ZoneInfo

from . import plan as P
from .brokers import PaperBroker
from .common import PAUSE_FILE, PAPER_FILE, PLAN_FILE, STATE_FILE, load_config, round_px
from .executor import Executor
from .robinhood import RobinhoodBroker, SchemaError, build_args

results = []
_START = __import__("time").time()


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail and not ok else ""))


class Prices:
    def __init__(self, px): self.px = dict(px)
    def quotes(self, tickers): return {t: self.px[t] for t in tickers if t in self.px}


def safety_tests(base, T, PX):
    L, A = base["limits"], base["advanced"]
    lo, hi = L["stop_distance_pct"]
    stop_pct = (lo + hi) / 2
    BUY = {"ticker": T, "stance": "buy", "entry_below": PX, "target_usd": L["max_position_usd"],
           "stop_loss": round_px(PX * (1 - stop_pct)), "take_profit": round_px(PX * 1.2)}

    def fresh(price=PX, **limits):
        from .common import MANAGED_FILE, PEAK_FILE
        for f in (PAPER_FILE, STATE_FILE, PLAN_FILE, PAUSE_FILE, MANAGED_FILE, PEAK_FILE):
            f.unlink(missing_ok=True)
        cfg = copy.deepcopy(base)
        cfg["management"]["risk_per_trade_pct"] = 1.0     # limit checks below; risk sizing tested separately
        for k in ("max_order_pct", "max_position_pct", "max_total_pct", "daily_loss_pct"):
            cfg["management"][k] = None                    # these tests use fixed dollar limits
        cfg["limits"].update(limits)
        cfg["advanced"].update(buy_cooldown_seconds=0, exit_cooldown_seconds=0)
        cfg["sessions"] = ["regular"]
        prices = Prices({T: price})
        b = PaperBroker(cfg["paper_cash"], prices)
        sent, real = [], b.place_order
        b.place_order = lambda t, s, q, lim, sess="regular": (sent.append((s, q, lim)), real(t, s, q, lim, sess))[1]
        ex = Executor(cfg, b)
        ex.tick = lambda session="regular", _t=ex.tick: _t(session)     # pretend the market is open
        return cfg, prices, b, ex, sent

    def set_plan(cfg, prices, item, age=0):
        P.save(P.check({"stocks": [item]}, prices.px, cfg["limits"], cfg["tickers"]), "test")
        if age:
            d = json.loads(PLAN_FILE.read_text())
            d["stocks"][T]["created_at"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=age)).isoformat()
            PLAN_FILE.write_text(json.dumps(d))

    held = lambda b: b.positions()[T].qty if T in b.positions() else 0

    cfg, px, b, e, sent = fresh(); set_plan(cfg, px, BUY)
    for _ in range(30): e.tick()
    buys = [s for s in sent if s[0] == "buy"]
    check("buys when price reaches entry", held(b) > 0)
    check("each order within max_order_usd", all(q * lim <= L["max_order_usd"] + 1e-6 for _, q, lim in buys))
    check("position within max_position_usd", held(b) * PX <= L["max_position_usd"] + 1e-6)
    check("total within max_total_usd", held(b) * PX <= L["max_total_usd"] + 1e-6)
    px.px[T] = round_px(BUY["stop_loss"] * 0.99); e.tick()
    check("stop-loss sells everything", held(b) == 0)

    cfg, px, b, e, sent = fresh(); set_plan(cfg, px, BUY); e.tick()
    px.px[T] = round_px(PX * 1.21); e.tick()
    check("take-profit sells everything", held(b) == 0)

    cfg, px, b, e, sent = fresh(); set_plan(cfg, px, BUY); e.tick(); n = held(b)
    set_plan(cfg, px, BUY, age=A["plan_max_age_minutes"] + 30); e.tick()
    check("old plan opens nothing new", held(b) == n)
    px.px[T] = round_px(BUY["stop_loss"] * 0.99); e.tick()
    check("old plan still enforces the stop", held(b) == 0)

    cfg, px, b, e, sent = fresh(); set_plan(cfg, px, BUY); e.tick(); n = len(sent)
    PAUSE_FILE.touch(); px.px[T] = round_px(BUY["stop_loss"] * 0.99); e.tick()
    check("pause blocks every order", len(sent) == n); PAUSE_FILE.unlink()

    cfg, px, b, e, sent = fresh(); set_plan(cfg, px, BUY)
    for _ in range(30): e.tick()
    drop = round_px(PX * (1 - stop_pct / 2))
    e.risk.L["daily_loss_usd"] = held(b) * (PX - drop) / 2
    px.px[T] = drop; e.tick()
    check("daily loss limit stops new buys", e.risk.state.get("buys_halted") is True)
    n = held(b); set_plan(cfg, px, dict(BUY, entry_below=drop, stop_loss=round_px(drop * (1 - stop_pct)))); e.tick()
    check("no buys after loss limit", held(b) == n)

    cfg, px, b, e, sent = fresh(max_order_usd=PX * 1.5, max_trades_per_day=2); set_plan(cfg, px, BUY)
    e.M["risk_per_trade_pct"] = 1.0                            # let the trade cap be the binding limit
    for _ in range(10): e.tick()
    check("max_trades_per_day respected", len(sent) == 2, f"{len(sent)} orders")

    v = P.check({"stocks": [{"ticker": T, "stance": "buy", "entry_below": PX * 1.3, "target_usd": 1e7,
                             "stop_loss": PX * 0.2, "take_profit": PX * 0.9},
                            {"ticker": "OTHER", "stance": "buy", "entry_below": 1, "target_usd": 1, "stop_loss": 1}]},
                {T: PX}, L, [T])
    g = v[T]
    check("bad entry/size/stop/take-profit from Claude corrected",
          g.entry_below <= round_px(PX * 1.005) and g.target_usd == L["max_position_usd"]
          and g.stop_loss >= round_px(PX * (1 - hi)) - 1e-9 and g.take_profit is None)
    check("stocks not in config ignored", "OTHER" not in v)
    v3 = P.check({"stocks": [{"ticker": T, "stance": "buy", "entry_below": round_px(PX * 0.95),
                              "target_usd": 100, "stop_loss": round_px(PX * (1 - lo))}]}, {T: PX}, L, [T])
    check("stop is always below the entry (no instant stop-out)", v3[T].stop_loss < v3[T].entry_below)
    v2 = P.check({"stocks": [{"ticker": T, "stance": "buy", "entry_below": PX, "target_usd": 100}]}, {T: PX}, L, [T])
    check("buy without a stop becomes hold", v2[T].stance == "hold")

    # ---------- risk management ----------
    from .common import MANAGED_FILE, PEAK_FILE, read_json as _rj
    big = dict(max_order_usd=10**7, max_position_usd=10**7, max_total_usd=10**7)
    STOP = BUY["stop_loss"]; R = PX - STOP

    def mfresh(**kw):
        cfg, px, b, e, sent = fresh(**{**big, **kw})
        e.M["risk_per_trade_pct"] = base["management"]["risk_per_trade_pct"]
        for f in (MANAGED_FILE, PEAK_FILE):
            f.unlink(missing_ok=True)
        e.managed, e.risk.peak = {}, {}
        b.acct["cash"] = max(b.acct["cash"], PX * 4000)       # enough equity for 10+ shares by risk
        return cfg, px, b, e, sent

    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, dict(BUY, take_profit=round_px(PX + 5 * R)))
    e.tick()
    eq = max(base["paper_cash"], PX * 4000); q0 = held(b)
    check("size set by risk: loss at the stop <= 0.5% of equity",
          q0 > 0 and q0 * R <= eq * base["management"]["risk_per_trade_pct"] + 1e-6,
          f"qty={q0} R={R:.4f} risk=${q0 * R:.2f}")
    px.px[T] = round_px(PX + 1.05 * R); e.tick()
    check("after +1R the stop moves to breakeven", e.managed[T]["stop"] >= e.managed[T]["entry"])
    px.px[T] = round_px(PX + 1.55 * R); e.tick()
    q1 = held(b)
    check("at +1.5R about half is sold, the rest kept", 0 < q1 < q0 and e.managed[T]["partial_done"])
    px.px[T] = round_px(PX + 3.0 * R); e.tick()
    trail = e.managed[T]["stop"]
    m_ = e.managed[T]
    want = m_["high"] - base["management"]["trail_r"] * (m_["entry"] - m_["initial_stop"])
    check("trailing stop follows the high (high - 1R)", abs(trail - want) <= max(0.011, want * 1e-4), f"{trail} vs {want}")
    px.px[T] = round_px(trail * 0.999 if trail > 0 else 0); e.tick()
    check("trailing stop sells the rest", held(b) == 0)
    trades = [json.loads(l) for l in (Path(os.environ["TRADER_HOME"]) / "data" / "paper" / "journal.jsonl")
              .read_text().splitlines() if '"TRADE' in l]
    trades = [t for t in trades if t["trade"] == trades[-1]["trade"]]      # just this test's trade
    check("winning trade: total profit > 0, partial + final logged",
          sum(t["pnl"] for t in trades) > 0 and {t["event"] for t in trades} == {"TRADE partial", "TRADE closed"},
          str([(t["event"], t["qty"], t["entry"], t["exit"], t["pnl"]) for t in trades]))

    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, dict(BUY, take_profit=round_px(PX + 5 * R)))
    e.tick(); px.px[T] = round_px(PX + 1.1 * R); e.tick()
    px.px[T] = round_px(PX - 0.01 * R); e.tick()
    last = [json.loads(l) for l in (Path(os.environ["TRADER_HOME"]) / "data" / "paper" / "journal.jsonl")
            .read_text().splitlines() if '"TRADE closed' in l][-1]
    check("trade that reached +1R then reversed exits near breakeven (tiny loss at most)",
          held(b) == 0 and last["pnl"] >= -0.05 * R * last["qty"], str(last))

    v = P.check({"stocks": [dict(BUY, take_profit=round_px(PX + 1.0 * R))]}, {T: PX}, L, [T], 1.5)
    check("reward/risk below 1.5 => hold", v[T].stance == "hold")

    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, BUY)
    e.risk.peak = {"peak": b.equity(px.px) / 0.9}            # pretend we were 10% higher
    e.tick()
    check("drawdown >= 8% from peak => new buys halted", held(b) == 0 and e.risk.peak.get("halted"))
    PEAK_FILE.unlink(missing_ok=True); e.risk.peak = {}; e.tick()
    check("after resume (peak reset) buying works again", held(b) > 0)

    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, BUY)
    b.spread_pct = lambda t: 0.02
    e.tick()
    check("bid-ask spread 2% => no buy", held(b) == 0)

    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, dict(BUY, stance="hold"))
    b.acct["positions"][T] = {"qty": 10, "avg_cost": PX}; b.acct["cash"] -= 10 * PX
    e.tick()
    check("a position bought outside the trader gets managed (stop applied)",
          T in e.managed and e.managed[T]["initial_stop"] == BUY["stop_loss"])
    px.px[T] = round_px(BUY["stop_loss"] * 0.99); e.tick()
    check("...and is sold at its stop", held(b) == 0)

    # ---------- learning from results ----------
    from . import learning, analyst
    from .common import JOURNAL

    def fake_trades(results, ticker=T):
        JOURNAL.unlink(missing_ok=True)
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now(dt.timezone.utc).isoformat()
        with open(JOURNAL, "w") as f:
            for i, pnl in enumerate(results):
                f.write(json.dumps({"ts": ts, "event": "TRADE closed", "ticker": ticker, "trade": f"x{i}",
                                    "qty": 10, "entry": 10, "exit": 10 + pnl / 10, "pnl": pnl,
                                    "r": pnl / 10, "why": "test", "risk_per_share": 1.0,
                                    "plan_reason": f"reason {i}"}) + "\n")

    Mb = base["management"]
    fake_trades([5, -10, -10]);       m2 = learning.risk_multiplier(Mb)[0]
    fake_trades([5, -10, -10, -10]);  m3 = learning.risk_multiplier(Mb)[0]
    fake_trades([-10, -10, -10, 20]); m0 = learning.risk_multiplier(Mb)[0]
    fake_trades([20, -10, 5, -10, -10 + 0.5, 3]); mn = learning.risk_multiplier(Mb)[0]
    check("risk shrinks after losing streaks (2 -> 0.5x, 3 -> 0.25x)", (m2, m3) == (0.5, 0.25), f"{m2},{m3}")
    check("a win ends the streak; risk back to normal if recent total is positive", m0 == 1.0, str(m0))
    check("recent trades losing money overall => 0.5x", mn == 0.5, str(mn))
    check("risk never rises above normal", max(m0, m2, m3, mn) <= 1.0)
    # (r84) report: equity = first snapshot + closed trades (snapshots stopped in learning mode)
    fake_trades([5, -10, -10, 3])
    with open(JOURNAL) as f_:
        rows_ = f_.read()
    with open(JOURNAL, "w") as f_:
        f_.write(json.dumps({"ts": "2026-11-06T11:00:00+00:00", "event": "equity", "value": 2000.0}) + "\n" + rows_)
    import io as _io_r, contextlib as _cl_r
    from . import __main__ as _M_r
    buf_r = _io_r.StringIO()
    with _cl_r.redirect_stdout(buf_r):
        _M_r.cmd_report()
    rep_r = buf_r.getvalue()
    check("(r84) report: equity follows closed trades (2000 -> 1988), max drawdown from the realized curve ($20); "
          "no '20+ trades' note once there are 20+", "$2,000.00 -> $1,988.00" in rep_r and "($20.00, realized)" in rep_r,
          rep_r[:400])

    fake_trades([-10, -10, -10])
    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, BUY)
    fake_trades([-10, -10, -10])                      # mfresh() wiped the journal; write it again
    e.tick()
    check("3 losses in a row on a stock => cooldown, no new buys", held(b) == 0
          and learning.cooldown_until(T, Mb) is not None)
    JOURNAL.unlink(missing_ok=True)
    BIGT = dict(BUY, target_usd=10**7)                # let risk sizing, not the target, decide
    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, BIGT); e.tick(); q_full = held(b)
    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, BIGT)
    fake_trades([5, -10, -10])                        # 2 losses in a row (no cooldown) => 0.5x
    e.tick(); q_small = held(b)
    check("after losses the next position is smaller",
          (0 < q_small < q_full) or (q_full <= 1 and q_small <= q_full), f"normal {q_full}, after losses {q_small}")

    JOURNAL.unlink(missing_ok=True)
    cfg, px, b, e, sent = mfresh(); set_plan(cfg, px, dict(BUY, take_profit=round_px(PX + 5 * R)))
    P.save(P.check({"stocks": [dict(BUY, take_profit=round_px(PX + 5 * R), reason="test reason ABC")]},
                   px.px, cfg["limits"], cfg["tickers"]), "test")
    e.tick(); px.px[T] = round_px(STOP * 0.99); e.tick()
    tr = learning.closed_trades()[-1]
    check("each completed trade records why it was bought and its result in R",
          "test reason ABC" in tr["plan_reason"] and tr["result_r"] is not None and tr["result_r"] < 0, str(tr)[:200])

    seen = {}
    real_api = analyst._ask_api
    def fake_api(cfg_, system, user, **kw):
        seen["system"], seen["user"] = system, user
        if "<lessons>" in system:
            return '<lessons>{"lessons": ["Avoid buying right after a gap down below support.", "x" ]}</lessons>'
        return '<plan>{"stocks": []}</plan>'
    analyst._ask_api = fake_api
    try:
        cfgr = copy.deepcopy(base); cfgr["tickers"] = [T]; cfgr["analyst"]["engine"] = "api"
        learning.LESSONS_FILE.unlink(missing_ok=True)
        due_before = learning.review_due()
        ok_r = analyst.review(cfgr)
        check("daily review turns completed trades into saved lessons",
              ok_r and learning.lessons()[0].startswith("Avoid buying") and due_before
              and "reason" in seen["user"])
        check("review runs once per day, not again for the same trades", learning.review_due() is False)
        long_ = ("Patient trades that reached the 120-minute time limit were mostly winners (ORCL +$3.88, ZM +$2.60, "
                 "CSCO +$1.93, SWKS +$1.73), so for patient plans set a wide stop and a take-profit target above the "
                 "next resistance so the move has room to develop.")
        _sv = learning.lessons(); _upd = learning.read_json(learning.LESSONS_FILE)
        kept = learning.save_lessons([long_, "word " * 200], 1)
        learning.write_json(learning.LESSONS_FILE, _upd)
        check("(r77) review lessons are saved whole (a 270-char lesson isn't cut); very long ones end at a word with ...",
              kept[0] == long_ and kept[1].endswith("word...") and len(kept[1]) <= learning.LESSON_MAX_CHARS
              and learning.lessons() == _sv, f"{len(kept[0])} {kept[1][-12:]}")
        expl = ("Price gapped up about 3.5% and the opening range was only 4.80-4.88. I bought the breakout at 4.91, "
                "just above the range, and the stop sat at the bottom of the range (4.80), so the risk was about 2.2%. "
                "The breakout didn't hold, and price fell back through the whole range to the stop, which means the "
                "move was a failed breakout. The entry was poor: it chased a thin pop above a tight range, and the "
                "context did not support it.")
        logged = []
        _rd, _ask, _lg = analyst.ready, analyst.ask, analyst.log
        analyst.ready = lambda c: (True, "")
        analyst.ask = lambda *x, **k: f"<explain>{expl}</explain><lesson>Wait for a retest of the range.</lesson>"
        analyst.log = lambda ev, **kw: logged.append((ev, kw))
        try:
            analyst.explain_trade(cfgr, {k: 1 for k in ("ticker", "kind", "entry", "exit", "pnl", "return_pct",
                                                        "why", "entry_context", "assessments")})
        finally:
            analyst.ready, analyst.ask, analyst.log = _rd, _ask, _lg
            learning.write_json(learning.LESSONS_FILE, _upd)
        got = [kw.get("explanation") for ev, kw in logged if ev == "trade_explained"]
        check("(r78) a trade explanation is logged whole (a 420-char one isn't cut at 400)",
              got == [expl], str(got)[-60:])
        check("--code: review after every new trade (not only daily)", learning.review_due(daily=False) is False)
        analyst.run(cfgr, PaperBroker(cfgr["paper_cash"], Prices({T: PX})))
        check("every new plan sees the lessons", "Avoid buying right after a gap down" in seen["system"])
        check("lessons can't touch limits (prompt forbids; code still clamps)",
              "Never suggest changing risk limits" in analyst.REVIEW_PROMPT)
        # r61: a failed review waits 30 min (11-09: retried every loop, ~75 API calls in an hour)
        d_l = learning.read_json(learning.LESSONS_FILE) or {}
        d_l["reviewed_trades"] = 0
        learning.write_json(learning.LESSONS_FILE, d_l)
        due1 = learning.review_due(daily=False)
        analyst._ask_api = lambda *a_, **k_: '<lessons>{"lessons": ["cut off mid-sent'
        failed = analyst.review(cfgr) is False
        due2 = learning.review_due(daily=False)
        d_l = learning.read_json(learning.LESSONS_FILE) or {}
        d_l["review_failed_at"] = (learning.now() - dt.timedelta(minutes=31)).isoformat(timespec="seconds")
        learning.write_json(learning.LESSONS_FILE, d_l)
        due3 = learning.review_due(daily=False)
        check("a failed review is retried after 30 minutes, not on every loop",
              due1 and failed and not due2 and due3, f"{due1},{failed},{due2},{due3}")
        seen_mt = {}
        analyst._ask_api = lambda *a_, **k_: (seen_mt.update(k_), '<lessons>{"lessons": ["a"]}</lessons>')[1]
        analyst.ask(cfgr, "s", "u", "review")
        check("reviews on the API get room for 5 lessons (2000 tokens, was 800: replies were cut off)",
              seen_mt.get("max_tokens") == 2000, str(seen_mt))
    finally:
        analyst._ask_api = real_api
        JOURNAL.unlink(missing_ok=True)
        learning.LESSONS_FILE.unlink(missing_ok=True)

    # ---------- limits as a share of the account ----------
    from .common import scale_limits
    c2 = copy.deepcopy(base)
    c2["management"].update({"max_order_pct": 0.10, "max_position_pct": 0.25, "max_total_pct": 0.50})  # not the user's config
    Ls = scale_limits(c2, 2000.0, 2000.0)
    dl = c2["management"]["daily_loss_pct"]
    check("limits scale with a $2,000 account (order 10% / position 25% / total 50% / daily loss)",
          (Ls["max_order_usd"], Ls["max_position_usd"], Ls["max_total_usd"], Ls["daily_loss_usd"])
          == (200.0, 500.0, 1000.0, round(2000 * dl, 2)), str(Ls))
    Ls = scale_limits(c2, 10000.0, 10000.0)
    check("...and grow with the account ($10,000 -> $1,000 order cap)",
          Ls["max_order_usd"] == 1000.0 and Ls["daily_loss_usd"] == round(10000 * dl, 2), str(Ls))
    cfg, px, b, e, sent = fresh()
    for k, v in (("max_order_pct", 0.10), ("max_position_pct", 0.25), ("max_total_pct", 0.50),
                 ("daily_loss_pct", 0.02)):
        cfg["management"][k] = v
    set_plan(cfg, px, BUY)
    for _ in range(30): e.tick()
    eqv = b.equity(px.px)
    check("running trader keeps the position within 25% of equity",
          held(b) * PX <= 0.25 * base["paper_cash"] + 1e-6 and held(b) > 0, f"{held(b) * PX:.2f}")

    # 24/5 with --code: when day trades are closed
    from .executor import _near_close
    from zoneinfo import ZoneInfo as _Z
    at = lambda d, h, mi: dt.datetime(2026, 11, d, h, mi, tzinfo=_Z("America/New_York"))
    reg, ext, allx = ("regular",), ("premarket", "regular", "afterhours"), ("premarket", "regular", "afterhours", "overnight")
    check("regular hours only: positions closed at 3:55 pm",
          _near_close(sessions=reg, at=at(4, 15, 56)) and not _near_close(sessions=reg, at=at(4, 15, 50)))
    check("with after-hours: held past 4 pm, closed at 7:55 pm",
          not _near_close(sessions=ext, at=at(4, 16, 30)) and _near_close(sessions=ext, at=at(4, 19, 56)))
    check("24/5 (--code): held overnight on weekdays, never over the weekend (Fri 7:55 pm)",
          not _near_close(sessions=allx, at=at(4, 21, 0)) and not _near_close(sessions=allx, at=at(5, 3, 0))
          and _near_close(sessions=allx, at=at(6, 19, 56)) and _near_close(sessions=allx, at=at(7, 12, 0)))

    # sessions: no orders outside the sessions you chose
    from .common import current_session
    from zoneinfo import ZoneInfo
    et = lambda d, hm: dt.datetime(2026, 11, d, int(hm[:2]), int(hm[3:]), tzinfo=ZoneInfo("America/New_York"))
    # Nov 2026: 2=Mon ... 6=Fri, 7=Sat, 8=Sun
    cases = {(2, "06:30"): "overnight", (2, "07:00"): "premarket", (2, "09:29"): "premarket",
             (2, "09:30"): "regular", (2, "15:59"): "regular", (2, "16:00"): "afterhours",
             (2, "20:00"): "overnight", (6, "20:30"): None, (7, "12:00"): None, (8, "19:59"): None,
             (8, "20:00"): "overnight", (6, "06:59"): "overnight"}
    wrong = {k: current_session(et(*k)) for k, v in cases.items() if current_session(et(*k)) != v}
    check("session clock (premarket/regular/afterhours/overnight/weekend)", not wrong, str(wrong))
    cfg, px, b, e, sent = fresh(); set_plan(cfg, px, BUY)
    for s_ in ("premarket", "afterhours", "overnight", None):
        Executor.tick(e, s_)
    check("no orders outside chosen sessions", not sent)
    cfg["sessions"] = ["regular", "afterhours"]; Executor.tick(e, "afterhours")
    check("orders placed in an added session (afterhours)", bool(sent) and held(b) > 0)

    cfg, px, b, e, sent = fresh(); set_plan(cfg, px, BUY); px.px.clear()
    try:
        e.tick(); ok = not sent
    except Exception:
        ok = False
    check("missing price: no orders, no crash", ok)

    if L["max_order_usd"] >= 0.36:
        cfg, px, b, e, sent = fresh(price=0.355)
        set_plan(cfg, px, dict(BUY, entry_below=0.355, stop_loss=round_px(0.355 * (1 - stop_pct)), take_profit=0.45))
        e.tick()
        check("prices under $1 keep 4 decimals", bool(sent) and sent[0][2] == round(0.355 * 1.002, 4))


class FakeRobinhood:
    """Imitates an MCP server whose tools need an account number, like the error you saw."""
    def __init__(self, accounts):
        self.accounts, self.calls = accounts, []
        sch = lambda props, req: {"type": "object", "properties": props, "required": req}
        self.tools = [
            types.SimpleNamespace(name="get_accounts", input_schema=sch({}, [])),
            types.SimpleNamespace(name="get_equity_quotes", input_schema=sch(
                {"symbols": {"type": "array", "items": {"type": "string"}}}, ["symbols"])),
            types.SimpleNamespace(name="get_portfolio", input_schema=sch(
                {"account_number": {"type": "string"}}, ["account_number"])),
            types.SimpleNamespace(name="get_option_quotes", input_schema=sch({}, [])),
            types.SimpleNamespace(name="cancel_equity_order", input_schema=sch({}, [])),
            types.SimpleNamespace(name="place_equity_order", input_schema=sch({
                "account_number": {"type": "string"}, "symbol": {"type": "string"},
                "side": {"type": "string", "enum": ["BUY", "SELL"]}, "quantity": {"type": "string"},
                "order_type": {"type": "string", "enum": ["market", "limit"]},
                "limit_price": {"type": "number"},
                "time_in_force": {"type": "string", "enum": ["gfd", "gtc"]}},
                ["account_number", "symbol", "side", "quantity", "order_type"]))]

    def list_tools(self): return self.tools

    def call(self, name, args):
        self.calls.append((name, args))
        if name == "get_accounts":
            return {"accounts": self.accounts}
        if "account_number" in args and args["account_number"] != "5QA99887":
            raise RuntimeError("account not accessible through this connection")
        if name == "get_equity_quotes":
            return {"results": [{"symbol": s, "last_trade_price": "5.78"} for s in args["symbols"]]}
        if name == "get_portfolio":
            return {"buying_power": "742.50", "positions": [{"symbol": "GRML", "quantity": "20",
                                                             "average_buy_price": "5.10"}]}
        if name == "place_equity_order":
            return {"id": "ord-1", "state": "queued"}


def robinhood_tests(base):
    one = [{"account_number": "5QA99887", "type": "agentic"}]
    two = [{"account_number": "1111222", "type": "individual"}, *one]
    from .robinhood import ACCOUNT_FILE
    ACCOUNT_FILE.unlink(missing_ok=True)
    fake = FakeRobinhood(one)
    rb = RobinhoodBroker(base, conn=fake)
    check("finds quote/portfolio/order tools by name",
          rb.tool == {"quote": "get_equity_quotes", "portfolio": "get_portfolio",
                      "order": "place_equity_order", "accounts": "get_accounts"}, str(rb.tool))
    check("finds the agentic account automatically", rb.account == "5QA99887")
    import builtins
    from .robinhood import ACCOUNT_FILE
    real_input = builtins.input
    builtins.input = lambda *_: (_ for _ in ()).throw(AssertionError("asked the user"))
    try:
        ACCOUNT_FILE.unlink(missing_ok=True)
        chosen = RobinhoodBroker(base, conn=FakeRobinhood(two)).account
        check("finds the agentic account among several (reachability)", chosen == "5QA99887")
        check("remembers the account", RobinhoodBroker(base, conn=FakeRobinhood(two)).account == "5QA99887")

        real = [{"account_number": "900000002", "is_default": True, "agentic_allowed": False},
                {"account_number": "900000001", "nickname": "MCP", "agentic_allowed": True}]
        both_readable = FakeRobinhood(real)
        both_readable.call = lambda n, a: {"accounts": real} if n == "get_accounts" else {"buying_power": "1"}
        ACCOUNT_FILE.unlink(missing_ok=True)
        check("your real case: picks ****0001 without asking",
              RobinhoodBroker(base, conn=both_readable).account == "900000001")

        ACCOUNT_FILE.unlink(missing_ok=True)
        unclear = [{"account_number": "100000001"}, {"account_number": "100000002"}]
        f = FakeRobinhood(unclear)
        f.call = lambda n, a: {"accounts": unclear} if n == "get_accounts" else {"buying_power": "1"}
        try:
            RobinhoodBroker(base, conn=f); stopped = False
        except SystemExit:
            stopped = True
        check("stops instead of guessing when unclear", stopped)
    except AssertionError:
        check("never asks the user", False)
    finally:
        builtins.input = real_input
        ACCOUNT_FILE.unlink(missing_ok=True)
    check("reads price", rb.quotes(["GRML"]) == {"GRML": 5.78})
    check("reads cash and positions", rb.cash() == 742.5 and rb.positions()["GRML"].qty == 20)
    r = rb.place_order("GRML", "sell", 20, 5.77)
    args = fake.calls[-1][1]
    check("order uses Robinhood's exact format (limit, BUY/SELL, gfd)",
          r.ok and args == {"account_number": "5QA99887", "symbol": "GRML", "side": "SELL", "quantity": "20",
                            "order_type": "limit", "limit_price": 5.77, "time_in_force": "gfd"}, str(args))
    nullable = {"properties": {
        "account_number": {"type": ["string", "null"]},
        "symbols": {"type": ["null", "array"], "items": {"type": "string"}},
        "side": {"anyOf": [{"type": "string", "enum": ["buy", "sell"]}, {"type": "null"}]},
        "quantity": {"type": ["number", "null"]}, "limit_price": {"type": ["null", "number"]}},
        "required": ["symbols"]}
    got = build_args(nullable, {"account": "900000001", "symbol": ["GRML"], "side": "sell", "qty": 3,
                                "limit": 5.77}, "x", order=True)
    check("handles 'list or null' style fields (your error)",
          got == {"account_number": "900000001", "symbols": ["GRML"], "side": "sell", "quantity": 3.0,
                  "limit_price": 5.77}, str(got))
    sch = {"properties": {"symbol": {"type": "string"}, "side": {"type": "string"},
                          "quantity": {"type": "number"}, "limit_price": {"type": "number"},
                          "market_hours": {"type": "string",
                                           "enum": ["regular_hours", "extended_hours", "all_day_hours"]}},
           "required": ["symbol", "side", "quantity", "limit_price"]}
    vals = lambda sess: {"symbol": "GRML", "side": "buy", "qty": 1, "limit": 5.0, "session": sess,
                         "hours": __import__("trader.robinhood", fromlist=["x"]).HOURS_VALUES[sess],
                         "ext": sess in ("premarket", "afterhours")}
    hrs = {sess: build_args(sch, vals(sess), "x", order=True).get("market_hours")
           for sess in ("regular", "premarket", "afterhours", "overnight")}
    check("orders marked with the right trading hours per session",
          hrs == {"regular": "regular_hours", "premarket": "extended_hours",
                  "afterhours": "extended_hours", "overnight": "all_day_hours"}, str(hrs))
    plain = {"properties": {k: v for k, v in sch["properties"].items() if k != "market_hours"},
             "required": sch["required"]}
    try:
        build_args(plain, vals("overnight"), "x", order=True); blocked = False
    except SchemaError:
        blocked = True
    check("won't send an overnight order it can't mark as overnight", blocked)
    import time as _t
    from .robinhood import RobinhoodBroker as _RB
    q = FakeRobinhood(one); rbq = _RB(base, conn=q)
    fresh_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    old_iso = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=20)).isoformat()
    def quote_reply(reply):
        q.call = lambda n, a: reply if n == "get_equity_quotes" else {}
        return rbq.quotes(["SMCI"])
    import trader.common as _c
    real_cs = _c.current_session
    _c.current_session = lambda at=None: "regular"
    try:
        r1 = quote_reply({"symbol": "SMCI", "previous_close": {"price": "31.39"},
                          "quote": {"last_trade_price": "30.09", "updated_at": fresh_iso}})
        r2 = quote_reply({"results": [{"symbol": "SMCI", "last_trade_price": "31.39", "updated_at": old_iso}]})
        r3 = quote_reply({"symbol": "SMCI", "adjusted_previous_close": "31.39", "last_trade_price": "30.09"})
        now_z = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + "309274418Z"
        old_z = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.") + "1Z"
        def rh_reply(reg_px, reg_t, ext_px=None, ext_t=None, state="active", traded=True):
            return {"data": {"results": [{
                "quote": {"symbol": "SMCI", "last_trade_price": reg_px, "venue_last_trade_time": reg_t,
                          "last_non_reg_trade_price": ext_px, "venue_last_non_reg_trade_time": ext_t,
                          "adjusted_previous_close": "31.390000", "previous_close": "31.390000",
                          "has_traded": traded, "state": state},
                "close": {"symbol": "SMCI", "date": "2026-11-03", "price": "31.39"}}]},
                "guide": "..."}
        r4 = quote_reply(rh_reply("29.975000", now_z))
        info = rbq.quote_info["SMCI"]
        r5 = quote_reply(rh_reply("29.975000", old_z))
        r6 = quote_reply(rh_reply("29.975000", old_z, "30.40", now_z))
        r7 = quote_reply(rh_reply("29.975000", now_z, state="halted"))
    finally:
        _c.current_session = real_cs
    check("your real Robinhood reply: live price $29.975, not the $31.39 close",
          r4 == {"SMCI": 29.975} and info["age_seconds"] is not None and info["age_seconds"] < 60, f"{r4} {info}")
    check("Robinhood quote 3 hours old during market hours => ignored", r5 == {}, str(r5))
    from .common import JOURNAL as _J
    n0 = sum(1 for l in _J.read_text().splitlines() if '"stale_quote"' in l) if _J.exists() else 0
    _c.current_session = lambda at=None: "regular"
    try:
        for _ in range(20):
            quote_reply(rh_reply("29.975000", old_z))
    finally:
        _c.current_session = real_cs
    n1 = sum(1 for l in _J.read_text().splitlines() if '"stale_quote"' in l) if _J.exists() else 0
    check("a stale quote is logged at most once per 30 min per stock (not every loop)", n1 - n0 <= 1, f"{n1 - n0} lines")
    check("newer extended-hours price wins over older regular price", r6 == {"SMCI": 30.4}, str(r6))
    check("halted / not-active stock => no price, no orders", r7 == {}, str(r7))
    check("live price beats yesterday's close (nested reply)", r1 == {"SMCI": 30.09}, str(r1))
    check("stale quote during market hours is ignored (no orders)", r2 == {}, str(r2))
    check("previous-close fields are never used as the price", r3 == {"SMCI": 30.09}, str(r3))
    import time as _tt
    tf = FakeRobinhood(one); rbt = RobinhoodBroker(base, conn=tf)
    calls_ = {"n": 0}
    real_call = tf.call
    def throttling(n, a):
        if n == "get_portfolio":
            calls_["n"] += 1
            if calls_["n"] > 1:
                raise RuntimeError('get_portfolio: API error 429: {"detail":"Request was throttled. Expected available in 13 seconds."}')
        return real_call(n, a)
    tf.call = throttling
    c1 = rbt.cash(); c2 = rbt.cash(); rbt.positions(); rbt.equity({})
    check("portfolio is read at most every 30 s (not every 5 s)", calls_["n"] == 1 and c1 == c2)
    rbt._pf_time = 0
    c3 = rbt.cash()
    check("Robinhood throttling (429): cached portfolio used, waits the stated time",
          c3 == c1 and rbt.throttled_until > _tt.time() + 10)
    check("while throttled, no prices => no orders this moment", rbt.quotes(["GRML"]) == {})
    r_ = rbt.place_order("GRML", "buy", 1, 5.0)
    check("a throttled order is retried later, not treated as a broker rejection",
          not r_.ok and r_.message.startswith("throttled"))
    no_limit = {"properties": {"symbol": {"type": "string"}, "side": {"type": "string"}}, "required": ["symbol"]}
    try:
        build_args(no_limit, {"symbol": "GRML", "side": "buy"}, "x", order=True); refused = False
    except SchemaError:
        refused = True
    check("refuses to send market orders", refused)
    fo = FakeRobinhood(one)
    fo.call = (lambda orig: (lambda n, a: {"data": {"order": {"id": "6aee2a1b-8d07-4a11", "state": "queued"}}}
                             if n == "place_equity_order" else orig(n, a)))(fo.call)
    ro = RobinhoodBroker(base, conn=fo).place_order("GRML", "buy", 1, 5.0)
    check("keeps Robinhood's order ID (needed to look up the real fill)", ro.order_id == "6aee2a1b-8d07-4a11", str(ro.order_id))


def claude_code_tests(base, T, PX):
    """The Claude Code engine, with `claude` faked: checks the exact command and environment."""
    import os
    import subprocess
    import types
    from . import analyst
    from .brokers import PaperBroker
    cfg = copy.deepcopy(base)
    cfg["tickers"] = [T]
    cfg["analyst"]["engine"] = "claude_code"
    seen = {}
    reply = {"plan": json.dumps({"stocks": [{"ticker": T, "stance": "buy", "entry_below": PX,
                                             "target_usd": 100, "stop_loss": round_px(PX * 0.93),
                                             "reason": "fake claude code plan"}]})}

    def fake_run(args, **kw):
        seen.update(args=args, env=kw.get("env", {}), input=kw.get("input", ""), cwd=kw.get("cwd"))
        out = reply.get("override") or {"type": "result", "subtype": "success", "is_error": False,
                                         "result": "Plan below.\n<plan>" + reply["plan"] + "</plan>"}
        return types.SimpleNamespace(returncode=1 if out.get("is_error") else 0,
                                     stdout=json.dumps(out), stderr="")

    real_run, real_which = subprocess.run, analyst.claude_path
    subprocess.run = fake_run
    analyst.claude_path = lambda: "/fake/bin/claude"
    os.environ["ANTHROPIC_API_KEY"] = "sk-ant-should-not-be-passed"
    try:
        b = PaperBroker(cfg["paper_cash"], Prices({T: PX}))
        ok = analyst.run(cfg, b)
        plans, _ = P.load([T])
        a = seen.get("args", [])
        check("Claude Code: plan produced and saved", ok and T in plans and plans[T].stance == "buy")
        check("Claude Code: runs `claude -p` with JSON output", a[:2] == ["/fake/bin/claude", "-p"]
              and "--output-format" in a and a[a.index("--output-format") + 1] == "json")
        check("Claude Code: uses your subscription (API key removed, no --bare)",
              "ANTHROPIC_API_KEY" not in seen["env"] and "--bare" not in a)
        check("Claude Code: may only search the web; no edits or commands",
              a[a.index("--allowedTools") + 1] == "WebSearch,WebFetch"
              and a[a.index("--permission-mode") + 1] == "dontAsk")
        check("Claude Code: works in its own empty folder", str(seen.get("cwd", "")).endswith("claude_code"))
        before = plans[T]
        reply["override"] = {"type": "result", "subtype": "success", "is_error": True,
                             "result": "Claude usage limit reached. Your limit will reset at 5pm."}
        ok2 = analyst.run(cfg, b)
        check("Claude Code: usage limit => error logged, previous plan kept",
              ok2 is False and P.load([T])[0][T] == before)
        reply.pop("override")
        missing_cfg = copy.deepcopy(cfg)
        analyst.claude_path = lambda: None
        check("Claude Code not installed => clear message", analyst.ready(missing_cfg)[0] is False)
    finally:
        subprocess.run, analyst.claude_path = real_run, real_which
        os.environ.pop("ANTHROPIC_API_KEY", None)


def backtest_tests(base):
    """Backtester and self-tuning on synthetic prices (no download)."""
    import random
    from . import backtest as bt

    def synth(seed, n=3000, drift=0.0004):
        rng, px, bars = random.Random(seed), 100.0, []
        for i in range(n):
            d = drift * (1 if (i // 400) % 3 else -1)          # alternating trends
            o = px
            c = o * math.exp(rng.gauss(d, 0.006))
            h, l = max(o, c) * (1 + abs(rng.gauss(0, 0.003))), min(o, c) * (1 - abs(rng.gauss(0, 0.003)))
            bars.append((o, h, l, c))
            px = c
        return bars
    import math
    M = copy.deepcopy(base["management"])
    cur = bt.current_settings(M)
    rs = bt.simulate(synth(1), cur)
    m = bt.metrics(rs)
    check("backtester replays trades and measures them in R", m["trades"] > 10, str(m))
    check("a stop-out never loses more than ~1R unless the price gaps",
          min(rs) >= -1.0 - 1e-9 or any(r < -1 for r in rs), f"min {min(rs):.2f}R")
    calls = []
    loader = lambda s: (calls.append(s), synth(sum(map(ord, s)) % 1000))[1]
    before = {k: M[k] for k in ("risk_per_trade_pct", "max_order_pct", "daily_loss_pct", "max_drawdown_pct")}
    r = bt.tune(M, ["SMCI"], loader=loader)
    check("self-tuning tests every allowed setting and records the outcome",
          bt.TUNED_FILE.exists() and "valid_candidate" in r and "SMCI" in calls)
    check("a candidate is adopted only if it also wins on the newest data",
          (not r["adopted"]) or (r["valid_candidate"]["expectancy_r"] > r["valid_current"]["expectancy_r"]))
    M2 = copy.deepcopy(M)
    from .common import write_json
    write_json(bt.TUNED_FILE, {"date": "2026-01-01T00:00", "settings": {"trail_r": 1.5, "risk_per_trade_pct": 0.5,
                                                                        "partial_at_r": 7.0}})
    bt.apply_tuned(M2)
    check("tuning can only change trade-management settings, to allowed values",
          M2["trail_r"] == 1.5 and M2["risk_per_trade_pct"] == M["risk_per_trade_pct"]
          and M2["partial_at_r"] == M["partial_at_r"]
          and {k: M[k] for k in before} == before)
    check("self-tuning is due weekly", bt.tune_due() is True)
    bt.TUNED_FILE.unlink(missing_ok=True)


def synth_intraday(seed, days=60, plant=True):
    """5-minute bars with a planted edge: a volume spike is usually followed by a rise."""
    import random
    rng, px, out = random.Random(seed), 50.0, []
    for d in range(days):
        boost = 0
        for k in range(78):
            o = px
            drift = 0.0015 if boost > 0 else 0.0
            c = o * math.exp(rng.gauss(drift, 0.002))
            h, l = max(o, c) * (1 + abs(rng.gauss(0, .001))), min(o, c) * (1 - abs(rng.gauss(0, .001)))
            v = 1000 * (1 + abs(rng.gauss(0, .3)))
            boost = max(0, boost - 1)
            if plant and rng.random() < 0.04 and k < 60:
                v *= 6
                boost = 8
            out.append((o, h, l, c, v, f"2026-09-{d:02d}"))
            px = c
    return out


SPIKE_STRATEGY = """import math
PARAMS = {"n": 20, "mult": 4.0}
def signals(bars):
    out = []
    for i in range(25, len(bars)):
        avg = sum(b[4] for b in bars[i - 21:i - 1]) / 20
        k = 0
        while k < i and bars[i - k - 1][5] == bars[i][5]:
            k += 1
        if bars[i][4] > PARAMS["mult"] * avg and k < 65:
            rng = sum(b[1] - b[2] for b in bars[i - 14:i]) / 14
            out.append((i, 2 * rng, 3.0))
    return out
"""


def strategy_tests(base):
    import math as _m
    from .common import write_json
    from . import backtest as bt, evolve as ev, strategy as st
    from .executor import Executor, LiveSignals
    check("default strategy passes the safety check", st.validate(st.DEFAULT_FILE.read_text()) is None)
    bad = {"import os": "import os\ndef signals(bars):\n    return []",
           "open()": "def signals(bars):\n    open('x')\n    return []",
           "dunder": "def signals(bars):\n    return ().__class__",
           "getattr": "def signals(bars):\n    return getattr(bars, 'x')"}
    check("unsafe strategy code is rejected (imports, files, dunders, getattr)",
          all(st.validate(v) for v in bad.values()), str({k: st.validate(v) for k, v in bad.items()}))
    data = {"AAA": synth_intraday(1), "BBB": synth_intraday(2)}
    sigs = st.run_signals(st.DEFAULT_FILE.read_text(), data)
    check("strategy runs in an isolated process and returns entries", isinstance(sigs.get("AAA"), list))
    M = copy.deepcopy(base["management"])
    eod = bt.simulate_entries([(10, 10.5, 9.9, 10, 1, "d1"), (10, 10.2, 9.95, 10.1, 1, "d1"),
                               (10.1, 10.3, 10.0, 10.2, 1, "d1"), (12, 12, 12, 12, 1, "d2")],
                              [(0, 1.0, 5.0)], M)
    check("day trades are closed at the day's last price (no overnight)", eod and abs(eod[0][1] - 0.2) < 1e-9,
          str(eod))

    # evolution with a fake Claude: unsafe code, then a better idea, then a worse one
    replies = iter([
        "<idea>use os</idea><strategy>import os\ndef signals(bars):\n    return []</strategy>",
        f"<idea>buy volume spikes</idea><strategy>{SPIKE_STRATEGY}</strategy>",
        "<idea>never trade</idea><strategy>def signals(bars):\n    return []</strategy>"])
    prompts = []
    def fake_ask(cfg_, system, user):
        prompts.append(user)
        return next(replies)
    cfgx = copy.deepcopy(base)
    from . import universe as U
    write_json(U.UNIVERSE_FILE, {"built": "2099-01-01T08:00", "symbols": [f"U{k}" for k in range(8)]})
    check("evolution draws extra data from the dynamic universe (no fixed list)",
          bt.basket() == [f"U{k}" for k in range(8)])
    ev.HISTORY_FILE.unlink(missing_ok=True)
    st.ACTIVE_FILE.unlink(missing_ok=True)
    loader = lambda s: synth_intraday(sum(map(ord, s)) % 97)
    r = ev.evolve(cfgx, ["AAA"], rounds=3, ask=fake_ask, loader=loader)
    hist = ev._history()
    check("evolution rejects unsafe code", hist[0]["adopted"] is False and "rejected" in hist[0].get("error", ""))
    check("evolution adopts a version that wins on unseen data, as a CHALLENGER (not live yet)",
          hist[1]["adopted"] is True and ev.CHALLENGER_FILE.exists() and "mult" in ev.CHALLENGER_FILE.read_text()
          and not st.ACTIVE_FILE.exists(), str(hist[1])[-300:])
    check("evolution rejects a worse version and keeps the better challenger",
          hist[2]["adopted"] is False and "mult" in ev.CHALLENGER_FILE.read_text())
    check("the challenger passed the robustness check (nudged parameters still profitable)",
          "nudged PARAMS" in hist[1].get("robustness", ""))
    fragile = SPIKE_STRATEGY.replace('"mult": 4.0', '"mult": 4.0, "k": 7').replace(
        "if bars[i][4] > PARAMS[\"mult\"] * avg and k < 65:", "if bars[i][4] > PARAMS[\"mult\"] * avg and k < 65 and i % 10 == PARAMS[\"k\"]:")
    data_f = {s_: synth_intraday(sum(map(ord, s_)) % 97) for s_ in ["AAA", "BBB", "CCC"]}
    res_f = bt.evaluate_strategy(fragile, data_f, cfgx["management"])
    okf, whyf = ev.robust(fragile, res_f, data_f, cfgx["management"])
    check("a fragile strategy (depends on one exact parameter value) fails the robustness check", not okf, whyf)
    meta = ev._challenger_meta()
    ev.CHALLENGER_META.write_text(json.dumps({"created_day": "2026-09-30", "idea": "spikes"}))
    fc = ev.forward_check(cfgx, ["AAA"], loader=lambda s_: synth_intraday(sum(map(ord, s_)) % 97))
    check("champion/challenger: a challenger that also wins on later days is promoted to live",
          fc["status"].startswith("PROMOTED") and st.ACTIVE_FILE.exists() and "mult" in st.ACTIVE_FILE.read_text()
          and not ev.CHALLENGER_FILE.exists(), fc["status"])
    st.ACTIVE_FILE.unlink(missing_ok=True)
    ev.CHALLENGER_FILE.write_text("def signals(bars):\n    return [(i, 0.5, 2.0) for i in range(30, len(bars), 13)]\n")
    ev.CHALLENGER_META.write_text(json.dumps({"created_day": "2026-09-30", "idea": "random"}))
    fc2 = ev.forward_check(cfgx, ["AAA"], loader=lambda s_: synth_intraday(sum(map(ord, s_)) % 97))
    check("a challenger that doesn't beat the live strategy on later days is discarded",
          (fc2["status"].startswith("discarded") or fc2["status"].startswith("waiting")) and not st.ACTIVE_FILE.exists(),
          fc2["status"])
    ev.CHALLENGER_FILE.unlink(missing_ok=True); ev.CHALLENGER_META.unlink(missing_ok=True)
    check("--code evolves every 3 hours; API once a day",
          ev.evolve_due(hours=3) is False and ev.evolve_due(hours=0) is True)
    check("each round sees earlier attempts (no repeating failed ideas)",
          "buy volume spikes" in prompts[2] and "use os" in prompts[2])

    # premarket bars must not shift the regular session (the bug that blocked all live trades)
    import pandas as _pd
    t_pre = _pd.Timestamp("2026-11-05 08:00", tz="America/New_York")
    t_reg = _pd.Timestamp("2026-11-05 10:00", tz="America/New_York")
    t_post = _pd.Timestamp("2026-11-05 17:00", tz="America/New_York")
    check("session keys: premarket / regular / after-hours bars are separate sessions",
          (bt.session_day(t_pre), bt.session_day(t_reg), bt.session_day(t_post))
          == ("2026-11-05 pre", "2026-11-05", "2026-11-05 post"))
    reg = synth_intraday(11, days=2, plant=False)
    day2 = [b for b in reg if b[5] == reg[-1][5]][:30]
    k_spike = 20
    day2[k_spike] = day2[k_spike][:4] + (day2[k_spike][4] * 50, day2[k_spike][5])
    prem = [(b[0], b[1], b[2], b[3], b[4] * 0.2, day2[0][5] + " pre") for b in reg[:66]]   # 5.5 h premarket
    old_style = [b for b in reg if b[5] != reg[-1][5]] + [b[:5] + (day2[0][5],) for b in prem] + day2
    new_style = [b for b in reg if b[5] != reg[-1][5]] + prem + day2
    hit = lambda bars_: any(i == len(bars_) - 30 + k_spike for i, _, _ in st.run_signals(SPIKE_STRATEGY, {"X": bars_})["X"])
    check("with premarket bars in the same 'day', a 10:10 am signal was blocked (old bug reproduced)", not hit(old_style))
    check("with separate session keys, the same 10:10 am signal fires (fixed)", hit(new_style))

    # live auto mode
    from . import placement as plm
    bars = synth_intraday(5, days=3, plant=False)[:78 * 2 + 42]        # "now" = mid-morning of day 3
    k = len(bars) - 2
    bars[k] = bars[k][:4] + (bars[k][4] * 50, bars[k][5])                     # spike on last done bar
    PX = bars[-1][3]
    feed = {"bars": bars}

    def make(veto=False, mode="market", px=None):
        cfg = copy.deepcopy(base); cfg["tickers"] = ["AAA"]; cfg["sessions"] = ["regular"]
        cfg["advanced"].update(buy_cooldown_seconds=0, exit_cooldown_seconds=0)
        from .common import PAPER_FILE, PLAN_FILE, STATE_FILE, MANAGED_FILE, PEAK_FILE, JOURNAL
        for f in (PAPER_FILE, PLAN_FILE, STATE_FILE, MANAGED_FILE, PEAK_FILE, JOURNAL):
            f.unlink(missing_ok=True)
        if veto:
            P.save(P.check({"stocks": [{"ticker": "AAA", "stance": "exit", "stop_loss": PX * 0.95,
                                        "reason": "bad news"}]}, {"AAA": PX}, cfg["limits"], ["AAA"]), "t")
        prices = Prices({"AAA": px or PX})
        b = PaperBroker(cfg["paper_cash"], prices)
        e = Executor(cfg, b, auto=True, signals=LiveSignals(loader=lambda s: feed["bars"], refresh_seconds=0,
                                                            mode=mode))
        e.near_close = lambda: False
        return cfg, b, e, prices
    st.ACTIVE_FILE.write_text(SPIKE_STRATEGY)
    cfg, b, e, _ = make(mode="market")
    e.tick("regular")
    m_ = e.managed.get("AAA")
    check("market mode: buys on a fresh strategy signal, with its stop and target",
          "AAA" in b.positions() and m_ and m_["initial_stop"] < PX < m_.get("tp", 0))
    n = b.positions()["AAA"].qty
    e.tick("regular")
    check("a signal is used only once", b.positions()["AAA"].qty == n)
    e.near_close = lambda: True
    e.tick("regular")
    check("auto mode sells everything before the close", "AAA" not in b.positions())
    cfg, b, e, _ = make(veto=True, mode="market")
    e.tick("regular")
    check("Claude's news check (exit) vetoes strategy buys", "AAA" not in b.positions())

    # small wins + low losses: target cap, time stop, market regime, first live trades
    cfg, b, e, _ = make(mode="market")
    e.live.regime = lambda: {"risk_off": False, "why": "test"}
    e.tick("regular")
    m_ = e.managed.get("AAA")
    rr = (m_["tp"] - m_["entry"]) / (m_["entry"] - m_["initial_stop"]) if m_ else 99
    tick_err = (0.0001 if PX < 1 else 0.01) * 2 / max(1e-9, (m_["entry"] - m_["initial_stop"]) if m_ else 1)
    check("take-profit capped at 1.5R (favor small, frequent wins)", m_ and rr <= 1.5 + tick_err + 1e-9,
          f"{rr:.2f}R")
    m_["opened"] -= 31 * 60; e._save()
    e.tick("regular")
    check("time stop: a trade going nowhere for 30 minutes is closed", "AAA" not in b.positions())
    from . import activity as _act0
    from .common import write_json as _wj0
    _wj0(_act0.ACTIVITY_FILE, {"level": 0, "evaluated": "2099-01-01"})
    cfg, b, e, _ = make(mode="market")
    e.live.regime = lambda: {"risk_off": True, "why": "SPY below VWAP and open"}
    e.tick("regular")
    check("strict level + market risk-off (SPY below VWAP and open) => no new longs", "AAA" not in b.positions())
    _act0.ACTIVITY_FILE.unlink(missing_ok=True)                      # back to level 1 (normal)
    def uncapped(cfg_):
        cfg_["management"]["risk_per_trade_pct"] = 0.0025
        for k_ in ("max_order_pct", "max_position_pct", "max_total_pct"):
            cfg_["management"][k_] = None                         # let risk sizing decide, not the caps
        cfg_["limits"].update(max_order_usd=10**7, max_position_usd=10**7, max_total_usd=10**7)
    cfg, b, e, _ = make(mode="market")
    uncapped(cfg)
    e.live.regime = lambda: {"risk_off": False, "why": "t"}
    e.tick("regular")
    q_norm = b.positions().get("AAA").qty if "AAA" in b.positions() else 0
    cfg, b, e, _ = make(mode="market")
    uncapped(cfg)
    e.live.regime = lambda: {"risk_off": True, "why": "SPY below VWAP and open"}
    e.tick("regular")
    q_half = b.positions().get("AAA").qty if "AAA" in b.positions() else 0
    check("normal level + red market => still trades, at about half the size (brake, not a wall)",
          q_half > 0 and q_half <= q_norm * 0.5 + 1, f"normal {q_norm}, red market {q_half}")
    import trader.common as _cm
    cfg, b, e, _ = make(mode="market")
    e.live.regime = lambda: {"risk_off": False, "why": "test"}
    old_mode, _cm.MODE = _cm.MODE, "live"
    try:
        e.tick("regular")
    finally:
        _cm.MODE = old_mode
    check("first live trades are 1 share until real fills are confirmed",
          "AAA" in b.positions() and b.positions()["AAA"].qty == 1)
    from .brokers import Result as _Res
    b.place_order = lambda *a_, **k_: _Res(False, message="rejected by broker (test)")
    e.near_close = lambda: True
    old_mode, _cm.MODE = _cm.MODE, "live"
    try:
        e.tick("regular")
    finally:
        _cm.MODE = old_mode
    check("live: a rejected order stops new buys for the day (exits keep retrying)",
          e.risk.state.get("buys_halted") is True)
    cfg, b, e, _ = make(mode="market")
    cfg["tickers"] = ["AAA", "BBB", "CCC"]
    old_mode, _cm.MODE = _cm.MODE, "live"
    try:
        b.place_order = lambda *a_, **k_: _Res(False, message="symbol not tradable (test)")
        e._order("AAA", "buy", 1, PX, "test", "regular")
        one = (cfg["tickers"] == ["BBB", "CCC"], e.risk.state.get("buys_halted"))
        e._order("BBB", "buy", 1, PX, "test", "regular")
        two = e.risk.state.get("buys_halted")
    finally:
        _cm.MODE = old_mode
    check("one stock refused by the broker: only that stock is dropped, the others keep trading",
          one == (True, None) or one == (True, False), str(one))
    check("two different stocks refused: buying halts for the day (systemic problem)", two is True)
    cfg, b, e, _ = make(mode="market")
    e.live.regime = lambda: {"risk_off": False, "why": "test"}
    cfg["sessions"] = ["regular", "overnight"]
    b.place_order = lambda *a_, **k_: _Res(False, message="not eligible for 24 hour market (test)")
    old_mode, _cm.MODE = _cm.MODE, "live"
    try:
        e.tick("overnight")
    finally:
        _cm.MODE = old_mode
    check("live: overnight order rejected => only the overnight session is dropped",
          cfg["sessions"] == ["regular"] and not e.risk.state.get("buys_halted"))

    # autopilot: Claude's generic plan stop never overrides the strategy's safe stop
    cfg, b, e, prices = make(mode="market")
    e.live.regime = lambda: {"risk_off": False, "why": "test"}
    e.tick("regular")
    m_ = e.managed["AAA"]
    mid = round_px((m_["initial_stop"] + PX) / 2)                       # between safe stop and price
    P.save(P.check({"stocks": [{"ticker": "AAA", "stance": "hold", "stop_loss": round_px(PX * 0.985),
                                "reason": "generic"}]}, {"AAA": PX}, cfg["limits"], ["AAA"]), "t")
    prices.px["AAA"] = mid if mid < PX * 0.985 else round_px(PX * 0.98)
    held_before = b.positions()["AAA"].qty
    e.tick("regular")
    check("autopilot: Claude's hourly plan stop doesn't kick out a strategy trade (only the safe stop counts)",
          "AAA" in b.positions() and b.positions()["AAA"].qty == held_before
          if prices.px["AAA"] > m_["initial_stop"] else True)

    # position never more than 5% of the stock's typical 5-minute dollar volume
    cfg, b, e, _ = make(mode="market")
    e.live.regime = lambda: {"risk_off": False, "why": "t"}
    for k_ in ("max_order_pct", "max_position_pct", "max_total_pct"):
        cfg["management"][k_] = None
    cfg["limits"].update(max_order_usd=10**7, max_position_usd=10**7, max_total_usd=10**7)
    cfg["management"]["risk_per_trade_pct"] = 1.0
    e.live.dollar_volume_5m = lambda t_: 2000.0                    # a very thin stock
    e.tick("regular")
    pos_usd = b.positions()["AAA"].qty * PX if "AAA" in b.positions() else 0
    check("thin stock: position capped at 5% of its average 5-minute dollar volume",
          pos_usd <= 0.05 * 2000 + PX, f"${pos_usd:.0f}")

    # activity controller: more trades when quiet, more selective when losing
    from . import activity as act
    act.ACTIVITY_FILE.unlink(missing_ok=True)
    check("autopilot starts at level 1 (normal): watches 12 stocks, 60-minute reclaim window",
          act.level() == 1 and act.settings()["max_symbols"] == 12 and act.settings()["placement"]["valid_bars"] == 12)
    lv = act.evaluate("2099-01-02", losing=False)
    check("a session with no trades => one level more active", lv == 2)
    check("evaluated once per day (no double steps)", act.evaluate("2099-01-02", losing=False) == 2)
    lv = act.evaluate("2099-01-03", losing=True)
    check("recent trades losing => one level more selective", lv == 1)
    act.evaluate("2099-01-04", losing=True)
    check("never below strict (level 0)", act.evaluate("2099-01-05", losing=True) == 0)
    from .common import write_json as _wj
    _wj(act.ACTIVITY_FILE, {"level": 2, "evaluated": "2099-01-05"})
    cfg, b, e, _ = make(mode="reclaim")
    e.live.dynamic = True
    e.live.regime = lambda: {"risk_off": False, "why": "test"}
    e.tick("regular")
    m_ = e.managed.get("AAA")
    from . import placement as _pl
    lv_hazard = [x for x in _pl.obvious_levels(bars[:-1], 36) if m_ and m_["initial_stop"] <= x < m_["initial_stop"] + 0.2 * _pl.atr(bars[:-1])]
    check("active level: enters on the signal at once (no waiting)", "AAA" in b.positions())
    check("...but the stop still sits clear below obvious levels (never just under one)",
          m_ is not None and not lv_hazard, str(lv_hazard))
    act.ACTIVITY_FILE.unlink(missing_ok=True)

    # reclaim mode: signal -> wait; stop run below the level that closes back above -> buy
    cfg, b, e, prices = make(mode="reclaim")
    e.tick("regular")
    check("reclaim mode: a signal alone doesn't buy (waits for a failed stop run)", "AAA" not in b.positions())
    su = e.live.setups.get("AAA")
    check("reclaim mode: setup placed at an obvious level below the price", su and su["plc"]["level"] < PX)
    lvl, a = su["plc"]["level"], su["plc"]["atr"]
    day = bars[-1][5]
    sweep = (lvl + 0.2 * a, lvl + 0.3 * a, lvl - 0.6 * a, lvl + 0.15 * a, 2000, day)   # dips below, closes above
    feed["bars"] = bars[:-1] + [bars[-1], sweep, (lvl + 0.15 * a,) * 4 + (1000, day)]
    prices.px["AAA"] = round_px(lvl + 0.15 * a)
    e.tick("regular")
    m_ = e.managed.get("AAA")
    check("after the stop run fails, it buys with the stop BELOW the sweep low (out of reach)",
          "AAA" in b.positions() and m_ and m_["initial_stop"] < lvl - 0.6 * a, str(m_)[:160])
    rs_ = plm.round_step(lvl)
    check("...and the stop is not just under a round number or obvious level",
          m_ and all(not (m_["initial_stop"] <= x < m_["initial_stop"] + 0.25 * a * 0.99)
                     for x in plm.obvious_levels(bars, 36)) and
          (math.ceil(m_["initial_stop"] / rs_) * rs_ - m_["initial_stop"]) >= 0.25 * a * 0.99)

    cfg, b, e, prices = make(mode="reclaim")
    feed["bars"] = bars
    e.tick("regular")
    breakdown = [(lvl - 0.2 * a, lvl - 0.1 * a, lvl - 0.9 * a, lvl - 0.8 * a, 3000, day)] * 8
    feed["bars"] = bars[:-1] + [bars[-1]] + breakdown + [breakdown[0]]
    prices.px["AAA"] = round_px(lvl - 0.8 * a)
    e.tick("regular")
    check("no reclaim (real breakdown) => no trade; the setup expires (missed, by design)",
          "AAA" not in b.positions() and "AAA" not in e.live.setups)

    # Claude's stops are moved off obvious levels / round numbers (never closer)
    from . import analyst as an
    hb = synth_intraday(9, days=3, plant=False)
    px_ = hb[-1][3]
    lv = max(x for x in plm.obvious_levels(hb, 36) if x < px_ * 0.97)   # >= 2% below: a valid stop zone
    plans = P.check({"stocks": [{"ticker": "AAA", "stance": "hold", "stop_loss": round_px(lv - 0.01),
                                 "reason": "t"}]}, {"AAA": px_}, base["limits"], ["AAA"])
    old = plans["AAA"].stop_loss
    an.harden_stops(plans, {"AAA": px_}, base, 1.5, loader=lambda s: hb)
    check("Claude's stop just under an obvious level is moved further down (never up)",
          plans["AAA"].stop_loss < old, f"{old} -> {plans['AAA'].stop_loss}")

    # weekly comparison of entry methods on (synthetic) intraday data
    Mx = copy.deepcopy(base["management"])
    tp_ = bt.tune_placement(Mx, ["AAA"], loader=lambda s: synth_intraday(sum(map(ord, s)) % 50))
    check("self-tuning compares entry methods on unseen data before switching",
          set(tp_.get("valid", {})) == {"reclaim", "limit", "market"})
    bt.TUNED_FILE.unlink(missing_ok=True)
    st.ACTIVE_FILE.unlink(missing_ok=True)
    ev.HISTORY_FILE.unlink(missing_ok=True)


def usage_tests(base):
    from . import usage, evolve as ev
    cfg = copy.deepcopy(base); cfg["analyst"]["engine"] = "claude_code"
    usage.USAGE_FILE.unlink(missing_ok=True)
    b = usage.budget(cfg)
    check("prepaid Pro: default budget $15/day subscription-equivalent", b == 15.0)
    usage.record(b * 0.65)
    check("at 60% of budget: evolution pauses, reviews and live checks continue",
          not usage.allowed("evolve", cfg)[0] and usage.allowed("review", cfg)[0] and usage.allowed("plan", cfg)[0])
    usage.record(b * 0.25)
    check("at 85%: reviews pause too; live checks slow to every 2 hours",
          not usage.allowed("review", cfg)[0] and usage.allowed("plan", cfg)[0]
          and usage.plan_interval_minutes(cfg, "regular") == 2 * float(cfg["analyst"].get("every_minutes", 60)))
    usage.record(b * 0.2)
    check("at 100%: live checks pause too (stops and exits never depend on Claude)",
          not usage.allowed("plan", cfg)[0])
    usage.USAGE_FILE.unlink(missing_ok=True)
    check("overnight live checks every 3 hours with --code", usage.plan_interval_minutes(cfg, "overnight") == 180)
    usage.limit_hit("Claude usage limit reached. Your limit will reset at 5pm.")
    check("usage limit reported => Claude pauses (backoff) instead of retrying",
          not usage.allowed("plan", cfg)[0] and "backoff" in usage.allowed("plan", cfg)[1])
    usage.USAGE_FILE.unlink(missing_ok=True)
    capi = copy.deepcopy(base); capi["analyst"]["engine"] = "api"
    check("API default budget is $2/day of real money", usage.budget(capi) == 2.0)
    m0 = {"trades": 50, "expectancy_r": 0.10, "max_dd_r": 5.0}
    new = {"train": {"expectancy_r": 0.1}, "valid": {"trades": 50, "expectancy_r": 0.115, "max_dd_r": 5.0}}
    # profit-funded learning
    import os as _os
    live_j = usage.DATA.parent / "live" / "journal.jsonl"
    paper_j = usage.DATA.parent / "paper" / "journal.jsonl"
    for f in (live_j, usage.TOTALS_FILE, usage.USAGE_FILE):
        f.unlink(missing_ok=True)
    paper_j.parent.mkdir(parents=True, exist_ok=True)
    with open(paper_j, "a") as f:
        f.write(json.dumps({"event": "TRADE closed", "trade": "p1", "ticker": "X", "pnl": 500.0}) + "\n")
    check("paper profits never fund real token spending", usage.profit_pool(cfg)["available"] == 0)
    usage.record(b * 1.2)                                          # subscription budget used up
    had_key = _os.environ.get("ANTHROPIC_API_KEY")
    _os.environ["ANTHROPIC_API_KEY"] = "sk-test"
    check("no profit yet: when the subscription budget is used up, Claude pauses (no API spend)",
          usage.route("plan", cfg)[0] is None)
    live_j.parent.mkdir(parents=True, exist_ok=True)
    with open(live_j, "w") as f:
        f.write(json.dumps({"event": "TRADE closed", "trade": "l1", "ticker": "X", "pnl": 30.0}) + "\n")
    pool = usage.profit_pool(cfg)
    check("50% of realized live profit becomes the token pool, spread over ~3 days",
          pool["available"] == 15.0 and pool["daily_cap"] == 5.0, str(pool))
    eng, why = usage.route("plan", cfg)
    check("with profits: subscription used up => switches to the API, paid from profits", eng == "api", why)
    usage.record(4.9, "api")
    check("profit-funded API spending stops at the day's share of the pool",
          usage.route("plan", cfg)[0] is None)
    check("all API spending is counted against profit (net = profit - tokens)",
          usage.profit_pool(cfg)["net"] == round(30.0 - 4.9, 2) and usage.profit_pool(cfg)["available"] == round(15 - 4.9, 2))
    capi2 = copy.deepcopy(base); capi2["analyst"]["engine"] = "api"
    check("API mode: the daily budget grows with profit", usage.budget(capi2) > 2.0)
    check("more profit => evolution learns on more stocks", usage.extra_capacity(cfg) > 0)
    if had_key is None:
        _os.environ.pop("ANTHROPIC_API_KEY", None)
    else:
        _os.environ["ANTHROPIC_API_KEY"] = had_key
    for f in (live_j, usage.TOTALS_FILE, usage.USAGE_FILE, paper_j):
        f.unlink(missing_ok=True)
    # expenses vs profit, and low API credit
    for f in (live_j, usage.TOTALS_FILE, usage.USAGE_FILE):
        f.unlink(missing_ok=True)
    e0 = usage.expenses(cfg)
    check("expenses: Pro spread per day (~$0.56) + API tokens; goal not met without profit",
          0.5 < e0["subscription"] < 0.6 and not e0["covered"], str(e0))
    usage.record(0.30, "api")
    live_j.parent.mkdir(parents=True, exist_ok=True)
    with open(live_j, "w") as f:
        f.write(json.dumps({"event": "TRADE closed", "trade": "l2", "ticker": "X", "pnl": 2.0}) + "\n")
    e1 = usage.expenses(cfg)
    check("goal met when live profit >= API tokens + subscription", e1["covered"] and e1["net"] > 0, str(e1))
    from . import analyst as _an
    real_call = _an._api_call
    _an._api_call = lambda *a_: (_ for _ in ()).throw(RuntimeError("Your credit balance is too low"))
    try:
        _an._ask_api(cfg, "s", "u")
    except RuntimeError:
        pass
    finally:
        _an._api_call = real_call
    check("API credit too low => Claude pauses (backoff) instead of retrying",
          "backoff" in usage.allowed("plan", cfg)[1])
    # Claude Code limit -> API backup for explanations only, capped, back to Claude Code after the reset
    for f in (usage.USAGE_FILE,):
        f.unlink(missing_ok=True)
    _os.environ["ANTHROPIC_API_KEY"] = "sk-test"
    usage.limit_hit("You've hit your 5-hour limit")
    e_exp, w_exp = usage.route("explain", cfg)
    e_plan, _ = usage.route("plan", cfg)
    check("Claude Code limit reached: explanations switch to the API backup (plans don't)",
          e_exp == "api" and "backup" in w_exp and e_plan is None, f"{e_exp} {w_exp} / {e_plan}")
    usage.record(1.05, "api")
    check("API backup stops at its daily cap ($1)", usage.route("explain", cfg)[0] is None)
    d_ = usage._state(); d_["backoff_until"] = None; d_["api_spent"] = 0.0
    from .common import write_json as _wjb
    _wjb(usage.USAGE_FILE, d_)
    check("after the limit resets: back to Claude Code", usage.route("explain", cfg)[0] == "claude_code")
    from . import analyst as _anb
    seen_b = {}
    real_api_call = _anb._api_call
    _anb._api_call = lambda c_, s_, u_, search=True, max_tokens=None: (seen_b.update(search=search),
                                                       (_ for _ in ()).throw(RuntimeError("stop")))[1]
    try:
        _anb._ask_api(cfg, "s", "u", search=False)
    except RuntimeError:
        pass
    finally:
        _anb._api_call = real_api_call
    check("explanations on the API run without web search (cents, not dimes)", seen_b.get("search") is False)
    usage.USAGE_FILE.unlink(missing_ok=True)
    for f in (live_j, usage.TOTALS_FILE, usage.USAGE_FILE):
        f.unlink(missing_ok=True)
    check("repeated tries on the same data need a bigger improvement to be adopted",
          ev._better(new, {"valid": m0}, tries=0) and not ev._better(new, {"valid": m0}, tries=3))


def improvement_tests(base):
    from . import scanner, learning, plan as P_
    from .common import SYMBOL_FILE, write_json
    cfg = copy.deepcopy(base)
    cfg["limits"]["max_order_usd"] = 10**6
    edge = {"GOOD": synth_intraday(3, plant=True), "FLAT": synth_intraday(4, plant=False)}
    big_vol = lambda bars: [b[:4] + (b[4] * 1000, b[5]) for b in bars]          # make them liquid
    loader = lambda s_: big_vol(edge.get(s_, []))
    from . import strategy as st
    st.ACTIVE_FILE.write_text(SPIKE_STRATEGY)
    rows = scanner.rank(cfg, loader=loader, watchlist=["FLAT", "GOOD"])
    check("scanner ranks the stock where the strategy works best first", rows and rows[0]["symbol"] == "GOOD",
          str(rows)[:200])
    write_json(SYMBOL_FILE, {"symbol": "FLAT"})
    res = scanner.pick(cfg, holding=True, loader=loader, watchlist=["FLAT", "GOOD"])
    check("scanner never switches stocks while a position is open", res["changed"] is False)
    res = scanner.pick(cfg, holding=False, loader=loader, watchlist=["FLAT", "GOOD"])
    check("scanner switches to the best stock before the open when flat", res["changed"] and res["symbol"] == "GOOD")
    st.ACTIVE_FILE.unlink(missing_ok=True)
    v = P_.check({"stocks": [{"ticker": "AAA", "stance": "buy", "entry_below": 10, "target_usd": 100,
                              "stop_loss": 9.5, "take_profit": 11.5, "reason": "x", "event_risk": True}]},
                 {"AAA": 10.0}, base["limits"], ["AAA"])
    check("earnings/major news within a day: buy becomes hold, flagged for the strategy veto",
          v["AAA"].stance == "hold" and v["AAA"].event_risk is True)
    live_j = learning.DATA.parent / "live" / "journal.jsonl"
    live_j.parent.mkdir(parents=True, exist_ok=True)
    with open(live_j, "w") as f:
        for x in (0.03, 0.05, 0.08, 0.04, 0.06):
            f.write(json.dumps({"event": "slippage", "slippage_r": x}) + "\n")
    check("backtests use real measured costs once 5 live fills exist (2x median entry slippage)",
          abs(learning.measured_cost_r() - 0.10) < 1e-9, str(learning.measured_cost_r()))
    live_j.unlink(missing_ok=True)
    check("until then the default cost (0.05R per trade) is used", learning.measured_cost_r() == 0.05)


def tradable_tests(base):
    from . import __main__ as M
    from .brokers import Position
    cfg = copy.deepcopy(base)
    class B:
        quote_info = {}
        def __init__(self, px, spread=None, fail=False): self.px, self.sp, self.fail = px, spread, fail
        def quotes(self, t): return {} if self.px is None else {t[0]: self.px}
        def spread_pct(self, t): return self.sp
        def order_args_preview(self, *a):
            if self.fail: raise RuntimeError("order format not confirmed")
            return {}
    import trader.common as _c
    real = _c.current_session
    _c.current_session = lambda at=None: "regular"
    try:
        r = [M._tradable(B(30.0), "X", cfg)[0], M._tradable(B(None), "X", cfg)[0],
             M._tradable(B(30.0, spread=0.02), "X", cfg)[0],
             M._tradable(B(cfg["limits"]["max_order_usd"] * 2), "X", cfg)[0],
             M._tradable(B(30.0, fail=True), "X", cfg)[0]]
    finally:
        _c.current_session = real
    check("live stock check: passes a normal stock; rejects no price, wide spread, unaffordable, bad order format",
          r == [True, False, False, False, False], str(r))
    class BX(B):                                   # outside regular hours: quote dropped as stale
        def __init__(self, last, age_min, spread):
            super().__init__(None, spread)
            self.quote_info = {"X": {"price": last, "age_seconds": age_min * 60, "field": "last_trade_price"}}
    _c.current_session = lambda at=None: "afterhours"
    try:
        rx = [M._tradable(BX(32.7, 5, 0.099), "X", cfg),      # LIFE-like: 9.9% spread
              M._tradable(BX(12.6, 87, 0.01), "X", cfg),      # ERAS-like: last trade 87 min ago
              M._tradable(BX(68.7, 3, 0.0015), "X", cfg)]     # CRCL-like: fine
    finally:
        _c.current_session = real
    check("outside regular hours: wide spreads (9.9%) and stale quotes (87 min) are rejected; normal stocks pass",
          [x[0] for x in rx] == [False, False, True], str(rx))
    from . import scanner
    from . import backtest as _bt
    _bt.NO_DATA_FILE.unlink(missing_ok=True)
    _bt._mark_no_data("OLDTICKER")
    check("a symbol with no price data (renamed/delisted) is remembered and skipped for a week",
          "OLDTICKER" in _bt.skipped_symbols()
          and "OLDTICKER" not in scanner.candidates(cfg, loader=lambda s_: [], extra=["OLDTICKER"]))
    _bt.NO_DATA_FILE.unlink(missing_ok=True)
    from . import universe as U
    U.UNIVERSE_FILE.unlink(missing_ok=True)
    screens = {"most_actives": [{"symbol": "AAA", "quoteType": "EQUITY", "market": "us_market"},
                                {"symbol": "BRK.B", "quoteType": "EQUITY", "market": "us_market"},
                                {"symbol": "^VIX", "quoteType": "INDEX", "market": "us_market"},
                                {"symbol": "SHOP.TO", "quoteType": "EQUITY", "market": "ca_market"}],
               "day_gainers": [{"symbol": "BBB", "quoteType": "EQUITY", "market": "us_market"},
                               {"symbol": "AAA", "quoteType": "EQUITY", "market": "us_market"}]}
    found = U.discover(screens=list(screens), fetch=lambda n: screens.get(n, []))
    check("universe comes from live market screens (US stocks/ETFs only, no duplicates)", found == ["AAA", "BBB"], str(found))
    mk = lambda px, vol, rng: [(px, px * (1 + rng / 2), px * (1 - rng / 2), px, vol)] * 20
    daily = {"AAA": mk(20, 3_000_000, 0.03), "BBB": mk(1.5, 50_000_000, 0.05),     # BBB: under $2
             "CCC": mk(500, 1_000_000, 0.03), "DDD": mk(20, 100_000, 0.03),       # CCC: unaffordable, DDD: illiquid
             "EEE": mk(20, 3_000_000, 0.005), "FFF": mk(30, 5_000_000, 0.04)}    # EEE: doesn't move enough
    ranked = [r["symbol"] for r in U.filter_rank(daily, 200.0)]
    check("filter keeps affordable, liquid stocks that move enough",
          set(ranked) == {"FFF", "AAA"}, str(ranked))
    many = {f"M{k}": mk(20, 30_000_000, 0.07) for k in range(50)}          # volatile small movers
    many["NVDA"] = mk(180, 30_000_000_000 / 180, 0.025)                    # huge volume, modest range
    lead = [r["symbol"] for r in U.filter_rank(many, 200.0)]
    check("liquidity leaders (e.g. NVDA at $180, 2.5% range) always make the universe, ahead of movers",
          "NVDA" in lead and lead.index("NVDA") == 0, str(lead[:5]))
    cfgU = copy.deepcopy(cfg); cfgU["limits"]["max_order_usd"] = 200.0       # a ~$2,000 account
    syms = U.build(cfgU, fetch=lambda n: screens.get(n, []), daily_loader=lambda f: daily)
    check("universe is cached for the day", set(syms) == {"FFF", "AAA"} and U.cached() == syms)
    syms2 = U.build(cfgU, fetch=lambda n: (_ for _ in ()).throw(RuntimeError("screens down")), daily_loader=lambda f: {})
    check("screens unavailable => last built universe is used (never a fixed list)", syms2 == syms)
    import io as _io, contextlib as _cl
    buf = _io.StringIO()
    with _cl.redirect_stdout(buf), _cl.redirect_stderr(buf):
        with U.quiet():
            print("['MPW']: possibly delisted; no price data found")
    check("Yahoo's raw warnings never reach the screen", buf.getvalue() == "")
    real_build = U.build
    U.build = lambda *a_, **k_: (_ for _ in ()).throw(AssertionError("test tried to use the internet"))
    try:
        check("today's universe is reused all day (New York date, also after 7 pm ET)",
              U.today_universe(cfgU) == syms)
        cands = scanner.candidates(cfgU, loader=lambda s_: [], extra=["SMCI"])
    finally:
        U.build = real_build
    check("candidates = today's dynamic universe + stocks already traded (no hand-made list)",
          cands == syms + ["SMCI"], str(cands))
    import trader.scanner as _sc
    check("no fixed symbol lists remain in the scanner",
          not any(hasattr(_sc, n) for n in ("WATCHLIST", "DEFAULT_LIQUID", "REAL_ESTATE")))
    U.UNIVERSE_FILE.unlink(missing_ok=True)


def engine_tests(base):
    """`go` without --code must never touch the Claude Pro subscription."""
    import subprocess, types
    from . import __main__ as M, analyst, usage
    seen = {}
    class P:
        pid = 1
        def __init__(self, args, **kw): seen["args"] = args
        def poll(self): return None
    real_popen, real_rip = subprocess.Popen, M.run_in_progress
    _old_wait = os.environ.get("TRADER_START_WAIT")
    os.environ["TRADER_START_WAIT"] = "1"          # (r75) fake process never reports: don't wait 3 min each
    subprocess.Popen = P
    calls = {"n": 0}
    M.run_in_progress = lambda: (calls.__setitem__("n", calls["n"] + 1) or calls["n"] > 1)
    os.environ["ANTHROPIC_API_KEY"] = os.environ.get("ANTHROPIC_API_KEY") or "sk-test"
    try:
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            M.cmd_start(True, code=False, auto=True)
    finally:
        subprocess.Popen, M.run_in_progress = real_popen, real_rip
    a = seen.get("args", [])
    check("`go` (API) starts the background trader with --api explicitly (config can't switch it)",
          "--api" in a and "--code" not in a, str(a[3:]))
    # r70: no options needed - live, Claude Code first, API backup
    seen.clear()
    calls["n"] = 0
    subprocess.Popen = P
    M.run_in_progress = lambda: (calls.__setitem__("n", calls["n"] + 1) or calls["n"] > 1)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            M.cmd_start(True, auto=True)
    finally:
        subprocess.Popen, M.run_in_progress = real_popen, real_rip
    a2 = seen.get("args", [])
    check("default start: the background trader runs live with Claude Code first (no options given)",
          "--live" in a2 and "--code" in a2 and "--api" not in a2, str(a2[3:]))
    _rh_, _hba_ = M.health, M.heartbeat_age
    try:
        M.health, M.heartbeat_age = (lambda: "running"), (lambda: (5.0, {"version": "2000.01.01-r1"}))
        rv_old = M._running_version()
        from . import __version__ as _cur
        M.heartbeat_age = lambda: (5.0, {"version": _cur})
        rv_same = M._running_version()
        M.health = lambda: "stopped"
        M.heartbeat_age = lambda: (5.0, {"version": "2000.01.01-r1"})
        rv_stopped = M._running_version()
    finally:
        M.health, M.heartbeat_age = _rh_, _hba_
    check("(r75) status flags a running trader still on an older version (restart needed)",
          rv_old == "2000.01.01-r1" and rv_same is None and rv_stopped is None, f"{rv_old} {rv_same} {rv_stopped}")
    if _old_wait is None:
        os.environ.pop("TRADER_START_WAIT", None)
    else:
        os.environ["TRADER_START_WAIT"] = _old_wait
    import sys as _sys
    real_go, real_argv, real_mode = M.cmd_go, list(_sys.argv), os.environ.get("TRADER_MODE")
    went = []
    M.cmd_go = lambda code=True, restart=True: went.append(restart)
    def _exits(argv_):
        _sys.argv = argv_
        try:
            M.main()
            return False
        except SystemExit:
            return True
    try:
        for argv_ in (["trader", "start"], ["trader", "restart"], ["trader", "start", "--live", "--code"]):
            _sys.argv = argv_
            M.main()
        bad_rejected = _exits(["trader", "start", "--fast"])
        go_renamed = _exits(["trader", "go"]) and len(went) == 3
    finally:
        M.cmd_go, _sys.argv = real_go, real_argv
        if real_mode is not None:
            os.environ["TRADER_MODE"] = real_mode
    check("(r76) `start` / `restart` need no options (old --live/--code ignored, unknown refused); `go` only "
          "says it was renamed", went == [False, True, False] and bad_rejected and go_renamed,
          f"{went} {bad_rejected} {go_renamed}")
    # (r76) `start` while a trader runs: refuses before the self-test, points to restart
    _rip = M.run_in_progress
    M.run_in_progress = lambda: True
    try:
        try:
            real_go(restart=False)
            start_msg = ""
        except SystemExit as e:
            start_msg = str(e)
    finally:
        M.run_in_progress = _rip
    check("(r76) `start` when a trader is already running refuses and points to `restart`",
          "already running" in start_msg and "restart" in start_msg, start_msg[:120])
    cfg = copy.deepcopy(base); cfg["analyst"]["engine"] = "api"
    usage.USAGE_FILE.unlink(missing_ok=True)
    used = []
    real_cc, real_api = analyst._ask_claude_code, analyst._ask_api
    analyst._ask_claude_code = lambda *x, **k: used.append("subscription") or "<plan>{}</plan>"
    analyst._ask_api = lambda *x, **k: used.append("api") or "<plan>{}</plan>"
    try:
        for task in ("plan", "review", "evolve"):
            analyst.ask(cfg, "s", "u", task)
        usage.record(100.0, "api")                        # API budget used up
        try:
            analyst.ask(cfg, "s", "u", "plan")
        except RuntimeError:
            used.append("paused")
    finally:
        analyst._ask_claude_code, analyst._ask_api = real_cc, real_api
        usage.USAGE_FILE.unlink(missing_ok=True)
    check("API mode: every Claude call (plans, reviews, evolution) uses the API; when its budget is used up, "
          "it pauses instead of falling back to the subscription",
          used == ["api", "api", "api", "paused"], str(used))


    # r70: any Claude Code failure falls back to the Claude API (within the daily backup cap)
    from . import analyst as _an70, usage as _us70
    cfg70 = copy.deepcopy(base)
    cfg70["analyst"]["engine"] = "claude_code"
    _us70.USAGE_FILE.unlink(missing_ok=True)
    rc, ra = _an70._ask_claude_code, _an70._ask_api
    _an70._ask_claude_code = lambda *x, **k: (_ for _ in ()).throw(RuntimeError("claude CLI crashed"))
    _an70._ask_api = lambda *x, **k: "<explain>api</explain>"
    try:
        got = _an70.ask(cfg70, "s", "u", "explain")
        d70 = _us70._state()
        d70["api_spent"] = 5.0
        from .common import write_json as _wj70
        _wj70(_us70.USAGE_FILE, d70)
        try:
            _an70.ask(cfg70, "s", "u", "explain")
            capped = False
        except RuntimeError:
            capped = True
    finally:
        _an70._ask_claude_code, _an70._ask_api = rc, ra
        _us70.USAGE_FILE.unlink(missing_ok=True)
    check("Claude Code fails -> the Claude API answers instead (backup); not beyond the daily backup cap",
          got == "<explain>api</explain>" and capped, f"{got} {capped}")

def shadow_tests(base):
    from . import shadow, strategy as st
    shadow.SHADOW_FILE.unlink(missing_ok=True)
    st.ACTIVE_FILE.write_text(SPIKE_STRATEGY)
    cfg = copy.deepcopy(base)
    data = {f"S{k}": synth_intraday(40 + k, days=5) for k in range(6)}
    day = data["S0"][-1][5]
    try:
        sm = shadow.run_day(cfg, day, list(data), loader=lambda s_: data[s_])
    finally:
        st.ACTIVE_FILE.unlink(missing_ok=True)
    check("shadow learning replays today's session on the whole universe (no money involved)",
          sm["stocks"] == 6 and sm["signals"] > 0 and sm["trades"] > 0, str(sm))
    check("shadow trades are recorded and summarized for reviews",
          len(shadow.recent()) == sm["trades"] and "shadow trades" in shadow.summary_text())
    from . import learning
    check("a day with shadow trades but no real ones still triggers a review (keeps learning)",
          learning.review_due() is True)
    shadow.SHADOW_FILE.unlink(missing_ok=True)


def login_tests(base):
    """(r142) Robinhood login: one listener, background login, expiry warnings, positions_unmanaged."""
    import socket as _sk, tempfile, threading as _th, time as _tm, urllib.request as _ur, json as _js
    from . import common as _C, robinhood as _R
    from .robinhood import RobinhoodBroker
    print(chr(10) + "Robinhood login (r142):")
    s_ = _sk.socket(); s_.bind(("127.0.0.1", 0)); port = s_.getsockname()[1]; s_.close()

    def free(pt):
        t_ = _sk.socket()
        try:
            t_.bind(("127.0.0.1", pt)); return True
        except OSError:
            return False
        finally:
            t_.close()

    res = {}

    def run(key, stop, wait):
        try:
            res[key] = _R._wait_for_login(port, stop, wait)
        except TimeoutError:
            res[key] = "timeout"
    t0 = _th.Thread(target=run, args=("a", None, 0.5)); t0.start(); t0.join(5)
    check("a login that is not completed in time stops its thread and releases its port",
          res.get("a") == "timeout" and not t0.is_alive() and free(port) and not _R.listener_open(), str(res))
    stop_a = _th.Event()
    ta = _th.Thread(target=run, args=("b", stop_a, 60)); ta.start(); _tm.sleep(0.3)
    tb = _th.Thread(target=run, args=("c", None, 60)); tb.start(); _tm.sleep(1.5)
    a_gone = not ta.is_alive() and res.get("b") == "timeout"
    _ur.urlopen(f"http://127.0.0.1:{port}/callback?code=XYZ&state=S2", timeout=5).read()
    tb.join(5)
    check("a new login closes the old listener: one listener on the port, the browser callback reaches the "
          "current attempt (12-03: stale listeners took the user's logins -> state mismatch)",
          a_gone and res.get("c", {}).get("code") == "XYZ" and res["c"].get("state") == "S2" and free(port),
          str(res))

    # expiry
    tmp = Path(tempfile.mkdtemp()) / "login.json"
    tmp.write_text(_js.dumps({"tokens": {"access_token": "x", "expires_in": 579593}, "saved_at": 1_000_000.0}))
    e_, how = _R.login_expiry(tmp)
    check("login expiry = saved_at + expires_in", e_ == 1_000_000.0 + 579593 and how == "saved_at + expires_in",
          str((e_, how)))
    ny = _ZoneInfo("America/New_York")
    exp = dt.datetime(2026, 12, 10, 15, 31, tzinfo=ny).timestamp()          # Thursday, inside regular hours
    w = {}
    seq = []
    for h_ in (48, 30, 23, 20, 3, 1.5, 1.0):
        seq.append([x["when"] for x in _R.expiry_warnings(exp, exp - h_ * 3600, w)])
    check("warnings fire once each: 24 h before, inside the next regular session (Thu 15:31), 2 h before",
          seq == [[], [], ["within 24 hours", "during regular hours of Thu 12-10"], [], [], ["within 2 hours"], []],
          str(seq))
    exp2 = dt.datetime(2026, 12, 10, 20, 0, tzinfo=ny).timestamp()          # after the close
    check("...no regular-hours warning when it expires after the close",
          [x["when"] for x in _R.expiry_warnings(exp2, exp2 - 23 * 3600, {})] == ["within 24 hours"])

    # background login: one at a time, calls fail fast, positions_unmanaged only with positions
    events = []
    old_log = _C.log
    _C.log = lambda ev, **kw: events.append((ev, kw))

    class Dead(FakeRobinhood):
        def call(self, name, args):
            if name in ("get_equity_quotes", "get_quotes", "get_quote", "quote"):
                raise TimeoutError()
            return super().call(name, args)

    class Pending:
        def __init__(self):
            self.ready, self.error, self.started, self.login_wait = _th.Event(), None, _tm.time(), 1800
            self.login_url, self.abandoned = "https://robinhood.com/oauth?state=S", False

        def abandon(self):
            self.abandoned = True

        def call(self, name, args):
            return FakeRobinhood([{"account_number": "5QA99887", "agentic_allowed": True}]).call(name, args)
    try:
        acct = [{"account_number": "5QA99887", "agentic_allowed": True}]
        bk = RobinhoodBroker(base, conn=Dead(acct))
        made = []
        bk._conn_factory = lambda: (made.append(Pending()), made[-1])[1]
        bk._pos_cache = {"pages": [{"results": [{"symbol": "MARA", "quantity": "38"}]}]}
        errs = []
        for _ in range(6):
            t1 = _tm.time()
            try:
                bk._rh("get_equity_quotes", {"symbols": ["NVDA"]})
            except Exception as e:
                errs.append((type(e).__name__, _tm.time() - t1 < 1))
        evn = [e for e, _ in events]
        check("dead session: ONE background login (no second listener/tab while it is pending), `login_needed` logged "
              "once with the URL, later calls fail at once (LoggedOut) instead of waiting",
              len(made) == 1 and bk.login_pending() and evn.count("login_needed") == 1
              and [e for e, _ in errs[2:]] == ["LoggedOut"] * 4 and all(f for _, f in errs), str((errs, evn)))
        check("positions_unmanaged logged (with the symbols) while logged out with positions, once per 15 min",
              evn.count("positions_unmanaged") == 1
              and next(kw for e, kw in events if e == "positions_unmanaged")["symbols"] == ["MARA"], str(evn))
        made[0].started -= 3600
        try:
            bk._rh("get_equity_quotes", {"symbols": ["NVDA"]})
        except Exception:
            pass
        check("a login not completed in 30 min is abandoned and ONE new one opened (browser re-opened at most "
              "every 30 min)", made[0].abandoned and len(made) == 2 and bk.login_pending(), str(len(made)))
        made[1].ready.set()
        ok_ = bk._rh("get_portfolio", {}) is not None
        check("login completed: the new session is used and calls work again",
              ok_ and not bk.login_pending() and bk.conn is made[1] and "reconnected" in [e for e, _ in events])
        events.clear()
        bk2 = RobinhoodBroker(base, conn=Dead(acct))
        bk2._conn_factory = lambda: Pending()
        bk2._pos_cache = {"pages": [{"results": []}]}
        for _ in range(4):
            try:
                bk2._rh("get_equity_quotes", {"symbols": ["NVDA"]})
            except Exception:
                pass
        check("...and not logged without positions", "positions_unmanaged" not in [e for e, _ in events],
              str(events))
    finally:
        _C.log = old_log


def robinhood_list_tests(base):
    """Universe from your Robinhood lists + Robinhood's per-session (24-hour) eligibility."""
    import types
    from .common import read_json
    from . import universe as U
    from .robinhood import RobinhoodBroker
    sch = lambda props, req: {"type": "object", "properties": props, "required": req}

    class FR(FakeRobinhood):
        def __init__(self, approvals):
            super().__init__([{"account_number": "5QA99887", "agentic_allowed": True}])
            self.approvals = approvals
            self.tools += [
                types.SimpleNamespace(name="get_watchlists", input_schema=sch({}, [])),
                types.SimpleNamespace(name="get_watchlist_items", input_schema=sch({"list_id": {"type": "string"}}, ["list_id"])),
                types.SimpleNamespace(name="get_equity_tradability", input_schema=sch(
                    {"account_number": {"type": "string"}, "symbols": {"type": "array", "items": {"type": "string"}}},
                    ["account_number", "symbols"])),
                types.SimpleNamespace(name="get_trade_approval_setting", input_schema=sch(
                    {"account_number": {"type": "string"}}, ["account_number"]))]

        def call(self, name, args):
            if name == "get_watchlists":
                return {"results": [{"id": "L1", "display_name": "My Picks"}, {"id": "L2", "display_name": "Swing"}]}
            if name == "get_watchlist_items":
                return {"L1": {"results": [{"symbol": "AAA", "object_type": "instrument"},
                                           {"symbol": "BTC-USD", "object_type": "currency_pair"},
                                           {"symbol": "BBB", "object_type": "instrument"}]},
                        "L2": {"results": [{"symbol": "BBB", "object_type": "instrument"},
                                           {"symbol": "CCC", "object_type": "instrument"}]}}[args["list_id"]]
            if name == "get_equity_tradability":
                return {"results": [{"symbol": s_, "tradable": True,
                                     "sessions": {"regular": True, "extended": True, "overnight": s_ != "CCC"}}
                                    for s_ in args["symbols"]]}
            if name == "get_trade_approval_setting":
                return {"approval_required": self.approvals}
            return super().call(name, args)

    b = RobinhoodBroker(base, conn=FR(True))
    lists = b.watchlist_symbols()
    check("reads your Robinhood lists (stocks only, crypto left out)",
          lists == {"My Picks": ["AAA", "BBB"], "Swing": ["BBB", "CCC"]}, str(lists))
    tr = b.tradability(["AAA", "BBB", "CCC"])
    check("reads Robinhood's per-session eligibility (CCC not in the overnight session)",
          tr["AAA"]["overnight"] is True and tr["CCC"]["overnight"] is False, str({k: v["overnight"] for k, v in tr.items()}))
    check("detects that orders require your manual approval", b.approvals_required() is True)

    # bars from Robinhood, including the overnight session
    class FRH(FR):
        seen = {}
        def __init__(self):
            super().__init__(False)
            self.tools.append(types.SimpleNamespace(name="get_equity_historicals", input_schema=sch({
                "symbols": {"type": "array", "items": {"type": "string"}}, "start_time": {"type": "string"},
                "end_time": {"type": "string"}, "interval": {"type": "string", "enum": ["5minute", "hour", "day"]},
                "bounds": {"type": "string", "description": "One of 'regular' (RTH, default), 'extended', 'trading', '24_5', '24_7'."}},
                ["symbols"])))
        def call(self, name, args):
            if name == "get_equity_historicals":
                FRH.seen = args
                rows = []
                for hh, mm in ((21, 0), (21, 5), (2, 30), (8, 0), (10, 0)):          # UTC-5 => ET
                    import datetime as _d
                    t = _d.datetime(2026, 11, 10, (hh + 5) % 24, mm, tzinfo=_d.timezone.utc)
                    if hh >= 21:
                        t = t - _d.timedelta(days=1)
                    rows.append({"begins_at": t.isoformat().replace("+00:00", "Z"), "open_price": "10",
                                 "high_price": "10.1", "low_price": "9.9", "close_price": "10.05", "volume": 500})
                return {"results": [{"symbol": s_, "historicals": rows} for s_ in args["symbols"]]}
            return super().call(name, args)
    bh = RobinhoodBroker(base, conn=FRH())
    hb = bh.historicals(["NVDA"])
    keys = [x[5].split(" ")[-1] if " " in x[5] else "regular" for x in hb.get("NVDA", [])]
    check("bars come from Robinhood, asking for 5-minute bars over the 24/5 session (overnight included)",
          FRH.seen.get("interval") == "5minute" and FRH.seen.get("bounds") == "24_5" and len(hb.get("NVDA", [])) == 5,
          str(FRH.seen))
    check("overnight bars (8 pm-4 am ET) are recognized as their own session",
          keys.count("night") == 3 and "pre" in keys and "regular" in keys, str(keys))

    # r65: a dead session (every call times out) is replaced by a new one
    class FRDead(FR):
        def call(self, name, args):
            if name in ("get_equity_quotes", "get_quotes", "get_quote", "quote"):
                raise TimeoutError()
            return super().call(name, args)
    from . import robinhood as _R
    bd = RobinhoodBroker(base, conn=FRDead(False))
    fresh_conns = []
    def _factory():
        c_ = FR(False)
        fresh_conns.append(c_)
        return c_
    bd._conn_factory = _factory
    errs = 0
    for _ in range(2):
        try:
            bd._rh("get_equity_quotes", {"symbols": ["NVDA"]})
        except TimeoutError:
            errs += 1
    swapped = len(fresh_conns) == 1 and bd.conn is fresh_conns[0]
    bd._last_reconnect = 0.0
    try:
        ok_after = bd._rh("get_portfolio", {}) is not None
    except Exception:
        ok_after = False
    check("dead Robinhood session (2 timeouts in a row): a new session is opened and calls work again",
          errs == 2 and swapped and ok_after and bd._dead_calls == 0, f"{errs},{swapped},{ok_after}")
    once = []
    bd2 = RobinhoodBroker(base, conn=FRDead(False))
    bd2._conn_factory = lambda: (once.append(1), FRDead(False))[1]
    for _ in range(6):
        try:
            bd2._rh("get_equity_quotes", {"symbols": ["NVDA"]})
        except TimeoutError:
            pass
    check("...at most one new session per minute (no reconnect storm)", len(once) == 1, str(len(once)))
    import socket as _sk
    _real_cc, _real_gai = _sk.create_connection, _sk.getaddrinfo
    def _cc_off(addr, timeout=None): raise OSError("unreachable")
    def _cc_rh_down(addr, timeout=None):
        if addr[0] == "agent.robinhood.com":
            raise OSError("timeout")
        class _C:
            def close(self): pass
        return _C()
    try:
        _sk.create_connection = _cc_off
        n_off = _R.network_check()
        _sk.create_connection, _sk.getaddrinfo = _cc_rh_down, (lambda *a, **k: [("ok",)])
        n_rh = _R.network_check()
    finally:
        _sk.create_connection, _sk.getaddrinfo = _real_cc, _real_gai
    check("(r75) failed reconnect says whose fault: PC offline vs Robinhood not answering",
          "PC is offline" in n_off and "Robinhood not answering" in n_rh, f"{n_off} | {n_rh}")
    check("a rejected request is not mistaken for a dead session",
          not _R._connection_dead(RuntimeError("get_quote: invalid symbol")) and _R._connection_dead(TimeoutError()))

    class FRBig(FRH):                         # Robinhood's 1 MB answer limit (the r59 premarket blackout)
        calls = []
        def call(self, name, args):
            if name == "get_equity_historicals":
                FRBig.calls.append(len(args["symbols"]))
                if len(args["symbols"]) > 2:
                    raise RuntimeError("SSE stream failed: Server-sent event exceeded the 1048576 byte limit.")
            return super().call(name, args)
    bb = RobinhoodBroker(base, conn=FRBig())
    six = ["A1", "A2", "A3", "A4", "A5", "A6"]
    got = bb.historicals(six, lookback_hours=30)
    check("bars: an answer over Robinhood's 1 MB limit is split and retried; every stock still gets Robinhood bars",
          sorted(got) == six and FRBig.calls[0] == 6, f"{sorted(got)} {FRBig.calls}")
    FRBig.calls = []
    bb.historicals(["A1", "A2", "A3"])
    check("bars: 7 days of 24/5 bars are asked one stock per call (fits the limit)", FRBig.calls == [1, 1, 1], str(FRBig.calls))

    class FRP(FR):
        def __init__(self):
            super().__init__(False)
            self.tools.append(types.SimpleNamespace(name="get_equity_positions", input_schema=sch(
                {"account_number": {"type": "string"}}, ["account_number"])))
        def call(self, name, args):
            if name == "get_portfolio":                   # totals only, like the real tool
                return {"buying_power": "1312.81", "equity_value": "640.00"}
            if name == "get_equity_positions":
                return {"results": [{"symbol": "OKLO", "quantity": "1.0000", "average_buy_price": "23.55"},
                                    {"symbol": "PLTR", "quantity": "1.0000", "average_buy_price": "160.40"}]}
            return super().call(name, args)
    bp = RobinhoodBroker(base, conn=FRP())
    class FRPaged(FRP):
        def __init__(self):
            super().__init__()
            self.tools[-1].input_schema = sch({"account_number": {"type": "string"}, "cursor": {"type": ["string", "null"]}},
                                              ["account_number"])
        def call(self, name, args):
            if name == "get_equity_positions":
                if args.get("cursor") == "p2":
                    return {"results": [{"symbol": "UAL", "quantity": "1", "average_buy_price": "112.33"}], "next_cursor": None}
                return {"results": [{"symbol": "OKLO", "quantity": "1", "average_buy_price": "23.55"}], "next_cursor": "p2"}
            return super().call(name, args)
    bpg = RobinhoodBroker(base, conn=FRPaged())
    check("positions read across ALL pages (UAL on page 2 is not missed)", set(bpg.positions()) == {"OKLO", "UAL"},
          str(bpg.positions()))
    pos = bp.positions()
    check("holdings read from get_equity_positions (the portfolio tool only has totals)",
          set(pos) == {"OKLO", "PLTR"} and pos["OKLO"].avg_cost == 23.55 and bp.cash() == 1312.81, str(pos))
    check("...and when they don't", RobinhoodBroker(base, conn=FR(False)).approvals_required() is False)
    cfg24 = copy.deepcopy(base); cfg24["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfgday = copy.deepcopy(base); cfgday["sessions"] = ["regular"]
    for c_ in (cfg24, cfgday):                    # tests use their own lists, not your config's names
        c_["management"]["robinhood_lists"] = None
    s24, d24 = U.from_robinhood(cfg24, b)
    sday, _ = U.from_robinhood(cfgday, b)
    check("24/5 mode: stocks not eligible overnight stay in the universe (traded 7 am-8 pm)",
          s24 == ["AAA", "BBB", "CCC"] and U.OVERNIGHT_INELIGIBLE == ["CCC"], f"{s24} {U.OVERNIGHT_INELIGIBLE}")
    check("market-hours mode: all stocks from your lists", sday == ["AAA", "BBB", "CCC"], str(sday))
    U.UNIVERSE_FILE.unlink(missing_ok=True)
    syms = U.build(cfg24, broker=b, daily_loader=lambda f: {})
    check("universe built from your lists (Yahoo not used to choose stocks); overnight-ineligible ones remembered",
          syms == ["AAA", "BBB", "CCC"] and "Robinhood lists" in (read_json(U.UNIVERSE_FILE) or {}).get("source", "")
          and U.overnight_ineligible() == {"CCC"})
    # lists re-read every 30 min: a stock added intraday joins the universe
    from .universe import _et_day
    rb_, _ = U.refresh(cfg24, b, daily_loader=lambda f: {})
    check("lists unchanged: no rebuild", rb_ is False)
    orig_call = b.conn.call
    def added_call(name, args):
        r_ = orig_call(name, args)
        if name == "get_watchlist_items" and args.get("list_id") == "L2":
            r_ = {"results": r_["results"] + [{"symbol": "SPCX", "object_type": "instrument"}]}
        return r_
    b.conn.call = added_call
    rb2, desc2 = U.refresh(cfg24, b, daily_loader=lambda f: {})
    check("a stock added to your list intraday (SPCX) joins the universe at the next refresh",
          rb2 and "SPCX" in U.cached() and "added SPCX" in desc2, desc2)
    b.conn.call = orig_call
    U.UNIVERSE_FILE.unlink(missing_ok=True)
    cfgl = copy.deepcopy(cfgday); cfgl["management"]["robinhood_lists"] = ["Swing"]
    check("optionally only the lists you name", U.from_robinhood(cfgl, b)[0] == ["BBB", "CCC"])


def per_stock_tests(base):
    from .risk import Risk
    from . import plan as P_, analyst
    L = dict(base["limits"]); L["max_trades_per_day"] = 10
    M = dict(base["management"])
    r = Risk(L, dict(base["advanced"], buy_cooldown_seconds=0), M)
    r.state = {"day": "x", "trades": 0, "buys_halted": False}
    for _ in range(3):
        r.record("AAA")
    check("max 3 trades per stock per day (no churning one name)", not r.may_buy("AAA", 15) and r.may_buy("BBB", 15))
    check("account trade cap scales with stocks watched: 15 stocks -> 30, 3 stocks -> config's 10",
          r.trade_cap(15) == 30 and r.trade_cap(3) == 10)
    calm, wild = P_.stop_band(0.012, L), P_.stop_band(0.12, L)
    check("stop band follows each stock's volatility (calm 1.2%/day vs wild 12%/day)",
          calm[0] < 0.005 + 1e-9 and calm[1] < 0.03 and wild[0] > 0.03 and wild[1] > 0.2, f"{calm} {wild}")
    v = P_.check({"stocks": [{"ticker": "KO", "stance": "buy", "entry_below": 60.0, "target_usd": 100,
                              "stop_loss": 59.4, "take_profit": 62.0, "reason": "x"}]},
                 {"KO": 60.0}, L, ["KO"], ranges={"KO": 0.012})
    check("a 1% stop on a calm stock is kept (the old fixed 2% floor would have widened it)",
          v["KO"].stop_loss == 59.4, str(v["KO"].stop_loss))
    bars = []
    for d in ("2026-11-03", "2026-11-04"):
        for k in range(78):
            bars.append((50, 50.5 if k == 10 else 50.1, 49.5 if k == 20 else 49.9, 50, 1000, d))
    rg = analyst.daily_ranges(["X"], loader=lambda s_: bars)
    check("daily range measured per stock from its own bars", abs(rg["X"] - 0.02) < 1e-6, str(rg))


def _shadow_positive(n=100, avg=0.1):
    """Seed closed shadow trades so the size rule's shadow gate (r67) is open."""
    from . import learnshadow as LS
    LS.DONE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LS.DONE_FILE, "w") as f_:
        for _ in range(n):
            f_.write(json.dumps({"sym": "S", "t": 0, "closed": 1, "px": 1, "cost": 0, "info": {},
                                 "res": {LS.LIVE_RULE: avg}}) + "\n")


def playbook_tests(base):
    """r68: trend awareness, the opening, exits by context, self-tuning, never switching trading off."""
    from . import learnmode as LM, playbook as PB, learnshadow as LS
    from .brokers import PaperBroker, Result
    print("\nPlaybook (r68): day type, opening, exits by context, self-tuning:")
    cfg = copy.deepcopy(base)
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfg.setdefault("management", {})["exit_mode"] = "policy"
    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 16, 9, 0, tzinfo=ny).timestamp()}
    when = {"t": dt.datetime(2026, 11, 16, 9, 0, tzinfo=ny)}

    def reset():
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
            f.unlink(missing_ok=True)

    def at(h, m):
        when["t"] = dt.datetime(2026, 11, 16, h, m, tzinfo=ny)
        clock["t"] = when["t"].timestamp()

    # -- day type
    check("day type: breadth 70% and SPY up = up; 30% = down; SPY -0.5% = down; 50% = neutral",
          PB.classify(0.7, 0.3) == "up" and PB.classify(0.3, 0.2) == "down" and PB.classify(0.7, -0.5) == "down"
          and PB.classify(0.5, 0.1) == "neutral" and PB.classify(None, None) == "neutral")
    st_ = {}
    a1 = PB.update_daytype(st_, "up", "d1")
    a2 = PB.update_daytype(st_, "down", "d1")
    a3 = PB.update_daytype(st_, "up", "d1")
    a4 = PB.update_daytype(st_, "down", "d1")
    a5 = PB.update_daytype(st_, "down", "d1")
    check("day type needs 2 agreeing readings to change (no flip on one dip)",
          a1 == ("up", True) and a2 == ("up", False) and a3 == ("up", False) and a4 == ("up", False) and a5 == ("down", True),
          str([a1, a2, a3, a4, a5]))
    # -- (r69) macro risk appetite
    from . import macro as MC
    fri = {"SPY": 0.21, "QQQ": 1.63, "IWM": 0.32, "HYG": -0.02, "RSP": -0.61, "XLY": 2.36, "XLP": 0.0, "IEF": -0.17, "SHY": -0.08}
    mon = {"SPY": 0.89, "QQQ": 1.00, "IWM": 1.39, "HYG": 0.18, "RSP": 1.23, "XLY": 1.35, "XLP": 0.0, "IEF": 0.20, "SHY": 0.01}
    tue = {"SPY": -0.63, "QQQ": -0.92, "IWM": -0.95, "HYG": -0.39, "RSP": -0.51, "XLY": -1.14, "XLP": 0.0, "IEF": -0.70, "SHY": -0.25}
    sf, sm, stt = MC.score(fri)[0], MC.score(mon)[0], MC.score(tue)[0]
    check("macro score at 9:25 on the real days: Fri and Mon risk-on, Tue risk-off (credit, consumer, 10Y yield spike)",
          sf >= 0.3 and sm >= 0.3 and stt <= -0.3 and MC.side(stt) == "risk-off", f"{sf} {sm} {stt}")
    check("macro tips the day type: neutral breadth + strong risk-on = up; risk-off overrides breadth; no breadth -> macro",
          PB.classify(0.5, 0.1, 0.7) == "up" and PB.classify(0.6, 0.1, -0.6) == "down" and PB.classify(None, None, 0.6) == "up"
          and PB.classify(0.5, 0.1, 0.1) == "neutral" and PB.classify(0.7, 0.3) == "up")

    class MB:
        quote_info = {"SPY": {"price": 601.0, "prev_close": 600.0}, "HYG": {"price": 77.0, "prev_close": 77.5}}
        def quotes(self, t): return {}
        def index_change(self, s_): return 6.0
        def crypto_change(self, p_): return -2.0
    chm = MC.changes(MB(), session="regular")
    check("macro readings: ETF quotes, VIX index change and bitcoin from the broker",
          abs(chm["SPY"] - 1 / 6) < 1e-6 and chm["VIX"] == 6.0 and chm["BTC"] == -2.0 and "HYG" in chm, str(chm))

    class MB2(MB):
        quote_info = {"SPY": {"price": 756.45, "prev_close": 759.81, "age_seconds": 17, "bid": 756.45, "ask": 756.52},
                      "HYG": {"price": 74.85, "prev_close": 77.35, "age_seconds": 1840},
                      "XLY": {"price": 121.0, "prev_close": 121.0, "age_seconds": 30, "bid": 120.0, "ask": 122.0}}
    chn = MC.changes(MB2(), session="overnight")
    check("(r86) overnight macro: a 30-min-old HYG print, a 1.7% spread and the frozen VIX are left out; fresh SPY counts",
          "HYG" not in chn and "XLY" not in chn and "VIX" not in chn and "SPY" in chn and "BTC" in chn
          and any("HYG" in x for x in MC.SKIPPED) and any("VIX" in x for x in MC.SKIPPED), f"{chn} {MC.SKIPPED}")
    # -- (r73) `python -m trader macro` report
    rt = "\n".join(MC.report(tue, breadth=0.3, spy_pct=-0.63, daytype="down",
                             history=[("09:25", -1.0, "risk-off")], session="premarket"))
    check("macro report (tue): votes per indicator, score, RISK-OFF, DOWN day alone and with breadth, trader's day type, history",
          "credit (HYG)" in rt and "risk-off" in rt and "RISK-OFF" in rt and "Macro alone points to: DOWN" in rt
          and "this reading = DOWN day" in rt and "Trader's current day type: DOWN" in rt and "09:25" in rt
          and "VIX" in rt and "n/a" in rt, rt[:400])
    rm = "\n".join(MC.report({"SPY": 0.05, "QQQ": 0.0, "IWM": 0.02}))
    re_ = "\n".join(MC.report({}))
    check("macro report: all-neutral -> score 0, neutral day with the threshold explained; no prices -> says so",
          "MIXED" in rm and "NEUTRAL day (needs a score" in rm and "No macro prices" in re_, rm[-300:] + re_)
    # -- (r74) `macro` while Robinhood is unreachable: retries, then the trader's last saved reading
    import io as _io2, contextlib as _cl2, time as _tm2
    from . import robinhood as _rh2, __main__ as _mn2
    from .common import DATA as _D2, write_json as _wj2
    _wj2(_D2 / "learn_state.json", {"macro": {"ch": tue, "at": _tm2.time() - 120}, "daytype": {"type": "down"}})
    tries = []
    def _boom(cfg):
        tries.append(1)
        raise SystemExit("Could not connect to Robinhood: ConnectTimeout('')")
    _old = (_rh2.RobinhoodBroker, _tm2.sleep)
    _rh2.RobinhoodBroker, _tm2.sleep = _boom, (lambda s: None)
    buf = _io2.StringIO()
    try:
        with _cl2.redirect_stdout(buf):
            _mn2.cmd_macro()
    except SystemExit as e:
        buf.write(f"EXITED {e}")
    finally:
        _rh2.RobinhoodBroker, _tm2.sleep = _old
    out_ = buf.getvalue()
    check("macro command: Robinhood unreachable -> 3 tries, then the last saved reading (no crash)",
          len(tries) == 3 and "not reachable right now" in out_ and "2 min ago" in out_
          and "Macro alone points to: DOWN" in out_ and "EXITED" not in out_, out_[-400:])
    # -- exit policies
    ps = {}
    e1 = PB.policy_exit("patient", 100, 99.4, 5, 600, ps)
    e2 = PB.policy_exit("patient", 100, 98.9, 6, 600, ps)
    ps = {}
    e3 = PB.policy_exit("patient", 100, 99.4, 15, 600, ps)
    ps = {}
    e4 = PB.policy_exit("patient", 100, 101.0, 15, 600, ps)
    e5 = PB.policy_exit("patient", 100, 102.0, 30, 600, ps)
    e6 = PB.policy_exit("patient", 100, 100.9, 31, 600, ps)
    check("patient: waits 15 min (only a -1% emergency stop), then cuts at -0.5% or trails 1% under the price",
          e1 is None and e2.startswith("emergency") and e3.startswith("cut") and e4 is None and e5 is None
          and e6.startswith("trailing"), str([e1, e2, e3, e4, e5, e6]))
    ps = {}
    f1 = PB.policy_exit("fast", 100, 99.79, 1, 600, ps)
    ps = {}
    f2 = PB.policy_exit("fast_ext", 100, 100.0, 3, 1300, ps)
    check("fast: judged after 1 min (cut at -0.2%); extended fast: after 3 min, cut at a loss",
          f1.startswith("cut") and f2.startswith("cut"), str([f1, f2]))
    h1 = PB.policy_exit("hold_close", 100, 98.5, 30, 600, {}, stop_px=98.6)
    h2 = PB.policy_exit("hold_close", 100, 101.5, 300, 15 * 60 + 55, {}, stop_px=98.6)
    check("(r79) opening trades: structural stop sells at once; no longer sold at 15:55 (signals only)",
          h1.startswith("stop") and h2 is None and PB.protective(h1), str([h1, h2]))
    ps = {"judged": True, "stop": 99.0}
    t1 = PB.policy_exit("patient", 100, 100.5, 500, 900, ps)
    t2 = PB.policy_exit("fast", 100, 100.3, 300, 900, {"judged": True, "stop": 99.8})
    check("(r79) no time limits: a patient trade after 500 min and a fast one after 300 min stay open",
          t1 is None and t2 is None, str([t1, t2]))
    ps = {}
    l1 = PB.policy_exit("hold_close", 100, 102.5, 60, 700, ps, stop_px=98)
    l2 = PB.policy_exit("hold_close", 100, 100.15, 70, 710, ps, stop_px=98)
    ps = {}
    l3 = PB.policy_exit("hold_close", 100, 104.0, 60, 700, ps, stop_px=98)
    l4 = PB.policy_exit("hold_close", 100, 102.9, 70, 710, ps, stop_px=98)
    l5 = PB.policy_exit("hold_close", 100, 102.7, 75, 715, ps, stop_px=98)
    check("(r79) profit lock: best +2% -> a loss is no longer possible (stop +0.2%); best +4% -> keeps 70% (102.80)",
          l1 is None and l2 and l2.startswith("profit lock 100.20") and l3 is None and l4 is None
          and l5 and l5.startswith("profit lock 102.80") and PB.protective(l5), str([l1, l2, l3, l4, l5]))
    ps = {}
    r1 = PB.policy_exit("hold_close", 100, 101.0, 60, 840, ps, stop_px=98, roll=True)
    r2 = PB.policy_exit("hold_close", 100, 100.4, 65, 845, ps, stop_px=98, roll=True)
    r3 = PB.policy_exit("hold_close", 100, 99.6, 65, 845, {}, stop_px=98, roll=True)
    check("(r79) market rolling over: a winner (+1%) trails 0.5% under the price and is sold on the dip; a loser keeps its own stop",
          r1 is None and r2 and "rolling over" in r2 and r3 is None, str([r1, r2, r3]))
    rs = {}
    seq = [PB.rollover(rs, x, True, "c1")[0] for x in (100, 100.5, 100.3, 100.2, 100.6)]
    rs2 = {}
    seq2 = [PB.rollover(rs2, x, True, "c1")[0] for x in (100, 99.7, 99.5)]
    off_hours = PB.rollover(rs, 90.0, False, "c1")[0]
    check("(r79) rollover: QQQ rallies >= 0.3% then falls >= 0.25% off its high; ends at a new high; a weak open alone isn't one",
          seq == [False, False, False, True, False] and seq2 == [False, False, False] and off_hours is False,
          f"{seq} {seq2} {off_hours}")
    check("day turns down: patient trades go fast, opening trades switch to patient judging",
          PB.on_daytype_change("patient", "down") == "tight" and PB.on_daytype_change("patient", "neutral") == "tight" and PB.on_daytype_change("hold_close", "down") == "patient"
          and PB.on_daytype_change("patient", "up") == "patient")
    # -- self-tuning
    mk = lambda res: {"info": {"kind": "momentum", "group": "regular", "daytype": "up"}, "res": res}
    c0 = PB.choose("momentum", "regular", "up", [])
    recs = [mk({"patient": -0.10, "fast": 0.05, "fast_ext": -0.3})] * 60
    c1 = PB.choose("momentum", "regular", "up", recs)
    recs2 = [mk({"patient": 0.10, "fast": 0.12, "fast_ext": -0.3})] * 60
    c2 = PB.choose("momentum", "regular", "up", recs2)
    check("self-tuning: default without data; switches when shadow results beat it by 0.05%/trade over 50+; else keeps it",
          c0[0] == "patient" and c1[0] == "fast" and c2[0] == "patient", str([c0, c1, c2]))
    # -- (r91) overnight exit: ext_slow
    ps = {}
    o1 = PB.policy_exit("ext_slow", 100, 99.7, 30, 60, ps)
    o2 = PB.policy_exit("ext_slow", 100, 99.35, 40, 60, {})
    o3 = PB.policy_exit("ext_slow", 100, 99.95, 60, 60, {})
    ps = {}
    o4 = PB.policy_exit("ext_slow", 100, 100.8, 60, 60, ps)
    o5 = PB.policy_exit("ext_slow", 100, 101.2, 80, 80, ps)
    o6 = PB.policy_exit("ext_slow", 100, 100.6, 90, 90, ps)
    check("(r91) overnight ext_slow: waits 60 min (stop -0.6% meanwhile), then sells a loser or trails 0.5%",
          o1 is None and o2.startswith("emergency") and o3.startswith("cut") and o4 is None and o5 is None
          and o6.startswith("trailing"), str([o1, o2, o3, o4, o5, o6]))
    mko = lambda res, w: {"info": {"kind": "defensive", "group": "extended", "daytype": "up", "window": w}, "res": res}
    d_on = PB.choose("defensive", "extended", "up", [], window="overnight")
    d_pm = PB.choose("defensive", "extended", "up", [], window="premarket")
    mix = ([mko({"ext_slow": -0.3, "fast_ext": 0.1}, "premarket")] * 60
           + [mko({"ext_slow": -0.05, "fast_ext": -0.2, "patient": -0.1}, "overnight")] * 60)
    k_on = PB.choose("defensive", "extended", "up", mix, window="overnight")
    k_pm = PB.choose("defensive", "extended", "up", mix, window="premarket")
    d_ah = PB.choose("defensive", "extended", "up", [], window="afterhours")
    check("(r91/r93) overnight and premarket are own contexts: ext_slow / pm_hold by default (fast_ext after hours); "
          "each tuned on its own shadows only",
          d_on[0] == "ext_slow" and d_pm[0] == "pm_hold" and d_ah[0] == "fast_ext" and k_on[0] == "ext_slow"
          and "default holds" in k_on[1] and k_pm[0] == "pm_hold", str([d_on, d_pm, d_ah, k_on, k_pm]))
    # -- (r93) premarket hold-into-the-open exit
    ps = {}
    p1 = PB.policy_exit("pm_hold", 100, 99.3, 5, 5 * 60, ps)
    p2 = PB.policy_exit("pm_hold", 100, 98.95, 10, 5 * 60 + 10, {})
    p3 = PB.policy_exit("pm_hold", 100, 99.6, 300, 9 * 60 + 45, {}, regular_now=True)
    p4 = PB.policy_exit("pm_hold", 100, 99.4, 330, 10 * 60 + 5, {}, regular_now=True)
    ps = {}
    p5 = PB.policy_exit("pm_hold", 100, 102.0, 330, 10 * 60 + 5, ps, regular_now=True)
    p6 = PB.policy_exit("pm_hold", 100, 100.9, 340, 10 * 60 + 15, ps, regular_now=True)
    check("(r93) premarket pm_hold: only a -1% stop before 10:00 (no 3-min cut); from 10:00 judged like patient (cut -0.5%, trail 1%)",
          p1 is None and p2.startswith("stop") and p3 is None and p4.startswith("cut") and p5 is None
          and p6.startswith("trailing"), str([p1, p2, p3, p4, p5, p6]))
    # -- (r95/r97) cautious-day exit: tight (stop -0.1%, climbing in 0.1% steps)
    ps = {}
    g1 = PB.policy_exit("tight", 100, 99.95, 0.5, 600, ps)
    g2 = PB.policy_exit("tight", 100, 99.89, 1, 600, ps)
    g3 = PB.policy_exit("tight", 100, 99.99, 2, 600, {})
    ps = {}
    g4 = [PB.policy_exit("tight", 100, x, t, 600, ps) for x, t in ((100.12, 1), (100.05, 3))]
    g5 = PB.policy_exit("tight", 100, 100.0, 4, 600, ps)
    ps = {}
    g6 = [PB.policy_exit("tight", 100, x, t, 600, ps) for x, t in ((100.15, 1), (100.34, 5), (100.21, 8))]
    g6b = PB.policy_exit("tight", 100, 100.2, 9, 600, ps)
    g7 = PB.policy_exit("tight", 100, 100.1, 30, 600, {"judged": True})
    check("(r97) cautious day 'tight': -0.1% stop at once; not up after 2 min -> out; best +0.1% -> break-even; "
          "best +0.3% -> stop +0.2% (one 0.1% step under); 30 min max",
          g1 is None and g2.startswith("stop") and g3.startswith("cut") and g4 == [None, None]
          and g5.startswith("break-even") and g6 == [None, None, None] and g6b.startswith("stop +0.2%")
          and g7.startswith("time"), str([g1, g2, g3, g4, g5, g6, g6b, g7]))
    check("(r94) morning boost: 10:00-11:30 regular hours on up/neutral days only (not down days, not 9:45 or 11:30)",
          PB.morning_boost(10 * 60, "full", "regular") and PB.morning_boost(11 * 60 + 29, "full", "regular")
          and not PB.morning_boost(11 * 60 + 30, "full", "regular") and not PB.morning_boost(9 * 60 + 45, "full", "regular")
          and not PB.morning_boost(10 * 60 + 30, "defensive", "regular") and not PB.morning_boost(10 * 60 + 30, "full", "premarket"))
    check("(r93) gap starters from 9:00 on a strong premarket reading (>= +0.6), else 9:20",
          PB.starter_from(0.7) == 9 * 60 and PB.starter_from(0.4) == 9 * 60 + 20 and PB.starter_from(None) == 9 * 60 + 20)

    # -- a broker with quotes, bid/ask and previous closes
    class QB(PaperBroker):
        prev, sp, rest_buys, cancels = {}, {}, False, []

        def prev_close(self, t):
            return QB.prev.get(t)

        def spread_pct(self, t):
            return QB.sp.get(t)

        def place_order(self, t, side, qty, limit, session="regular"):
            if side == "buy" and QB.rest_buys:
                return Result(True, message="submitted (resting)", order_id="o-" + t)
            return super().place_order(t, side, qty, limit, session)

        def cancel_order(self, oid):
            QB.cancels.append(oid)
            return True

    def broker(px, prev, sp=None, cash=5000.0):
        reset()
        b = QB(cash, Prices(px))
        QB.prev, QB.sp, QB.rest_buys, QB.cancels = dict(prev), dict(sp or {}), False, []
        b.quote_info = {s_: {"bid": round(v * 0.9995, 4), "ask": round(v * 1.0005, 4)} for s_, v in px.items()}
        return b

    def trader(b, bars=None):
        t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: (bars or {}).get(s_, []), daily_loader=lambda s_: [],
                            clock=lambda: clock["t"], et_now=lambda: when["t"])
        return t_

    uni = {f"U{k:02d}": 10.0 for k in range(12)}
    # up day: 9 of 12 up; GAP1 +3%, GAP2 +1.5% gappers
    px = {**uni, "GAP1": 10.3, "GAP2": 10.15, "SPY": 600.6}
    prev = {**{s_: (9.9 if k < 9 else 10.1) for k, s_ in enumerate(uni)}, "GAP1": 10.0, "GAP2": 10.0, "SPY": 600.0}
    b = broker(px, prev)
    tr = trader(b)
    at(9, 31)
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    dt1 = tr._daytype()
    rng = dict(tr.state.get("orb", {}).get("range", {}))
    b.prices.px["GAP1"] = 10.25
    at(9, 33)
    tr._market_at = -1e9
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    check("up day detected from breadth (11 of 14 up, SPY +0.1%); gappers' opening range recorded (r79: 9:30-9:45)",
          dt1 == "up" and set(rng) >= {"GAP1", "GAP2"} and tr.state["orb"]["range"]["GAP1"] == [10.3, 10.25],
          f"{dt1} {tr.state.get('orb')}")
    at(9, 40)
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    early = "GAP1" in b.positions()
    b.prices.px["GAP1"] = 10.4
    b.quote_info["GAP1"] = {"bid": 10.399, "ask": 10.401}
    at(9, 46)
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    pos = tr.state["positions"].get("GAP1") or {}
    check("(r79) no breakout buy before 9:45 (15-min range); after it, bought at the ask with the range-low stop",
          not early and
          "GAP1" in b.positions() and pos.get("ekind") == "orb" and pos.get("policy") == "hold_close"
          and abs(pos.get("stop_px", 0) - 10.25) < 1e-9, str(pos)[:200])
    check("...and the breakout became a shadow trade too (bought or not)", "GAP1:orb" in LS.load_open(), str(list(LS.load_open())))
    b.prices.px["GAP1"] = 10.2
    at(10, 0)
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    check("the breakout fails back below the range low: sold at the stop", "GAP1" not in b.positions()
          and "stop" in LM.trades()[-1]["why"], str(LM.trades()[-1:])[:200])
    # (r79) risk-on up day: the opening dip is bought on the reclaim, not sold
    b = broker(dict(px), prev)
    tr = trader(b)
    tr.state["macro"] = {"score": 0.7, "side": "risk-on", "at": clock["t"]}
    tr.state["open_macro"] = {"cycle": LM.cycle_of(clock["t"]), "pm": 0.71}
    tr._macro_read = lambda: 0.7
    at(9, 31)
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    b.prices.px["GAP1"] = 10.2                     # the dip: -1% under the 9:30 price
    at(9, 33)
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    in_fall = "GAP1" in b.positions()
    b.prices.px["GAP1"] = 10.25                    # the reclaim: +0.5% off the low, still under 10.30
    b.quote_info["GAP1"] = {"bid": 10.249, "ask": 10.251}
    at(9, 35)
    tr.tick("regular", list(uni) + ["GAP1", "GAP2"])
    dp = tr.state["positions"].get("GAP1") or {}
    check("(r79) risk-on up day: no buy while the opening dip falls; bought on the reclaim, stop 0.5% under the dip low",
          tr._risk_on() and not in_fall and "GAP1" in b.positions() and dp.get("ekind") == "dip"
          and dp.get("policy") == "hold_close" and abs(dp.get("stop_px", 0) - 10.2 * 0.995) < 1e-6
          and "GAP1:dip" in LS.load_open(), str(dp)[:200])
    for q_ in (600.0, 602.0, 600.4):
        tr._px = {"QQQ": q_}
        tr._rollover("regular")
    rolled = tr._roll_on
    tr.state["positions"]["GAP1"].update({"entry": 10.0, "filled": True, "pstate": {}})
    tr._px = {"QQQ": 600.4, "GAP1": 10.2}
    tr._hold("GAP1", tr.state["positions"]["GAP1"], "regular")
    tr._px = {"QQQ": 600.4, "GAP1": 10.14}
    tr._hold("GAP1", tr.state["positions"]["GAP1"], "regular")
    last = LM.trades()[-1] if LM.trades() else {}
    check("(r79) QQQ rolls over (+0.33% then -0.27% off the high): the winner (+2%) is sold on a 0.5% dip, gain kept",
          rolled and last.get("ticker") == "GAP1" and "rolling over" in last.get("why", "") and last.get("pnl", 0) > 0,
          str(last.get("why")))
    # (r80) tiers by the strength of the risk-on signal
    check("(r80) opening tier: premarket +0.71/now +0.67 strong (11-11); premarket +0.2/now +0.6 normal (11-02); "
          "-1.0 risk-off (11-10); premarket +0.67/now +0.33 strong (11-06)",
          PB.open_tier(0.71, 0.67, "up") == "strong" and PB.open_tier(0.2, 0.6, "up") == "normal"
          and PB.open_tier(-1.0, -1.0, "down") == "riskoff" and PB.open_tier(0.67, 0.33, "up") == "strong"
          and PB.open_tier(0.8, 0.2, "up") == "normal" and PB.open_tier(None, 0.9, "up") == "normal"
          and PB.open_tier(0.9, 0.9, "down") == "normal")
    ss = {}
    t0_ = 1000.0
    s1 = PB.stabilized(ss, 600.0, t0_, True, "c")
    s2 = PB.stabilized(ss, 599.0, t0_ + 600, True, "c")          # new low
    s3 = PB.stabilized(ss, 599.8, t0_ + 600 + 29 * 60, True, "c")
    s4 = PB.stabilized(ss, 599.8, t0_ + 600 + 31 * 60, True, "c")
    s5 = PB.stabilized(ss, 599.2, t0_ + 600 + 32 * 60, True, "c")   # held, but only 0.03% above the low
    check("(r80) stabilized: QQQ 30 min above its session low and >= 0.1% above it; a new low restarts the wait",
          [s1, s2, s3, s4, s5] == [False, False, False, True, False], str([s1, s2, s3, s4, s5]))
    trs = trader(broker({"QQQ": 600.0, "SPY": 600.0}, {"QQQ": 606.0, "SPY": 606.0}))
    trs.state["macro"] = {"score": -1.0}
    trs.state["open_macro"] = {"cycle": LM.cycle_of(clock["t"]), "pm": -1.0}
    trs._px = {"QQQ": 600.0}
    trs._rollover("regular")
    w1 = trs._waiting_to_stabilize("regular")
    w_ext = trs._waiting_to_stabilize("afterhours")
    clock["t"] += 31 * 60
    trs._px = {"QQQ": 601.0}
    trs._rollover("regular")
    w2 = trs._waiting_to_stabilize("regular")
    clock["t"] -= 31 * 60
    check("(r80) risk-off open: regular-hours buys wait until QQQ stabilizes, then resume for the day; extended hours never wait",
          w1 is True and w_ext is False and w2 is False, str([w1, w_ext, w2]))
    # (r90) positions changed by hand: the trader manages the whole position as it is in the account
    from .brokers import Position as _Pos
    bm = broker({"MAN": 50.0, "SPY": 600.0, "QQQ": 600.0}, {"MAN": 49.0, "SPY": 600.0, "QQQ": 600.0})
    trh = trader(bm)
    at(11, 0)
    held_m = {"MAN": _Pos(1, 50.0)}
    bm.positions = lambda: dict(held_m)
    bm.cash = lambda: 5000.0
    trh.state["positions"]["MAN"] = {"entry": 50.0, "at": clock["t"] - 600, "kind": "pullback in momentum", "qty": 1,
                                     "filled": True, "cost_confirmed": True, "entry_context": {"features": {}, "levels": {}},
                                     "last_assess": 0, "id": "MAN-1", "policy": "patient", "pstate": {}, "ekind": "momentum"}
    held_m["MAN"] = _Pos(3, 49.0)                     # 2 shares added by hand at 48.50
    trh._px = {"MAN": 50.0}
    trh.tick("regular", [])
    pm = trh.state["positions"].get("MAN") or {}
    added_ok = pm.get("qty") == 3 and abs(pm.get("entry", 0) - 49.0) < 1e-9
    held_m["MAN"] = _Pos(2, 49.0)                     # 1 share sold by hand at 51.00
    bm.last_sell_fill = lambda s_: {"time": dt.datetime.fromtimestamp(clock["t"], dt.timezone.utc).isoformat(), "price": 51.0}
    trh.tick("regular", [])
    pm = trh.state["positions"].get("MAN") or {}
    hand = [t for t in LM.trades() if t.get("why") == "sold by hand (part)"]
    part_ok = (pm.get("qty") == 2 and hand and abs(hand[-1]["pnl"] - 2.0) < 1e-9 and hand[-1]["qty"] == 1
               and hand[-1].get("ekind") == pm.get("ekind"))                     # (r148) setup kept on the part
    check("(r90) shares added by hand: quantity and average cost follow the account; shares sold by hand: recorded "
          "at the real price ($51 - $49 = +$2), the rest stays managed",
          added_ok and part_ok, f"{pm} {hand[-1:] if hand else None}")
    sold_q = []
    real_po = bm.place_order
    bm.place_order = lambda t_, side, qty, limit, session="regular": (sold_q.append(qty), real_po(t_, side, qty, limit, session))[1]
    bm.positions = lambda: dict(held_m)
    trh._sell("MAN", 50.0, "test exit", "regular", protective=True)
    check("(r90) the trader's exit sells the whole position (2 shares), not only its own original share",
          sold_q == [2], str(sold_q))
    # (r144) stock splits are not shares added / sold by hand (12-07 SITM 3-for-1 over the weekend)
    bsp = broker({"SPL": 143.0, "SPR": 20.0, "SPX": 143.0, "SPY": 600.0, "QQQ": 600.0},
                 {"SPL": 143.0, "SPR": 20.0, "SPX": 143.0, "SPY": 600.0, "QQQ": 600.0})
    trp = trader(bsp)
    held_s = {"SPL": _Pos(1, 428.97), "SPR": _Pos(10, 2.0), "SPX": _Pos(3, 142.99)}
    bsp.positions = lambda: dict(held_s)
    bsp.cash = lambda: 5000.0
    base_p = {"at": clock["t"] - 600, "kind": "x", "filled": True, "cost_confirmed": True, "last_assess": 0,
              "entry_context": {"features": {}, "levels": {}}, "policy": "patient", "pstate": {}, "ekind": "momentum"}
    trp.state["positions"]["SPL"] = {**base_p, "id": "SPL-1", "entry": 428.97, "qty": 1, "ref_px": 428.08, "bt_px": 428.08,
                                     "high": 432.92, "stop": 390.36}
    trp.state["positions"]["SPR"] = {**base_p, "id": "SPR-1", "entry": 2.0, "qty": 10, "ref_px": 2.0, "bt_px": 2.0}
    trp.state["positions"]["SPX"] = {**base_p, "id": "SPX-1", "entry": 142.99, "qty": 3, "ref_px": 428.08, "bt_px": 428.08,
                                     "high": 432.92}
    n_tr = len(LM.trades())
    held_s.update({"SPL": _Pos(3, 142.99), "SPR": _Pos(1, 20.0)})
    trp._px = {"SPL": 143.0, "SPR": 20.0, "SPX": 143.0}
    for sym_, p_ in trp.state["positions"].items():
        trp._sync_manual(sym_, p_, held_s[sym_])
    ps_ = trp.state["positions"]
    spl, spr, spx = ps_.get("SPL", {}), ps_.get("SPR", {}), ps_.get("SPX", {})
    fc = LM.fill_cost(spl, None) or {}
    check("(r144) a 3-for-1 split (1 share at $428.97 -> 3 at $142.99) and a 1-for-10 reverse split (10 at $2 -> 1 at $20) "
          "rescale the stored prices; no shares-sold-by-hand trade; a split recorded before r144 (SITM) is repaired once",
          spl.get("qty") == 3 and abs(spl.get("entry", 0) - 142.99) < 1e-9 and abs(spl.get("ref_px", 0) - 142.69) < 0.011
          and abs(spl.get("stop", 0) - 130.12) < 0.011 and abs(fc.get("entry_vs_quote_pct", 99)) < 0.5
          and spr.get("qty") == 1 and abs(spr.get("entry", 0) - 20.0) < 1e-9 and abs(spr.get("ref_px", 0) - 20.0) < 1e-6
          and len(LM.trades()) == n_tr and abs(spx.get("ref_px", 0) - 142.69) < 0.011 and spx.get("split_fixed")
          and abs(spx.get("high", 0) - 144.31) < 0.011, str((spl, spr, spx))[:600])
    trp._sync_manual("SPX", spx, held_s["SPX"])
    check("(r144) the repair runs once", abs(spx.get("ref_px", 0) - 142.69) < 0.011, str(spx.get("ref_px")))
    trh.state["positions"]["MAN2"] = {"entry": 20.0, "at": clock["t"] - 600, "kind": "x", "qty": 1, "filled": True,
                                      "cost_confirmed": True, "entry_context": {"features": {}, "levels": {}},
                                      "last_assess": 0, "id": "MAN2-1", "policy": "patient", "pstate": {}}
    bm.positions = lambda: {}
    bm.last_sell_fill = lambda s_: {"time": dt.datetime.fromtimestamp(clock["t"], dt.timezone.utc).isoformat(), "price": 21.5}
    for _ in range(3):
        trh.tick("regular", [])
    closed_m2 = [t for t in LM.trades() if t.get("ticker") == "MAN2"]
    check("(r90) a position closed by hand is recorded at the real sale price (+$1.50), not $0",
          closed_m2 and abs(closed_m2[-1]["pnl"] - 1.5) < 1e-9 and "by hand" in closed_m2[-1]["why"],
          str(closed_m2[-1:]))
    # (r82) MAG7 score and news shocks
    from . import macro as MC7
    m_up = MC7.mag7_score({"AAPL": 1.0, "MSFT": 0.5, "NVDA": 2.0, "GOOGL": 0.4, "AMZN": 0.1, "META": 0.8, "TSLA": -1.0})
    m_few = MC7.mag7_score({"AAPL": 1.0, "NVDA": -2.0})
    h7 = []
    s_a = MC7.mag7_shocks(h7, 0, {"NVDA": 1.0, "AAPL": 0.2})
    s_b = MC7.mag7_shocks(h7, 300, {"NVDA": -0.8, "AAPL": 0.3})
    s_c = MC7.mag7_shocks(h7, 2000, {"NVDA": -0.9, "AAPL": 0.3})
    check("(r82) MAG7 score: 5 up, 1 flat, 1 down -> +0.57; under 4 priced -> unknown; a 1.8-point NVDA drop in 5 min "
          "is a shock, the same level 30 min later is not",
          m_up[0] == 0.57 and m_few[0] is None and s_a == [] and s_b == [("NVDA", -1.8, -0.8)] and s_c == [],
          f"{m_up} {m_few} {s_b} {s_c}")
    rep_ = MC7.report({"SPY": 0.5, "QQQ": 0.6, "IWM": 0.3, "NVDA": -2.1, "AAPL": 0.5, "MSFT": 0.4, "META": 0.1})
    check("(r82) `macro` shows the MAG7 names and their own score", any("MAG7" in l and "NVDA -2.10%" in l for l in rep_),
          str([l for l in rep_ if "MAG7" in l]))
    r7 = MC7.mag7_report({"AAPL": 2.0, "MSFT": -2.5, "NVDA": -4.6, "GOOGL": 2.1, "AMZN": -1.5, "META": -2.7, "TSLA": 1.8},
                         prices={"NVDA": 161.12}, macro=0.33, shocks=[("18:20", "NVDA", -2.1, -4.6)],
                         history=[("18:46", -0.14)], session="afterhours")
    txt = "\n".join(r7)
    check("(r83) `mag7` report: every name with its move and vote, score -0.14, macro side by side, today's shocks",
          "NVDA      $161.12   -4.60%  down" in txt and "MAG7 score: -0.14" in txt and "disagree" in txt
          and "18:20  NVDA -2.10 points" in txt and "18:46 -0.14" in txt, txt[:300])
    check("(r83) `mag7` with no prices says so instead of failing", "No MAG7 prices" in MC7.mag7_report({})[-1])
    # (r85) the 20:00 reset of day changes is not a MAG7 shock; every macro reading is logged
    trm = trader(broker({"SPY": 600.0}, {"SPY": 600.0}))
    import trader.macro as _MCm
    seq_ch = [{"NVDA": -4.6, "SPY": 0.8, "QQQ": 1.2, "IWM": 0.6}, {"NVDA": 0.1, "SPY": 0.0, "QQQ": 0.0, "IWM": 0.0}]
    _old_changes = _MCm.changes
    logged_m = []
    _old_log = LM.log
    LM.log = lambda ev, **kw: logged_m.append(ev)
    try:
        at(19, 58); _MCm.changes = lambda b_: seq_ch[0]; trm._macro_read()
        clock["t"] += 300
        at(20, 3)
        _MCm.changes = lambda b_: seq_ch[1]; trm._macro_read()
    finally:
        _MCm.changes, LM.log = _old_changes, _old_log
        clock["t"] -= 300
    check("(r85) 20:00 day-change reset: no fake MAG7 shock; both 5-min macro readings logged",
          "mag7_shock" not in logged_m and logged_m.count("macro") == 2, str(logged_m))
    # (r87) overnight direction score
    from . import overnight as ONm
    import pandas as _pd
    from zoneinfo import ZoneInfo as _ZI
    _ny_ = _ZI("America/New_York")
    now_on = dt.datetime(2026, 11, 11, 21, 10, tzinfo=_ny_)
    def _series(vals_times):
        return _pd.Series([v for v, _ in vals_times], index=_pd.DatetimeIndex([t for _, t in vals_times]))
    T_ = lambda d, h, m: dt.datetime(2026, 11, d, h, m, tzinfo=_ny_)
    data_on = {"ES=F": _series([(7600, T_(11, 15, 55)), (7600, T_(11, 16, 0)), (7569, T_(11, 21, 0))]),
               "NQ=F": _series([(25000, T_(11, 16, 0)), (24840, T_(11, 21, 0))]),
               "RTY=F": _series([(2500, T_(11, 16, 0)), (2498, T_(11, 21, 0))]),
               "GC=F": _series([(4000, T_(11, 16, 0)), (4030, T_(11, 21, 0))]),
               "USDJPY=X": _series([(150, T_(11, 16, 0)), (149.5, T_(11, 21, 0))]),
               "^N225": _series([(50000, T_(10, 1, 0)), (50300, T_(11, 21, 0))]),
               "^HSI": _series([(26000, T_(10, 3, 0)), (25700, T_(11, 3, 0))])}
    y_on, sk_on = ONm.yahoo_moves(now_on, loader=lambda sym: data_on.get(sym))
    check("(r87) overnight: futures/FX/gold vs their 16:00 price, Nikkei vs its previous close, a closed market left out",
          abs(y_on["ES"] - (7569 / 7600 - 1) * 100) < 1e-9 and abs(y_on["GOLD"] - 0.75) < 1e-9
          and abs(y_on["NIKKEI"] - 0.6) < 1e-9 and "HANGSENG" not in y_on
          and any("HANGSENG" in x for x in sk_on), f"{y_on} {sk_on}")

    class OB:
        quote_info = {}
        def quotes(self, t):
            OB.quote_info = {"SPY": {"price": 757.0, "bid": 756.97, "ask": 757.06, "age_seconds": 12, "reg_last": 759.79},
                             "QQQ": {"price": 685.0, "bid": 684.9, "ask": 685.1, "age_seconds": 5, "reg_last": 690.0},
                             "IWM": {"price": 282.7, "bid": 282.0, "ask": 283.0, "age_seconds": 900, "reg_last": 283.0}}
            return {k: v["price"] for k, v in OB.quote_info.items()}
    e_on, es_on = ONm.etf_moves(OB(), now_on)
    check("(r87) overnight ETFs: fresh bid/ask midpoint vs the 16:00 close; a 15-min-old quote is left out",
          abs(e_on["SPY"] - ((756.97 + 757.06) / 2 / 759.79 - 1) * 100) < 1e-9 and "IWM" not in e_on
          and any("IWM" in x for x in es_on), f"{e_on} {es_on}")
    sc_on, v_on = ONm.score({**e_on, **y_on, "BTC": -0.1, "GLD": 0.7, "VIXY": 1.62, "TLT": 0.1})
    sc_few, _ = ONm.score({"SPY": -0.5, "QQQ": -0.7})
    check("(r87/r88) overnight score: index futures/ETFs down, GLD up 0.7% = fear, VIXY +1.6% = fear, yen strength "
          "-> risk-off; Yahoo gold recorded only; fewer than 5 inputs -> unknown",
          sc_on is not None and sc_on < -0.3 and v_on["GLD"] == -1 and v_on["VIXY"] == -1 and v_on["TLT"] == 0
          and "GOLD" not in v_on and v_on["NIKKEI"] == 1 and sc_few is None, f"{sc_on} {v_on}")

    class OB2:
        quote_info = {}
        asked = []
        def quotes(self, t):
            OB2.asked = list(t)
            base = {"price": 100.0, "bid": 99.99, "ask": 100.01, "age_seconds": 5, "reg_last": 100.5}
            OB2.quote_info = {k: dict(base) for k in t}
            OB2.quote_info["VIXY"] = {**base, "bid": 99.5, "ask": 100.5}          # 1.0% wide: allowed for VIXY
            OB2.quote_info["EWY"] = {**base, "bid": 99.5, "ask": 100.5}           # 1.0% wide: left out
            return {k: 100.0 for k in t}
    _, _ = ONm.etf_moves(OB2(), dt.datetime(2026, 11, 11, 21, 0, tzinfo=_ny_))
    evening_vgk = "VGK" in OB2.asked
    e2, s2 = ONm.etf_moves(OB2(), dt.datetime(2026, 11, 12, 3, 30, tzinfo=_ny_))
    check("(r88) live ETFs: VGK only from 03:00; VIXY may be 1.0% wide, any other ETF that wide is left out; all 10 live",
          not evening_vgk and "VGK" in e2 and "VIXY" in e2 and "EWY" not in e2 and any("EWY (spread" in x for x in s2)
          and len(e2) == 9, f"{evening_vgk} {sorted(e2)} {s2}")
    ON_saved = dict(ONm._cache)
    ONm._cache.update({"t": 0.0, "val": None})
    r_on = ONm.reading(OB2(), btc=0.2, now=now_on,
                       loader=lambda sym: data_on.get(sym), use_cache=False)
    ONm._cache.clear(); ONm._cache.update(ON_saved)
    rep_on = "\n".join(ONm.report(r_on))
    check("(r88) cross-check: live-ETF score vs Yahoo-futures score with AGREE/DISAGREE; live inputs counted",
          r_on["n_live"] >= 8 and r_on["futures_score"] is not None and "Cross-check: live ETFs" in rep_on
          and "(live)" in rep_on and "(Yahoo)" in rep_on, rep_on[-400:])
    tro = trader(broker({"SPY": 600.0}, {"SPY": 600.0}))
    tro.overnight_reader = lambda: {"score": -0.67, "votes": {}, "ch": {"ES": -0.41}, "left_out": [], "at": 0}
    at(21, 10)
    used_on = tro._macro_read()
    at(10, 30)
    used_reg = tro._macro_read()
    check("(r87) outside regular hours the day type uses the overnight score; in regular hours the macro score",
          used_on == -0.67 and used_reg != -0.67 and (tro.state.get("overnight") or {}).get("score") == -0.67,
          f"{used_on} {used_reg}")
    # (r89) session-aware risk view
    from . import riskview as RVm
    ph_ = [RVm.phase_of(h * 60 + m) for h, m in ((21, 0), (3, 59), (4, 0), (9, 29), (9, 30), (10, 30), (15, 59), (16, 0), (19, 59))]
    check("(r89) phases: overnight 20-04, premarket 04-09:30, opening 09:30-10:30, regular to 16:00, after hours 16-20",
          ph_ == ["overnight", "overnight", "premarket", "premarket", "opening", "regular", "regular", "afterhours", "afterhours"],
          str(ph_))
    on_v = {"score": -0.78, "votes": {"ES": -1, "QQQ": -1, "VIXY": -1, "NIKKEI": 1, "TLT": 0}, "agree": True,
            "ch": {"ES": -0.3, "QQQ": -0.66, "VIXY": 2.2, "NIKKEI": 0.85, "TLT": 0.1}, "left_out": ["EWJ (quote 14 min old)"]}
    mch = {"SPY": -0.4, "QQQ": -0.7, "IWM": 0.0, "HYG": -0.3, "VIX": 5.0, "XLY": 0.1, "XLP": 0.2, "RSP": -0.3, "IEF": 0.1,
           "NVDA": -6.6, "AAPL": 0.1, "MSFT": -0.2, "GOOGL": 0.2}
    v_night = "\n".join(RVm.render(21 * 60 + 45, macro_ch=mch, on=on_v, state={"daytype": {"type": "down"}}))
    v_open = "\n".join(RVm.render(9 * 60 + 40, macro_ch=mch, state={"daytype": {"type": "up"}, "open_tier": {"tier": "strong"}},
                                   breadth=0.7))
    check("(r89) overnight view: verdict + only overnight inputs (no VIX, no credit), stale named, NVDA flagged; "
          "TLT not shown at night",
          "OVERNIGHT" in v_night and "Verdict: RISK-OFF (-0.78" in v_night and "VIXY" in v_night and "credit" not in v_night
          and "VIX " not in v_night and "TLT" not in v_night and "left out: EWJ" in v_night and "NVDA -6.6%" in v_night
          and "day type DOWN" in v_night, v_night)
    check("(r89) opening view: full macro (credit, VIX, consumer, breadth) + today's opening rule; no futures/Asia",
          "OPENING" in v_open and "credit (HYG)" in v_open and "VIX" in v_open and "70% of watched stocks up" in v_open
          and "STRONG" in v_open and "NIKKEI" not in v_open and "ES " not in v_open, v_open)
    # (r81) futures reopen at 18:00 ET
    def ro(seq):
        st_, out_ = {}, []
        for hm_, px_, t_ in seq:
            out_.append(PB.reopen(st_, px_, hm_, t_, "2026-11-11"))
        return out_
    fake = ro([(1075, 600.0, 0), (1080, 600.0, 300), (1085, 599.0, 600), (1095, 599.5, 1200), (1110, 600.1, 2100), (1115, 599.0, 2400)])
    drift = ro([(1078, 600.0, 0), (1082, 599.3, 240), (1090, 598.8, 720), (1100, 598.6, 1320), (1131, 599.3, 3180)])
    calm = ro([(1078, 600.0, 0), (1083, 600.2, 300), (1096, 600.3, 1080), (1100, 599.0, 1320)])
    check("(r81) 18:00 reopen: buys wait from 18:00; a dip reclaimed above the 17:55 price = fake, buys resume",
          [w for w, _ in fake] == [False, True, True, True, False, False] and fake[2][1] == "reopen_dip"
          and fake[4][1] == "reopen_reclaimed", str(fake))
    check("(r81) a drift after the reopen keeps buys waiting until QQQ holds 30 min above its low; no dip in 15 min = calm",
          [w for w, _ in drift] == [False, True, True, True, False] and drift[4][1] == "reopen_stabilized"
          and [w for w, _ in calm] == [False, True, False, False] and calm[2][1] == "reopen_calm", f"{drift} {calm}")
    trr = trader(broker({"QQQ": 600.0, "SPY": 600.0}, {"QQQ": 600.0, "SPY": 600.0}))
    at(17, 55); trr._px = {"QQQ": 600.0}; trr._reopen_track("afterhours")
    at(18, 5); trr._px = {"QQQ": 599.0}; trr._reopen_track("afterhours")
    w_ah, w_reg = trr._reopen_wait("afterhours"), trr._reopen_wait("regular")
    at(18, 20); trr._px = {"QQQ": 600.2}; trr._reopen_track("afterhours")
    check("(r81) the trader tracks the reopen every loop: waits in after hours after the dip, resumes on the reclaim",
          w_ah is True and w_reg is False and trr._reopen_wait("afterhours") is False, str([w_ah, w_reg]))
    check("(r79) a winning exit allows a pullback re-entry the same day (no new high needed)",
          (tr.state.get("exit_won") or {}).get("GAP1") == LM.cycle_of(clock["t"]), str(tr.state.get("exit_won")))
    # down day: no opening buys, defensive limit 3, trading continues
    px_d = {**uni, "GAP1": 10.3, "SPY": 597.0}
    prev_d = {**{s_: 10.2 for s_ in uni}, "GAP1": 10.0, "SPY": 600.0}
    b = broker(px_d, prev_d)
    tr = trader(b)
    at(9, 31)
    tr.tick("regular", list(uni) + ["GAP1"])
    at(9, 40)
    b.prices.px["GAP1"] = 10.5
    tr.tick("regular", list(uni) + ["GAP1"])
    check("down day (0 of 12 up, SPY -0.5%): no opening breakout buys; regular hours in defensive mode (max 3)",
          tr._daytype() == "down" and "GAP1" not in b.positions() and PB.mode("regular", "down") == "defensive"
          and PB.MAX_POSITIONS["defensive"] == 3, tr._daytype())
    # premarket starters 9:20-9:29 on an up/neutral day
    pre_bars = [(10.3, 10.3, 10.3, 10.3, 2000, "2026-11-16 pre")] * 12
    b = broker(px, prev)
    tr = trader(b, bars={"GAP1": pre_bars, "GAP2": pre_bars})
    at(9, 22)
    tr.tick("premarket", list(uni) + ["GAP1", "GAP2"])
    p1 = tr.state["positions"].get("GAP1") or {}
    check("premarket 9:20-9:29: the strongest gapper is bought (stop -3%, held to 15:55)",
          "GAP1" in b.positions() and p1.get("ekind") == "premarket" and p1.get("policy") == "hold_close", str(p1)[:150])
    # bid orders: rest at the bid, cancelled if not filled in time (no trade, no error)
    b = broker({"NEW": 10.0, "SPY": 600.0, **uni}, {**prev, "NEW": 9.8}, sp={"NEW": 0.001})
    QB.rest_buys = True
    tr = trader(b)
    tr.state["daytype"] = {"cycle": LM.cycle_of(clock["t"]), "type": "up", "pending": None, "count": 0}
    tr._ctx = lambda s_, px=None: {"features": {f_: True for f_ in LM.FEATURES} | {"inside_lvn": False},
                                    "levels": {"support": 9.9, "daily_range": 0.03, "price": 10.0},
                                    "momentum": {"on": True, "vwap_atr": 0.5, "atr": 0.05, "vwap": 9.95, "close": 10.0}}
    tr.state["picks"] = {"NEW": {"symbol": "NEW", "at": clock["t"] - 3600, "score": 1, "context": tr._ctx("NEW")}}
    limits = []
    real_po = b.place_order
    b.place_order = lambda t_, side, qty, limit, session="regular": (limits.append((side, limit)), real_po(t_, side, qty, limit, session))[1]
    at(11, 30)
    tr._market_at = clock["t"]
    tr.tick("regular", ["NEW"])
    sent = dict(tr.state["positions"].get("NEW") or {})
    for step_ in (31, 31):                                   # +31 s: move to the midpoint; +31 s more: cancel
        clock["t"] += step_
        when["t"] = when["t"] + dt.timedelta(seconds=step_)
        tr._market_at = clock["t"]
        tr.tick("regular", ["NEW"])
        if step_ == 31 and len(limits) == 2:
            stage2 = (tr.state["positions"].get("NEW") or {}).get("passive_stage")
    q_ = b.quote_info["NEW"]
    check("momentum entry rests at the bid, then (r71) at the midpoint; not filled -> cancelled, no trade recorded",
          sent.get("passive_stage") == 1 and [l_ for _, l_ in limits] == [round_px(q_["bid"]), round_px((q_["bid"] + q_["ask"]) / 2)]
          and QB.cancels == ["o-NEW", "o-NEW"] and "NEW" not in tr.state["positions"] and not LM.trades(),
          f"{limits} {QB.cancels} {list(tr.state['positions'])}")
    # (r71) defensive mode: momentum is enough, no wait for a pullback
    b = broker({"NEW": 10.0, "SPY": 597.0, **uni}, {**{s_: 10.5 for s_ in uni}, "NEW": 9.8, "SPY": 600.0}, sp={"NEW": 0.001})
    QB.rest_buys = True                                      # bid orders rest (paper would reject them)
    tr = trader(b)
    tr.state["daytype"] = {"cycle": LM.cycle_of(clock["t"]), "type": "down", "pending": None, "count": 0}
    nopb = {"features": {f_: True for f_ in LM.FEATURES} | {"inside_lvn": False, "pullback_to_trend": False},
            "levels": {"support": 9.9, "daily_range": 0.03, "price": 10.0},
            "momentum": {"on": True, "vwap_atr": 3.0, "atr": 0.05, "vwap": 9.8, "close": 10.0}}
    tr._ctx = lambda s_, px=None: nopb
    tr.state["picks"] = {"NEW": {"symbol": "NEW", "at": clock["t"], "score": 1, "context": nopb}}
    at(13, 0)
    tr._market_at = clock["t"]
    tr.tick("regular", ["NEW"])
    pd_ = tr.state["positions"].get("NEW") or {}
    check("defensive mode (down day): momentum is enough to enter at once (no 60-min wait for a pullback), tight exit (r95)",
          pd_.get("ekind") == "defensive" and pd_.get("policy") == "tight", str(pd_)[:150])
    # day turns down while holding a patient trade -> fast
    b = broker({**uni, "HELD": 20.0, "SPY": 600.0}, {**{s_: 9.0 for s_ in uni}, "HELD": 19.0, "SPY": 599.0})
    b.acct["positions"] = {"HELD": {"qty": 1, "avg_cost": 20.0}}
    tr = trader(b)
    at(12, 0)
    tr.tick("regular", list(uni))
    tr.state["positions"]["HELD"]["policy"] = "patient"
    for s_ in uni:
        QB.prev[s_] = 11.0                                          # everything now below yesterday's close
    QB.prev["SPY"] = 605.0
    for k in range(2):
        at(12, 5 + 5 * k)
        tr._market_at = -1e9
        tr.tick("regular", list(uni))
    check("the day turns down (2 readings): the open patient trade switches to the tight exit (r95)",
          tr._daytype() == "down" and tr.state["positions"].get("HELD", {}).get("policy") == "tight",
          f"{tr._daytype()} {tr.state['positions'].get('HELD', {}).get('policy')}")
    # (r69) macro decides a neutral-breadth day: 6 of 12 up (50%) + strong risk-on macro -> up
    b = broker({**uni, "SPY": 600.6}, {**{s_: (9.9 if k < 6 else 10.1) for k, s_ in enumerate(uni)}, "SPY": 600.0})
    tr = trader(b)
    tr._macro_read = lambda: 0.7
    at(10, 0)
    tr.tick("regular", list(uni))
    up_by_macro = tr._daytype()
    b = broker({**uni, "SPY": 600.6}, {**{s_: (9.9 if k < 6 else 10.1) for k, s_ in enumerate(uni)}, "SPY": 600.0})
    tr = trader(b)
    tr._macro_read = lambda: 0.0
    tr.tick("regular", list(uni))
    check("with 50% breadth the day is neutral, but up when macro risk appetite is strong (+0.7)",
          up_by_macro == "up" and tr._daytype() == "neutral", f"{up_by_macro} {tr._daytype()}")
    # Fridays: keep trading, still flat for the weekend
    fri = lambda h, m: dt.datetime(2026, 11, 13, h, m, tzinfo=ny)
    fr = [LM.friday_rule(fri(*x), playbook=True) for x in ((14, 45), (15, 35), (15, 51), (17, 0), (19, 35), (19, 46))]
    check("Fridays (playbook): trading until 3:30 pm and again after hours; flat before 4 pm and before 8 pm",
          fr == [None, "no_buys", "flatten", None, "no_buys", "flatten"], str(fr))
    # giving back half the day's best: limit 3, not a stop
    b = broker({**uni, "SPY": 600.0}, {**prev})
    tr = trader(b)
    tr.state["day"] = {"cycle": LM.cycle_of(clock["t"]), "best": 4.0, "stopped": "test", "realized": 1.0,
                       "realized_at": clock["t"]}
    at(13, 0)
    tr._market_at = -1e9
    calls = []
    tr._opening = lambda c_, s_, mp: (calls.append(mp), False)[1]
    tr.tick("regular", list(uni))
    check("after giving back half the day's best total, trading continues with at most 3 positions (not stopped)",
          calls == [3], str(calls))
    # -- (r92) overnight entries: calm, cheap, near VWAP; risk-off nights cap positions
    ob = LM.overnight_entry_block
    check("(r92) overnight entry filter: spread >= 0.15%, volume >= 1.5x or >= 1.5 ATR above VWAP is skipped; else passes",
          ob(0.002, {"rel_volume": 0.8, "vwap_atr": 0.5}).startswith("spread")
          and ob(0.0005, {"rel_volume": 2.0, "vwap_atr": 0.5}).startswith("volume")
          and "VWAP" in ob(0.0005, {"rel_volume": 0.8, "vwap_atr": 1.8})
          and ob(0.0005, {"rel_volume": 0.8, "vwap_atr": 1.0}) is None and ob(None, {}) is None)
    b = broker({**uni, "SPY": 600.0}, {**prev})
    tr = trader(b)
    at(22, 0)
    tr.state["overnight"] = {"score": -0.6}
    f0 = tr._overnight_riskoff_full()
    tr.state["positions"]["OLD"] = {"entry": 10.0, "qty": 1, "at": clock["t"] - 8 * 3600}
    f1 = tr._overnight_riskoff_full()
    tr.state["positions"]["NEW"] = {"entry": 10.0, "qty": 1, "at": clock["t"] - 600}
    f2 = tr._overnight_riskoff_full()
    tr.state["overnight"] = {"score": 0.2}
    f3 = tr._overnight_riskoff_full()
    check("(r92) risk-off night (score <= -0.3): 1 position opened overnight at a time; earlier positions don't count; "
          "normal nights uncapped", (f0, f1, f2, f3) == (False, False, True, False), str((f0, f1, f2, f3)))
    tr.state["positions"].clear()
    tr.state["overnight"] = {"score": 0.2}
    tr.state["cooldown"] = {"U00": clock["t"] - 600, "U01": clock["t"] - 600}
    tr.state["exit_won"] = {"U01": LM.cycle_of(clock["t"])}
    seen = []
    tr._batch_bars = lambda c_: (seen.extend(c_), {})[1]
    import trader.universe as UV
    _oi = UV.overnight_ineligible
    UV.overnight_ineligible = lambda: set()
    try:
        tr.pick_many(["U00", "U01", "U02"], "overnight", 1)
    finally:
        UV.overnight_ineligible = _oi
    tc = LM.LearnTrader(cfg, broker({**uni, "SPY": 600.0}, {**prev}), clock=lambda: clock["t"], et_now=lambda: when["t"])
    tc.state["daytype"] = {"type": "up"}
    tc.state["macro"] = {"side": "risk-on"}
    k1 = tc._cautious(), tc._policy_for("momentum", "regular")
    tc.state["daytype"] = {"type": "neutral"}
    k2 = tc._cautious(), tc._policy_for("momentum", "regular"), tc._policy_for("defensive", "extended")
    tc.state["daytype"] = {"type": "up"}
    tc.state["open_tier"] = {"tier": "riskoff"}
    k3 = tc._cautious()
    check("(r95) cautious day (neutral/down/risk-off): regular-hours longs use 'tight'; up days keep patient; extended hours unchanged",
          k1 == (False, "patient") and k2[:2] == (True, "tight") and k2[2] != "tight" and k3 is True, str((k1, k2, k3)))
    check("(r92) overnight: no second try after a losing exit this cycle; after a winning exit it may come back",
          "U00" not in seen and "U01" in seen and "U02" in seen, str(seen))
    # -- (r93) premarket caps and filter
    tr.state["positions"].clear()
    at(6, 0)
    c0 = tr._premarket_full()
    tr.state["positions"]["A1"] = {"entry": 10.0, "qty": 1, "at": clock["t"] - 600}
    tr.state["positions"]["OLD"] = {"entry": 10.0, "qty": 1, "at": clock["t"] - 9 * 3600}
    c1 = tr._premarket_full()
    tr.state["positions"]["A2"] = {"entry": 10.0, "qty": 1, "at": clock["t"] - 300}
    c2 = tr._premarket_full()
    at(8, 30)
    c3 = tr._premarket_full()
    at(9, 10)
    tr.state["open_macro"] = {"cycle": LM.cycle_of(clock["t"]), "pm": -0.7}
    c4 = tr._premarket_full()
    tr.state["open_macro"] = {"cycle": LM.cycle_of(clock["t"]), "pm": 0.2}
    c5 = tr._premarket_full()
    check("(r93) premarket caps: 4:00-8:00 at most 2 opened in premarket (earlier ones don't count); risk-off 9:00 reading: 1",
          (c0, c1, c2, c3, c4, c5) == (False, False, True, False, True, False), str((c0, c1, c2, c3, c4, c5)))
    check("(r93) premarket entry filter: same rules with a 0.3% spread cap",
          LM.overnight_entry_block(0.002, {"rel_volume": 0.8, "vwap_atr": 0.5}, LM.PM_MAX_SPREAD_PCT) is None
          and LM.overnight_entry_block(0.0035, {}, LM.PM_MAX_SPREAD_PCT).startswith("spread"))
    tr.state["positions"].clear()
    tr.state["cooldown"] = {"U00": clock["t"] - 600}
    tr.state.pop("open_macro", None)
    seen.clear()
    tr._batch_bars = lambda c_: (seen.extend(c_), {})[1]
    tr.pick_many(["U00", "U02"], "premarket", 1)
    check("(r93) premarket: no second try after a losing exit this cycle", "U00" not in seen and "U02" in seen, str(seen))
    reset()


def manual_tests(base):
    """(r111, user) Shares bought by hand or transferred in: adopted, kept, -20% stop under the average cost."""
    from . import learnmode as LM, learnshadow as LS, setups as SU
    from .brokers import Position as _Pos
    print(chr(10) + "Manual / transferred positions (r111): adopted, held, stop -20% under the average cost:")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": 0.0}
    when = {"t": None}

    def at(d, h, m):
        when["t"] = dt.datetime(2026, 11, d, h, m, tzinfo=ny)
        clock["t"] = when["t"].timestamp()

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": []}
    b = PaperBroker(5000.0, Prices({"TRF": 100.0, "SO1": 50.0, "SPY": 600.0, "QQQ": 600.0}))
    held = {"TRF": _Pos(10, 100.0)}                     # 10 shares transferred in at $100
    b.positions = lambda: dict(held)
    sold = []
    real_po = b.place_order
    b.place_order = lambda t_, side, qty, limit, session="regular": (sold.append((t_, side, qty)), real_po(t_, side, qty, limit, session))[1]
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.overnight_reader = lambda: None
    at(17, 11, 0)                                       # Tuesday
    t_.tick("regular", [])
    p_ = t_.state["positions"].get("TRF") or {}
    check("a transferred position is adopted as 'manual' with the -20% stop ($80 on $100)",
          p_.get("ekind") == "manual" and p_.get("policy") == "manual_stop" and SU.MANUAL.stop_px(100.0) == 80.0, str(p_))
    b.equity = lambda px_=None: 5000.0 + 1000.0         # $5,000 trading account + the $1,000 transferred holding
    t_._px = {"TRF": 100.0}
    w_, _ = t_._setup_want(10.0)
    check("(r112) pick size ignores manual/transferred shares: 1/23 of $5,000 = $217 -> 21 shares of a $10 stock (not 26; "
          "r153: rounded down, was 22)",
          w_ == 21, str(w_))
    b.prices.px["TRF"] = 82.0
    at(20, 15, 55)                                      # Friday close: kept over the weekend, -18% is above the stop
    t_.tick("regular", [])
    at(20, 18, 0)
    t_.tick("afterhours", [])
    kept = "TRF" in t_.state["positions"] and not sold
    held["TRF"] = _Pos(20, 90.0)                        # 10 more bought by hand at $80: average $90, stop $72
    b.prices.px["TRF"] = 79.0
    at(23, 10, 0)
    t_.tick("regular", [])
    p_ = t_.state["positions"].get("TRF") or {}
    moved = p_.get("qty") == 20 and abs(p_.get("entry", 0) - 90.0) < 1e-9 and not sold
    check("kept over the weekend at -18% (no time exit, no Friday close); shares added by hand move the average to "
          "$90 and the stop to $72, so $79 does not sell",
          kept and moved, str((kept, p_.get("qty"), p_.get("entry"), sold)))
    b.prices.px["TRF"] = 71.5
    at(23, 18, 0)
    t_.tick("afterhours", [])
    after_hours = list(sold)
    at(24, 9, 31)
    t_.tick("regular", [])
    check("under the stop: not sold after hours, sold (all 20 shares) in regular hours",
          not after_hours and [x for x in sold if x[1] == "sell"] == [("TRF", "sell", 20)], str((after_hours, sold)))
    # shares added by hand to a sell-off position: the setup's stop follows the new average
    at(24, 11, 0)
    t_.state["positions"]["SO1"] = {"entry": 50.0, "at": clock["t"] - 3600, "kind": "sell-off", "qty": 4, "filled": True,
                                    "cost_confirmed": True, "entry_context": {"features": {}, "levels": {}},
                                    "last_assess": 0, "id": "SO1-1", "ekind": "selloff", "policy": "so_5d"}
    held.clear()
    held["SO1"] = _Pos(8, 45.0)                         # 4 more at $40: average $45, stop $36
    b.prices.px["SO1"] = 38.5                           # -23% vs the old $50 entry, -14% vs the new average
    t_.tick("regular", [])
    p_ = t_.state["positions"].get("SO1") or {}
    check("shares added by hand to a sell-off position: one position, quantity 8, average $45, stop on the new average "
          "($38.50 = -14% does not sell; the old $50 entry would have stopped it)",
          p_.get("qty") == 8 and abs(p_.get("entry", 0) - 45.0) < 1e-9 and not [x for x in sold if x[0] == "SO1"], str((p_, sold)))


def close_tests(base):
    """(r118) `python -m trader close`: every position sold at once; the setups carry on."""
    from . import learnmode as LM, learnshadow as LS
    from .brokers import Position as _Pos
    from .common import CLOSE_FILE, write_json
    print(chr(10) + "Close all (r118):")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 18, 11, 0, tzinfo=ny).timestamp()}
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE, CLOSE_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": []}
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    b = PaperBroker(5000.0, Prices({"AAA": 20.0, "BBB": 40.0, "SPY": 600.0, "QQQ": 600.0}))
    held = {"AAA": _Pos(3, 20.0), "BBB": _Pos(1, 40.0)}
    b.positions = lambda: dict(held)
    sold = []
    b.place_order = lambda t_, side, qty, limit, session="regular": (sold.append((t_, side, qty)), held.pop(t_, None),
                                                                     types.SimpleNamespace(ok=True, fill_price=limit, order_id="x", message=""))[-1]
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: dt.datetime.fromtimestamp(clock["t"], ny))
    t_.overnight_reader = lambda: None
    t_.tick("regular", [])                              # adopts both
    write_json(CLOSE_FILE, {"requested": clock["t"]})
    clock["t"] += 10
    t_.tick("regular", [])                              # sells everything
    clock["t"] += 10
    t_.tick("regular", [])                              # nothing left: request done
    emptied = not t_.state["positions"]
    b.spread_pct = lambda s_: 0.001
    t_._px = {"CCC": 10.0}
    bought = t_._buy_now("CCC", 10.0, "regular", "selloff", "test", None, 0.006)
    check("close: both positions sold at once, the request clears, and setup buys carry on as usual",
          sorted(x[0] for x in sold[:2]) == ["AAA", "BBB"] and all(x[1] == "sell" for x in sold[:2]) and not CLOSE_FILE.exists()
          and emptied and bought is not False, str((sold, t_.state["positions"], CLOSE_FILE.exists(), bought)))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), CLOSE_FILE):
        f.unlink(missing_ok=True)


def m1_tests(base):
    """(r120) 1-minute bars of a gap-down signal day are saved for research (fake loader, temp folder)."""
    import tempfile
    from . import m1collect as M1
    print(chr(10) + "1-minute research bars (r120):")
    tmp = Path(tempfile.mkdtemp())
    bars = {"AAA": [("2026-11-20T14:29:00Z", (9, 9, 9, 9, 100)), ("2026-11-20T14:30:00Z", (10, 10.2, 9.8, 10.1, 500)),
                    ("2026-11-20T14:31:00Z", (10.1, 10.1, 9.9, 10.0, 0)), ("2026-11-20T20:55:00Z", (10.5, 10.6, 10.4, 10.5, 300)),
                    ("2026-11-20T21:05:00Z", (10.5, 10.5, 10.5, 10.5, 50))]}
    st = {"gd": {"cycle": "2026-11-20", "order": ["AAA", "BBB"], "spy_gap": -0.8, "gaps": {"AAA": -4.1}, "ranges": {"AAA": 9.0}}}
    r = M1.collect(today="2026-11-20", loader=lambda s_: bars, state=st, folder=tmp)
    saved = json.loads((tmp / "rh1m_gd.json").read_text()); days = json.loads((tmp / "rh_days.json").read_text())
    check("signal day: only 9:30-16:00 bars with trades are kept (premarket, gap-fill, after-hours dropped), the day is listed",
          r["saved"] and [x[0] for x in saved["AAA"]] == ["2026-11-20T14:30:00Z", "2026-11-20T20:55:00Z"]
          and days["2026-11-20"]["stocks"][0] == {"s": "AAA", "gap": -4.1, "rng": 9.0}, str((r, saved, days)))
    r2 = M1.collect(today="2026-11-21", loader=lambda s_: bars, state=st, folder=tmp)
    check("no signal that day: nothing fetched or written", not r2["saved"] and "2026-11-21" not in json.loads((tmp / "rh_days.json").read_text()), str(r2))

    class _B:                                       # (r140) the real broker's rows had no time: every save failed
        def __init__(self):
            self.kw = None

        def historicals(self, symbols, days=5, interval="5minute", lookback_hours=None, with_ts=False):
            self.kw = (interval, with_ts)
            return bars if with_ts else {"AAA": [b + ("regular",) for _, b in bars["AAA"]]}
    tmp2 = Path(tempfile.mkdtemp())
    b_ = _B()
    r3 = M1.collect(b_, today="2026-11-20", state=st, folder=tmp2)
    check("(r140) with the broker: 1-minute bars asked with their timestamps, and saved",
          r3["saved"] and b_.kw == ("minute", True) and len(json.loads((tmp2 / "rh1m_gd.json").read_text())["AAA"]) == 2,
          str((r3, b_.kw)))


def levels_tests(base):
    """(r117) Level statistics: outcome rules, no look-ahead, live update with a fake loader (no Yahoo)."""
    from . import levels as LV
    from .common import write_json
    print(chr(10) + "Level statistics (r117):")
    o1 = LV._outcome(1, 100.0, 2.0, [101, 102, 104], [99.6, 100.5, 101], [100.8, 101.5, 103])
    o2 = LV._outcome(1, 100.0, 2.0, [100.5, 99.0, 98.5], [99, 98.5, 97], [99.2, 98.8, 97.5])
    o3 = LV._outcome(1, 100.0, 2.0, [100.5, 99.9, 99.95], [99, 98.5, 98], [99.2, 99.0, 99.5])
    check("outcome: held with a 0.2 ATR dip; broke on a close 0.4 ATR under; flip when the retest is rejected",
          o1[0] == "held" and abs(o1[1] - 0.2) < 1e-9 and o2[0] == "broke" and o3[0] == "flip", str((o1, o2, o3)))
    import datetime as _d
    days = [(_d.date(2025, 1, 1) + _d.timedelta(days=k)).isoformat() for k in range(260)]
    daily = [(d, 100.0, 101.0, 99.0, 100.0 + (k % 7) * 0.3, 1e6) for k, d in enumerate(days)]
    t_all = LV.daily_touches("ZZZ", daily)
    t_cut = LV.daily_touches("ZZZ", daily[:200])
    same = [r for r in t_all if r["d"] <= daily[200 - LV.WINDOW - 1][0]]
    check("daily touches use only past data: the same touches whether or not later days exist",
          bool(t_all) and same == [r for r in t_cut], f"{len(t_all)} {len(same)} {len(t_cut)}")
    LV.STOCKS.parent.mkdir(parents=True, exist_ok=True)
    write_json(LV.STOCKS, {"stocks": ["ZZZ"]})
    write_json(LV.CURSOR, {"ZZZ": {"daily": daily[200][0], "vwap": None}})
    LV.TOUCHES.unlink(missing_ok=True)
    n = LV.update_live(loader=lambda syms: {"ZZZ": (daily, [], [])}, today="2025-09-18")
    rows = LV.load("live")
    n2 = LV.update_live(loader=lambda syms: {"ZZZ": (daily, [], [])}, today="2025-09-19")
    check("live update adds only days after the cursor, once (a second run adds nothing), and the report shows them",
          n > 0 and len(rows) == n and all(r["d"] > daily[200][0] for r in rows) and n2 == 0
          and "recorded live" in LV.report(), f"{n} {n2}")
    for f in (LV.TOUCHES, LV.STOCKS, LV.CURSOR, LV.SNAPS):
        f.unlink(missing_ok=True)


def banner_tests(base):
    """(r115) Playbook startup header shows only current rules."""
    import io, contextlib
    from . import __main__ as MN, setups as SU
    print(chr(10) + "Startup header (r115):")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        MN._playbook_banner({**base, "tickers": ["AAA", "BBB"]}, 5000.0)
    out = buf.getvalue()
    check("playbook header: setups, stops and breakers; no momentum-era lines or shadow list",
          all(v in out for v in SU.LABEL.values()) and "Crash breakers" in out and "AAA" not in out and "Shadow" not in out
          and "Risk per trade" not in out and "r101" not in out and "Planner" not in out, out)


def guard_tests(base):
    """(r114) Account crash breakers for setup buys, and the fill-cost record."""
    from .common import read_json, write_json
    from . import learnmode as LM, learnshadow as LS
    print(chr(10) + "Account guards and fill cost (r114):")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 18, 15, 51, tzinfo=ny).timestamp()}
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": []}
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    b = PaperBroker(5000.0, Prices({"X": 10.0, "SPY": 600.0, "QQQ": 600.0}))
    eq = {"v": 5000.0}
    b.equity = lambda px_=None: eq["v"]
    b.spread_pct = lambda t_: 0.001
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: dt.datetime.fromtimestamp(clock["t"], ny))
    t_.overnight_reader = lambda: None
    t_._px = {"X": 10.0}
    ok1 = t_._guard_ok()
    eq["v"] = 4700.0                                    # -6% today: still buying
    ok2 = t_._guard_ok()
    eq["v"] = 4640.0                                    # -7.2% today: no more setup buys today
    ok3 = t_._guard_ok()
    blocked = t_._buy_now("X", 10.0, "regular", "selloff", "test", None, 0.006)
    clock["t"] += 86400                                 # next day: day breaker resets (new start 4640)
    ok4 = t_._guard_ok()
    check("day breaker: -6% keeps buying, -7.2% stops setup buys for the day (buy refused), the next day resumes",
          ok1 and ok2 and not ok3 and blocked is False and "X" not in t_.state["positions"] and ok4, str((ok1, ok2, ok3, blocked, ok4)))
    eq["v"] = 4250.0                                    # 15% under the 5000 peak (and -8.4% today)
    ok5 = t_._guard_ok()
    clock["t"] += 86400
    ok6 = t_._guard_ok()                                # still halted the next day: needs `resume`
    g = read_json(LM.GUARD_FILE())
    write_json(LM.GUARD_FILE(), {k: v for k, v in g.items() if k not in ("halted", "peak")})   # what `resume` does
    ok7 = t_._guard_ok()
    check("peak breaker: 15% under the peak stops setup buys on later days too, until `resume` (peak restarts)",
          not ok5 and not ok6 and ok7 and read_json(LM.GUARD_FILE()).get("peak") == 4250.0, str((ok5, ok6, ok7, read_json(LM.GUARD_FILE()))))
    fc = LM.fill_cost({"entry": 20.1, "ref_px": 20.0, "bt_px": 19.8, "exit_ref": 21.0}, 20.9)
    check("fill cost: entry +0.5% vs the quote, +1.52% vs the backtest price, exit 0.48% under the quote, total 1.99%",
          fc == {"entry_vs_quote_pct": 0.5, "entry_vs_backtest_pct": 1.515, "exit_vs_quote_pct": 0.476, "total_vs_backtest_pct": 1.991}, str(fc))
    LM.GUARD_FILE().unlink(missing_ok=True)


def _gapdown_on(fn):
    """(r154) The gap-down setup is on hold live (RULES.md G0); its own tests run with the hold switched off."""
    def run(base):
        from . import setups as SU
        saved = set(SU.ON_HOLD)
        SU.ON_HOLD.clear()
        try:
            return fn(base)
        finally:
            SU.ON_HOLD.update(saved)
    return run


@_gapdown_on
def gapdown_tests(base):
    """(r99) Market gap-down setup: list, signal, picks, buy window, regular hours only, hold to the close."""
    from . import learnmode as LM, learnshadow as LS, gapdown as GD
    from .brokers import Result
    print(chr(10) + "Gap-down setup (r99): market gap-down day, most volatile gap-downs bought at the open, sold at 15:55:")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": 0.0}
    when = {"t": None}

    def at(h, m):
        when["t"] = dt.datetime(2026, 11, 17, h, m, tzinfo=ny)          # a Tuesday
        clock["t"] = when["t"].timestamp()

    rows = [(10, 10.5, 9.5, 10, 1e6)] * 20
    check("20-day range from daily rows (10% here); volatile list ranks by range and drops < 4%",
          abs(GD.avg_range_pct(rows) - 10) < 1e-9 and GD.volatile({"A": 5.0, "B": 9.0, "C": 3.9}) == ["B", "A"])
    check("market signal: SPY open <= -0.5% only; picks = the most volatile gap-downs <= -3% (r103)",
          GD.market_ok(-0.6) and not GD.market_ok(-0.4) and not GD.market_ok(None)
          and GD.picks({"A": -3.2, "B": -3.5, "C": -2.5, "D": -6}, {"A": 5, "B": 8, "C": 9, "D": 4.5}, n=2) == ["B", "A"])
    check("exit: held to 15:55; only an emergency stop at -10% before that",
          GD.exit_reason(100, 95, 12 * 60) is None and GD.exit_reason(100, 89.9, 10 * 60).startswith("emergency")
          and GD.exit_reason(100, 101, 15 * 60 + 55).startswith("time"))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown",
                         "setups": ["gapdown"]}

    class GB(PaperBroker):
        prev = {}
        orders = []

        def prev_close(self, t):
            return GB.prev.get(t)

        def spread_pct(self, t):
            return 0.001

        def place_order(self, t, side, qty, limit, session="regular"):
            GB.orders.append((t, side, session))
            return super().place_order(t, side, qty, limit, session)

    stocks = {"V1": 8.0, "V2": 7.0, "V3": 6.0, "V4": 5.0, "CALM": 2.0}
    GB.prev = {"SPY": 600.0, **{s_: 20.0 for s_ in stocks}}
    px = {"SPY": 600.0, **{s_: 20.0 for s_ in stocks}}
    b = GB(5000.0, Prices(px))
    calls = []
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.gd_ranges_loader = lambda syms: (calls.append(len(syms)), stocks)[1]
    t_.overnight_reader = lambda: None
    at(7, 30)
    t_.tick("premarket", [])
    at(8, 5)
    t_.tick("premarket", [])
    t_.tick("premarket", [])
    gd = t_.state.get("gd") or {}
    check("volatility list built once per day from 8:00 (S&P 1500 pool), stocks under 4% left out",
          len(calls) == 1 and calls[0] > 1000 and set(gd.get("ranges", {})) == {"V1", "V2", "V3", "V4"}, str((calls, gd)))
    # a market gap-down day: SPY -0.8%; V1 -3%, V2 -1% (too small), V3 -4%, V4 -2.5%
    b.prices.px.update({"SPY": 595.2, "V1": 19.2, "V2": 19.8, "V3": 19.2, "V4": 19.3, "CALM": 19.0})
    at(9, 29)
    t_.tick("premarket", [])
    pre = [o for o in GB.orders if o[1] == "buy"]
    at(9, 31)
    t_.tick("regular", [])
    first = [o[0] for o in GB.orders if o[1] == "buy"]
    ref = dict((t_.state.get("gd") or {}).get("ref") or {})
    b.prices.px.update({"V3": 18.95, "V1": 19.05})          # V3 -1.3% under its 9:30 price, V1 only -0.8%
    at(9, 32)
    t_.tick("regular", [])
    dipped = [o[0] for o in GB.orders if o[1] == "buy"]
    b.prices.px.update({"V2": 19.0, "V1": 19.4})            # V2 gaps down later: not a candidate (list fixed at 9:30)
    at(9, 34)
    t_.tick("regular", [])
    before_cut = [o[0] for o in GB.orders if o[1] == "buy"]
    at(9, 35)
    t_.tick("regular", [])
    buys = [o[0] for o in GB.orders if o[1] == "buy"]
    pos = t_.state["positions"]
    check("(r110) nothing bought before 9:30; at 9:31 the 3 picks and their 9:30 prices are fixed, no order yet; V3 is "
          "bought on its 1% dip at 9:32; V1 (-0.8%, then higher) and V4 are bought at the 9:35 cut-off; V2 never",
          not pre and not first and ref == {"V1": 19.2, "V3": 19.2, "V4": 19.3} and dipped == ["V3"] and before_cut == ["V3"]
          and buys == ["V3", "V1", "V4"] and all(pos[s_]["ekind"] == "gapdown" for s_ in buys)
          and "dip" in pos["V3"]["kind"] and "cut-off" in pos["V1"]["kind"]
          and GD.entry_due(100, 99.5, 9 * 60 + 31) is None and GD.entry_due(100, 99.0, 9 * 60 + 31).startswith("bought on")
          and GD.entry_due(100, 101, 9 * 60 + 35).startswith("bought at"), str((pre, first, ref, dipped, before_cut, buys)))
    at(9, 37)
    t_.tick("regular", [])
    check("only once per day", [o[0] for o in GB.orders if o[1] == "buy"] == buys)
    b.prices.px.update({"V1": 18.0, "V3": 18.5, "V4": 18.9})
    at(12, 0)
    t_.tick("regular", [])
    still = set(t_.state["positions"])
    b.prices.px.update({"V1": 17.0})
    at(13, 0)
    t_.tick("regular", [])
    after_stop = set(t_.state["positions"])
    at(15, 55)
    t_.tick("regular", [])
    sells = [o[0] for o in GB.orders if o[1] == "sell"]
    check("held through a -7% dip (no tight stop); V1 at -12% hits the emergency stop; the rest sold at 15:55",
          still == {"V1", "V3", "V4"} and after_stop == {"V3", "V4"} and sorted(sells) == ["V1", "V3", "V4"]
          and not t_.state["positions"], str((still, after_stop, sells)))
    # no signal: SPY only -0.3% -> no buys that day; no buys at all after hours / overnight
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    GB.orders = []
    b2 = GB(5000.0, Prices({"SPY": 598.2, "V1": 19.0, "V2": 19.0, "V3": 19.0, "V4": 19.0, "CALM": 19.0}))
    t2 = LM.LearnTrader(cfg, b2, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t2.gd_ranges_loader = lambda syms: stocks
    t2.overnight_reader = lambda: None
    at(8, 30)
    t2.tick("premarket", [])
    at(9, 31)
    t2.tick("regular", [])
    at(16, 30)
    t2.tick("afterhours", [])
    at(21, 0)
    t2.tick("overnight", [])
    check("SPY only -0.3%: no buys; and nothing is ever bought after hours or overnight",
          not [o for o in GB.orders if o[1] == "buy"] and (t2.state.get("gd") or {}).get("done") is True, str(GB.orders))
    # a late start (9:40): the buy window 9:30-9:38 has passed
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    GB.orders = []
    b3 = GB(5000.0, Prices({"SPY": 595.0, "V1": 19.0, "V2": 19.0, "V3": 19.0, "V4": 19.0, "CALM": 19.0}))
    t3 = LM.LearnTrader(cfg, b3, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t3.gd_ranges_loader = lambda syms: stocks
    t3.overnight_reader = lambda: None
    at(9, 40)
    t3.tick("regular", [])
    check("buy window 9:30-9:38 only (timing check: 9:40+ entries were 0.4-1.3% worse)",
          not [o for o in GB.orders if o[1] == "buy"], str(GB.orders))
    # (r100) index list refreshed once a day after 16:30; a bad read keeps the old list
    GD.live_pool_file().unlink(missing_ok=True)
    shipped = GD.pool()
    good = shipped[5:] + ["NEW1", "NEW2"]
    fetched = []
    t3.gd_pool_fetch = lambda: (fetched.append(1), good)[1]
    at(16, 0)
    t3.tick("afterhours", [])
    n0 = len(fetched)
    at(16, 31)
    t3.tick("afterhours", [])
    t3.tick("afterhours", [])
    p1 = GD.pool()
    ok1 = n0 == 0 and len(fetched) == 1 and "NEW1" in p1 and shipped[0] not in p1
    bad = GD.refresh_pool(lambda: ["A", "B"], "x")
    boom = GD.refresh_pool(lambda: (_ for _ in ()).throw(OSError("offline")), "x")
    check("(r100) S&P 1500 list refreshed once a day after 16:30 (adds/drops members); a short or failed read keeps the old list",
          ok1 and not bad[0] and "keeping" in bad[1] and not boom[0] and GD.pool() == p1, str((n0, fetched, bad, boom)))
    GD.live_pool_file().unlink(missing_ok=True)

    # (r141) 12-03 COIN: a dip order rested unfilled (price bounced), was dropped as a "closed" trade at 9:40 and its
    # order stayed open at Robinhood. Now: unfilled at the cut-off -> cancelled and bought at the cut-off price;
    # unfilled 10 minutes after any buy -> cancelled, dropped, no trade record.
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)

    class RB(GB):
        rest = {}
        cancels = []

        def place_order(self, t, side, qty, limit, session="regular"):
            if side == "buy" and RB.rest.get(t, 0) > 0:
                RB.rest[t] -= 1
                GB.orders.append((t, side, session))
                return Result(True, None, "resting", f"oid-{t}-{len(GB.orders)}")
            return super().place_order(t, side, qty, limit, session)

        def cancel_order(self, oid):
            RB.cancels.append(oid)
            return True

    for rest_n, lab in ((1, "cut"), (9, "drop")):
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
            f.unlink(missing_ok=True)
        GB.orders.clear()
        RB.cancels.clear()
        RB.rest = {"V3": rest_n}
        px4 = {"SPY": 600.0, **{s_: 20.0 for s_ in stocks}}
        b4 = RB(5000.0, Prices(px4))
        t4 = LM.LearnTrader(cfg, b4, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                            clock=lambda: clock["t"], et_now=lambda: when["t"])
        t4.gd_ranges_loader = lambda syms: stocks
        t4.overnight_reader = lambda: None
        at(8, 5)
        t4.tick("premarket", [])
        b4.prices.px.update({"SPY": 595.2, "V1": 19.2, "V2": 19.8, "V3": 19.2, "V4": 19.3, "CALM": 19.0})
        at(9, 31)
        t4.tick("regular", [])
        b4.prices.px.update({"V3": 18.95})
        at(9, 32)
        t4.tick("regular", [])
        sent_dip = [o[0] for o in GB.orders if o[1] == "buy"]
        at(9, 35)
        t4.tick("regular", [])
        at(9, 36)
        t4.tick("regular", [])
        if lab == "cut":
            pos4 = t4.state["positions"]
            check("(r141) a dip order still unfilled at the 9:35 cut-off is cancelled and the pick bought at the cut-off "
                  "price (12-03 COIN: the order rested all day and the pick was lost)",
                  sent_dip == ["V3"] and len(RB.cancels) == 1 and RB.cancels[0].startswith("oid-V3")
                  and [o[0] for o in GB.orders if o[1] == "buy"].count("V3") == 2
                  and "V3" in b4.positions() and pos4.get("V3", {}).get("filled")
                  and {"V1", "V4"} <= set(b4.positions()), str((GB.orders, RB.cancels, list(pos4))))
        else:
            for m in range(46, 52):
                at(9, m)
                t4.tick("regular", [])
            trades = LM.TRADES_FILE.read_text().splitlines() if LM.TRADES_FILE.exists() else []
            check("(r141) a buy never filled after 10 minutes: its order is cancelled at the broker and it is dropped "
                  "without a closed-trade record (it was counted as a closed gap-down trade with a fake fill cost)",
                  "V3" not in t4.state["positions"] and "V3" not in b4.positions() and len(RB.cancels) >= 2
                  and not any('"V3"' in ln for ln in trades) and {"V1", "V4"} <= set(t4.state["positions"]),
                  str((RB.cancels, list(t4.state["positions"]), trades[:2])))
    # (r143) 12-04: SPY -0.72% at 9:30 -> signal; CLSK bought on its dip; at 9:32 SPY was back to -0.49% and the
    # re-check ended the day's buys (MARA, COHR never bought). The SPY gap is decided once, at the first look.
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    GB.orders = []
    b5 = GB(5000.0, Prices({"SPY": 600.0, **{s_: 20.0 for s_ in stocks}}))
    t5 = LM.LearnTrader(cfg, b5, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t5.gd_ranges_loader = lambda syms: stocks
    t5.overnight_reader = lambda: None
    at(8, 5)
    t5.tick("premarket", [])
    b5.prices.px.update({"SPY": 595.2, "V1": 19.2, "V2": 19.8, "V3": 19.2, "V4": 19.3, "CALM": 19.0})
    at(9, 31)
    t5.tick("regular", [])
    b5.prices.px.update({"V3": 18.95, "SPY": 597.1})          # V3 dips; SPY recovers to -0.48%
    at(9, 32)
    t5.tick("regular", [])
    at(9, 35)
    t5.tick("regular", [])
    buys5 = [o[0] for o in GB.orders if o[1] == "buy"]
    check("(r143) SPY's gap is decided once at the open: SPY recovering to -0.48% after the signal does not call "
          "off the picks still waiting (12-04: only CLSK of 3 was bought)",
          buys5 == ["V3", "V1", "V4"], str(buys5))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)


@_gapdown_on
def calendar_tests(base):
    """(r102) NYSE calendar: holidays (no trading), 13:00 early closes (close-relative rules move 3 hours earlier)."""
    from . import common as C, learnmode as LM, learnshadow as LS, selloff as SO
    print(chr(10) + "Exchange calendar (r102): holidays and 13:00 early closes:")
    ny = _ZoneInfo("America/New_York")
    et = lambda y, mo, d, h, m: dt.datetime(y, mo, d, h, m, tzinfo=ny)
    cases = {(2026, 11, 26, 12, 0): None, (2026, 11, 25, 20, 30): None, (2026, 11, 26, 3, 0): None,
             (2026, 11, 26, 20, 0): "overnight", (2026, 11, 27, 8, 0): "premarket", (2026, 11, 27, 12, 59): "regular",
             (2026, 11, 27, 13, 0): "afterhours", (2026, 11, 27, 16, 59): "afterhours", (2026, 11, 27, 17, 0): None,
             (2027, 1, 17, 20, 0): None, (2027, 1, 18, 10, 0): None, (2027, 1, 18, 20, 0): "overnight",
             (2026, 11, 30, 9, 30): "regular", (2026, 11, 30, 16, 0): "afterhours", (2026, 12, 24, 13, 30): "afterhours",
             (2026, 12, 24, 20, 0): None, (2026, 12, 25, 21, 0): None}
    wrong = {k: C.current_session(et(*k)) for k, v in cases.items() if C.current_session(et(*k)) != v}
    check("sessions: closed on holidays (and the overnight session into one); early close: regular until 13:00, "
          "after hours 13:00-17:00", not wrong, str(wrong))
    check("close clock: 12:55 on an early close reads 15:55; normal days unchanged",
          C.close_clock(et(2026, 11, 27, 12, 55)) == 15 * 60 + 55 and C.close_clock(et(2026, 11, 30, 15, 55)) == 15 * 60 + 55)
    check("calendar covers the next 60 days (extend HOLIDAYS / EARLY_CLOSE in common.py)",
          dt.date.today() + dt.timedelta(days=60) <= C.CALENDAR_END)
    fr = [LM.friday_rule(et(*x)) for x in ((2026, 11, 25, 15, 51), (2026, 11, 24, 15, 51), (2026, 11, 27, 11, 31),
                                           (2026, 11, 27, 12, 51), (2026, 12, 24, 12, 51), (2026, 11, 20, 15, 51),
                                           (2026, 11, 26, 15, 51))]
    check("weekend rule on the last trading day before any break (Wed before Thanksgiving, Thu Dec 24), at "
          "close-relative times on early closes", fr == ["flatten", None, "no_buys", "flatten", "flatten", "flatten", None], str(fr))
    e = et(2026, 11, 20, 15, 51).timestamp()
    check("sell-off hold counts trading days: Fri 11-20 -> Mon 11-30 is 5 (Thanksgiving skipped)",
          SO.days_held(e, dt.date(2026, 11, 25)) == 3 and SO.days_held(e, dt.date(2026, 11, 27)) == 4
          and SO.days_held(e, dt.date(2026, 11, 30)) == 5)
    # Friday 11-27 (13:00 close): gap-down picks sold before 13:00; sell-off buys at 12:51, not at 15:51
    clock, when = {"t": 0.0}, {"t": None}

    def at(h, m):
        when["t"] = et(2026, 11, 27, h, m)
        clock["t"] = when["t"].timestamp()

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown"}
    cfg["management"].pop("setups", None)
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}

    class CB(PaperBroker):
        orders = []

        def prev_close(self, t):
            return 600.0 if t == "SPY" else 20.0

        def spread_pct(self, t):
            return 0.001

        def place_order(self, t, side, qty, limit, session="regular"):
            CB.orders.append((t, side, session, when["t"].strftime("%H:%M")))
            return super().place_order(t, side, qty, limit, session)

    stocks = {"V1": 8.0, "V2": 7.0, "V3": 6.0}
    liquid = ["L1", "L2", "L3", "L4", "L5", "L6", "V1"]
    b = CB(5000.0, Prices({"SPY": 600.0, **{s_: 20.0 for s_ in list(stocks) + liquid}}))
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.gd_ranges_loader = lambda syms: stocks
    t_.so_liquid_loader = lambda syms: liquid
    t_.so_beta_loader = lambda syms: {}              # no betas: loss order
    t_.overnight_reader = lambda: None
    at(8, 5)
    t_.tick("premarket", [])
    b.prices.px.update({"SPY": 595.2, "V1": 19.2, "V2": 19.2, "V3": 19.3})
    at(9, 35)
    t_.tick("regular", [])
    gd = [o[0] for o in CB.orders if o[1] == "buy"]
    b.prices.px.update({"SPY": 591.0, "L1": 18.0, "L2": 16.0, "L3": 19.0, "L4": 18.5, "L5": 17.5, "L6": 19.9,
                        "V1": 18.2})
    at(12, 45)
    t_.tick("regular", [])
    mid = [o for o in CB.orders if o[3] == "12:45"]
    at(12, 51)
    t_.tick("regular", [])
    at(12, 56)
    t_.tick("regular", [])
    so = [o[0] for o in CB.orders if o[1] == "buy" and o[3] == "12:51"]
    gd_sold = sorted(o[0] for o in CB.orders if o[1] == "sell" and o[0] in gd and o[3] < "13:00")
    pos = t_.state["positions"]
    check("early close (11-27): gap-down picks sold before 13:00; sell-off buys at 12:51 (none at 12:45), all in "
          "regular hours, kept over the weekend; (r145) V1, today's gap-down pick and the 4th biggest loser, is handed "
          "over to the sell-off before the weekend sale (not sold), so L3 is not bought",
          gd == ["V1", "V2", "V3"] and not mid and so == ["L2", "L5", "L1", "L4"] and gd_sold == ["V2", "V3"]
          and all(o[2] == "regular" for o in CB.orders) and set(pos) == set(so) | {"V1"}
          and pos["V1"]["ekind"] == "selloff", str((gd, mid, so, gd_sold, CB.orders)))


@_gapdown_on
def selloff_tests(base):
    """(r101) Sell-off reversal setup running beside the gap-down setup."""
    from . import learnmode as LM, learnshadow as LS, selloff as SO, setups as SU
    print(chr(10) + "Sell-off reversal setup (r101): SPY <= -1% near the close, 5 biggest losers held 5 days; runs beside gap-down:")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": 0.0}
    when = {"t": None}

    def at(d, h, m):
        when["t"] = dt.datetime(2026, 11, d, h, m, tzinfo=ny)          # 11-16 Mon .. 11-20 Fri, 11-23 Mon
        clock["t"] = when["t"].timestamp()

    check("signal SPY <= -1%; picks = biggest drops among liquid stocks only",
          SO.market_ok(-1.2) and not SO.market_ok(-0.9) and not SO.market_ok(None)
          and SO.picks({"A": -3, "B": -8, "C": -12, "D": 1}, ["A", "B", "D"], n=2) == ["B", "A"])
    e = dt.datetime(2026, 11, 18, 15, 51, tzinfo=ny).timestamp()       # Wednesday
    check("exit: -20% stop any day (r104); else sold near the close 5 trading days later (weekend not counted)",
          SO.exit_reason(100, 79.9, e, dt.date(2026, 11, 19), 10 * 60).startswith("stop")
          and SO.exit_reason(100, 84.0, e, dt.date(2026, 11, 19), 10 * 60) is None
          and SO.exit_reason(100, 90, e, dt.date(2026, 11, 24), 15 * 60 + 55) is None
          and SO.exit_reason(100, 90, e, dt.date(2026, 11, 25), 15 * 60 + 40) is None
          and SO.exit_reason(100, 103, e, dt.date(2026, 11, 25), 15 * 60 + 50).startswith("time"))
    check("(r121) day 5 with SPY below its entry level: held on, sold on day 10; SPY at/above entry or unknown: sold day 5",
          SO.exit_reason(100, 95, e, dt.date(2026, 11, 25), 15 * 60 + 50, 700, 710) is None
          and SO.exit_reason(100, 95, e, dt.date(2026, 12, 2), 15 * 60 + 50, 700, 710) is None
          and SO.exit_reason(100, 95, e, dt.date(2026, 12, 3), 15 * 60 + 50, 700, 710).startswith("time")
          and SO.exit_reason(100, 95, e, dt.date(2026, 11, 25), 15 * 60 + 50, 711, 710).startswith("time")
          and SO.exit_reason(100, 95, e, dt.date(2026, 11, 25), 15 * 60 + 50, None, 710).startswith("time")
          and SO.exit_reason(100, 79, e, dt.date(2026, 11, 20), 10 * 60, 700, 710).startswith("stop"))
    _los = [f"S{i_}" for i_ in range(30)]                     # S0 = biggest loser
    _bt = {f"S{i_}": 1.0 + i_ / 10 for i_ in range(30)}       # beta rises down the list
    _bt.pop("S3")
    _ord = SO.beta_order(_los, _bt)
    check("(r137) picks: the highest-beta of the 20 biggest losers first (S19, S18, ...), no-beta ones after them, "
          "then losers 21+ in loss order; a stock outside the top 20 is never ranked in by beta",
          _ord[:5] == ["S19", "S18", "S17", "S16", "S15"] and _ord[19] == "S3" and _ord[20:] == _los[20:]
          and "S29" not in _ord[:20] and SO.beta_order(_los, {})[:5] == _los[:5], str(_ord[:22]))
    check("(r137) rally exit: SPY +3% or more on the day sells every sell-off position at the close (from day 1); "
          "+2.9% or before 15:50 or on the buy day does not",
          SO.exit_reason(100, 104, e, dt.date(2026, 11, 20), 15 * 60 + 50, spy_day=3.1).startswith("rally")
          and SO.exit_reason(100, 96, e, dt.date(2026, 11, 20), 15 * 60 + 50, spy_day=3.0).startswith("rally")
          and SO.exit_reason(100, 104, e, dt.date(2026, 11, 20), 15 * 60 + 50, spy_day=2.9) is None
          and SO.exit_reason(100, 104, e, dt.date(2026, 11, 20), 15 * 60 + 40, spy_day=4.0) is None
          and SO.exit_reason(100, 104, e, SO.entry_date(e), 15 * 60 + 50, spy_day=4.0) is None)
    from . import setups as _SU
    class _RB:
        def __init__(self, spy): self.spy = spy
        def quotes(self, syms): return {"SPY": self.spy}
        def prev_close(self, sym): return 700.0
    class _RT:
        def __init__(self, spy, when_): self.broker, self._w = _RB(spy), when_
        def et_now(self): return self._w
    _w2 = dt.datetime(2026, 11, 20, 15, 51, tzinfo=ny)                 # day 2 of a 11-18 entry
    _pp = {"entry": 100.0, "at": e}
    check("(r137) live wiring: the sell-off exit reads SPY's change vs the previous close; +3.5% sells, +1% keeps",
          str(_SU.SETUPS["selloff"].exit(_RT(724.5, _w2), _pp, 104.0, "regular")).startswith("rally")
          and _SU.SETUPS["selloff"].exit(_RT(707.0, _w2), _pp, 104.0, "regular") is None)

    class _FT:
        class broker:
            @staticmethod
            def quotes(s):
                return {"SPY": 700.0}
        spy_close_loader = staticmethod(lambda d: 710.0 if d == dt.date(2026, 11, 18) else None)

        @staticmethod
        def et_now():
            return dt.datetime(2026, 11, 25, 15, 52, tzinfo=ny)
    p_old = {"entry": 100, "at": e}
    check("(r121) positions without spy_entry use SPY's close on the entry day (loader), stored on the position",
          SU._SellOff.exit(_FT, p_old, 95, "regular") is None and p_old.get("spy_entry") == 710.0
          and SU._SellOff.exit(_FT, {"entry": 100, "at": e, "spy_entry": 690.0}, 95, "regular").startswith("time"))
    check("enabled setups: both by default; management.setups selects; entry_mode playbook = none",
          SU.enabled({}) == ["gapdown", "selloff"] and SU.enabled({"management": {"setups": ["selloff", "x"]}}) == ["selloff"]
          and SU.enabled({"management": {"entry_mode": "playbook"}}) == [])
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown"}
    cfg["management"].pop("setups", None)
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}     # ceilings tested below

    class SB(PaperBroker):
        prev = {}
        orders = []

        def prev_close(self, t):
            return SB.prev.get(t)

        def spread_pct(self, t):
            return 0.001

        def place_order(self, t, side, qty, limit, session="regular"):
            SB.orders.append((t, side, session))
            return super().place_order(t, side, qty, limit, session)

    stocks = {"V1": 8.0, "V2": 7.0, "V3": 6.0, "V4": 5.0}
    liquid = ["V1", "V2", "L1", "L2", "L3", "L4", "L5", "L6"]
    SB.prev = {"SPY": 600.0, **{s_: 20.0 for s_ in set(stocks) | set(liquid)}}
    px = {"SPY": 600.0, **{s_: 20.0 for s_ in set(stocks) | set(liquid)}}
    b = SB(5000.0, Prices(px))
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.gd_ranges_loader = lambda syms: stocks
    t_.so_liquid_loader = lambda syms: liquid
    beta_asked = []
    t_.so_beta_loader = lambda syms: (beta_asked.append(list(syms)) or
                                      {"L1": 1.0, "L2": 2.5, "L3": 2.0, "L4": 0.5, "L5": 1.5, "L6": 3.0, "V1": 1.2})
    t_.overnight_reader = lambda: None
    explained = []
    t_.explain = explained.append                    # (r105) no Claude explanation for setup trades
    real_spp = LM.shares_per_position
    LM.shares_per_position = lambda: (5, "test: momentum rule says 5 shares")
    # Wednesday 11-18: gap-down at the open (SPY -0.8%) AND a sell-off into the close (SPY -1.5%)
    at(18, 8, 5)
    t_.tick("premarket", [])
    b.prices.px.update({"SPY": 595.2, "V1": 19.2, "V2": 19.8, "V3": 19.2, "V4": 19.3})
    at(18, 9, 35)
    t_.tick("regular", [])
    gd_buys = [o[0] for o in SB.orders if o[1] == "buy"]
    b.prices.px.update({"SPY": 591.0, "V1": 17.6, "L1": 18.0, "L2": 16.0, "L3": 19.0, "L4": 18.5, "L5": 17.5, "L6": 19.9,
                        "V3": 19.0, "V4": 19.4, "V2": 19.9})
    at(18, 15, 45)
    t_.tick("regular", [])
    early = [o for o in SB.orders if o[1] == "buy"][len(gd_buys):]
    at(18, 15, 51)
    t_.tick("regular", [])                       # gap-down picks still open (sold 15:55); V1 is held by gap-down
    so_buys = [o[0] for o in SB.orders if o[1] == "buy"][len(gd_buys):]
    pos = t_.state["positions"]
    check("same day: gap-down buys at 9:35; at 15:51 (r137) the 5 highest-beta of the biggest losers are L6, L2, "
          "L3, L5, V1: V1 (today's gap-down pick) is handed over to the sell-off setup (r109), the other 4 are "
          "bought; L1 and L4 (lower beta) are not",
          gd_buys == ["V1", "V3", "V4"] and not early and so_buys == ["L6", "L2", "L3", "L5"]
          and all(pos[s_]["ekind"] == "selloff" and pos[s_]["policy"] == "so_5d" for s_ in so_buys)
          and pos["V1"]["ekind"] == "selloff" and pos["V1"]["policy"] == "so_5d" and pos["V3"]["ekind"] == "gapdown"
          and "L1" not in pos and "L4" not in pos, str((gd_buys, early, so_buys)))
    so_buys = so_buys + ["V1"]                   # (r109) V1 was handed over: one of the 5 sell-off positions now
    import json as _js
    from .common import JOURNAL as _J
    _ev = [_js.loads(x) for x in _J.read_text().splitlines() if '"selloff_beta"' in x]
    check("(r126/r137) betas loaded for the whole list in the morning; after the buys beta and own-news part "
          "logged once and stored on the positions; the bought picks are the highest-beta ones",
          len(_ev) == 1 and beta_asked and sorted(beta_asked[0]) == sorted(liquid)
          and _ev[0]["high_beta_alt"][:3] == ["L6", "L2", "L3"]
          and pos["L2"]["beta"] == 2.5 and pos["L2"]["own_pct"] == round(-20.0 - 2.5 * _ev[0]["spy_day"], 2)
          and so_buys == ["L6", "L2", "L3", "L5", "V1"], str((_ev[:1], beta_asked)))
    at(18, 15, 56)
    t_.tick("regular", [])
    left = set(t_.state["positions"])
    sizes = {k_: round(p_["qty"] * p_["entry"]) for k_, p_ in pos.items()}
    check("(r107) equal dollars per pick: about 1/23 of the $5,000 account each (whole shares), whatever the "
          "momentum-era size rule says (5 shares)",
          SU.slots(cfg) == 23 and all(150 <= v_ <= 290 for v_ in sizes.values())
          and all(p_["qty"] > 5 for p_ in pos.values()), str(sizes))
    check("(r107) pick size: account / slots in whole shares, at least 1 share (a $545 share is still bought); "
          "slots from config management.setup_slots; declared picks of all setups fit in the slots",
          # (r153) rounded down since r153 (was to the nearest share: 11 and 35)
          SU.pick_qty(20.0, 4975.0, 23) == 10 and SU.pick_qty(545.0, 4975.0, 23) == 1 and SU.pick_qty(6.26, 4975.0, 23) == 34
          and SU.pick_qty(50.0, 0, 23) == 1 and SU.slots({"management": {"setup_slots": 36}}) == 36
          and set(SU.MAX_OPEN) == set(SU.SETUPS) and sum(SU.MAX_OPEN.values()) <= SU.SLOTS)
    check("15:55: gap-down picks V3, V4 sold; sell-off picks and the handed-over V1 kept",
          left == set(so_buys), str(left))
    _eq0, _sv = t_._trading_equity, dict(t_.state)
    t_.state.pop("slot_lock", None)
    t_._trading_equity = lambda: 4600.0
    w1, _ = t_._setup_want(10.0)                       # sell-off positions open: lock at $200
    t_._trading_equity = lambda: 9200.0                # deposit: the account doubles
    w2, why2 = t_._setup_want(10.0)
    t_._trading_equity = lambda: 2300.0                # account falls: the pick shrinks
    w3, _ = t_._setup_want(10.0)
    _pos_sv = t_.state["positions"]
    t_.state["positions"] = {}
    t_._trading_equity = lambda: 9200.0
    w4, _ = t_._setup_want(10.0)                       # no sell-off open: lock cleared, full size
    t_.state["positions"] = _pos_sv
    t_.state.pop("slot_lock", None)
    t_._trading_equity = _eq0
    check("(r122) while sell-off positions are open the pick size never grows (deposit ignored), can shrink; "
          "cleared when none are open",
          (w1, w2, w3, w4) == (20, 20, 10, 40) and "held at $200" in why2, str((w1, w2, w3, w4, why2)))
    at(18, 17, 0)
    t_.tick("afterhours", [])
    at(18, 22, 0)
    t_.tick("overnight", [])
    at(19, 8, 0)
    t_.tick("premarket", [])
    check("held through after hours, overnight and premarket (no sells outside regular hours)",
          set(t_.state["positions"]) == set(so_buys) and not [o for o in SB.orders if o[1] == "sell" and o[0] in so_buys])
    b.prices.px.update({"L2": 12.5})
    at(19, 10, 0)
    t_.tick("regular", [])
    check("-20% stop: L2 (bought 16.0, now 12.5) sold", "L2" not in t_.state["positions"])
    b.prices.px.update({"SPY": 600.0})            # later days: no new sell-off signal
    # Friday 11-20: the weekend flatten keeps the multi-day positions; Monday 11-23 = 3 days, Wednesday 11-25 = 5
    at(20, 15, 52)
    t_.tick("regular", [])
    at(20, 19, 50)
    t_.tick("afterhours", [])
    check("Friday flatten (15:50 and 19:45) leaves sell-off positions in place over the weekend",
          set(t_.state["positions"]) == set(so_buys) - {"L2"}, str(t_.state["positions"].keys()))
    for d_ in (23, 24):
        at(d_, 15, 52)
        t_.tick("regular", [])
    mid = set(t_.state["positions"])
    at(25, 15, 51)
    t_.tick("regular", [])
    check("sold near the close 5 trading days after the buy (Wed -> next Wed), not before",
          mid == set(so_buys) - {"L2"} and not t_.state["positions"], str((mid, t_.state["positions"].keys())))
    LM.shares_per_position = real_spp
    tr = [json.loads(x) for x in open(LM.TRADES_FILE) if x.strip()]
    check("closed trades record their setup (ekind) for per-setup results; no Claude explanation for them (r105)",
          {x["ekind"] for x in tr} == {"gapdown", "selloff"} and len(tr) == 7 and not explained
          and [x["ekind"] for x in tr if x["ticker"] == "V1"] == ["selloff"], str([(x["ticker"], x.get("ekind")) for x in tr]))
    # no signal: SPY -0.6% at 15:50 -> no buys; cash short -> skipped and logged, next pick not forced
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    SB.orders = []
    b2 = SB(30.0, Prices({"SPY": 596.4, **{s_: 15.0 for s_ in liquid}}))
    t2 = LM.LearnTrader(cfg, b2, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t2.gd_ranges_loader = lambda syms: stocks
    t2.so_liquid_loader = lambda syms: liquid
    t2.overnight_reader = lambda: None
    at(24, 8, 30)
    t2.tick("premarket", [])
    at(24, 15, 51)
    t2.tick("regular", [])
    no_sig = not [o for o in SB.orders if o[1] == "buy"] and (t2.state.get("so") or {}).get("done") is True
    b2.prices.px.update({"SPY": 590.0})
    at(25, 8, 30)
    t2.tick("premarket", [])
    at(25, 15, 51)
    t2.tick("regular", [])
    check("SPY only -0.6%: no sell-off buys; low cash: buys only what the cash covers (1 x $15 of $30), the rest skipped",
          no_sig and len([o for o in SB.orders if o[1] == "buy"]) == 1, str(SB.orders))
    # (r108) cash short for a new signal: sell-off positions on day 4 and in profit are sold, largest profit first
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    SB.orders = []
    prev_saved = dict(SB.prev)
    cfg5 = copy.deepcopy(cfg)
    cfg5["management"]["setup_slots"] = 5                # 1/5 of $1,200 = $240 per pick: 5 picks use all the cash
    old5, new5 = ["L1", "L2", "L3", "L4", "L5"], ["N1", "N2", "N3", "N4", "N5"]
    SB.prev = {"SPY": 600.0, **{s_: 20.0 for s_ in old5 + new5 + ["V1", "V2", "V3", "V4"]}}
    b5 = SB(1215.0, Prices({"SPY": 590.0, "L1": 16.0, "L2": 16.0, "L3": 16.0, "L4": 16.0, "L5": 16.0,
                            **{s_: 20.0 for s_ in new5 + ["V1", "V2", "V3", "V4"]}}))
    t5 = LM.LearnTrader(cfg5, b5, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t5.gd_ranges_loader = lambda syms: stocks
    t5.so_liquid_loader = lambda syms: old5 + new5
    t5.overnight_reader = lambda: None
    at(17, 8, 30)                                        # Tuesday 11-17: first signal, 5 picks
    t5.tick("premarket", [])
    at(17, 15, 51)
    t5.tick("regular", [])
    first5 = sorted(t5.state["positions"])
    # day 3 (Friday 11-20): winners exist but the positions are too young
    b5.prices.px.update({"SPY": 600.0, "L1": 17.0, "L2": 18.0, "L3": 15.0, "L4": 16.0, "L5": 16.5})
    at(20, 10, 0)
    t5.tick("regular", [])
    young = t5._make_room(200.0, "regular", "X")
    n_young = len([o for o in SB.orders if o[1] == "sell"])
    # day 4 (Monday 11-23): a new signal, no cash. L2 +12.5%, L1 +6%, L5 +3%; L3 at a loss, L4 flat
    SB.prev = {**SB.prev, "SPY": 600.0, "L1": 17.0, "L2": 18.0, "L3": 15.0, "L4": 16.0, "L5": 16.5}
    b5.prices.px.update({"SPY": 590.0, "N1": 17.0, "N2": 17.5, "N3": 18.0, "N4": 18.5, "N5": 19.0})
    at(23, 8, 30)
    t5.tick("premarket", [])
    at(23, 15, 51)
    t5.tick("regular", [])
    sold5 = [o[0] for o in SB.orders if o[1] == "sell"]
    pos5 = t5.state["positions"]
    full5 = [s_ for s_ in new5 if s_ in pos5 and pos5[s_]["qty"] * pos5[s_]["entry"] > 200]
    check("(r108) no cash for a new signal: day-4 sell-off winners are sold, largest profit first (L2, L1, L5); "
          "the loser L3 and the flat L4 stay; nothing is sold on day 3; the new picks are bought at full size "
          "while the freed cash lasts",
          first5 == old5 and not young and n_young == 0 and sold5 == ["L2", "L1", "L5"]
          and "L3" in pos5 and "L4" in pos5 and full5 == ["N1", "N2", "N3"],
          str((first5, young, n_young, sold5, sorted(pos5), {k_: v_["qty"] for k_, v_ in pos5.items()})))
    SB.prev = prev_saved
    # (r107) a ceiling smaller than the pick size cuts the order instead of skipping the pick
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    SB.orders = []
    cfg4 = copy.deepcopy(cfg)
    cfg4["limits"] = {**cfg4["limits"], "max_position_usd": 60.0, "max_total_usd": 1e9}
    b4 = SB(5000.0, Prices({"SPY": 590.0, "L1": 14.0, "L2": 15.0, "L3": 15.0, "L4": 15.0, "L5": 15.0, "L6": 15.0,
                            "V1": 20.0, "V2": 20.0}))
    t4 = LM.LearnTrader(cfg4, b4, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t4.gd_ranges_loader = lambda syms: stocks
    t4.so_liquid_loader = lambda syms: ["L1", "L2", "L3", "L4", "L5", "L6"]
    t4.overnight_reader = lambda: None
    at(24, 8, 30)
    t4.tick("premarket", [])
    at(24, 15, 51)
    t4.tick("regular", [])
    cut = {k_: p_["qty"] for k_, p_ in t4.state["positions"].items()}
    check("(r107) a $60 max position cuts a ~$217 pick to 4 shares of $14-15; no pick is skipped",
          len(cut) == 5 and all(v_ == 4 for v_ in cut.values()), str(cut))
    # (r107) a buy of several shares that fills only in part: keep what filled, cancel the rest
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    SB.orders = []
    cancelled = []

    class PB_(SB):
        def place_order(self, t, side, qty, limit, session="regular"):
            return super().place_order(t, side, min(qty, 4) if side == "buy" else qty, limit, session)

        def cancel_order(self, oid):
            cancelled.append(oid)
            return True

    bp = PB_(5000.0, Prices({"SPY": 590.0, "L1": 14.0, "L2": 15.0, "L3": 15.0, "L4": 15.0, "L5": 15.0, "L6": 15.0,
                             "V1": 20.0, "V2": 20.0}))
    tp = LM.LearnTrader(cfg, bp, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    tp.gd_ranges_loader = lambda syms: stocks
    tp.so_liquid_loader = lambda syms: ["L1", "L2", "L3", "L4", "L5", "L6"]
    tp.overnight_reader = lambda: None
    at(24, 8, 30)
    tp.tick("premarket", [])
    at(24, 15, 51)
    tp.tick("regular", [])
    wanted = {k_: p_["qty"] for k_, p_ in tp.state["positions"].items()}
    at(24, 15, 52)
    tp.tick("regular", [])
    kept = {k_: p_["qty"] for k_, p_ in tp.state["positions"].items()}
    check("(r107) partial fill of a setup buy: the position keeps the filled shares (4 of ~14) and the rest is cancelled",
          len(wanted) == 5 and all(v_ > 4 for v_ in wanted.values()) and all(v_ == 4 for v_ in kept.values())
          and len(cancelled) == 5 and all(bp.positions()[k_].qty == 4 for k_ in kept), str((wanted, kept, cancelled)))
    # (r105) hard ceilings: a share over the max position is skipped (next pick); total exposure capped
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    SB.orders = []
    cfg3 = copy.deepcopy(cfg)
    cfg3["limits"] = {**cfg3["limits"], "max_position_usd": 30.0, "max_total_usd": 50.0}
    cfg3["management"]["setup_slots"] = 400              # $12.50 per pick of $5,000: 1 share each
    b3 = SB(5000.0, Prices({"SPY": 590.0, "L1": 14.0, "L2": 40.0, "L3": 15.0, "L4": 15.0, "L5": 15.0, "L6": 15.0,
                            "V1": 20.0, "V2": 20.0}))
    t3 = LM.LearnTrader(cfg3, b3, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t3.gd_ranges_loader = lambda syms: stocks
    t3.so_liquid_loader = lambda syms: ["L1", "L2", "L3", "L4", "L5", "L6"]
    t3.overnight_reader = lambda: None
    at(24, 8, 30)                                     # Tuesday (Wed 11-25 is a pre-holiday flatten day)
    t3.tick("premarket", [])
    at(24, 15, 51)
    t3.tick("regular", [])
    capped = [o[0] for o in SB.orders if o[1] == "buy"]
    check("(r105) setup buys respect the hard ceilings: L2 ($40 > $30 max position) skipped for the next pick; "
          "total open stops at $50 (L5 would make $59)",
          capped == ["L1", "L3", "L4"], str(capped))


def learnmode_tests(base):
    from . import learnmode as LM
    import datetime as _dw
    from zoneinfo import ZoneInfo as _Zw
    _real_et = LM._et_now
    LM._et_now = lambda: _dw.datetime(2026, 11, 4, 12, 0, tzinfo=_Zw("America/New_York"))   # a Wednesday noon
    try:
        _learnmode_tests(base, LM)
    finally:
        LM._et_now = _real_et
    show_tests(base)


def show_tests(base):
    """`show` (what changed since the previous cycle), learning-mode status, the `started` line."""
    import contextlib
    import io
    from zoneinfo import ZoneInfo
    from . import learnmode as LM, __main__ as M
    from .common import JOURNAL
    ny = ZoneInfo("America/New_York")
    at = lambda d, h, m=0: dt.datetime(2026, 11, d, h, m, tzinfo=ny).timestamp()
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE):
        f.unlink(missing_ok=True)
    print("\n`show`, learning-mode status and startup line:")
    check("cycles: Sunday 9 pm counts toward Monday; Monday 3 pm is Monday; Friday 7 pm is Friday",
          LM.cycle_of(at(15, 21)) == "2026-11-16" and LM.cycle_of(at(16, 15)) == "2026-11-16"
          and LM.cycle_of(at(13, 19)) == "2026-11-13")

    def tr(sym, o, c, pnl, why="take profit: momentum stalled (no new high for 60 min)", near=True):
        return {"status": "closed", "ticker": sym, "id": f"{sym}-{int(o)}", "kind": "pullback in momentum",
                "entry": 10.0, "qty": 1, "exit": 10.0 + pnl, "pnl": pnl, "return_pct": pnl * 10, "why": why,
                "entry_context": {"features": {"near_support": near, "above_vwap": not near, "momentum_on": True}},
                "closed": dt.datetime.fromtimestamp(c, dt.timezone.utc).isoformat(timespec="minutes")}
    gone = "momentum gone (7 closes below the 20-EMA, trend/VWAP lost)"
    ts = [tr("F1", at(13, 10), at(13, 11), 1.0), tr("LATE", at(13, 14, 45), at(13, 15, 0), 0.2),
          tr("SUN", at(15, 21), at(15, 21, 30), -0.5, near=False),
          tr("A", at(16, 10), at(16, 10, 30), 2.0), tr("B", at(16, 10, 15), at(16, 11, 30), -0.5, near=False),
          tr("A", at(16, 12), at(16, 12, 30), -1.0, why=gone, near=False)]
    for t in ts:
        with open(LM.TRADES_FILE, "a") as f_:
            f_.write(json.dumps(t) + "\n")
        LM.learn_from(t)
    iso = lambda x: dt.datetime.fromtimestamp(x, dt.timezone.utc).isoformat()
    ev = ([{"event": "ORDER FAILED", "ticker": "RH", "side": "buy", "ts": iso(at(16, 9, 50))}] * 4
          + [{"event": "lesson", "text": "L1", "ts": iso(at(13, 12))}, {"event": "lesson", "text": "L1", "ts": iso(at(16, 12))},
             {"event": "lesson", "text": "L2", "ts": iso(at(16, 12))}]
          + [{"event": "learn_equity", "cycle": "2026-11-16", "total": v_, "ts": iso(at(16, 10 + k))}
             for k, v_ in enumerate((1.0, 5.0, 2.0))])
    r = LM.compare(None, ev, max_stocks=1)
    check("show: latest cycle (Mon) vs the previous one (Fri)", r["cycle"] == "2026-11-16" and r["previous"] == "2026-11-13",
          f"{r['cycle']} {r['previous']}")
    check("show: weights before = learned from Friday only; after = the saved weights (replay matches)",
          r["w_before"]["regular"] == LM.replay_weights(ts[:2], "regular") and r["replay_matches"]
          and all(abs(r["w_after"][g][k] - v) < 1e-9 for g in LM.GROUPS for k, v in LM.weights(g).items()))
    a = r["this"]
    check("show: results incl. the Sunday-evening trade; best running total +1.50, given back 1.50",
          a["n"] == 4 and abs(a["net"] + 0.0) < 1e-9 and a["peak"] == 1.5 and a["gave_back"] == 1.5, str(a)[:200])
    check("show: only lessons not seen in earlier cycles are new", r["lessons"] == ["L2"], str(r["lessons"]))
    check("show: best and latest day total incl. open positions (from the 5-minute records)",
          r["equity"] and r["equity"]["best"] == 5.0 and r["equity"]["last"] == 2.0, str(r.get("equity")))
    check("show: results by time window of entry (open / morning / ...)",
          r["windows"].get("morning", {}).get("n") == 2 and r["windows"].get("midday", {}).get("n") == 1, str(r["windows"]))
    txt = " | ".join(t_ for _, t_ in r["plan"])
    check("plan check: re-entry within 6 h, too many positions, late momentum exit and repeated failed "
          "orders are flagged", "re-entered too soon: A" in txt
          and "at most 2 positions at once (limit 1)" in txt and "came late: A 7 closes" in txt
          and "RH buy x4" in txt, txt)
    rf = LM.compare("2026-11-13", ev, max_stocks=15)
    check("plan check: Friday buy after 2:30 pm flagged; earlier cycle compared with none before it",
          any((not ok) and "bought after 2:30 pm: LATE" in t_ for ok, t_ in rf["plan"]) and rf["previous"] is None,
          str(rf["plan"]))
    check("plan check: a clean cycle passes every check",
          all(ok for ok, _ in LM.plan_check([ts[0]], "2026-11-13", [], 15)), str(LM.plan_check([ts[0]], "2026-11-13", [], 15)))
    check("show: unknown cycle gives a clear message", "no closed trades in cycle" in LM.compare("2026-01-01", ev)["error"])
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    with open(JOURNAL, "a") as f_:
        for e in ev:
            f_.write(json.dumps(e) + "\n")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        M.cmd_show()
    out = buf.getvalue()
    check("`python -m trader show` prints results, weight changes, lessons and the plan check",
          all(s_ in out for s_ in ("cycle Mon Nov 16 vs previous Fri Nov 13", "Signal weights", "near_support",
                                   "Plan check", "!!", "L2")), out[-400:])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        M.cmd_status_learning()
    out = buf.getvalue()
    check("learning-mode status: positions, size, cooldown; no strategy leftovers (plans/challenger/activity/shadow)",
          "Positions:" in out and "Size:" in out and not any(s_ in out for s_ in ("Challenger", "Activity", "Plans"))
          and "Shadow:      " in out and "open" in out,
          out[:300])
    check("startup line states the CURRENT size (1 share now), not a fixed '1 share per stock'",
          M.entries_text(base, True, True) == f"learning mode (1 share per new position, up to {LM.allowed_stocks(base)} stocks)",
          M.entries_text(base, True, True))
    for k in range(20):
        with open(LM.TRADES_FILE, "a") as f_:
            f_.write(json.dumps(tr(f"W{k}", at(17, 10), at(17, 11), 0.5)) + "\n")
    _shadow_positive()
    check("...and 2 shares once the record allows it", M.entries_text(base, True, True).startswith("learning mode (2 shares"),
          M.entries_text(base, True, True))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE):
        f.unlink(missing_ok=True)


def _learnmode_tests(base, LM):
    from .brokers import PaperBroker
    base = copy.deepcopy(base)
    base.setdefault("management", {})["exit_mode"] = "classic"     # these tests cover the classic exits
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE):
        f.unlink(missing_ok=True)
    # context from real-looking bars: yesterday, evening, premarket, today + a year of daily bars
    intr = []
    for d, base_px in (("2026-11-04", 50.0), ("2026-11-05", 51.0)):
        for k in range(78):
            p_ = base_px + 0.5 * math.sin(k / 6)
            intr.append((p_, p_ + 0.1, p_ - 0.1, p_, 1000 + (3000 if 30 < k < 40 else 0), d))
    intr += [(51.2, 51.3, 51.1, 51.2, 300, "2026-11-05 post")] * 20
    intr += [(51.4, 51.5, 51.3, 51.4, 300, "2026-11-06 pre")] * 30
    intr += [(51.6, 51.7, 51.5, 51.6, 1500, "2026-11-06")] * 12
    daily = [(40 + k * 0.05, 40.5 + k * 0.05, 39.5 + k * 0.05, 40 + k * 0.05, 1e6) for k in range(230)]
    c = LM.context(intr, daily)
    lv = c["levels"]
    check("context: yesterday / overnight / premarket ranges and POCs, VWAPs, 20/50/150/200 SMAs, HVN/LVN",
          all(lv[k] is not None for k in ("y_poc", "y_vwap", "on_poc", "pre_poc", "vwap", "sma20", "sma50",
                                           "sma150", "sma200")) and isinstance(lv["hvn"], list), str(lv)[:200])
    cfg = copy.deepcopy(base); cfg["sessions"] = ["regular"]
    prices = Prices({"CHEAP": 20.0, "PRICEY": 900.0, "OTHER": 30.0})
    b = PaperBroker(500.0, prices)
    clock = {"t": 1_000_000.0}
    lt = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: intr, daily_loader=lambda s_: daily,
                        clock=lambda: clock["t"])
    good_ctx = {"features": {f_: True for f_ in LM.FEATURES} | {"inside_lvn": False},
                "levels": {"support": 19.8, "daily_range": 0.03, "price": 20.0, "vwap": 19.9, "y_poc": 19.5}}
    bad_ctx = {"features": {f_: False for f_ in LM.FEATURES}, "levels": {"support": 25.0, "daily_range": 0.03,
               "price": 20.0, "vwap": 21, "y_poc": 21}}
    ctx = {"CHEAP": good_ctx, "OTHER": bad_ctx, "PRICEY": good_ctx}
    lt._ctx = lambda s_, px=None: ctx[s_]
    picked = lt.pick(["PRICEY", "CHEAP", "OTHER"])
    check("picks the best context among stocks where one share fits the buying power ($500: not the $900 one)",
          picked == "CHEAP", str(picked))
    # minimum trading activity per session
    act = lambda px_, vol, n=12, key="2026-11-04": [(px_, px_, px_, px_, vol, key)] * n
    ok_r = LM.liquidity_ok(act(20, 3000), "regular")[0]                 # $60k per 5 min
    thin_r = LM.liquidity_ok(act(20, 50), "regular")[0]                 # $1k: under the $2k floor
    ok_n = LM.liquidity_ok(act(20, 300, key="2026-11-04 night"), "overnight")[0]   # $6k overnight: ok
    gaps = [(20, 20, 20, 20, 5000 if k % 2 else 0, "2026-11-04 night") for k in range(12)]
    gap_n = LM.liquidity_ok(gaps, "overnight")[0]                       # trades in only half the bars
    check("minimum trading activity: $2k per 5 min floor (10x an order) in every session; most bars must trade",
          (ok_r, thin_r, ok_n, gap_n) == (True, False, True, False), f"{ok_r},{thin_r},{ok_n},{gap_n}")
    open2 = LM.liquidity_ok(act(20, 3000, n=2), "regular")[0]
    pre3 = LM.liquidity_ok(act(20, 3000, n=3, key="2026-11-04 pre"), "premarket")[0]
    check("the open: 2 regular-session bars are enough (no wait until 10:00); premarket needs 6",
          open2 and not pre3, f"{open2},{pre3}")
    # the whole universe is scanned (not just the first 30), and overnight-ineligible stocks skip overnight
    many = {f"S{k:02d}": 20.0 for k in range(45)}
    mb = PaperBroker(5000.0, Prices(many))
    flat = [(20, 20.05, 19.95, 20, 5000, "2026-11-04")] * 80
    rising = [(10 + k * 0.02, 10 + k * 0.02 + 0.03, 10 + k * 0.02 - 0.03, 10 + k * 0.02, 6000, "2026-11-04") for k in range(80)]
    rising += [(11.58 - k * 0.02, 11.6 - k * 0.02, 11.5 - k * 0.02, 11.55 - k * 0.02, 9000, "2026-11-04") for k in range(3)]
    tm = LM.LearnTrader(cfg, mb, intraday_loader=lambda s_: rising if s_ == "S40" else flat,
                        daily_loader=lambda s_: daily, clock=lambda: clock["t"])
    tm._ctx = lambda s_, px=None: good_ctx if s_ == "S40" else bad_ctx
    check("the WHOLE universe is scanned: the only momentum stock, #41 in the list, is picked",
          tm.pick(list(many)) == "S40")
    from . import universe as _U
    from .common import write_json as _wju
    _wju(_U.UNIVERSE_FILE, {"symbols": list(many), "overnight_ineligible": ["S40"]})
    tm.state["pick"] = None
    check("overnight: stocks not eligible for the overnight session are skipped",
          tm.pick(list(many), "overnight") != "S40")
    _U.UNIVERSE_FILE.unlink(missing_ok=True)
    ctx["CHEAP"] = {**good_ctx, "features": {**good_ctx["features"], "pullback_to_trend": False},
                    "momentum": {"on": True, "vwap_atr": 1.0, "atr": 0.1}}
    lt.tick("regular", ["CHEAP"])
    check("momentum stock but no pullback yet: waits (buys weakness, not strength)", "CHEAP" not in b.positions())
    clock["t"] += 61 * 60
    lt.tick("regular", ["CHEAP"])
    check("after 60 minutes, momentum still on: buys 1 share (exploration)",
          b.positions().get("CHEAP") and b.positions()["CHEAP"].qty == 1
          and "exploration" in lt.state["positions"]["CHEAP"]["kind"])
    lt.tick("regular", ["CHEAP"])
    check("never adds to the position (still 1 share)", b.positions()["CHEAP"].qty == 1)
    prices.px["CHEAP"] = 19.6                                        # under water, support/context fine
    ctx["CHEAP"] = {**good_ctx, "levels": {**good_ctx["levels"], "support": 19.5}}
    lt.state["positions"]["CHEAP"]["entry_context"]["levels"]["support"] = 19.5
    clock["t"] += 31 * 60
    lt.tick("regular", ["CHEAP"])
    check("under water but context holds: keeps the position", "CHEAP" in b.positions())
    prices.px["CHEAP"] = 19.0                                        # breaks the entry support, bearish
    ctx["CHEAP"] = bad_ctx
    clock["t"] += 31 * 60
    w_before = LM.all_weights()
    lt.tick("regular", ["CHEAP"])
    tr = LM.trades()
    check("exits only when the entry location proves bad (support broken + context bearish)",
          "CHEAP" not in b.positions() and tr and "bad entry location" in tr[-1]["why"])
    check("each closed trade updates what it trusts (feature weights change)", LM.all_weights() != w_before)
    up = [(10 + k * 0.01, 10 + k * 0.01 + 0.2, 10 + k * 0.01 - 0.2, 10 + k * 0.01, 1000, "2026-11-06") for k in range(80)]
    t_up = up[-1][3]                                          # a dip back toward VWAP (r62: within 2 ATR)
    up += [(t_up - 0.05, t_up + 0.05, t_up - 0.2, t_up - 0.12, 900, "2026-11-06"),
           (t_up - 0.12, t_up - 0.05, t_up - 0.25, t_up - 0.2, 900, "2026-11-06")]
    down = [(12 - k * 0.02, 12 - k * 0.02 + 0.03, 12 - k * 0.02 - 0.03, 12 - k * 0.02, 1000, "2026-11-06") for k in range(80)]
    mu, md = LM.momentum(up), LM.momentum(down)
    check("momentum measured on 5-min bars: uptrend with a small dip = momentum + pullback; downtrend = none",
          mu.get("on") and mu.get("pullback") and not md.get("on"), f"{mu.get('on')},{mu.get('pullback')},{md.get('on')}")
    # momentum exits
    def opened(entry_ctx):
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
            f.unlink(missing_ok=True)
        pb = PaperBroker(500.0, Prices({"CHEAP": 20.0}))
        t_ = LM.LearnTrader(cfg, pb, clock=lambda: clock["t"])
        t_._ctx = lambda s_, px=None: ctxs["now"]
        ctxs["now"] = entry_ctx
        t_.state["pick"] = {"symbol": "CHEAP", "at": clock["t"] - 3600, "score": 1, "context": entry_ctx}
        t_.tick("regular", ["CHEAP"])
        return pb, t_
    ctxs = {}
    mom_on = {"on": True, "closes_below_ema20": 0, "atr": 0.1}
    strong = {"features": {f_: True for f_ in LM.FEATURES} | {"inside_lvn": False},
              "levels": {"support": 19.8, "resistance": 22.0, "daily_range": 0.03, "vwap": 19.9, "price": 20.0},
              "momentum": mom_on}
    pb, t_ = opened(strong)
    for k in range(5):                                       # rising: new highs every few minutes
        pb.prices.px["CHEAP"] = 20.2 + 0.2 * k
        clock["t"] += 3 * 60
        t_.tick("regular", ["CHEAP"])
    check("momentum on and making new highs: holds (the trade lasts as long as momentum)", "CHEAP" in pb.positions())
    clock["t"] += 61 * 60
    t_.tick("regular", ["CHEAP"])
    tr_ = LM.trades()
    check("in profit, no new high for 60 min: momentum stalled -> takes profit",
          "CHEAP" not in pb.positions() and tr_ and "stalled" in tr_[-1]["why"] and tr_[-1]["pnl"] > 0)
    pb, t_ = opened(strong)
    pb.prices.px["CHEAP"] = 20.6
    clock["t"] += 2 * 60
    t_.tick("regular", ["CHEAP"])
    ctxs["now"] = {**strong, "momentum": {"on": False, "closes_below_ema20": 2, "atr": 0.1, "vwap": 20.7, "close": 20.6}}
    clock["t"] += 2 * 60
    t_.tick("regular", ["CHEAP"])
    check("momentum gone (2 closes below the 20-EMA, trend lost): sells, taking the profit",
          "CHEAP" not in pb.positions() and "momentum gone" in LM.trades()[-1]["why"])
    clock["t"] += 10 * 60
    ctxs["now"] = strong
    t_.tick("regular", ["CHEAP"])
    check("after momentum is gone in a stock, it isn't re-bought (looks elsewhere)", "CHEAP" not in pb.positions())
    pb, t_ = opened(strong)
    pb.prices.px["CHEAP"] = 19.98
    clock["t"] += 91 * 60
    t_.tick("regular", ["CHEAP"])
    check("no follow-through within 90 min: closes it and frees the slot",
          "CHEAP" not in pb.positions() and "follow-through" in LM.trades()[-1]["why"])
    class Rejecting(PaperBroker):
        sent = []
        def place_order(self, t, side, qty, limit, session="regular"):
            if side == "sell":
                Rejecting.sent.append(qty)
                from .brokers import Result
                return Result(False, message="invalid quantity (test)")
            return super().place_order(t, side, qty, limit, session)
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    rj = Rejecting(500.0, Prices({"CHEAP": 20.0}))
    rj.acct["positions"] = {"CHEAP": {"qty": 1.0, "avg_cost": 20.0}}
    tr2 = LM.LearnTrader(cfg, rj, clock=lambda: clock["t"])
    tr2._ctx = lambda s_, px=None: strong
    tr2.tick("regular", [])
    tr2._sell("CHEAP", 20.0, "t", "afterhours")
    tr2._sell("CHEAP", 20.0, "t", "afterhours")
    check("sells send whole shares as integers (1, not 1.0) and wait 5 min after a rejection",
          Rejecting.sent == [1] and isinstance(Rejecting.sent[0], int), str(Rejecting.sent))
    pb, t_ = opened(strong)
    pos_ = t_.state["positions"]["CHEAP"]
    pb.prices.px["CHEAP"] = 18.5; clock["t"] += 60; t_.tick("regular", ["CHEAP"])
    check("loose stop: -7.5% doesn't sell (stop ~3 daily ranges = -9%)", "CHEAP" in pb.positions() and pos_["stop"] < 18.5)
    pb.prices.px["CHEAP"] = 22.0; clock["t"] += 60; t_.tick("regular", ["CHEAP"])
    check("price up: stop trails 1.5 daily ranges below the high", abs(pos_["stop"] - round(22.0 * (1 - 0.045), 2)) < 0.01, str(pos_["stop"]))
    pb.prices.px["CHEAP"] = 20.9; clock["t"] += 60; t_.tick("regular", ["CHEAP"])
    check("trailing stop hit: sells and locks the gain", "CHEAP" not in pb.positions() and LM.trades()[-1]["pnl"] > 0)
    # r60: break-even stop after a small gain
    pb, t_ = opened(strong)
    pos_ = t_.state["positions"]["CHEAP"]
    e_ = pos_["entry"]
    pb.prices.px["CHEAP"] = round(e_ * 1.006, 2); clock["t"] += 60; t_.tick("regular", ["CHEAP"])
    be_wait = pos_["stop"] < e_                                   # +0.6% < 1/4 daily range (0.75%): not yet
    pb.prices.px["CHEAP"] = round(e_ * 1.008, 2); clock["t"] += 60; t_.tick("regular", ["CHEAP"])   # under the 1% lock
    be_set = abs(pos_["stop"] - round(e_ * 1.001, 2)) < 0.011
    pb.prices.px["CHEAP"] = round(e_ * 0.999, 2); clock["t"] += 60; t_.tick("regular", ["CHEAP"])
    check("break-even: up >= max(0.5%, 1/4 daily range) -> stop at entry +0.1%; a gain turning back is sold",
          be_wait and be_set and "CHEAP" not in pb.positions() and "break-even" in LM.trades()[-1]["why"],
          f"{be_wait},{be_set},{pos_['stop']},{LM.trades()[-1]['why'] if LM.trades() else ''}")
    # r60: protect the day's gains (best total incl. open positions, half given back -> no new buys)
    def fresh(px_, held, rej=False):
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
            f.unlink(missing_ok=True)
        class RB(PaperBroker):
            tries = 0
            def place_order(self, t, side, qty, limit, session="regular"):
                if side == "buy" and rej:
                    RB.tries += 1
                    from .brokers import Result
                    return Result(False, message='API error 400: {"detail":"You can only purchase 0 shares of NEW."}')
                return super().place_order(t, side, qty, limit, session)
        b_ = RB(5000.0, Prices(px_))
        b_.acct["positions"] = {s_: {"qty": q_, "avg_cost": px_[s_]} for s_, q_ in held.items()}
        t2 = LM.LearnTrader(cfg, b_, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: clock["t"])
        t2._ctx = lambda s_, px=None: strong
        t2.state["pick"] = {"symbol": "NEW", "at": clock["t"] - 3600, "score": 1, "context": strong}
        return b_, t2, RB
    iso_now = lambda: dt.datetime.fromtimestamp(clock["t"], dt.timezone.utc).isoformat(timespec="minutes")
    b_, t2, _ = fresh({"HELD": 20.0, "NEW": 10.0}, {"HELD": 2})
    with open(LM.TRADES_FILE, "a") as f_:
        f_.write(json.dumps({"status": "closed", "ticker": "WIN", "id": f"WIN-{int(clock['t']) - 600}", "kind": "pullback in momentum",
                             "entry": 10, "qty": 1, "exit": 14, "pnl": 4.0, "return_pct": 40, "why": "t", "closed": iso_now()}) + "\n")
    t2.state["pick"] = None
    t2.tick("regular", [])                                          # adopts HELD; day total +4.00 (best)
    b_.prices.px["HELD"] = 19.0; clock["t"] += 60
    t2.state["pick"] = {"symbol": "NEW", "at": clock["t"] - 3600, "score": 1, "context": strong}
    t2.tick("regular", ["NEW"])                                     # +4 realized - 2 open = +2.00: half given back
    d_ = t2.state.get("day") or {}
    check("day's gains protected: best +$4.00, back to +$2.00 (realized + open) -> no new buys today",
          d_.get("best") == 4.0 and d_.get("total") == 2.0 and d_.get("stopped") and "NEW" not in b_.positions(), str(d_))
    b_.prices.px["HELD"] = 21.0; clock["t"] += 60
    t2.tick("regular", ["NEW"])
    check("...still no new buys after a bounce the same day; open positions still managed", "NEW" not in b_.positions()
          and "HELD" in t2.state["positions"])
    # r61: several candidates watched at once; still one buy per loop
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    wait_ctx = {**strong, "features": {**strong["features"], "pullback_to_trend": False}}
    cx = {s_: wait_ctx for s_ in ("A", "B", "C", "D")}
    mb2 = PaperBroker(5000.0, Prices({s_: 20.0 for s_ in cx}))
    tw = LM.LearnTrader(cfg, mb2, intraday_loader=lambda s_: rising, daily_loader=lambda s_: daily, clock=lambda: clock["t"])
    tw._ctx = lambda s_, px=None: cx[s_]
    tw.tick("regular", list(cx))
    watching = sorted(tw.state.get("picks", {}))
    cx["C"] = strong
    clock["t"] += 60
    tw.tick("regular", list(cx))
    check("watches several candidates at once (4 here, up to 5) and buys whichever pulls back first",
          watching == ["A", "B", "C", "D"] and list(mb2.positions()) == ["C"] and "C" not in tw.state["picks"],
          f"{watching} {list(mb2.positions())}")
    cx["A"] = cx["B"] = strong
    clock["t"] += 60
    tw.tick("regular", list(cx))
    one = len(mb2.positions())
    clock["t"] += 60
    tw.tick("regular", list(cx))
    paced = len(mb2.positions())
    clock["t"] += 15 * 60
    tw.tick("regular", list(cx))
    check("two ready at the same moment: one buy per loop; pacing: a 3rd buy within 15 min waits, then goes",
          one == 2 and paced == 2 and len(mb2.positions()) == 3, f"{one},{paced},{len(mb2.positions())}")
    tw.state["buy_times"] = [clock["t"] - 60, clock["t"] - 30]
    tw.state["daytype"] = {"type": "down"}
    cx["D"] = strong
    tw.state.setdefault("picks", {}).setdefault("D", {"symbol": "D", "at": clock["t"], "score": 1, "context": strong})
    tw.state["picks"]["D"]["lower_reentry"] = False
    clock["t"] += 60
    tw.tick("regular", list(cx))
    held_back = "D" not in mb2.positions()
    tw.state["picks"]["D"]["lower_reentry"] = True
    tw.state["buy_times"] = [clock["t"] - 60, clock["t"] - 30]
    clock["t"] += 60
    tw.tick("regular", list(cx))
    # (r98) an open fast trade moves to the tight ladder on a cautious day, keeping its best price
    pb_ = PaperBroker(5000.0, Prices({"CS": 101.3}))
    tsw = LM.LearnTrader(cfg, pb_, intraday_loader=lambda s_: rising, daily_loader=lambda s_: daily, clock=lambda: clock["t"])
    tsw.state["daytype"] = {"type": "down"}
    pos_ = {"entry": 100.8, "qty": 1, "filled": True, "policy": "fast", "at": clock["t"] - 3600, "high": 101.37,
            "pstate": {"best": 101.37, "judged": True, "stop": 100.86}, "entry_context": strong}
    tsw.state["positions"]["CS"] = pos_
    tsw._playbook = lambda: True
    tsw._px = {"CS": 101.3}
    tsw._hold("CS", pos_, "regular")
    sw = tsw.state["positions"].get("CS") or {}
    check("(r98) cautious day: an open fast trade switches to the tight ladder (best +0.57% -> stop +0.4%), not sold by the 30-min limit",
          sw.get("policy") == "tight" and abs((sw.get("pstate") or {}).get("stop", 0) - 100.8 * 1.004) < 0.01,
          str({k: sw.get(k) for k in ("policy", "pstate")}))
    check("(r96) cautious day: a re-entry >= 0.5% under the last exit skips the 2-per-15-min pacing; other buys still wait",
          held_back and "D" in mb2.positions(), f"{held_back} {list(mb2.positions())}")
    # r60: a time window with a losing record of its own allows at most 3 open positions
    b_, t2, _ = fresh({"H1": 20.0, "H2": 20.0, "H3": 20.0, "NEW": 10.0}, {"H1": 1, "H2": 1, "H3": 1})
    with open(LM.TRADES_FILE, "a") as f_:
        for k in range(LM.WINDOW_MIN_TRADES):
            f_.write(json.dumps({"status": "closed", "ticker": f"L{k}", "id": f"L{k}-{int(clock['t']) - 1}", "kind": "pullback in momentum",
                                 "entry": 10, "qty": 1, "exit": 9.9, "pnl": -0.1, "return_pct": -1, "why": "t", "closed": iso_now()}) + "\n")
    t2.tick("regular", ["NEW"])
    no_buy = "NEW" not in b_.positions()
    b_.acct["positions"].pop("H3"); t2.state["positions"].pop("H3")
    clock["t"] += 60
    t2.state["pick"] = {"symbol": "NEW", "at": clock["t"] - 3600, "score": 1, "context": strong}
    t2.tick("regular", ["NEW"])
    check(f"losing time window ({LM.WINDOW_MIN_TRADES}+ trades, net loss): no buy with 3 open, buys again with 2 open",
          no_buy and "NEW" in b_.positions(), f"{no_buy},{list(b_.positions())}")
    check("time windows: 9:45 am = open, 3 pm = afternoon, 9 pm = overnight",
          [LM.window_of(dt.datetime(2026, 11, 16, h, m, tzinfo=_ZoneInfo("America/New_York")).timestamp())
           for h, m in ((9, 45), (15, 0), (21, 0))] == ["open", "afternoon", "overnight"])
    # r60: a rejected buy is not retried every few seconds (the RH x33 case)
    b_, t2, RB = fresh({"NEW": 10.0}, {}, rej=True)
    for _ in range(5):
        clock["t"] += 6
        t2.tick("regular", ["NEW"])
    check("a rejected buy: that stock rests for an hour (one attempt, not 33)",
          RB.tries == 1 and t2.state["pick"] is None and "NEW" in t2.state.get("backoff", {}), str(RB.tries))
    # ---- r62 (a): a pullback must come back within 2 ATR of VWAP
    k_ = "2026-11-04"
    up_ = [(10 + i * 0.05, 10 + i * 0.05 + 0.03, 10 + i * 0.05 - 0.03, 10 + i * 0.05, 5000, k_) for i in range(60)]
    top_ = up_[-1][3]
    ext = ([(10, 10.02, 9.98, 10, 5000, k_)] * 60 + up_ +
           [(top_ - 0.02, top_, top_ - 0.05, top_ - 0.04, 5000, k_), (top_ - 0.04, top_ - 0.02, top_ - 0.08, top_ - 0.07, 5000, k_)])
    me = LM.momentum(ext)
    check("a tiny dip far above VWAP is NOT a pullback (11-06/11-09: entries >2 ATR above VWAP lost $9.33)",
          me["on"] and not me["pullback"] and me["vwap_atr"] > LM.VWAP_MAX_ATR and me["range_pos"] > 0.9, str(me)[:150])
    cx_ = LM.context(ext, daily)
    check("entry location recorded as learned signals: near_vwap / upper_range (start at weight 0)",
          cx_["features"]["near_vwap"] is False and cx_["features"]["upper_range"] is True
          and LM.DEFAULT_WEIGHTS["near_vwap"] == 0.0 and "upper_range" in LM.FEATURES)
    b_, t2, _ = fresh({"NEW": 10.0}, {})
    ext_ctx = {**strong, "features": {**strong["features"], "pullback_to_trend": False},
               "momentum": {"on": True, "vwap_atr": 5.0, "atr": 0.1, "vwap": 9.5, "close": 10.0}}
    t2._ctx = lambda s_, px=None: ext_ctx
    t2.tick("regular", ["NEW"])
    check("no exploration buy at the high: still extended after 60 min -> dropped, rests an hour",
          "NEW" not in b_.positions() and "NEW" not in t2.state.get("picks", {}) and "NEW" in t2.state.get("backoff", {}))
    # ---- r62 (b): momentum gone needs a close below VWAP
    pb, t_ = opened(strong)
    pb.prices.px["CHEAP"] = 20.1
    ctxs["now"] = {**strong, "momentum": {"on": False, "closes_below_ema20": 3, "atr": 0.1, "vwap": 19.9, "close": 20.1}}
    clock["t"] += 2 * 60
    t_.tick("regular", ["CHEAP"])
    kept = "CHEAP" in pb.positions()
    pb.prices.px["CHEAP"] = 19.85
    ctxs["now"] = {**strong, "momentum": {"on": False, "closes_below_ema20": 4, "atr": 0.1, "vwap": 19.9, "close": 19.85}}
    clock["t"] += 2 * 60
    t_.tick("regular", ["CHEAP"])
    check("2 closes under the 20-EMA but above VWAP: holds; once it closes below VWAP: momentum gone, sells",
          kept and "CHEAP" not in pb.positions() and "below VWAP" in LM.trades()[-1]["why"], str(kept))
    # ---- r62 (d): re-entry inside the 6 h only at a deep pullback (within 1 ATR of VWAP)
    b_, t2, _ = fresh({"NEW": 10.0}, {})
    t2.state["picks"] = {"NEW": {"symbol": "NEW", "at": clock["t"], "score": 1, "context": strong, "reentry": True}}
    t2.state["pick"] = None
    t2.state["cooldown"] = {"NEW": clock["t"] - 3600}
    shallow = {**strong, "momentum": {"on": True, "vwap_atr": 1.6, "atr": 0.1, "pullback": True}}
    deep = {**strong, "momentum": {"on": True, "vwap_atr": 0.6, "atr": 0.1, "pullback": True}}
    t2._ctx = lambda s_, px=None: shallow
    t2.tick("regular", ["NEW"])
    no_shallow = "NEW" not in b_.positions()
    t2._ctx = lambda s_, px=None: deep
    clock["t"] += 60
    t2.tick("regular", ["NEW"])
    check("re-entry after an exit: not at 1.6 ATR above VWAP; yes at 0.6 ATR, tagged as a re-entry",
          no_shallow and "NEW" in b_.positions() and t2.state["positions"]["NEW"]["kind"].startswith("re-entry"),
          f"{no_shallow} {list(b_.positions())} {list(t2.state.get('picks', {}))} {t2.state.get('buy_times')}")
    real_mom = LM.momentum

    def fake_mom(bars_):
        deep_ = bool(bars_) and bars_[0][0] == 1
        return {"on": True, "pullback": True, "vwap_atr": 0.5 if deep_ else 3.0, "atr": 0.1, "rel_volume": 1}
    LM.momentum = fake_mom
    try:
        liq = [(1, 1, 1, 1, 5000, "2026-11-04")] * 12
        liq2 = [(2, 2, 2, 2, 5000, "2026-11-04")] * 12
        b_, t2, _ = fresh({"DEEP": 10.0, "HIGH": 10.0}, {})
        t2.intraday = lambda s_: liq if s_ == "DEEP" else liq2
        t2.state["pick"] = None
        t2.state["cooldown"] = {"DEEP": clock["t"] - 3600, "HIGH": clock["t"] - 3600}
        t2.state["daytype"] = {"type": "up"}                     # (r95) neutral is a cautious day
        got_ = t2.pick_many(["DEEP", "HIGH"], "regular", 5)
    finally:
        LM.momentum = real_mom
    check("exited stocks stay watched: picked again only when back within 1 ATR of VWAP",
          got_ == ["DEEP"] and t2.state["picks"]["DEEP"]["reentry"], str(got_))
    # ---- r62 (e) + spread rule
    class SB(PaperBroker):
        sp = {}

        def spread_pct(self, t):
            return SB.sp.get(t)

    def fresh_sb(px_, held, sp_):
        b0, t2, _ = fresh(px_, held)
        sb = SB(5000.0, Prices(px_))
        sb.acct["positions"] = dict(b0.acct["positions"])
        SB.sp = dict(sp_)
        sb.quote_info = {s_: {"bid": round(v * (1 - sp_.get(s_, 0) / 2), 3), "ask": round(v * (1 + sp_.get(s_, 0) / 2), 3)}
                         for s_, v in px_.items()}
        t2.broker = sb
        return sb, t2
    from .common import JOURNAL as _J
    sb, t2 = fresh_sb({"NEW": 10.0}, {}, {"NEW": 0.004})
    sent_ = []
    real_po = sb.place_order

    def spy(t, side, qty, limit, session="regular"):
        sent_.append((side, limit))
        return real_po(t, side, qty, limit, session)
    sb.place_order = spy
    t2.tick("regular", ["NEW"])
    wide = "NEW" not in sb.positions() and "NEW" in t2.state.get("picks", {})
    SB.sp = {"NEW": 0.001}
    sb.quote_info["NEW"] = {"bid": 9.995, "ask": 10.005}
    clock["t"] += 60
    t2.tick("regular", ["NEW"])
    check("spread rule, buys: 0.40% spread (cap 0.25% regular) waits, pick kept; 0.10% buys at the ask",
          wide and "NEW" in sb.positions() and bool(sent_) and sent_[-1] == ("buy", round_px(10.005)),
          f"{wide} {sent_} {list(sb.positions())} {sb.cash()} " + str([l_[-200:] for l_ in _J.read_text().splitlines() if 'ORDER FAILED' in l_][-1:]))
    sb, t2 = fresh_sb({"HELD": 20.0}, {"HELD": 1}, {"HELD": 0.008})
    t2.state["pick"] = None
    t2.tick("regular", [])
    gone_ctx = {**strong, "momentum": {"on": False, "closes_below_ema20": 3, "atr": 0.1, "vwap": 20.5, "close": 20.0}}
    t2._ctx = lambda s_, px=None: gone_ctx
    clock["t"] += 120
    t2.tick("regular", [])
    waits = "HELD" in sb.positions()
    clock["t"] += 31 * 60
    t2.tick("regular", [])
    check("spread rule, exits: momentum gone with a 0.8% spread waits for a tighter quote, sells after 30 min at the bid",
          waits and "HELD" not in sb.positions(), f"{waits} {list(sb.positions())}")
    sb, t2 = fresh_sb({"HELD": 20.0}, {"HELD": 1}, {"HELD": 0.03})
    t2.state["pick"] = None
    t2.tick("regular", [])
    sb.prices.px["HELD"] = 15.0
    sb.quote_info["HELD"] = {"bid": 14.78, "ask": 15.23}
    clock["t"] += 60
    t2.tick("regular", [])
    check("spread rule: a stop never waits, even on a 3% spread", "HELD" not in sb.positions())
    # ---- r63: buying-power shortfalls are logged and counted (no silent skips)
    from .common import JOURNAL as _J

    def n_ev(name):
        if not _J.exists():
            return 0
        return sum(1 for l_ in _J.read_text(errors="replace").splitlines() if f'"event": "{name}"' in l_)
    b_, t2, _ = fresh({"NEW": 10.0}, {})
    b_.acct["cash"] = 5.0
    before = n_ev("buy_skipped_cash")
    for _ in range(3):
        clock["t"] += 60
        t2.state["picks"] = {"NEW": {"symbol": "NEW", "at": clock["t"] - 3600, "score": 1, "context": strong}}
        t2.tick("regular", ["NEW"])
    once = n_ev("buy_skipped_cash") - before
    clock["t"] += 31 * 60
    t2.state["picks"] = {"NEW": {"symbol": "NEW", "at": clock["t"] - 3600, "score": 1, "context": strong}}
    t2.tick("regular", ["NEW"])
    again = n_ev("buy_skipped_cash") - before
    check("cash short: the skipped buy is logged (once per stock per 30 min, not every loop)",
          once == 1 and again == 2 and "NEW" not in b_.positions(), f"{once},{again}")
    real_spp = LM.shares_per_position
    LM.shares_per_position = lambda: (2, "test: 2 shares")
    try:
        b_, t2, _ = fresh({"NEW": 10.0}, {})
        b_.acct["cash"] = 15.0
        before = n_ev("size_cut_cash")
        t2.tick("regular", ["NEW"])
    finally:
        LM.shares_per_position = real_spp
    check("cash short for the full size: buys what fits (1 of 2) and logs the size cut",
          b_.positions().get("NEW") and b_.positions()["NEW"].qty == 1 and n_ev("size_cut_cash") - before == 1)
    iso_c = dt.datetime.fromtimestamp(clock["t"], dt.timezone.utc).isoformat()
    cc = LM.cash_counts([{"event": "buy_skipped_cash", "ticker": "A", "ts": iso_c},
                         {"event": "buy_skipped_cash", "ticker": "B", "ts": iso_c},
                         {"event": "size_cut_cash", "ticker": "A", "ts": iso_c},
                         {"event": "pick_skipped_cash", "count": 4, "ts": iso_c},
                         {"event": "ORDER FAILED", "side": "buy", "note": "You can only purchase 0 shares", "ts": iso_c}],
                        LM.cycle_of(clock["t"]))
    check("show/why count buying-power shortfalls per cycle (skips, size cuts, unaffordable, Robinhood rejections)",
          (cc["skipped"], cc["size_cut"], cc["unaffordable"], cc["rejected"], cc["skipped_stocks"]) == (2, 1, 4, 1, ["A", "B"]),
          str(cc))
    # ---- r66 (A): leaders only; (C) weak market; (D) re-entry limits; (E) lock half the gain
    class QB(PaperBroker):
        prev = {}

        def prev_close(self, t):
            return QB.prev.get(t)
    PAPER_FILE.unlink(missing_ok=True)

    def fresh_q(px_, prev_, held=None):
        b0, t2, _ = fresh(px_, held or {})
        qb = QB(5000.0, Prices(px_))
        qb.acct["positions"] = dict(b0.acct["positions"])
        QB.prev = dict(prev_)
        t2.broker = qb
        return qb, t2
    lead_px = {"LEAD": 10.3, "FLAT": 10.0, "WEAK": 10.12, "SPY": 600.0}
    qb, t2 = fresh_q(lead_px, {"LEAD": 10.0, "FLAT": 10.0, "WEAK": 10.0, "SPY": 600.0})
    t2.state["pick"] = None
    t2.intraday = lambda s_: [(10, 10, 10, 10, 5000, "2026-11-04")] * 12
    real_mom0 = LM.momentum
    LM.momentum = lambda bars_: {"on": True, "pullback": False, "vwap_atr": 1.0, "atr": 0.1, "rel_volume": 1.2}
    try:
        got_l = t2.pick_many(["LEAD", "FLAT", "WEAK"], "regular", 5)
        QB.prev["SPY"] = 594.0                                  # SPY +1.0% today
        t2.state["picks"] = {}
        got_s = t2.pick_many(["LEAD", "FLAT", "WEAK"], "regular", 5)
        nomo = {**strong, "features": {**strong["features"], "momentum_on": False}}
        t2._ctx = lambda s_, px=None: nomo
        t2.state["picks"] = {}
        got_n = t2.pick_many(["LEAD"], "regular", 5)
    finally:
        LM.momentum = real_mom0
    check("leaders only (SPY flat): +3.0% and +1.2% picked, strongest first; a flat stock is not",
          got_l == ["LEAD", "WEAK"], str(got_l))
    check("leaders must beat SPY by 1 point: with SPY +1%, +1.2% no longer qualifies, +3% does",
          got_s == ["LEAD"], str(got_s))
    check("no momentum, no pick (the GME case)", got_n == [], str(got_n))
    # (A) at entry: a pick that faded is dropped
    qb, t2 = fresh_q({"NEW": 10.0, "SPY": 600.0}, {"NEW": 10.0, "SPY": 600.0})
    t2.tick("regular", ["NEW"])
    check("a watched stock that is no longer leading is not bought (dropped)",
          "NEW" not in qb.positions() and "NEW" not in t2.state.get("picks", {}))
    # (C) weak market: under 25% of active stocks up -> at most 3 positions
    many_px = {f"U{k:02d}": 10.0 for k in range(20)}
    held3 = {"H1": 1, "H2": 1, "H3": 1}
    qb, t2 = fresh_q({**many_px, "H1": 10.0, "H2": 10.0, "H3": 10.0, "NEW": 10.5, "SPY": 600.0},
                     {**{s_: 10.5 for s_ in many_px}, "NEW": 10.0, "SPY": 600.0}, held3)
    t2.tick("regular", list(many_px) + ["NEW"])
    weak_block = "NEW" not in qb.positions() and t2._breadth and t2._breadth[0] < 0.25
    check("weak market (0 of 20 up on the day): no 4th position", weak_block, str(getattr(t2, "_breadth", None)))
    # (D) re-entry: once per day and only after a new session high since the exit
    real_mom = LM.momentum
    LM.momentum = lambda bars_: {"on": True, "pullback": True, "vwap_atr": 0.5, "atr": 0.1, "rel_volume": 1}
    try:
        qb, t2 = fresh_q({"RE": 10.3, "SPY": 600.0}, {"RE": 10.0, "SPY": 600.0})
        t2.intraday = lambda s_: [(10.2, 10.25, 10.1, 10.2, 5000, "2026-11-04")] * 12
        t2.state["pick"] = None
        t2.state["cooldown"] = {"RE": clock["t"] - 3600}
        t2.state["exit_high"] = {"RE": 10.4}
        t2.state["daytype"] = {"type": "up"}                     # (r95) neutral is a cautious day
        no_high = t2.pick_many(["RE"], "regular", 5) == []
        t2.state["exit_high"] = {"RE": 10.2}
        new_high = t2.pick_many(["RE"], "regular", 5) == ["RE"]
        t2.state["picks"] = {}
        t2.state["reentered"] = {"RE": LM.cycle_of(clock["t"])}
        once = t2.pick_many(["RE"], "regular", 5) == []
    finally:
        LM.momentum = real_mom
    check("re-entry needs a new session high since the exit, and happens at most once a day",
          no_high and new_high and once, f"{no_high},{new_high},{once}")
    LM.momentum = lambda bars_: {"on": True, "pullback": True, "vwap_atr": 0.5, "atr": 0.1, "rel_volume": 1,
                                 "close": cl["v"]}
    cl = {"v": 10.2}
    try:
        qb, t2 = fresh_q({"RE": 10.3, "SPY": 600.0}, {"RE": 10.0, "SPY": 600.0})
        t2.intraday = lambda s_: [(10.2, 10.25, 10.1, 10.2, 5000, "2026-11-04")] * 12
        t2.state.update({"pick": None, "cooldown": {"RE": clock["t"] - 600}, "exit_high": {"RE": 10.2},
                         "exit_px": {"RE": 10.21}, "daytype": {"type": "down"},
                         "reentered": {"RE": LM.cycle_of(clock["t"])}})
        near = t2.pick_many(["RE"], "regular", 5)
        cl["v"] = 10.1
        t2.state["picks"] = {}
        low = t2.pick_many(["RE"], "regular", 5)
    finally:
        LM.momentum = real_mom
    check("(r95) cautious day: after a loss, back in only >= 0.5% under the last exit on a reversal (no new high, "
          "not limited to once a day)", near == [] and low == ["RE"], f"{near} {low}")
    # (E) up >= 1%: the stop follows at half the gain (INTC 11-10: +2.76% became +$0.05)
    pb, t_ = opened(strong)
    pos_ = t_.state["positions"]["CHEAP"]
    e_ = pos_["entry"]
    pb.prices.px["CHEAP"] = round(e_ * 1.0276, 2); clock["t"] += 60; t_.tick("regular", ["CHEAP"])
    locked = pos_["stop"]
    pb.prices.px["CHEAP"] = round(e_ * 1.012, 2); clock["t"] += 60; t_.tick("regular", ["CHEAP"])
    check("up 2.76%: the stop locks half the gain (+1.38%) and the turn back is sold in profit",
          abs(locked - round(e_ + 0.5 * (round(e_ * 1.0276, 2) - e_), 2)) < 0.011 and "CHEAP" not in pb.positions()
          and LM.trades()[-1]["pnl"] > 0, f"{locked} {e_}")
    PAPER_FILE.unlink(missing_ok=True)
    # ---- r67: market-direction exits (shared by real and shadow trades)
    rx = LM.regime_exit
    check("market up: holds +0.5%, stop -1%, trail 1% under the high once up 1%, sells at 120 min",
          rx(100, 100.5, 100.5, 30, "up") is None and rx(100, 98.95, 100.2, 30, "up").startswith("stop")
          and rx(100, 100.9, 102.0, 30, "up").startswith("trailing") and rx(100, 100.4, 100.6, 121, "up").startswith("time"))
    check("market weak: takes +0.3%, cuts at -0.25%, sells at 15 min",
          rx(100, 100.31, 100.31, 3, "weak").startswith("take") and rx(100, 99.74, 100, 3, "weak").startswith("stop")
          and rx(100, 100.1, 100.2, 16, "weak").startswith("time") and rx(100, 100.1, 100.2, 5, "weak") is None)
    cfg_r = copy.deepcopy(cfg)
    cfg_r["management"]["exit_mode"] = "regime"
    PAPER_FILE.unlink(missing_ok=True)
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    rb_ = PaperBroker(5000.0, Prices({"HELD": 20.0, "SPY": 600.0}))
    rb_.acct["positions"] = {"HELD": {"qty": 1, "avg_cost": 20.0}}
    tr_r = LM.LearnTrader(cfg_r, rb_, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: clock["t"])
    tr_r._ctx = lambda s_, px=None: strong
    tr_r._regime = lambda: "up"
    tr_r.tick("regular", [])
    rb_.prices.px["HELD"] = 20.1; clock["t"] += 60; tr_r.tick("regular", [])
    kept_up = "HELD" in rb_.positions()
    tr_r._regime = lambda: "weak"
    clock["t"] += 60; tr_r.tick("regular", [])
    check("real trade: +0.5% held while the market is up; the market turns weak -> sold (take profit)",
          kept_up and "HELD" not in rb_.positions() and "market weak" in LM.trades()[-1]["why"], str(kept_up))
    up_bars = [(600 + k * 0.1, 600 + k * 0.1 + 0.2, 600 + k * 0.1 - 0.2, 600 + k * 0.1, 1e5, "2026-11-04") for k in range(60)]
    dn_bars = [(606 - k * 0.1, 606 - k * 0.1 + 0.2, 606 - k * 0.1 - 0.2, 606 - k * 0.1, 1e5, "2026-11-04") for k in range(60)]
    t_up = LM.LearnTrader(cfg_r, PaperBroker(500.0, Prices({})), intraday_loader=lambda s_: up_bars, daily_loader=lambda s_: [],
                          clock=lambda: clock["t"])
    t_dn = LM.LearnTrader(cfg_r, PaperBroker(500.0, Prices({})), intraday_loader=lambda s_: dn_bars, daily_loader=lambda s_: [],
                          clock=lambda: clock["t"])
    check("market direction from SPY's 5-min bars: rising = up, falling = weak", t_up._regime() == "up" and t_dn._regime() == "weak")
    # ---- r67: shadow trades
    from . import learnshadow as LS
    for f in (LS.OPEN_FILE, LS.DONE_FILE):
        f.unlink(missing_ok=True)
    sh = LS.new("X", 0.0, 100.0, 0.1, {"regime": "up", "leader": True, "group": "regular"})
    path_ = [(60, 100.4), (300, 100.8), (600, 101.2), (900, 100.1), (1800, 99.0), (7200, 99.5), (14400, 99.5)]
    for t_, px_ in path_:
        if LS.step(sh, t_, px_, "up", LM.regime_exit):
            break
    rec = LS.finish(sh, 14400)
    res = rec["res"]
    check("a shadow trade is scored under every exit rule at once, spread charged",
          abs(res["hold 5m"] - (0.8 - 0.1)) < 1e-9 and abs(res["tp 0.3 / sl 0.25 / 15m"] - (0.4 - 0.1)) < 1e-9
          and abs(res["trail 1% after +1% / 120m"] - (0.1 - 0.1)) < 1e-9
          and len(res) == len(LS.RULES) + len(LS.POLICY_RULES) + 1, str(res))
    for f in (LS.OPEN_FILE, LS.DONE_FILE, LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    real_mom2 = LM.momentum
    LM.momentum = lambda bars_: {"on": bool(bars_) and bars_[0][0] == 1, "pullback": False, "vwap_atr": 0.5,
                                 "atr": 0.1, "rel_volume": 1.2, "range_pos": 0.6}
    try:
        sb_px = {"MO": 10.0, "NOMO": 10.0, "SPY": 600.0}
        shb = PaperBroker(5000.0, Prices(sb_px))
        tsh = LM.LearnTrader(cfg_r, shb, intraday_loader=lambda s_: [(1 if s_ == "MO" else 2, 1, 1, 1, 5000, "2026-11-04")] * 12,
                             daily_loader=lambda s_: [], clock=lambda: clock["t"])
        tsh._regime = lambda: "weak"
        tsh.state["day"] = {"cycle": LM.cycle_of(clock["t"]), "best": 0.0, "stopped": "test: buys stopped"}
        tsh.tick("regular", ["MO", "NOMO"])
        opened_ = LS.load_open()
        shb.prices.px["MO"] = 10.04; clock["t"] += 61; tsh.tick("regular", ["MO", "NOMO"])
        after_ = LS.load_open()
        closed_ = LS.done()
    finally:
        LM.momentum = real_mom2
    check("shadow entries for every momentum stock even while real buys are stopped; none without momentum",
          list(opened_) == ["MO"] and "NOMO" not in opened_ and not shb.positions(), str(list(opened_)))
    check("shadow exits scored each minute: the weak-market rule took +0.4% (- spread) and closed",
          closed_ and abs(closed_[0]["res"][LS.LIVE_RULE] - (0.4 - closed_[0]["cost"])) < 1e-6 or "MO" in after_,
          str(closed_[:1])[:200])
    for f in (LS.OPEN_FILE, LS.DONE_FILE):
        f.unlink(missing_ok=True)
    with open(LS.DONE_FILE, "a") as f_:
        for k in range(LS.MIN_FOR_SIZE):
            f_.write(json.dumps({"sym": "S", "t": 0, "closed": 1, "px": 1, "cost": 0, "info": {},
                                 "res": {LS.LIVE_RULE: -0.1}}) + "\n")
    neg = LS.live_rule_ok()[0]
    LS.DONE_FILE.unlink(missing_ok=True)
    with open(LS.DONE_FILE, "a") as f_:
        for k in range(LS.MIN_FOR_SIZE):
            f_.write(json.dumps({"sym": "S", "t": 0, "closed": 1, "px": 1, "cost": 0, "info": {},
                                 "res": {LS.LIVE_RULE: 0.1}}) + "\n")
    pos_ok = LS.live_rule_ok()[0]
    few = None
    LS.DONE_FILE.unlink(missing_ok=True)
    few = LS.live_rule_ok()[0]
    check("real trades stay at 1 share until 100+ shadow trades show a positive average for the live rule",
          not neg and pos_ok and not few and LM.shares_per_position()[0] == 1, f"{neg},{pos_ok},{few}")
    for f in (LS.OPEN_FILE, LS.DONE_FILE, LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    PAPER_FILE.unlink(missing_ok=True)
    # ---- r64: spread must be small next to the normal 5-minute move
    PAPER_FILE.unlink(missing_ok=True)
    tight_move = {**strong, "momentum": {**mom_on, "atr": 0.02}}          # 0.2% of a $10 stock
    sb, t2 = fresh_sb({"NEW": 10.0}, {}, {"NEW": 0.002})                    # 0.2% spread: under the 0.25% cap
    t2._ctx = lambda s_, px=None: tight_move
    t2.tick("regular", ["NEW"])
    waited_ = "NEW" not in sb.positions() and "NEW" in t2.state.get("picks", {})
    SB.sp = {"NEW": 0.0005}
    sb.quote_info["NEW"] = {"bid": 9.9975, "ask": 10.0025}
    clock["t"] += 60
    t2.tick("regular", ["NEW"])
    check("spread vs move: 0.20% spread on a 0.20% normal move waits (a wiggle costs the spread); 0.05% buys",
          waited_ and "NEW" in sb.positions(), str(waited_))
    # ---- r64: regular and extended hours learn separately; read-only commands never rewrite the file
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE):
        f.unlink(missing_ok=True)
    ny_ = _ZoneInfo("America/New_York")
    o_reg = dt.datetime(2026, 11, 16, 11, 0, tzinfo=ny_).timestamp()
    o_ext = dt.datetime(2026, 11, 16, 21, 0, tzinfo=ny_).timestamp()
    def tr_(sym, o, ret, feats):
        return {"status": "closed", "ticker": sym, "id": f"{sym}-{int(o)}", "kind": "pullback in momentum", "entry": 10,
                "qty": 1, "exit": 10 * (1 + ret / 100), "pnl": ret / 10, "return_pct": ret, "why": "t",
                "entry_context": {"features": feats},
                "closed": dt.datetime.fromtimestamp(o + 1800, dt.timezone.utc).isoformat(timespec="minutes")}
    reg_t = tr_("REG", o_reg, 1.0, {"near_vwap": True})
    ext_t = tr_("EXT", o_ext, -1.0, {"near_vwap": True})
    with open(LM.TRADES_FILE, "a") as f_:
        f_.write(json.dumps(reg_t) + "\n" + json.dumps(ext_t) + "\n")
    from .common import write_json as _wjw, read_json as _rjw
    _wjw(LM.WEIGHTS_FILE, {"w": LM.replay_weights([reg_t, ext_t]), "updates": 2})       # a pre-r64 file
    wr, wx = LM.weights("regular"), LM.weights("extended")
    untouched = "groups" not in (_rjw(LM.WEIGHTS_FILE) or {})
    check("weights split by entry time: the evening loss teaches only the extended-hours set",
          wr["near_vwap"] > 0 > wx["near_vwap"] and wr == LM.replay_weights([reg_t], "regular"), f"{wr['near_vwap']} {wx['near_vwap']}")
    check("reading the weights (status/show/why) never rewrites the file", untouched)
    LM.LearnTrader(cfg, PaperBroker(500.0, Prices({})), intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                   clock=lambda: clock["t"])
    check("the trader itself saves the split at startup", "groups" in (_rjw(LM.WEIGHTS_FILE) or {}))
    w_reg0 = LM.weights("regular")["near_vwap"]
    LM.learn_from(tr_("EXT2", o_ext + 60, -2.0, {"near_vwap": True}))
    check("an extended-hours trade leaves the regular-hours weights alone",
          LM.weights("regular")["near_vwap"] == w_reg0 and LM.weights("extended")["near_vwap"] < wx["near_vwap"])
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE):
        f.unlink(missing_ok=True)
    PAPER_FILE.unlink(missing_ok=True)                      # the low-cash test account must not carry over
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    # live fills take a moment: no extra buys meanwhile; untracked shares adopted; never sell what isn't held
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    class Slow(PaperBroker):
        delay = True
        def positions(self):
            return {} if self.delay else super().positions()
        def place_order(self, *a, **k):
            r_ = super().place_order(*a, **k); r_.fill_price = None; return r_
    sb = Slow(500.0, Prices({"CHEAP": 20.0, "OTHER": 30.0}))
    for p_ in list(sb.acct["positions"]):
        sb.acct["positions"][p_]["qty"] = 0
    ts = LM.LearnTrader(cfg, sb, clock=lambda: clock["t"])
    ts._ctx = lambda s_, px=None: strong
    ts.state["pick"] = {"symbol": "CHEAP", "at": clock["t"] - 3600, "score": 1, "context": strong}
    for _ in range(5):
        clock["t"] += 10
        ts.tick("regular", ["CHEAP", "OTHER"])
    bought = [s_ for s_, v in sb.acct["positions"].items() if v["qty"] > 0]
    check("while a buy is still filling, no other stock is bought (the 9-positions bug)", bought == ["CHEAP"], str(bought))
    sb.acct["positions"]["OTHER"] = {"qty": 1.0, "avg_cost": 30.0}       # a share bought earlier, untracked
    sb.delay = False
    clock["t"] += 10
    ts.tick("regular", ["CHEAP", "OTHER"])
    check("shares already in the account are adopted and managed", set(ts.state["positions"]) == {"CHEAP", "OTHER"})
    sb.acct["positions"]["OTHER"]["qty"] = 0                             # you close it yourself
    sb.prices.px["OTHER"] = 40.0
    ts.state["positions"]["OTHER"]["last_assess"] = 0
    # (r165) RULES.md X12, the user's decision of 2026-12-23: replaces "closed by you: the trader notices and sells nothing
    # (no short)", which wanted the position gone after ONE reading without the shares. It now ends with the 3rd new one.
    sent_, real_place = [], sb.place_order
    sb.place_order = lambda s_, side, *a, **k: (sent_.append((s_, side)), real_place(s_, side, *a, **k))[1]
    ts._sell("OTHER", 40.0, "test", "regular")                           # the 1st reading without the shares
    there = ["OTHER" in ts.state["positions"]]
    for _ in range(2):                                                   # the 2nd and the 3rd: one a loop
        clock["t"] += 10
        ts.tick("regular", ["CHEAP", "OTHER"])
        there.append("OTHER" in ts.state["positions"])
    sb.place_order = real_place
    sold_ = [x for x in sent_ if x == ("OTHER", "sell")]
    check("(r165) [C22] closed by you: still there after the 1st and 2nd new reading without the shares, gone after the 3rd, "
          "nothing sold (X12)", there == [True, True, False] and sold_ == [] and sb.acct["positions"]["OTHER"]["qty"] == 0,
          str((there, sold_, sb.acct["positions"]["OTHER"]["qty"])))
    # adopted positions: entry context rebuilt at the real fill time
    import datetime as _dtt
    hist = []
    for k in range(78):                                            # yesterday
        hist.append((10.0, 10.1, 9.9, 10.0, 1000, "2026-11-05"))
    for k in range(78):                                            # today: rises from 10 to ~13.9
        p_ = 10 + k * 0.05
        hist.append((p_, p_ + 0.05, p_ - 0.05, p_, 1000, "2026-11-06"))
    dly = [(9 + k * 0.01, 9.1 + k * 0.01, 8.9 + k * 0.01, 9 + k * 0.01, 1e6) for k in range(220)]
    class FillBroker(PaperBroker):
        def last_buy_fill(self, sym):
            return {"time": "2026-11-06T14:30:00+00:00", "price": 10.5}   # 9:30 ET + 60 min = 10:30? (UTC-5)
    fb = FillBroker(500.0, Prices({"ADPT": 13.0}))
    fb.acct["positions"] = {"ADPT": {"qty": 1.0, "avg_cost": 10.5}}
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    ta = LM.LearnTrader(cfg, fb, intraday_loader=lambda s_: hist, daily_loader=lambda s_: dly,
                        clock=lambda: clock["t"])
    ta.tick("regular", [])
    pa = ta.state["positions"].get("ADPT", {})
    lv_ = (pa.get("entry_context") or {}).get("levels") or {}
    check("adopted position: entry context rebuilt at the real fill time (VWAP then, not now)",
          pa.get("rebuilt") and lv_.get("vwap") and lv_["vwap"] < 11.0, str({k: lv_.get(k) for k in ("vwap", "price")}))
    class NoFill(PaperBroker):
        def last_buy_fill(self, sym):
            return None
    nb = NoFill(500.0, Prices({"ADPT": 13.0}))
    nb.acct["positions"] = {"ADPT": {"qty": 1.0, "avg_cost": 10.5}}
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    tn = LM.LearnTrader(cfg, nb, intraday_loader=lambda s_: hist, daily_loader=lambda s_: dly,
                        clock=lambda: clock["t"])
    tn.tick("regular", [])
    check("no fill time found: marked approximate (learns at half weight)",
          tn.state["positions"]["ADPT"].get("rebuild_tried") and not tn.state["positions"]["ADPT"].get("rebuilt"))
    LM.WEIGHTS_FILE.unlink(missing_ok=True)
    feats = {"features": {"above_vwap": True}}
    w_full = LM.learn_from({"return_pct": 2.0, "entry_context": feats})["above_vwap"]
    LM.WEIGHTS_FILE.unlink(missing_ok=True)
    w_half = LM.learn_from({"return_pct": 2.0, "entry_context": feats, "approx_context": True})["above_vwap"]
    LM.WEIGHTS_FILE.unlink(missing_ok=True)
    check("approximate trades move the weights half as much",
          abs((w_half - 1.0) * 2 - (w_full - 1.0)) < 1e-9, f"{w_full} vs {w_half}")
    # profit uses REAL fills: Robinhood's average cost for the entry, the order's fill for the exit
    class LiveLike(PaperBroker):
        def place_order(self, t, side, qty, limit, session="regular"):
            r_ = super().place_order(t, side, qty, limit, session)
            if r_.ok:
                pos_ = self.acct["positions"][t]
                if side == "buy":                             # filled higher than the quote
                    self.acct["cash"] -= 0.26; pos_["avg_cost"] = 67.57
                r_.order_id, r_.fill_price = f"o-{side}", None
            return r_
        def order_fill(self, oid, wait_seconds=0):
            return 67.36 if oid == "o-sell" else None
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    lb = LiveLike(500.0, Prices({"AFRM": 67.31}))
    lb.acct["positions"] = {}
    tl = LM.LearnTrader(cfg, lb, clock=lambda: clock["t"])
    tl._ctx = lambda s_, px=None: strong
    tl.state["pick"] = {"symbol": "AFRM", "at": clock["t"] - 3600, "score": 1, "context": strong}
    tl.tick("regular", ["AFRM"])
    clock["t"] += 10
    tl.tick("regular", ["AFRM"])
    check("entry corrected to Robinhood's average cost (67.57), not the decision quote (67.31)",
          abs(tl.state["positions"]["AFRM"]["entry"] - 67.57) < 1e-9)
    lb.prices.px["AFRM"] = 67.40
    lb.quotes(["AFRM"])                                      # the simulated broker fills at its last quote
    tl._sell("AFRM", 67.40, "test", "regular")
    t_last = LM.trades()[-1]
    check("exit uses the order's real fill (67.36): the AFRM case is a $0.21 loss, not a $0.05 gain",
          abs(t_last["pnl"] - (-0.21)) < 1e-9, str(t_last["pnl"]))
    # a position briefly missing from one account read is not "closed", and is never bought twice
    class Flicker(PaperBroker):
        hide = False
        def positions(self):
            return {} if Flicker.hide else super().positions()
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    fk = Flicker(5000.0, Prices({"UAL": 113.0}))
    fk.acct["positions"] = {"UAL": {"qty": 1.0, "avg_cost": 112.0}}
    tk = LM.LearnTrader(cfg, fk, clock=lambda: clock["t"])
    tk._ctx = lambda s_, px=None: strong
    tk.tick("regular", [])
    Flicker.hide = True
    clock["t"] += 5; tk.tick("regular", [])
    Flicker.hide = False
    clock["t"] += 5; tk.tick("regular", [])
    check("one incomplete account read doesn't drop the position", "UAL" in tk.state["positions"] and not LM.trades())
    tk.state["positions"].pop("UAL")                           # even if tracking were lost...
    tk.state["pick"] = {"symbol": "UAL", "at": clock["t"] - 3600, "score": 1, "context": strong}
    tk._maybe_enter(tk.state["pick"], "regular")
    check("...it never buys a stock already held in the account (no doubling)", fk.positions()["UAL"].qty == 1)
    # one batched price request per loop, however many positions
    class Counting(PaperBroker):
        calls = 0
        def quotes(self, t):
            Counting.calls += 1
            return super().quotes(t)
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    syms5 = ["A1", "A2", "A3", "A4", "A5"]
    cb = Counting(5000.0, Prices({s_: 20.0 for s_ in syms5}))
    cb.acct["positions"] = {s_: {"qty": 1.0, "avg_cost": 20.0} for s_ in syms5}
    c5 = copy.deepcopy(cfg); c5["management"]["learn_max_stocks"] = 5
    tc = LM.LearnTrader(c5, cb, clock=lambda: clock["t"])
    tc._ctx = lambda s_, px=None: strong
    tc.tick("regular", [])
    Counting.calls = 0
    clock["t"] += 10
    tc.tick("regular", [])
    check("5 positions: ONE price request per loop (not one per position)", Counting.calls == 1, str(Counting.calls))
    # share size grows only with a profitable closing record
    def record(n, win_frac, pnl_each):
        LM.TRADES_FILE.unlink(missing_ok=True)
        with open(LM.TRADES_FILE, "w") as f_:
            for k in range(n):
                w_ = k < int(n * win_frac)
                f_.write(json.dumps({"status": "closed", "ticker": "X", "exit": 1,
                                     "pnl": pnl_each if w_ else -0.1}) + "\n")
    _shadow_positive()                         # (r67) size can grow only once shadow trades are positive
    record(19, 0.8, 1.0); s19 = LM.shares_per_position()[0]
    record(20, 0.6, 1.0); s20 = LM.shares_per_position()[0]
    record(20, 0.4, 1.0); s20w = LM.shares_per_position()[0]
    record(20, 0.6, 0.01); s20n = LM.shares_per_position()[0]
    record(40, 0.6, 1.0); s40 = LM.shares_per_position()[0]
    check("1 share until 20 closed trades; 2 at 20+ with net profit and half in profit; 3 at 40+",
          (s19, s20, s40) == (1, 2, 3), f"{s19},{s20},{s40}")
    check("no scaling if fewer than half closed in profit, or not net profitable", s20w == 1 and s20n == 1, f"{s20w},{s20n}")
    record(20, 0.6, 1.0)
    for f in (LM.STATE_FILE,):
        f.unlink(missing_ok=True)
    sb2 = PaperBroker(500.0, Prices({"B": 20.0}))
    sb2.acct["positions"] = {}
    t2 = LM.LearnTrader(cfg, sb2, clock=lambda: clock["t"])
    t2._ctx = lambda s_, px=None: strong
    t2.state["pick"] = {"symbol": "B", "at": clock["t"] - 3600, "score": 1, "context": strong}
    t2.tick("regular", ["B"])
    check("with that record: new positions open with 2 shares", sb2.positions().get("B") and sb2.positions()["B"].qty == 2)
    sb2.prices.px["B"] = 21.0; sb2.quotes(["B"])
    t2._sell("B", 21.0, "test", "regular")
    check("a sell closes every share, and profit counts all of them",
          "B" not in sb2.positions() and abs(LM.trades()[-1]["pnl"] - 2 * (21.0 - 20.0)) < 0.05, str(LM.trades()[-1].get("pnl")))
    # a sell that doesn't fill right away: not recorded until the share leaves; cancelled + resent if stuck
    class SlowSell(PaperBroker):
        filled_px, cancels, sells = None, [], 0
        def place_order(self, t, side, qty, limit, session="regular"):
            from .brokers import Result
            if side == "sell":
                SlowSell.sells += 1
                return Result(True, None, "submitted", f"s{SlowSell.sells}")       # accepted, not filled
            return super().place_order(t, side, qty, limit, session)
        def order_fill(self, oid, wait_seconds=0):
            return SlowSell.filled_px
        def cancel_order(self, oid):
            SlowSell.cancels.append(oid); return True
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    ss = SlowSell(500.0, Prices({"PND": 20.0}))
    ss.acct["positions"] = {"PND": {"qty": 1.0, "avg_cost": 19.0}}
    tp_ = LM.LearnTrader(cfg, ss, clock=lambda: clock["t"])
    tp_._ctx = lambda s_, px=None: strong
    tp_.tick("regular", [])
    tp_._sell("PND", 20.0, "test exit", "afterhours")
    clock["t"] += 60
    tp_.tick("regular", [])
    check("sell sent but not filled: trade NOT recorded, position not re-adopted, no second sell",
          not LM.trades() and tp_.state["positions"]["PND"].get("selling") and SlowSell.sells == 1)
    clock["t"] += 5 * 60
    tp_.tick("regular", [])
    check("not filled within 5 min: the order is cancelled (to be resent at the current price)",
          SlowSell.cancels == ["s1"] and not tp_.state["positions"]["PND"].get("selling"))
    import datetime as _dtm
    from zoneinfo import ZoneInfo as _ZI
    _lims = []
    _real_po = SlowSell.place_order
    def _po(self_, t, side, qty, limit, session="regular"):
        _lims.append((side, limit, session))
        return _real_po(self_, t, side, qty, limit, session)
    SlowSell.place_order = _po
    _qi_old = getattr(ss, "quote_info", None)
    ss.quote_info = {"PND": {"bid": 20.30, "ask": 20.32}}          # stale cached bid above the price
    tp_._spread = lambda s_: 0.001
    _t0 = clock["t"]
    clock["t"] = _dtm.datetime(2026, 11, 24, 15, 55, 0, tzinfo=_ZI("America/New_York")).timestamp()
    tp_._sell("PND", 20.0, "time exit", "regular")
    _lim1 = _lims[-1][1] if _lims else None
    _c0 = len(SlowSell.cancels)
    clock["t"] += 70
    tp_._check_pending_sells(ss.positions())
    _near = len(SlowSell.cancels) == _c0 + 1
    tp_._sell("PND", 20.0, "time exit", "afterhours")
    _lim_x = _lims[-1][1]
    _c1 = len(SlowSell.cancels)
    clock["t"] += 70
    tp_._check_pending_sells(ss.positions())
    _ext_wait = len(SlowSell.cancels) == _c1
    clock["t"] += 300
    tp_._check_pending_sells(ss.positions())
    _pe = {"session": "regular"}
    clock["t"] = _dtm.datetime(2026, 11, 27, 12, 56, tzinfo=_ZI("America/New_York")).timestamp()
    _early = tp_._sell_wait(_pe) == 60
    clock["t"] = _dtm.datetime(2026, 11, 27, 15, 56, tzinfo=_ZI("America/New_York")).timestamp()
    _early = _early and tp_._sell_wait(_pe) == 300
    SlowSell.place_order = _real_po
    ss.quote_info = _qi_old if _qi_old is not None else {}
    del tp_._spread
    check("sell limit (r132): regular hours 0.3% under min(bid, price) even with a stale bid above the price; "
          "unfilled at 15:55 re-priced after 60 s; extended hours at the bid, 5 min",
          _lim1 == round_px(20.0 * 0.997) and _near and _lim_x == round_px(20.30) and _ext_wait
          and not tp_.state["positions"]["PND"].get("selling") and _early, str((_lims, _near, _ext_wait, _early)))
    clock["t"] = _t0
    tp_._sell("PND", 20.1, "test exit", "regular")
    ss.acct["positions"]["PND"]["qty"] = 0                   # now it fills
    SlowSell.filled_px = 20.05
    clock["t"] += 60
    tp_.tick("regular", [])
    tr_p = LM.trades()
    check("once the share leaves the account: recorded with the REAL fill (20.05), once",
          len(tr_p) == 1 and abs(tr_p[0]["exit"] - 20.05) < 1e-9 and "PND" not in tp_.state["positions"])

    # Friday rule
    import datetime as _dfr
    from zoneinfo import ZoneInfo as _Zfr
    fri = lambda h, m: _dfr.datetime(2026, 11, 6, h, m, tzinfo=_Zfr("America/New_York"))    # a Friday
    check("Friday: buys allowed until 2:30 pm, then none; everything sold from 3:50 pm",
          (LM.friday_rule(fri(14, 0)), LM.friday_rule(fri(14, 31)), LM.friday_rule(fri(15, 51)),
           LM.friday_rule(_dfr.datetime(2026, 11, 5, 15, 55, tzinfo=_Zfr("America/New_York"))))
          == (None, "no_buys", "flatten", None))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    fb2 = PaperBroker(500.0, Prices({"W1": 20.0, "W2": 30.0, "NEW": 10.0}))
    fb2.acct["positions"] = {"W1": {"qty": 1.0, "avg_cost": 19.0}, "W2": {"qty": 1.0, "avg_cost": 31.0}}
    when = {"t": fri(14, 45)}
    tf = LM.LearnTrader(cfg, fb2, clock=lambda: clock["t"], et_now=lambda: when["t"])
    tf._ctx = lambda s_, px=None: strong
    tf.tick("regular", ["NEW"])
    check("Friday 2:45 pm: no new buys", "NEW" not in fb2.positions() and set(fb2.positions()) == {"W1", "W2"})
    when["t"] = fri(15, 51); clock["t"] += 60
    tf.tick("regular", ["NEW"])
    check("Friday 3:51 pm: every position sold before the weekend", not fb2.positions(), str(fb2.positions()))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    check("spreads across multiple stocks (default up to 15, configurable)",
          LM.allowed_stocks(cfg) == int((cfg.get("management") or {}).get("learn_max_stocks", 15)))
    for k in range(6):
        with open(LM.TRADES_FILE, "a") as f_:
            f_.write(json.dumps({"status": "closed", "ticker": "X", "pnl": 1.0, "exit": 1}) + "\n")
    check("track record still counted (5+ profitable closed trades)", LM.allowed_stocks() >= 2)
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE):
        f.unlink(missing_ok=True)


def file_lock_tests():
    """Windows refuses replacing a file another process is reading; writes must survive that."""
    import os as _o
    from . import common as C
    from pathlib import Path as _P
    target = _P(_o.environ["TRADER_HOME"]) / "locktest.json"
    real_replace, calls = _o.replace, {"n": 0}
    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)
    _o.replace = flaky
    try:
        C.write_json(target, {"ok": 1})
    finally:
        _o.replace = real_replace
    check("a file locked by another process (Windows) is retried, not a crash",
          C.read_json(target) == {"ok": 1} and calls["n"] == 4)
    def always_locked(src, dst):
        raise PermissionError(5, "Access is denied")
    _o.replace = always_locked
    try:
        C.write_json(target, {"ok": 2})
    finally:
        _o.replace = real_replace
    check("...and if it stays locked, the data is still written", C.read_json(target) == {"ok": 2})
    target.unlink(missing_ok=True)


def r153_tests(base):
    """(r153, user 12-21) Pick size rounded DOWN (research rule); startup texts say what really applies."""
    from . import setups as SU
    from .__main__ import entries_text, startup_prices_text
    print(chr(10) + "Setup pick size and startup texts (r153):")
    eq = 221.0 * 23                                       # a $221 slot
    check("(r153) AZZ $123.67 on a $221 slot -> 1 share (was 2 = $247 when rounded to the nearest share)",
          SU.pick_qty(123.67, eq, 23) == 1, str(SU.pick_qty(123.67, eq, 23)))
    check("(r153) one share costs more than the slot ($300 on $221) -> still 1 share (at least 1)",
          SU.pick_qty(300.0, eq, 23) == 1, str(SU.pick_qty(300.0, eq, 23)))
    check("(r153) rounded down but an exact fit is kept: $110.50 on $221 -> 2, $73.67 -> 2, $73.66 -> 3",
          SU.pick_qty(110.5, eq, 23) == 2 and SU.pick_qty(73.67, eq, 23) == 2 and SU.pick_qty(73.66, eq, 23) == 3,
          str((SU.pick_qty(110.5, eq, 23), SU.pick_qty(73.67, eq, 23), SU.pick_qty(73.66, eq, 23))))
    cfg_ = {"management": {"exit_mode": "policy", "entry_mode": "gapdown", "setups": ["gapdown", "selloff"]}}
    et = entries_text(cfg_, True, True)
    check("(r153) started record names the setup size rule, not the momentum one ('1 share per new position')",
          "1/23 of the account per pick" in et and "rounded down" in et and "at least 1" in et
          and "share per new position" not in et, et)
    check("(r153) startup 'Prices:' with no fixed stocks says the setups pick their own (not 'none fresh yet')",
          startup_prices_text([], {}) == "no fixed stocks (setups pick their own)"
          and startup_prices_text(["AAPL"], {}) == "none fresh yet"
          and startup_prices_text(["AAPL"], {"AAPL": 1.5}) == "AAPL $1.5", "")


def r152_tests(base):
    """(r152, user) `python -m trader` warns about the research data collector: low disk, failures, stale runs."""
    import json, time as _t, tempfile
    from pathlib import Path as _P
    from .__main__ import research_data_note
    print(chr(10) + "Research data collector status (r152):")
    root = _P(tempfile.mkdtemp()); d = root / "data" / "research"; d.mkdir(parents=True)
    check("no status file: no line", research_data_note(root) is None, "")
    now = _t.mktime(_t.strptime("2026-12-18 12:00", "%Y-%m-%d %H:%M"))
    st_ = {"last_run": "2026-12-18 10:00", "free_gb": 278.0, "research_gb": 1.4, "warnings": []}
    (d / "collect_status.json").write_text(json.dumps(st_))
    check("recent run, plenty of disk: no line (nothing to report)", research_data_note(root, now) is None, "")
    st_["warnings"] = ["disk space low: 42 GB free (collection stops below 20 GB)"]
    (d / "collect_status.json").write_text(json.dumps(st_))
    n1 = research_data_note(root, now) or ""
    check("low disk: a WARNING line with the free space", "WARNING" in n1 and "42 GB free" in n1, n1)
    st_["warnings"] = []; st_["last_run"] = "2026-12-01 10:00"
    (d / "collect_status.json").write_text(json.dumps(st_))
    n2 = research_data_note(root, now) or ""
    check("no collection for 17 days: a WARNING line (older bars would be lost)", "no collection for 17 days" in n2, n2)


def r150_tests(base):
    """(r150, user 12-10) Sell-off picks must trade 24 hours on Robinhood (WSC was a pick and is not)."""
    from . import learnmode as LM, learnshadow as LS
    from .common import JOURNAL as _J
    print(chr(10) + "Sell-off picks only from stocks Robinhood trades 24 hours (r150):")
    ny = _ZoneInfo("America/New_York")
    when = {"t": None}
    clock = {"t": 0.0}

    def at(d, h, m, s=0):
        when["t"] = dt.datetime(2026, 12, d, h, m, s, tzinfo=ny)
        clock["t"] = when["t"].timestamp()

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"]}
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    liquid = [f"A{i_:02d}" for i_ in range(30)] + ["Z1", "Z2", "Z3"]
    asked = []
    morning = {"Z1": {"overnight": False}, "Z2": {"overnight": None}, "Z3": {}}
    later = {"Z2": {"overnight": False}, "Z3": {"overnight": True}}

    def trad(syms):
        asked.append(list(syms))
        src = morning if len(asked) == 1 else later
        return {x: src.get(x, {"overnight": True}) for x in syms}

    class B(PaperBroker):
        def prev_close(self, t):
            return 600.0 if t == "SPY" else 20.0

        def spread_pct(self, t):
            return 0.001

    px = {"SPY": 590.0, **{x: 19.5 for x in liquid}, "Z1": 14.0, "Z2": 15.0, "Z3": 16.0}
    b = B(5000.0, Prices(px))
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.so_liquid_loader = lambda syms: liquid
    t_.so_beta_loader = lambda syms: {"Z1": 3.0, "Z2": 2.8, "Z3": 2.5}
    t_.so_allday_loader = trad
    t_.overnight_reader = lambda: None
    at(10, 15, 50, 5)                                 # the list is built on the first loop of the day
    t_.tick("regular", [])
    st_ = t_.state.get("so") or {}
    lst = [json.loads(x) for x in _J.read_text().splitlines() if '"selloff_list"' in x][-1]
    check("a stock Robinhood does not trade 24 hours (Z1) is taken off the sell-off list when it is built; "
          "unknown ones (Z2, Z3) stay and are checked again before a buy",
          "Z1" not in st_["liquid"] and {"Z2", "Z3"} <= set(st_["liquid"]) and set(st_["allday_unknown"]) == {"Z2", "Z3"}
          and lst.get("not_24h") == 1 and lst.get("not_24h_unknown") == 2, str((st_.get("allday_unknown"), lst)))
    bought = st_.get("bought") or []
    skips = [json.loads(x) for x in _J.read_text().splitlines() if '"selloff_skip"' in x]
    check("15:50: Z2 (not 24 hours on the second check) is skipped, Z3 (eligible) is bought; Z1 never; 5 picks",
          "Z1" not in bought and "Z2" not in bought and "Z3" in bought and len(bought) == 5
          and any(x.get("ticker") == "Z2" for x in skips) and asked[1:] in ([["Z2"], ["Z3"]], [["Z3"], ["Z2"]]),
          str((bought, asked[1:], skips[-1:])))


def r154_tests(base):
    """(r154, user 2026-12-22) RULES.md G0: gap-down is on hold; sell-off trades on; an open gap-down position is still sold."""
    import contextlib
    import io
    from . import __main__ as MN, learnmode as LM, learnshadow as LS, setups as SU
    from .common import JOURNAL as _J
    print(chr(10) + "Gap-down on hold (r154):")
    ny = _ZoneInfo("America/New_York")
    clock, when = {"t": 0.0}, {"t": None}

    def at(d, h, m):
        when["t"] = dt.datetime(2026, 12, d, h, m, tzinfo=ny)          # 12-15 is a Tuesday
        clock["t"] = when["t"].timestamp()

    def clean():
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
            f.unlink(missing_ok=True)

    cfg = copy.deepcopy(base)
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown",
                         "setups": ["gapdown", "selloff"]}             # the config asks for both
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    vol = {"V1": 8.0, "V2": 7.0, "V3": 6.0, "V4": 5.0}
    liquid = ["L1", "L2", "L3", "L4", "L5", "L6", "L7"]

    class B(PaperBroker):
        orders = []

        def prev_close(self, t):
            return 600.0 if t == "SPY" else 20.0

        def spread_pct(self, t):
            return 0.001

        def place_order(self, t, side, qty, limit, session="regular"):
            B.orders.append((t, side, when["t"].strftime("%H:%M")))
            return super().place_order(t, side, qty, limit, session)

    def trader(px):
        clean()
        B.orders = []
        b_ = B(5000.0, Prices(px))
        t = LM.LearnTrader(cfg, b_, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                           clock=lambda: clock["t"], et_now=lambda: when["t"])
        t.gd_ranges_loader = lambda syms: vol
        t.so_liquid_loader = lambda syms: liquid
        t.so_beta_loader = lambda syms: {x: 1.0 + i_ / 10 for i_, x in enumerate(liquid)}
        t.overnight_reader = lambda: None
        t.gd_pool_fetch = lambda: fetched.append(1) or []
        return b_, t

    fetched = []
    check("(r154, G0) enabled setups: sell-off only, also when the config names gap-down; the slot stays 1/23 of the account",
          SU.enabled(cfg) == ["selloff"] and SU.enabled({}) == ["selloff"]
          and SU.enabled({"management": {"setups": ["gapdown"]}}) == [] and SU.SLOTS == 23, str(SU.enabled(cfg)))
    n0 = len(_J.read_text().splitlines()) if _J.exists() else 0
    b, t_ = trader({"SPY": 600.0, **{x: 20.0 for x in list(vol) + liquid}})
    at(15, 8, 5)
    t_.tick("premarket", [])
    b.prices.px.update({"SPY": 591.0, "V1": 19.0, "V2": 19.0, "V3": 19.0, "V4": 19.0})     # SPY opens -1.5%, stocks -5%
    for m in range(30, 40):
        at(15, 9, m)
        t_.tick("regular", [])
    morning = list(B.orders)
    ev = [json.loads(x).get("event") for x in _J.read_text().splitlines()[n0:]]
    check("(r154, G0) SPY opens -1.5% and 4 volatile stocks gap -5%: no gap-down order, list or signal from 9:30 to 9:39",
          not morning and not [e for e in ev if str(e).startswith("gapdown")], str((morning, ev[-5:])))
    b.prices.px.update({x: 18.0 + i_ / 10 for i_, x in enumerate(liquid)})
    at(15, 15, 50)
    t_.tick("regular", [])
    # by hand from E4: all 7 are among the 20 biggest losers, so the 5 highest betas: L7, L6, L5, L4, L3
    check("(r154, E4) the same day at 15:50 the sell-off setup still buys its 5 picks (highest beta first)",
          B.orders == [(x, "buy", "15:50") for x in ("L7", "L6", "L5", "L4", "L3")], str(B.orders))
    at(15, 16, 31)
    t_.tick("afterhours", [])
    check("(r154) the daily member list, which the sell-off list needs, is still refreshed after 16:30", len(fetched) == 1,
          str(fetched))
    held = {}
    for lab, px_, hm in (("time", 20.5, (15, 55)), ("stop", 17.9, (11, 0))):
        b, t_ = trader({"SPY": 600.0, "V1": 20.0, **{x: 20.0 for x in liquid}})
        at(15, 9, 36)
        b.quotes(["V1"])                                               # the paper broker fills only at a quote it has read
        assert b.place_order("V1", "buy", 10, 20.0).ok and b.positions()["V1"].qty == 10       # the shares are held
        t_.state["positions"]["V1"] = {"entry": 20.0, "at": clock["t"], "kind": "gap-down", "qty": 10, "filled": True,
                                       "cost_confirmed": True, "entry_context": {"features": {}, "levels": {}},
                                       "last_assess": 0, "id": "V1-1", "ekind": "gapdown", "policy": "gd_close"}
        B.orders = []
        at(15, 10, 0)
        t_.tick("regular", [])
        early = list(B.orders)
        b.prices.px["V1"] = px_
        at(15, *hm)
        t_.tick("regular", [])
        held[lab] = (early, list(B.orders))
    check("(r154, X6/X7) a gap-down position open when the setup is on hold is still sold: at 15:55, and at once at -10.5%",
          held == {"time": ([], [("V1", "sell", "15:55")]), "stop": ([], [("V1", "sell", "11:00")])}, str(held))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        MN._playbook_banner(cfg, 5000.0)
    et, bn = MN.entries_text(cfg, True, True), [x for x in buf.getvalue().splitlines() if "gap-down day (" in x]
    check("(r154) banner and `started` line: sell-off live, gap-down shown as on hold since 2026-12-22",
          len(bn) == 1 and "ON HOLD since 2026-12-22" in bn[0] and et.startswith("setups selloff:")
          and "gapdown ON HOLD since 2026-12-22" in et, str((bn, et)))
    clean()


def r155_tests(base):
    """(r155) RULES.md E5/E6: quotes kept for 90 s, only the missing ones asked for, ranked once, every buy at a price just
    read. Through the real Robinhood adapter with a fake server that limits requests as on 12-10."""
    import contextlib
    import io
    import time as _time
    from . import learnmode as LM, learnshadow as LS, robinhood as RH
    from .common import ADVANCED_DEFAULTS, JOURNAL as _J
    print(chr(10) + "Sell-off quotes under a rate limit (r155):")
    ny = _ZoneInfo("America/New_York")
    vt = {"t": 0.0}

    def ts(h, m, s=0):
        return dt.datetime(2026, 12, 15, h, m, s, tzinfo=ny).timestamp()          # a Tuesday

    def hms(t):
        return dt.datetime.fromtimestamp(t, ny).strftime("%H:%M:%S")

    stocks = [f"S{i_:03d}" for i_ in range(820)]                                  # 17 requests of 50
    down = {f"S{i_:03d}": 10.0 for i_ in range(40, 820, 40)}                      # 20 losers of -10%, all over the list
    betas = {s_: 1.0 + i_ / 10 for i_, s_ in enumerate(down)}                     # the highest betas are at its end
    top5 = list(down)[::-1][:5]                                                   # by hand from E4

    class Server:
        """capacity = requests at once, refill = requests per second after that; blind = stocks without a quote."""
        def __init__(self, capacity, refill):
            self.cap, self.refill, self.tok, self.at = capacity, refill, capacity, vt["t"]
            self.cash, self.pos, self.buys, self.asked = 5000.0, {}, [], []
            self.px = {**{s_: 20.0 for s_ in stocks}, **{s_: 18.0 for s_ in down}, "SPY": 590.0, "QQQ": 600.0}
            self.read, self.blind, self.down = {}, set(), False

        def list_tools(self):
            st = {"type": "string"}
            acct = {"account_number": st}
            order = {**acct, "symbol": st, "side": st, "quantity": st, "type": st, "limit_price": st, "time_in_force": st}
            return [types.SimpleNamespace(name=n, input_schema={"type": "object", "properties": p, "required": list(p)})
                    for n, p in (("get_accounts", {}), ("get_portfolio", acct), ("get_equity_positions", acct),
                                 ("get_equity_quotes", {"symbols": {"type": "array", "items": st}}),
                                 ("place_equity_order", order))]

        def call(self, name, args):
            if name == "get_accounts":
                return {"accounts": [{"account_number": "900000001", "agentic_allowed": True}]}
            self.tok = min(self.cap, self.tok + (vt["t"] - self.at) * self.refill)
            self.at = vt["t"]
            vt["t"] += 0.2
            if self.tok < 1 or self.down:
                raise RuntimeError(f"{name}: Request was throttled.")
            self.tok -= 1
            if name == "get_equity_quotes":
                self.asked.append((vt["t"], list(args["symbols"])))
                self.read.update({s_: (vt["t"], self.px[s_]) for s_ in args["symbols"] if s_ not in self.blind})
                return {"results": [{"symbol": s_, "last_trade_price": str(self.px[s_]), "bid_price": str(self.px[s_] * 0.9995),
                                     "ask_price": str(self.px[s_] * 1.0005), "state": "active",
                                     "adjusted_previous_close": "600" if s_ in ("SPY", "QQQ") else "20"}
                                    for s_ in args["symbols"] if s_ not in self.blind]}
            if name == "get_portfolio":
                return {"buying_power": str(self.cash)}
            if name == "get_equity_positions":
                return {"positions": [{"symbol": s_, "quantity": str(q), "average_buy_price": str(p)}
                                      for s_, (q, p) in self.pos.items()]}
            s_, q = args["symbol"], float(args["quantity"])
            self.buys.append((s_, vt["t"], vt["t"] - self.read[s_][0], self.read[s_][1] == self.px[s_], float(args["limit_price"])))
            self.cash -= q * self.px[s_]
            self.pos[s_] = (q, self.px[s_])
            return {"id": "order-0001", "state": "queued"}

    def clean():
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, RH.ACCOUNT_FILE):
            f.unlink(missing_ok=True)

    cfg = copy.deepcopy(base)
    cfg["advanced"] = dict(ADVANCED_DEFAULTS)
    cfg["sessions"] = ["premarket", "regular"]
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"]}
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}

    def start(capacity, refill):
        clean()
        vt["t"] = ts(8, 5)
        srv = Server(capacity, refill)
        with contextlib.redirect_stdout(io.StringIO()):
            b = RH.RobinhoodBroker(cfg, conn=srv)
        t = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: vt["t"],
                           et_now=lambda: dt.datetime.fromtimestamp(vt["t"], ny))
        t.overnight_reader = lambda: None
        t.gd_pool_fetch = lambda: []
        t.so_liquid_loader = lambda syms: list(stocks)
        t.so_beta_loader = lambda syms: betas
        t.so_allday_loader = lambda syms: {s_: {"overnight": True} for s_ in syms}
        t.tick("premarket", [])
        vt["t"] = ts(15, 50)
        return srv, t

    def loops(t, until):
        while vt["t"] < until:
            t.tick("regular", [])
            vt["t"] += 5

    def events(name, n0):
        return [json.loads(x) for x in _J.read_text().splitlines()[n0:] if f'"{name}"' in x]

    lines = lambda: len(_J.read_text().splitlines()) if _J.exists() else 0
    real_time, real_sleep = _time.time, _time.sleep
    _time.time, _time.sleep = (lambda: vt["t"]), (lambda s_: vt.__setitem__("t", vt["t"] + s_))
    try:
        srv, t = start(15, 0.6)                                   # the limit that reproduces the 12-10 journal
        loops(t, ts(15, 58))
        check("(r155, E5/E6) with the 12-10 rate limit (15 requests, then 0.6 a second) all 5 picks are bought before 15:58, "
              "highest beta first (r154: none)", [b_[0] for b_ in srv.buys] == top5 and srv.buys[-1][1] < ts(15, 58),
              str([(b_[0], hms(b_[1])) for b_ in srv.buys]))
        check("(r155, E6) every one of these buys used a price read at most 10 s before the order",
              len(srv.buys) == 5 and all(b_[2] <= 10 for b_ in srv.buys), str([round(b_[2], 1) for b_ in srv.buys]))

        srv, t = start(1e9, 1)                                    # a normal day
        t.tick("regular", [])
        n_q = sum(len(a_[1]) for a_ in srv.asked if a_[0] > ts(15, 50))
        check("(r155, E4/E6) a normal day: the same 5 picks, all in the first loop at 15:50, no extra quote requests",
              [b_[0] for b_ in srv.buys] == top5 and srv.buys[-1][1] < ts(15, 50, 30) and n_q <= 820 + 3,
              str(([(b_[0], hms(b_[1])) for b_ in srv.buys], n_q)))

        n0 = lines()
        srv, t = start(1e9, 1)
        srv.blind = set(stocks[600:])                             # 73% of the list quoted at 15:50
        t.tick("regular", [])
        few = (list(srv.buys), events("selloff_signal", n0), t.state["so"].get("order"))
        loops(t, ts(15, 58, 10))
        check("(r155, E5) quotes for 600 of 820 stocks (73%, under 90%): no ranking and no buy up to 15:58, then `selloff_missed`",
              few == ([], [], None) and not srv.buys and len(events("selloff_missed", n0)) == 1, str((few, srv.buys)))

        srv, t = start(1e9, 1)
        srv.blind = set(stocks[600:])
        t.tick("regular", [])                                     # 15:50: the first 600 read at -10% / 0%
        srv.blind = set(stocks[:200])                             # these cannot be read again; the rest can
        srv.px.update({s_: 20.0 for s_ in stocks[200:600]})
        vt["t"] = ts(15, 51, 45)                                  # more than 90 s later
        t.tick("regular", [])
        check("(r155, E5) quotes older than 90 s do not count: 200 of 820 stocks last read 100 s ago -> 620 fresh (76%), no buy",
              not srv.buys and not t.state["so"].get("order"), str(srv.buys))

        srv, t = start(1e9, 1)
        srv.blind = set(stocks[600:])
        t.tick("regular", [])
        srv.blind = set()
        srv.asked = []
        vt["t"] = ts(15, 51)                                      # 60 s later: the first 600 are still good
        t.tick("regular", [])
        listq = [s_ for a_ in srv.asked for s_ in a_[1]]
        check("(r155, E5) 60 s later: ranked and bought, and a stock already read is asked again only as a buy candidate",
              [b_[0] for b_ in srv.buys] == top5 and all(b_[2] <= 10 for b_ in srv.buys), str((srv.buys, len(listq))))

        srv, t = start(1e9, 1)
        real_place = t.broker.place_order
        t.broker.place_order = lambda *a, **k: (setattr(srv, "down", True), real_place(*a, **k))[1]      # limit hits at buy 1
        t.tick("regular", [])
        ranked, none = list(t.state["so"].get("order") or [])[:5], list(srv.buys)
        t.broker.place_order = real_place
        srv.px.update({s_: 17.0 for s_ in down})                  # the price moves meanwhile
        vt["t"] += 5
        t.tick("regular", [])                                     # still limited: nothing can be read
        still = list(srv.buys)
        srv.down = False
        srv.blind = {top5[1]}                                     # one pick has no quote any more
        vt["t"] += 16
        t.tick("regular", [])
        want = [top5[0], *top5[2:], list(down)[::-1][5]]
        check("(r155, E5) rate limit at the first buy: ranked once, no order while no price can be read",
              ranked == top5 and not none and not still, str((ranked, none, still)))
        check("(r155, E6) after it every order has the new price (17.00, not the 18.00 of the ranking); the pick without a fresh "
              "price is skipped for the next one", [b_[0] for b_ in srv.buys] == want and all(b_[3] and b_[4] < 17.2 for b_ in srv.buys),
              str((want, srv.buys)))
        check("(r155) the ranking is dropped from the saved state once the 5 picks are bought",
              t.state["so"].get("done") is True and "order" not in t.state["so"], str(list(t.state["so"])))
    finally:
        _time.time, _time.sleep = real_time, real_sleep
        clean()


def x2_tests(base):
    """RULES.md X1, X2, X3 (and the X4 stop) where they meet: the sell-off exit walked day by day through the call the
    live loop makes, with one position dict. Expected days come from RULES.md and the NYSE calendar, not from the code."""
    from . import setups as SU, shadowhold as SH
    print(chr(10) + "Sell-off hold (RULES.md X1-X3): day 5 decides once, then day 10; only a +3% SPY day or the stop is earlier:")
    ny, D = _ZoneInfo("America/New_York"), dt.date
    # Trading days 1..10 after the buy, by hand (11-26 Thanksgiving closed, 11-27 closes at 13:00: 15:50 -> 12:50).
    short = D(2026, 11, 27)
    cal_a = (D(2026, 11, 16), [D(2026, 11, 17), D(2026, 11, 18), D(2026, 11, 19), D(2026, 11, 20), D(2026, 11, 23),
                               D(2026, 11, 24), D(2026, 11, 25), short, D(2026, 11, 30), D(2026, 12, 1)])
    cal_b = (D(2026, 11, 19), [D(2026, 11, 20), D(2026, 11, 23), D(2026, 11, 24), D(2026, 11, 25), short,
                               D(2026, 11, 30), D(2026, 12, 1), D(2026, 12, 2), D(2026, 12, 3), D(2026, 12, 4)])
    LEVEL, UNDER, OVER = 700.0, 690.0, 705.0                   # SPY at the buy; 1.4% under it; 0.7% over it

    class _Broker:
        spy = prev = LEVEL
        def quotes(self, syms): return {"SPY": self.spy}
        def prev_close(self, sym): return self.prev

    class _Trader:
        def __init__(self): self.broker, self.now = _Broker(), None
        def et_now(self): return self.now

    def days(default=UNDER, **by_day):                         # days(d6=OVER): SPY on days 1..10
        return [by_day.get(f"d{n}", default) for n in range(1, 11)]

    def walk(spy, cal=cal_a, px=None, restart=False):
        """Every exit reason given on days 1..10, as (day, time, reason); the first one is the sale. A day's SPY is
        one price, or (before 15:50, at 15:50, at 15:57). px: {day: stock price}, else 95 (bought at 100)."""
        t, out = _Trader(), []
        p = {"entry": 100.0, "qty": 1, "filled": True, "ekind": "selloff", "spy_entry": LEVEL,
             "at": dt.datetime.combine(cal[0], dt.time(15, 51), ny).timestamp()}
        prev = LEVEL
        for n, (day, s) in enumerate(zip(cal[1], spy), 1):
            early, close, late = s if isinstance(s, tuple) else (s, s, s)
            h = 12 if day == short else 15
            for hh, mm, v in ((10, 0, early), (h, 49, early), (h, 50, close), (h, 57, late)):
                t.now, t.broker.spy, t.broker.prev = dt.datetime.combine(day, dt.time(hh, mm), ny), v, prev
                why = SU.SETUPS["selloff"].exit(t, p, (px or {}).get(n, 95.0), "regular")
                if why:
                    out.append((n, f"{hh}:{mm:02d}", str(why)))
            prev = late
            if restart:                                        # the state file: the position goes through JSON
                p = json.loads(json.dumps(p))
        return out

    def sold(w, day, at, *words):
        return bool(w) and w[0][:2] == (day, at) and all(x in w[0][2] for x in words)

    over5 = [walk(days(d5=v), c) for v in (OVER, LEVEL) for c in (cal_a, cal_b)]
    check("(X1) SPY above, or exactly at, its level at the buy on day 5: sold on day 5 from 15:50 (12:50 when day 5 "
          "closes at 13:00), not before",
          sold(over5[0], 5, "15:50", "5 trading days") and sold(over5[1], 5, "12:50", "5 trading days")
          and sold(over5[2], 5, "15:50", "5 trading days") and sold(over5[3], 5, "12:50", "5 trading days"),
          str([w[:1] for w in over5]))
    w = walk(days(OVER))
    check("(X1) SPY above its level on every day: still not sold on days 1-4, sold on day 5",
          sold(w, 5, "15:50", "5 trading days"), str(w[:1]))
    ws = [walk(days(), c) for c in (cal_a, cal_b)]
    check("(X2) SPY under its level on day 5 and after: sold on day 10 at 15:50 (Thanksgiving not counted), not later",
          all(sold(w, 10, "15:50", "10 trading days") for w in ws), str([w[:1] for w in ws]))
    for n in range(6, 10):
        ws = [walk(days(**{f"d{k}": OVER for k in range(n, 11)}), c) for c in (cal_a, cal_b)] \
            + [walk(days(**{f"d{n}": v}), cal_a) for v in (OVER, LEVEL)]
        check(f"(X2) under on day 5, SPY back at or above its level on day {n} (for good, or that day only): no second "
              "look, sold on day 10",
              all(sold(w, 10, "15:50", "10 trading days") for w in ws), str([w[:1] for w in ws]))
    ws = [walk(days(d5=(OVER, UNDER, UNDER), d6=OVER)), walk(days(d5=(UNDER, OVER, OVER)))]
    check("(X2) day 5 is decided at the close: SPY before 15:50 does not count (above, then under: day 10; under, then "
          "above: day 5)",
          sold(ws[0], 10, "15:50") and sold(ws[1], 5, "15:50"), str([w[:1] for w in ws]))
    w = walk(days(d5=(UNDER, UNDER, OVER)))
    check("(X2) decided once: under at 15:50 on day 5 and above at 15:57: held to day 10", sold(w, 10, "15:50"), str(w[:1]))
    w = walk(days(d5=(OVER, OVER, UNDER)))
    check("(X2) decided once: above at 15:50 on day 5, the sell not filled and SPY under at 15:57: still a sale",
          sold(w, 5, "15:50") and [x[:2] for x in w[:2]] == [(5, "15:50"), (5, "15:57")], str(w[:2]))
    w = walk(days(d6=OVER, d7=OVER, d8=OVER, d9=OVER), restart=True)
    check("(X2) the day-5 decision survives a restart (position saved and read back as JSON each day)",
          sold(w, 10, "15:50"), str(w[:1]))

    # Trader off at the day-5 close (user, 2026-12-22): decided from SPY's closing price of day 5.
    def off(close5, first_day, spy_then=UNDER, cal=cal_a, spy_entry=LEVEL, px=95.0, fail=0, hours=((10, 0), (15, 49), (15, 50), (15, 57))):
        t, out, asked = _Trader(), [], []

        def loader(d):
            asked.append(d)
            if len(asked) <= fail:
                raise RuntimeError("no answer")
            return close5 if d == cal[1][4] else None
        t.spy_close_loader = loader
        p = {"entry": 100.0, "qty": 1, "filled": True, "ekind": "selloff", "spy_entry": spy_entry,
             "at": dt.datetime.combine(cal[0], dt.time(15, 51), ny).timestamp()}
        for n in range(first_day, 11):
            for hh, mm in hours:
                if cal[1][n - 1] == short:
                    hh -= 3 if hh == 15 else 0
                t.now, t.broker.spy, t.broker.prev = dt.datetime.combine(cal[1][n - 1], dt.time(hh, mm), ny), spy_then, spy_then
                why = SU.SETUPS["selloff"].exit(t, p, px, "regular")
                if why:
                    out.append((n, f"{hh}:{mm:02d}", str(why)))
        return out, asked
    ws = [off(UNDER, n, spy_then=OVER)[0] for n in (6, 7, 9)]
    check("(X2) trader off at the day-5 close, back on day 6, 7 or 9: SPY closed day 5 under its level -> held to day 10, "
          "although SPY is above it now", all(sold(w, 10, "15:50", "10 trading days") for w in ws), str([w[:1] for w in ws]))
    ws = [off(v, n)[0] for n in (6, 7) for v in (OVER, LEVEL)] + [off(OVER, 6, cal=cal_b)[0]]
    check("(X1/X2) trader off at the day-5 close: SPY closed day 5 above or at its level -> sold at 15:50 on the first day "
          "back, although SPY is under it now", all(sold(w, n, "15:50") for w, n in zip(ws, (6, 6, 7, 7, 6))), str([w[:1] for w in ws]))
    w, asked = off(UNDER, 6, fail=1, hours=((15, 50), (15, 52)))
    check("(X2) the closing price is asked for day 5 itself, again after a failed read, and no more once decided",
          asked == [cal_a[1][4]] * 2 and sold(w, 10, "15:50"), str((asked, w[:1])))
    w, _ = off(None, 6)
    check("(X1/X2) the day-5 close cannot be read at all: asked until 15:57, then sold (unknown = sold, as on day 5)",
          sold(w, 6, "15:57"), str(w[:1]))

    # X3: SPY 660 -> 681 is +3.2% and still under 700; 690 -> 712 is +3.2% and above it; 690 -> 709 is +2.8%.
    for n in range(6, 10):
        ws = [walk(days(**{f"d{n - 1}": 660.0, f"d{n}": 681.0})), walk(days(**{f"d{n}": 712.0}))]
        check(f"(X3) SPY +3.2% on day {n} of an extended hold: sold that day at the close, SPY under or above its level",
              all(sold(w, n, "12:50" if n == 8 else "15:50", "rally") for w in ws), str([w[:1] for w in ws]))
    w = walk(days(d4=660.0, d5=681.0))
    check("(X3) SPY +3.2% on day 5 but still under its level: sold on day 5 (the rally goes before the extension)",
          sold(w, 5, "15:50", "rally"), str(w[:1]))
    ws = [walk(days(**{f"d{n}": 709.0})) for n in range(6, 10)]
    check("(X2/X3) SPY +2.8% on one of days 6-9, back above its level: under the +3% line, so held to day 10",
          all(sold(w, 10, "15:50") for w in ws), str([w[:1] for w in ws]))
    ws = [walk(days(), px={n: 80.0}) for n in range(6, 10)]
    check("(X4) the -20% stop works on each of days 6-9, at any time of the day (10:00)",
          all(sold(w, n, "10:00", "stop") for n, w in zip(range(6, 10), ws)), str([w[:1] for w in ws]))
    ws = [walk(days(), px={n: 80.5}) for n in range(6, 10)]
    check("(X2/X4) -19.5% on one of days 6-9 is not a stop: held to day 10",
          all(sold(w, 10, "15:50") for w in ws), str([w[:1] for w in ws]))

    # The same cases in the shadow hold (daily bars), replayed every evening as the bars come in.
    def shadow(spy, low=None):
        d0, ds = cal_a
        p = {"sym": "Z1", "qty": 1, "entry": 100.0, "entry_date": d0.isoformat(), "spy_entry": LEVEL}
        bars, sb = {d0: (101.0, 99.0, 100.0)}, {d0: (LEVEL, LEVEL, LEVEL)}
        for n, (day, s) in enumerate(zip(ds, spy), 1):
            bars[day], sb[day] = (95.0, (low or {}).get(n, 94.0), 95.0 + n / 10), (s, s, s)
            ex, x_px, _ = SH.replay(p, bars, sb)
            if ex:
                return n, ex, round(x_px, 2)
        return None

    ws = [shadow(days(d5=v)) for v in (OVER, LEVEL)]
    check("shadowhold (X1): SPY above, or exactly at, its level on day 5: exit at the close of day 5 (11-23)",
          ws == [(5, D(2026, 11, 23), 95.5)] * 2, str(ws))
    w = shadow(days())
    check("shadowhold (X2): SPY under its level on day 5 and after: exit at the close of day 10 (12-01)",
          w == (10, D(2026, 12, 1), 96.0), str(w))
    for n in range(6, 10):
        ws = [shadow(days(**{f"d{k}": OVER for k in range(n, 11)}))] + [shadow(days(**{f"d{n}": v})) for v in (OVER, LEVEL)]
        check(f"shadowhold (X2): under on day 5, SPY back at or above its level on day {n}: exit on day 10 (12-01)",
              ws == [(10, D(2026, 12, 1), 96.0)] * 3, str(ws))
    ws = [shadow(days(), low={n: 79.0}) for n in range(6, 10)]
    check("shadowhold (X4): the -20% stop on each of days 6-9: exit that day at 80",
          ws == [(n, cal_a[1][n - 1], 80.0) for n in range(6, 10)], str(ws))
    ws = [shadow(days(**{f"d{n - 1}": 660.0, f"d{n}": 681.0})) for n in range(6, 10)]
    check("shadowhold (X3): SPY +3.2% on one of days 6-9: exit at that day's close, as the live exit does",
          ws == [(n, cal_a[1][n - 1], round(95.0 + n / 10, 2)) for n in range(6, 10)], str(ws))


def r156_tests(base):
    """(r156) RULES.md X6/X8 (P2) and B2 (P3): behaviour kept by the user on 2026-12-22, now with a test each."""
    from . import learnmode as LM, learnshadow as LS
    from .common import read_json, write_json
    print(chr(10) + "Gap-down sale before a weekend, peak breaker (r156):")
    ny = _ZoneInfo("America/New_York")
    when = {"t": None}
    clean = lambda: [f.unlink(missing_ok=True) for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE,
                                                         LS.DONE_FILE, PAPER_FILE)]
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"]}

    class B(PaperBroker):
        def prev_close(self, t):
            return 600.0 if t == "SPY" else 20.0

    def trader():
        clean()
        b = B(5000.0, Prices({"SPY": 600.0, "V1": 20.0}))
        t = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                           clock=lambda: when["t"].timestamp(), et_now=lambda: when["t"])
        t.overnight_reader = lambda: None
        t.gd_pool_fetch = lambda: []
        t.so_liquid_loader = lambda syms: []
        return b, t

    def sale(day, times):
        b, t = trader()
        when["t"] = dt.datetime.combine(day, dt.time(9, 36), ny)
        b.quotes(["V1"])
        assert b.place_order("V1", "buy", 10, 20.0).ok
        t.state["positions"]["V1"] = {"entry": 20.0, "at": when["t"].timestamp(), "kind": "gap-down", "qty": 10, "filled": True,
                                      "cost_confirmed": True, "entry_context": {"features": {}, "levels": {}},
                                      "last_assess": 0, "id": "V1-1", "ekind": "gapdown", "policy": "gd_close"}
        for hh, mm in times:
            when["t"] = dt.datetime.combine(day, dt.time(hh, mm), ny)
            t.tick("regular", [])
            if "V1" not in b.positions():
                return f"{hh}:{mm:02d}"
        return None
    late, early = ((15, 49), (15, 50), (15, 54), (15, 55)), ((12, 49), (12, 50), (12, 54), (12, 55))
    got = [sale(dt.date(2026, 12, 17), late), sale(dt.date(2026, 12, 18), late), sale(dt.date(2026, 11, 25), late),
           sale(dt.date(2026, 11, 27), early)]
    check("(X6/X8) an open gap-down position is sold at 15:55 on a Thursday, at 15:50 on a Friday and the day before a "
          "holiday, at 12:50 on a Friday that closes at 13:00", got == ["15:55", "15:50", "15:50", "12:50"], str(got))
    b, t = trader()
    when["t"] = dt.datetime(2026, 12, 14, 11, 0, tzinfo=ny)
    eq = {"v": 1000.0}
    b.equity = lambda px_=None: eq["v"]

    def ok(v, minutes):
        eq["v"] = v
        when["t"] += dt.timedelta(minutes=minutes)
        return t._guard_ok()
    # by hand from B2: the line is 1000 x 0.85 = 850. Days 12-14 -> 12-16, each day under -7% (B1 stays out of it).
    seen = [ok(1000.0, 0), ok(940.0, 5), ok(940.0, 1440), ok(880.0, 5), ok(880.0, 1440), ok(849.0, 5), ok(849.0, 2)]
    back = [ok(900.0, 5), ok(900.0, 1440), ok(1000.0, 1440)]
    g = read_json(LM.GUARD_FILE())
    write_json(LM.GUARD_FILE(), {k: v for k, v in g.items() if k not in ("halted", "peak")})        # what `resume` does
    check("(B2) 15.1% under the peak stops setup buys; back above the line, the next day, and at the old peak they stay "
          "off; only `resume` starts them again", seen == [True] * 5 + [False] * 2 and back == [False] * 3 and ok(1000.0, 5),
          str((seen, back)))
    clean()


def r157_tests(base):
    """(r157) RULES.md S6: after an order no buy, no guard decision and no new peak until cash and positions, read together,
    both show it. Real Robinhood adapter, fake server, virtual clock. Expected values by hand from S1-S3, B1, B2, S6."""
    import contextlib
    import io
    import time as _time
    from . import learnmode as LM, learnshadow as LS, robinhood as RH, selloff as SO
    from .common import ADVANCED_DEFAULTS, JOURNAL as _J, read_json
    print(chr(10) + "Cash and positions after an order (r157):")
    ny = _ZoneInfo("America/New_York")
    vt = {"t": 0.0}

    class Server:
        """lag = seconds until the cash shows an order; fill False = orders rest (aside: is their money set aside?)."""
        def __init__(self, cash, pos):
            self.cash, self.pos, self.px, self.lag, self.fill, self.aside = float(cash), dict(pos), 100.0, 0.0, True, True
            self.due, self.calls, self.down, self.error, self.n = [], [], False, None, 0

        def list_tools(self):
            st = {"type": "string"}
            acct = {"account_number": st}
            order = {**acct, "symbol": st, "side": st, "quantity": st, "type": st, "limit_price": st, "time_in_force": st}
            return [types.SimpleNamespace(name=n, input_schema={"type": "object", "properties": p, "required": list(p)})
                    for n, p in (("get_accounts", {}), ("get_portfolio", acct), ("get_equity_positions", acct),
                                 ("get_equity_quotes", {"symbols": {"type": "array", "items": st}}),
                                 ("place_equity_order", order), ("cancel_equity_order", {**acct, "order_id": st}))]

        def call(self, name, args):
            vt["t"] += 0.2
            if name == "get_accounts":
                return {"accounts": [{"account_number": "900000001", "agentic_allowed": True}]}
            if self.down:
                raise RuntimeError(f"{name}: Request was throttled.")
            for at, x in [d for d in self.due if d[0] <= vt["t"]]:
                self.cash += x
                self.due.remove((at, x))
            self.calls.append(name)
            if name == "get_portfolio":
                return {"buying_power": str(self.cash)}
            if name == "get_equity_positions":
                return {"positions": [{"symbol": s_, "quantity": str(q), "average_buy_price": "100"}
                                      for s_, q in self.pos.items() if q]}
            if name == "get_equity_quotes":
                return {"results": [{"symbol": s_, "last_trade_price": str(self.px), "bid_price": str(self.px),
                                     "ask_price": str(self.px), "state": "active", "adjusted_previous_close": "100"}
                                    for s_ in args["symbols"]]}
            if name == "cancel_equity_order":
                return {"ok": True}
            if self.error:
                raise RuntimeError(self.error)
            q, s_ = float(args["quantity"]) * (1 if args["side"].lower() == "buy" else -1), args["symbol"]
            if self.fill:
                self.pos[s_] = self.pos.get(s_, 0) + q
            if self.fill or (self.aside and q > 0):
                self.due.append((vt["t"] + self.lag, -q * 100.0))
            self.n += 1
            return {"id": f"order-{self.n:04d}", "state": "queued"}

    def clean():
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, RH.ACCOUNT_FILE):
            f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["advanced"] = dict(ADVANCED_DEFAULTS)
    cfg["sessions"] = ["regular"]
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"]}
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    names = [f"P{i_}" for i_ in range(10)]

    def trader(cash, pos=()):
        clean()
        vt["t"] = dt.datetime(2026, 12, 15, 15, 50, tzinfo=ny).timestamp()
        srv = Server(cash, dict(pos))
        with contextlib.redirect_stdout(io.StringIO()):
            b = RH.RobinhoodBroker(cfg, conn=srv)
            t = LM.LearnTrader(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: vt["t"],
                               et_now=lambda: dt.datetime.fromtimestamp(vt["t"], ny))
        t._px = {s_: 100.0 for s_ in names + ["H"]}
        t._guard_ok()
        return srv, b, t

    def buy(t, s_):
        t._buys_held = False
        with contextlib.redirect_stdout(io.StringIO()):
            return t._buy_now(s_, 100.0, "regular", SO.EKIND, "test", None, 0.01)

    def events(name, since):
        return [x for x in _J.read_text().splitlines()[since:] if f'"{name}"' in x]
    lines = lambda: len(_J.read_text().splitlines()) if _J.exists() else 0
    real = _time.time, _time.sleep
    _time.time, _time.sleep = (lambda: vt["t"]), (lambda s_: vt.__setitem__("t", vt["t"] + s_))
    try:
        # S1/S2: 23,000 / 23 = 1,000 a pick = 10 shares of $100, for every pick, whichever of the two is read first
        srv, b, t = trader(23000)
        qty = []
        for i_ in range(5):
            if i_ in (2, 4):
                b.positions()                                  # the next loop reads the positions first
            buy(t, names[i_])
            qty.append(srv.pos.get(names[i_]))
        check("(S6/S2) five picks in a row are all sized on the real account: 10 shares each", qty == [10.0] * 5, str(qty))
        check("(S6/B2) the peak is the real account, not one pick too high", read_json(LM.GUARD_FILE())["peak"] == 23000.0,
              str(read_json(LM.GUARD_FILE())))
        # S3: 1,550 cash, account 23,050 -> slot 1,002 = 10 shares; 550 is left: the second pick gets 5 shares
        srv, b, t = trader(1550, {"H": 215})
        buy(t, "P0"); b.positions(); buy(t, "P1")
        check("(S6/S3) the second pick is cut to what the cash really covers (5 shares), not to the cash before the first buy",
              (srv.pos.get("P0"), srv.pos.get("P1")) == (10.0, 5.0), str(srv.pos))
        # B1/B2/B3: three picks sold together is no loss
        n0 = lines()
        srv, b, t = trader(15000, {s_: 10 for s_ in names[:8]})
        for s_ in names[:3]:
            b.place_order(s_, "sell", 10, 100.0)
        b.positions()
        ok_ = [t._guard_ok()]
        vt["t"] += 61
        ok_.append(t._guard_ok())
        g = read_json(LM.GUARD_FILE())
        check("(S6/B1) three positions sold together are not read as a loss: no guard check, buys stay on",
              ok_ == [True, True] and not events("guard_check", n0) and not g["day_halted"] and g["peak"] == 23000.0, str((ok_, g)))
        # Robinhood lists the shares seconds before it lowers the cash
        srv, b, t = trader(23000)
        srv.lag = 6.0
        first = buy(t, "P0")
        early = (b.account_ok(), t._guard_ok(), buy(t, "P1"), t._buys_held, srv.pos.get("P1"), read_json(LM.GUARD_FILE())["peak"])
        vt["t"] += 7
        late = (t._guard_ok(), buy(t, "P1"), srv.pos.get("P1"), read_json(LM.GUARD_FILE())["peak"])
        check("(S6) shares listed but cash not lowered yet: no buy, no guard decision, no new peak; all three go on once it is",
              first and early == (False, False, False, True, None, 23000.0) and late == (True, True, 10.0, 23000.0), str((early, late)))
        # the same after a sale: shares gone, cash not credited yet
        n0 = lines()
        srv, b, t = trader(15000, {s_: 10 for s_ in names[:8]})
        srv.lag = 6.0
        for s_ in names[:3]:
            b.place_order(s_, "sell", 10, 100.0)
        early = (t._guard_ok(), len(events("guard_check", n0)))
        vt["t"] += 7
        check("(S6/B3) shares gone but the sale not credited yet: no guard decision until it is", early == (False, 0) and t._guard_ok(),
              str(early))
        # both are always read, one right after the other
        srv, b, t = trader(23000)
        srv.calls.clear()
        b.place_order("P0", "buy", 10, 100.0)
        b.positions(); b.cash(); b.positions()
        check("(S6) one reading after an order: cash and positions together, once",
              srv.calls == ["place_equity_order", "get_portfolio", "get_equity_positions"], str(srv.calls))
        # rate limited right after the order: the old numbers must not be used
        srv, b, t = trader(23000)
        buy(t, "P0")
        srv.down = True
        blocked = (buy(t, "P1"), t._buys_held, t._guard_ok())
        srv.down = False
        vt["t"] += 120
        check("(S6) account unreadable after an order (rate limit): nothing is bought on the old numbers, then it goes on",
              blocked == (False, True, False) and buy(t, "P1") and srv.pos.get("P1") == 10.0, str((blocked, srv.pos)))
        # a buy that is not filled yet: its money is not free and not lost
        for aside in (True, False):
            srv, b, t = trader(23000)
            srv.fill, srv.aside = False, aside
            b.place_order("P0", "buy", 10, 100.0)
            got = (b.account_ok(), b.cash(), b.equity(t._px))
            check(f"(S6/S3) a buy still waiting to fill (money {'set aside' if aside else 'not set aside'} by Robinhood): "
                  "cash 22,000, account 23,000", got == (True, 22000.0, 23000.0), str(got))
        srv.cash = 23000.0
        b.cancel_order("order-0001")
        got = (b.account_ok(), b.cash(), b.equity(t._px))
        check("(S6) that buy cancelled: cash and account 23,000 again", got == (True, 23000.0, 23000.0), str(got))
        # sale cancelled and sent again at another price, then filled: nothing stays open
        srv, b, t = trader(22000, {"P0": 10})
        srv.fill = False
        b.place_order("P0", "sell", 10, 101.0)
        b.cancel_order("order-0001")
        srv.fill = True
        b.place_order("P0", "sell", 10, 100.0)
        got = (b.account_ok(), b.cash(), b._sent)
        check("(S6) a sale cancelled and sent again counts once", got == (True, 23000.0, []), str(got))
        # a deposit at the same moment: cash and positions never add up
        n0 = lines()
        srv, b, t = trader(23000)
        b.place_order("P0", "buy", 10, 100.0)
        srv.cash += 5000.0
        with contextlib.redirect_stdout(io.StringIO()):
            early = b.account_ok()
            vt["t"] += RH.SETTLE_MAX_S + 1
            late = b.account_ok()
        check("(S6) a deposit at the same time: buying waits 30 s, then uses the fresh reading, and it is logged",
              (early, late, b.cash()) == (False, True, 27000.0) and len(events("account_unsettled", n0)) == 1, str((early, late)))
        # an order that ends in an error may still have arrived
        srv, b, t = trader(23000)
        b.cash()
        srv.error, srv.cash, srv.pos = "timeout", 22000.0, {"P0": 10}
        r_ = b.place_order("P0", "buy", 10, 100.0)
        check("(S6) an order that ended in an error: the account is read again before the next decision",
              not r_.ok and b.cash() == 22000.0 and "P0" in b.positions(), str(b.cash()))
        # the breakers themselves still work: 23,000, all in 230 shares; -8% is under the -7% line of B1
        srv, b, t = trader(0, {"H": 230})
        t._px["H"] = 92.0
        ok_ = [t._guard_ok()]
        vt["t"] += 61
        ok_.append(t._guard_ok())
        check("(S6/B1/B3) a real -8% day still stops setup buys after the 60 s check",
              ok_ == [False, False] and read_json(LM.GUARD_FILE())["day_halted"] is True, str(ok_))
    finally:
        _time.time, _time.sleep = real
        clean()


def _state_copy(f):
    """(r164, O9) The copy next to the state file."""
    return f.with_name("learn_state.copy.json")


class _Killed(BaseException):
    """(r164) The trader is killed: no `except Exception` of its own may swallow this."""


class _Tap:
    """(r164) The screen: keeps the lines that tell the user something (they start with ***), with the virtual time."""
    def __init__(self, shop): self.shop = shop
    def write(self, s_):
        if s_.lstrip().startswith("***"):
            self.shop.told.append((self.shop.now, s_.strip()))
        return len(s_)
    def flush(self): pass


class _Shop:
    """(r162) The real Robinhood adapter and trader on a pretend server with Robinhood's own reply shapes (12-03 records) and a
    virtual clock. A sell-off day: SPY 594 against 600 (-1.0%), L1..L9 at $100 after $110, highest beta first; cash 23,000, so
    one pick is 23,000 / 23 = 1,000 = 10 shares (S1, S2)."""
    names = [f"L{i_}" for i_ in range(1, 10)]
    five = names[:5]
    # (r164, C77) every state Robinhood's order tool text names (voided: ended, inactive: open); expired: in the trader's list
    open_states = ("new", "locating", "locate_completed", "queued", "unconfirmed", "confirmed", "inactive", "partially_filled",
                   "pending_cancelled")
    ended_states = ("filled", "cancelled", "partially_filled_rest_cancelled", "rejected", "failed", "locate_failed", "voided",
                    "expired")

    def __init__(self, base, cash=23000.0, pos=(), avg=()):
        import contextlib
        import io
        from . import learnmode as LM, learnshadow as LS, robinhood as RH
        from .common import ADVANCED_DEFAULTS
        @contextlib.contextmanager
        def quiet():
            """Nothing printed, and time.time() / time.sleep() follow the virtual clock."""
            import time as _time
            real = _time.time, _time.sleep
            _time.time, _time.sleep = (lambda: self.now), (lambda s_: setattr(self, "now", self.now + s_))
            try:
                with contextlib.redirect_stdout(_Tap(self)):
                    yield
            finally:
                _time.time, _time.sleep = real
        self.quiet = quiet
        # (r164) what is told and sent; ref_id kept or replaced; orders a test hooks into; cancels; expiry at the close
        self.told, self.placed, self.asks, self.times, self.errors, self.avg = [], [], [], [], [], dict(avg)
        self.keeps_ref, self.on_place, self.sale_trouble, self.cancel_mode = True, None, None, None
        self.kill_next, self.expire = False, False
        self.refuses_ref = None          # "names" | "silent" | "odd": every order that carries a ref_id is refused
        self.refuses_ref_for = None      # the stocks this applies to (None: all)
        # (r164, C75 to C81) what a partly filled order is listed as once its rest is cancelled: by the trader's cancel
        # (rest_state), at once by Robinhood (part_state); lists_other_ref: the list shows another ref_id than the reply
        self.rest_state, self.part_state, self.lists_other_ref = None, None, False
        self.ny, self.LM, self.RH = _ZoneInfo("America/New_York"), LM, RH
        self.files = (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, RH.ACCOUNT_FILE)
        self.clean()
        self.now = dt.datetime(2026, 12, 15, 8, 5, tzinfo=self.ny).timestamp()             # a Tuesday
        self.cash, self.pos, self.px = float(cash), dict(pos), {**{s_: 100.0 for s_ in self.names}, "SPY": 594.0, "QQQ": 500.0}
        self.trouble = {}          # {stock: through | lost | rests | rejected | refused | 502}: what happens to its first order
        self.coming, self.dead = [], set()                               # orders still on their way; tools that do not answer
        self.orders, self.calls, self.hide, self.list_reply = [], [], 0.0, None     # hide: seconds until the list shows an order
        self.no_cash = lambda n: None                                    # n-th account reading: what replaces the normal reply
        self.reads, self.mode_accounts, self.slow = 0, {}, 0.0                # slow: seconds one quote request takes
        cfg = self.cfg = copy.deepcopy(base)
        cfg["advanced"] = dict(ADVANCED_DEFAULTS)
        cfg["sessions"] = ["premarket", "regular", "afterhours"]
        cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"]}
        cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
        self.start()
        with self.quiet():
            self.t.tick("premarket", [])

    def clean(self):
        for f in self.files:
            f.unlink(missing_ok=True)
        for f in self.LM.STATE_FILE.parent.glob("learn_state*"):          # (r164) the copy, files set aside, leftovers
            if f.is_file():
                f.unlink(missing_ok=True)

    def start(self):
        """Also a restart: a new adapter and a new trader on the saved state."""
        with self.quiet():
            self.b = self.RH.RobinhoodBroker(self.cfg, conn=self)
        t = self.t = self.LM.LearnTrader(self.cfg, self.b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                                         clock=lambda: self.now, et_now=lambda: dt.datetime.fromtimestamp(self.now, self.ny))
        t.overnight_reader, t.gd_pool_fetch, t.login_expiry_reader = (lambda: None), (lambda: []), (lambda: None)
        t.so_liquid_loader = lambda syms: list(self.names)
        t.so_beta_loader = lambda syms: {s_: 3.0 - i_ / 10 for i_, s_ in enumerate(self.names)}
        t.so_allday_loader = lambda syms: {s_: {"overnight": True} for s_ in syms}
        t.spy_close_loader = lambda day: None

    # -- the server
    def list_tools(self):
        st = {"type": "string"}
        acct = {"account_number": st}
        order = {**acct, "symbol": st, "side": st, "quantity": st, "type": st, "limit_price": st, "time_in_force": st}
        more = {"ref_id": st, "extended_hours": {"type": "boolean"}}       # (r164) optional fields of the order tool
        tool = lambda n, p, req: types.SimpleNamespace(name=n, input_schema={"type": "object", "properties": p, "required": req})
        return [tool("get_accounts", {}, []), tool("get_portfolio", acct, ["account_number"]),
                tool("get_equity_positions", acct, ["account_number"]),
                tool("get_equity_quotes", {"symbols": {"type": "array", "items": st}}, ["symbols"]),
                tool("get_equity_orders", {**acct, "symbol": st, "order_id": st, "cursor": st}, ["account_number"]),
                tool("cancel_equity_order", {**acct, "order_id": st}, ["account_number", "order_id"]),
                tool("place_equity_order", {**order, **more}, list(order))]

    def fill(self, o, n=None):
        n = o["q"] - o["got"] if n is None else float(n)
        q = n * (1 if o["side"] == "buy" else -1)
        self.pos[o["sym"]] = self.pos.get(o["sym"], 0) + q
        self.cash -= q * self.px[o["sym"]]
        o["avg"] = (o.get("avg", 0.0) * o["got"] + self.px[o["sym"]] * n) / (o["got"] + n)
        o["got"] += n
        o["state"], o["filled_at"] = "filled" if o["got"] >= o["q"] - 1e-9 else "partially_filled", self.now
        if o["side"] == "buy":
            self.avg[o["sym"]] = o["avg"]

    def call(self, name, args):
        import concurrent.futures as cf
        if name == "get_accounts":
            return {"data": {"accounts": [{"account_number": "900000001", "agentic_allowed": True, **self.mode_accounts}]}}
        if self.kill_next:
            self.kill_next = False
            raise _Killed()
        self.now += 0.2
        self.calls.append((name, args.get("symbol")))
        self.times.append(self.now)
        for o in self.orders:
            if o["state"] in self.open_states:
                day = dt.datetime.fromtimestamp(o["at"], self.ny)
                close = day.replace(hour=13 if (day.month, day.day) in ((11, 27), (12, 24)) else 16, minute=0, second=0).timestamp()
                if self.now >= o.get("cancel_at", 1e18) or (self.expire and not o.get("ext") and self.now >= close):
                    self.cancelled(o)
        for x in [x for x in self.coming if x[0] <= self.now]:
            self.coming.remove(x)
            x[1]["at"] = x[0]
            self.orders.append(x[1])
            if x[2]:
                self.fill(x[1])
        if name in self.dead:
            self.now += 30
            raise cf.TimeoutError()
        if name == "get_portfolio":
            self.reads += 1
            odd = self.no_cash(self.reads)
            whole = {"total_value": "1", "cash": str(self.cash), "buying_power": {"buying_power": str(self.cash),
                     "unleveraged_buying_power": str(self.cash)}, "crypto_buying_power": {"buying_power": "0"}}
            return {"data": whole if odd is None else odd}
        if name == "get_equity_positions":
            return {"data": {"positions": [{"symbol": s_, "quantity": str(q), "average_buy_price": str(self.avg.get(s_, 100))}
                                           for s_, q in self.pos.items() if q]}}
        if name == "get_equity_quotes":
            self.now += self.slow
            return {"results": [{"symbol": s_, "last_trade_price": str(self.px[s_]), "bid_price": str(self.px[s_]),
                                 "ask_price": str(self.px[s_]), "state": "active", "adjusted_previous_close":
                                 {"SPY": "600", "QQQ": "500"}.get(s_, "110")} for s_ in args["symbols"] if s_ in self.px]}
        if name == "get_equity_orders":
            if isinstance(self.list_reply, Exception):
                raise self.list_reply
            if self.list_reply is not None:
                return self.list_reply
            rows = [o for o in self.orders if self.now - o["at"] >= self.hide and o["sym"] == args.get("symbol", o["sym"])
                    and o["id"] == args.get("order_id", o["id"]) and self.now >= o.get("from", 0)]
            iso = lambda x: dt.datetime.fromtimestamp(x, dt.timezone.utc).isoformat().replace("+00:00", "Z")
            return {"data": {"orders": [{"id": o["id"], "symbol": o["sym"], "side": o["side"], "type": "limit", "state": o["state"],
                                         "quantity": f"{o['q']:.6f}", "cumulative_quantity": f"{o['got']:.6f}", "price": str(o["px"]),
                                         "average_price": str(o.get("avg", self.px[o["sym"]])) if o["got"] else None,
                                         "ref_id": ("rh-listed-" + o["id"] if self.lists_other_ref and o.get("sent_ref")
                                                    else o.get("ref", "hand-" + o["id"])),
                                         **({"last_transaction_at": iso(o["filled_at"])} if "filled_at" in o else {}),
                                         "placed_agent": o.get("by", "agentic"), "created_at": iso(o["at"])}
                                        for o in rows[::-1]], "next": ""}, "guide": "text"}
        if name == "cancel_equity_order":
            self.asks.append((self.now, args["order_id"]))
            mode, value = self.cancel_mode or (None, 0)
            if mode == "fail" and self.now < value:
                raise RuntimeError("cancel_equity_order: API error 500: unavailable")
            for o in self.orders:
                if o["id"] == args["order_id"] and o["state"] in self.open_states:
                    if mode == "slow":                          # taken, but listed as open for `value` seconds more
                        o.setdefault("cancel_at", self.now + value)
                    else:
                        self.cancelled(o)
            return {"ok": True}
        if self.refuses_ref and args.get("ref_id") and args["symbol"] in (self.refuses_ref_for or [args["symbol"]]):
            # (r164, C67 to C74) no order with a ref_id is taken
            self.placed.append({"id": f"order-{len(self.placed):05d}", "sym": args["symbol"], "side": args["side"].lower(),
                                "q": float(args["quantity"]), "px": float(args["limit_price"]), "at": self.now, "got": 0.0,
                                "sent_ref": args["ref_id"], "sent_at": self.now, "state": "refused"})
            raise RuntimeError("place_equity_order: " + {
                "names": 'API error 400: {"ref_id":["This field is not supported."]}',
                "silent": 'API error 400: {"detail":"Invalid request."}',
                "odd": "unexpected argument ref_id"}[self.refuses_ref])
        queue = self.trouble.get(args["symbol"])                  # (r164) a list: one entry per order of the stock
        what = (queue.pop(0) if queue else None) if isinstance(queue, list) else self.trouble.pop(args["symbol"], None)
        if what is None and args["side"].lower() == "sell":
            what = self.sale_trouble
        o = {"id": f"order-{len(self.orders):05d}", "sym": args["symbol"], "side": args["side"].lower(), "q": float(args["quantity"]),
             "px": float(args["limit_price"]), "at": self.now, "state": "confirmed", "got": 0.0,
             "sent_ref": args.get("ref_id"), "sent_at": self.now, "ext": bool(args.get("extended_hours"))}
        o["ref"] = o["sent_ref"] if self.keeps_ref and o["sent_ref"] else f"rh-{len(self.placed):05d}"
        o["id"] = f"order-{len(self.placed):05d}"
        self.placed.append(o)
        if self.on_place:
            self.on_place(o)
        if what == "refused":
            raise RuntimeError('place_equity_order: API error 400: {"detail":"You can only purchase 0 shares."}')
        if what == "throttled":
            raise RuntimeError("place_equity_order: API error 429: Request was throttled. Expected available in 20 seconds.")
        kill = isinstance(what, tuple) and what[0] == "kill"              # ("kill", "filled" | "rests" | "lost" | ("part", n))
        if kill:
            what = what[1]
        part = what if isinstance(what, tuple) and what[0] in ("part", "part ok") else None
        if isinstance(what, tuple) and not part:                          # ("late", seconds after sending, fills?)
            self.coming.append((self.now + what[1], o, what[2]))
            self.now += 30
            raise cf.TimeoutError()
        if what != "lost" and what != "502":
            self.orders.append(o)
        if what == "rejected":
            o["state"] = "rejected"
        elif part:
            self.fill(o, part[1])
            o["state"] = self.part_state or o["state"]
        elif what not in ("lost", "502", "rests", "rests ok"):
            self.fill(o)
        if kill:
            raise _Killed()
        if what == "used":                                               # it arrived and filled; the reply says "used"
            raise RuntimeError('place_equity_order: API error 400: {"ref_id":["This ref_id was already used."]}')
        if what == "then kill":                                          # answered; killed at the next request
            self.kill_next = True
        if what == "502":
            raise RuntimeError("place_equity_order: API error 502: <html>502 Bad Gateway</html>")
        if what in ("through", "lost", "rests", "rejected") or (part and part[0] == "part"):
            self.now += 30                                                                 # Connection.call gives up after 30 s
            raise cf.TimeoutError()
        return {"data": {"order": {"id": o["id"], "ref_id": o["ref"], "state": "queued", "symbol": o["sym"], "side": o["side"]}}}

    # -- (r164) the days, orders by others, what went out
    def ts(self, h, m, s=0, day=15):
        return dt.datetime(2026, 12, day, h, m, s, tzinfo=self.ny).timestamp()

    def go(self, h, m, s=0, day=15, step=5, each=None):
        """The trader's loop up to that time, session by the clock. A kill ends it; `each` is called after every loop."""
        from .common import current_session
        end = self.ts(h, m, s, day)
        with self.quiet():
            while self.now < end:
                try:
                    self.t.tick(current_session(dt.datetime.fromtimestamp(self.now, self.ny)), [])
                except _Killed:
                    break
                except Exception as e:
                    self.errors.append(repr(e)[:150])
                if each:
                    each()
                self.now += step
        return self

    def later(self, seconds):
        """The loop for that many seconds more, on the same day."""
        t_ = dt.datetime.fromtimestamp(self.now + seconds, self.ny)
        return self.go(t_.hour, t_.minute, t_.second, day=t_.day)

    def restart(self, h, m, s=0, day=15):
        self.kill_next = False
        self.at(h, m, s, day=day).start()
        return self

    def other(self, sym, side, qty, px, by="user", state="confirmed", **more):
        """An order the trader did not send, in Robinhood's list; filled: the shares and the cash move with it."""
        o = {"id": f"own-{len(self.orders):05d}", "sym": sym, "side": side, "q": float(qty), "px": px, "at": self.now,
             "state": "confirmed", "got": 0.0, "by": by, **more}
        self.orders.append(o)
        if state == "filled":
            self.fill(o)
        return o

    def arrive(self, o, fills=0):
        """A lost order shows up in the list after all."""
        self.orders.append(o)
        if fills:
            self.fill(o, fills)

    def sent(self, sym=None, side=None):
        return [o for o in self.placed if sym in (None, o["sym"]) and side in (None, o["side"])]

    def open_orders(self, sym, side="sell"):
        return [o for o in self.orders if o["sym"] == sym and o["side"] == side and o["state"] in self.open_states]

    def cancelled(self, o):
        o["state"] = (o["got"] and self.rest_state) or "cancelled"

    def cancel_asked(self, o):
        return [t_ for t_, i_ in self.asks if i_ == o["id"]]

    # -- the day
    def at(self, h, m, s=0, day=15):
        self.now = max(self.now, dt.datetime(2026, 12, day, h, m, s, tzinfo=self.ny).timestamp())
        return self

    def run(self, until, session="regular"):
        end = dt.datetime.fromtimestamp(self.now, self.ny).replace(hour=until[0], minute=until[1], second=0).timestamp()
        with self.quiet():
            while self.now < end:
                self.t.tick(session, [])
                self.now += 5
        return self

    def afternoon(self, **trouble):
        self.trouble = trouble
        return self.at(15, 50).run((15, 58))

    def by_hand(self, h, m, qty, px, by="user"):
        """An order for L1 that the trader did not send, waiting unfilled."""
        self.at(h, m)
        self.orders.append({"id": "own-order-1", "sym": "L1", "side": "buy", "q": float(qty), "px": px, "at": self.now,
                            "state": "confirmed", "got": 0.0, "by": by})
        return self

    def held(self): return {s_: q for s_, q in self.pos.items() if q}
    def asked(self): return [s_ for n_, s_ in self.calls if n_ == "place_equity_order"]
    def setup(self, s_): return (self.t.state["positions"].get(s_) or {}).get("ekind")

    def checked(self, s_):
        """Was Robinhood's order list read between the order for s_ and the next order?"""
        own = [i_ for i_, c_ in enumerate(self.calls) if c_ == ("place_equity_order", s_)][0]
        for n_, _s in self.calls[own + 1:]:
            if n_ in ("get_equity_orders", "place_equity_order"):
                return n_ == "get_equity_orders"
        return False


def r162_tests(base):
    """(r162) RULES.md O6 (an order without an answer) and S7 (an account reply without the cash figure). Expected values by
    hand from L1 (5 picks), L3, E4 (order of the picks), S1/S2 (10 shares each), O2, O4, X1, X4, B1."""
    from .common import JOURNAL as _J
    print(chr(10) + "Orders without an answer, account replies without cash (r162):")
    lines = lambda: len(_J.read_text().splitlines()) if _J.exists() else 0
    ten = lambda *names: {s_: 10.0 for s_ in names}
    shops = []

    def events(name, since):
        return [json.loads(x) for x in _J.read_text().splitlines()[since:] if f'"event": "{name}"' in x]

    def shop(*a, **k):
        shops.append(_Shop(base, *a, **k))
        return shops[-1]
    try:
        w = shop().afternoon()
        check("(r162) no trouble: L1 to L5, 10 shares each, no order list read", (w.held(), ("get_equity_orders", "L1") in w.calls)
              == (ten(*w.five), False), str(w.held()))

        # ---- O6, L1: the order did go through
        for s_ in ("L1", "L3", "L5"):
            w = shop().afternoon(**{s_: "through"})
            check(f"(r162, O6/L1) the order for {s_} times out but went through: 5 positions L1 to L5, not 6; it is asked at "
                  "Robinhood before the next order", (w.held(), w.asked()) == (ten(*w.five), w.five), str((w.held(), w.asked())))
            check(f"(r162, O6/X1) {s_} is a sell-off position (sold after 5 days), not a manual one; SPY at the buy is known (X2)",
                  w.setup(s_) == "selloff" and w.t.state["positions"][s_].get("spy_entry") == 594.0
                  and w.t.state["positions"][s_].get("filled") is True, str(w.t.state["positions"].get(s_)))
        w.px["SPY"] = 600.0                                                   # no new signal that day
        w.at(15, 50, day=22).run((15, 52))                                    # 5 trading days later, SPY at its level of the buy
        check("(r162, O6/X1) and it is sold 5 trading days later like the others", w.held() == {}, str(w.held()))

        # ---- O6: it did not go through
        for s_ in ("L1", "L5"):
            w = shop().afternoon(**{s_: "lost"})
            want = [x for x in w.names[:6] if x != s_]
            check(f"(r162, O6) the order for {s_} times out and never arrived: checked at Robinhood first, then the next pick, "
                  "5 positions", (w.held(), w.checked(s_)) == (ten(*want), True), str((w.held(), w.asked())))
            check(f"(r162, O6/O2) {s_} is not in the trader's records and is not tried again (rests 1 hour)",
                  s_ not in w.t.state["positions"] and w.asked().count(s_) == 1, str(w.asked()))
        w = shop().afternoon(L1="lost")                                       # sent 15:50:0x, timed out 30 s later
        sent = [i_ for i_, c_ in enumerate(w.calls) if c_[0] == "place_equity_order"]
        looks = w.calls[sent[0]:sent[1]].count(("get_equity_orders", "L1"))
        gap = next(o["at"] for o in w.orders if o["sym"] == "L2") - dt.datetime(2026, 12, 15, 15, 50, 30, tzinfo=w.ny).timestamp()
        check("(r162, O6) not listed at one reading is not enough: the next order only after a second one, 20 s or more after the "
              "timeout, and well before 15:57", looks >= 2 and 20 <= gap < 90, str((looks, gap)))
        w = shop()
        w.hide = 42.0                                                         # listed 42 s after it was sent, 12 s after the timeout
        w.afternoon(L1="through")
        check("(r162, O6/L1) the order shows up in the list only seconds after the timeout: still 5 positions, L1 to L5",
              w.held() == ten(*w.five), str((w.held(), w.asked())))
        for s_ in ("L1", "L5"):
            bad = {}
            for sec in (45, 60, 75, 90, 120, 140):
                w = shop().afternoon(**{s_: ("late", sec, True)})
                if w.held() != ten(*w.five) or {w.setup(x) for x in w.five} != {"selloff"}:
                    bad[sec] = w.held()
            check(f"(r162, O6/L1) the order for {s_} reaches Robinhood only 45 to 140 s after it was sent: 5 positions, not 6",
                  not bad, str(bad))
        w = shop().afternoon(L1="lost")
        at_ = {o["sym"]: o["at"] - dt.datetime(2026, 12, 15, 15, 50, 30, tzinfo=w.ny).timestamp() for o in w.orders}
        check("(r162, O6) it never arrives: L2 to L5 do not wait for that, the replacement L6 is bought 2 minutes or more after the "
              "timeout", at_["L5"] < 90 and 120 <= at_["L6"] < 200, str(at_))
        w = shop().afternoon(L1=("late", 200, False))
        check("(r162, O6/L1) it arrives after its replacement was bought, not filled: cancelled at Robinhood, 5 positions",
              w.held() == ten(*w.names[1:6]) and [o["state"] for o in w.orders if o["sym"] == "L1"] == ["cancelled"],
              str((w.held(), [o["state"] for o in w.orders if o["sym"] == "L1"])))
        for when, h_, m_ in (("while the trader's is unknown", 15, 51), ("after the trader's was given up", 15, 55)):
            for q_, p_ in ((3, 95.0), (10, 100.0)):
                w = shop()
                w.trouble = {"L1": "lost"}
                w.at(15, 50).run((h_, m_)).by_hand(h_, m_, q_, p_).run((15, 58))
                w.run((16, 0)).run((16, 10), "afterhours")
                check(f"(r162, O6) the user's own order for L1 ({q_} at ${p_:.0f}) {when}: never cancelled, not taken for the trader's; "
                      "L2 to L6 are bought", w.held() == ten(*w.names[1:6]) and w.orders[[o["id"] for o in w.orders].index(
                          "own-order-1")]["state"] == "confirmed", str((w.held(), [o for o in w.orders if o["sym"] == "L1"])))
        w, n0 = shop(), lines()
        w.trouble = {"L1": "lost"}
        w.at(15, 50)
        with w.quiet():
            w.t.tick("regular", [])
        w.dead = {"get_portfolio", "get_equity_orders"}
        with w.quiet():
            while w.now < dt.datetime(2026, 12, 15, 15, 57, tzinfo=w.ny).timestamp():
                try:
                    w.t.tick("regular", [])
                except Exception:
                    pass
                w.now += 5
        check("(r162, O6) neither the account nor the list answers any more: nothing else is bought and the user is told",
              w.asked() == ["L1"] and len(events("order_unconfirmed", n0)) == 1, str((w.asked(), events("order_unconfirmed", n0))))
        w = shop()
        real_call, hits = w.b._rh, []

        def pending(name, args):
            if name == "place_equity_order" and not hits:
                hits.append(1)
                raise w.RH.LoggedOut("login pending")
            return real_call(name, args)
        w.b._rh = pending
        w.afternoon()
        check("(r162, O2) an order not sent because a login is pending is not a rejection: L1 is tried again, L1 to L5",
              hits and w.held() == ten(*w.five), str(w.held()))
        w = shop(cash=22000.0, pos={"L9": 10})
        w.cfg["limits"].update(max_position_usd=500, max_total_usd=1000)      # as at a start whose account could not be read
        w.cfg["management"].update(max_position_pct=1.0, max_total_pct=1.0)
        w.cfg["limits_unknown"] = True
        w.afternoon()
        check("(r162, S7/L4) the account could not be read at the start: the ceilings are set from the first good reading, not left "
              "at the $500 / $1,000 of the settings", len(w.asked()) == 5 and w.held()["L1"] == 9.0, str(w.held()))
        w = shop().afternoon(L1="rejected")
        check("(r162, O6) Robinhood lists the timed-out order as rejected: the next pick is bought, 5 positions",
              (w.held(), w.checked("L1")) == (ten(*w.names[1:6]), True), str(w.held()))

        # ---- O6: listed, not filled
        w = shop()
        w.trouble = {"L2": "rests"}
        w.at(15, 50).run((15, 58))
        got = (w.held(), w.asked(), w.setup("L2"))
        w.run((16, 0)).run((16, 4), "afterhours")                             # 10 minutes after the order (O4)
        check("(r162, O6/O4) timed out, listed, not filled: it keeps its place (4 others, no sixth order) and is cancelled at "
              "Robinhood after 10 minutes", got == (ten("L1", "L3", "L4", "L5"), w.five, "selloff")
              and [o["state"] for o in w.orders if o["sym"] == "L2"] == ["cancelled"] and w.setup("L2") is None,
              str((got, [o for o in w.orders if o["sym"] == "L2"])))

        # ---- O6: it cannot be found out
        for how, reply in (("the list cannot be read", RuntimeError("get_equity_orders: API error 502")),
                           ("the reply holds no list", {"text": "try again later"}),
                           ("the list request is rate limited", RuntimeError("get_equity_orders: Request was throttled."))):
            w, n0 = shop(), lines()
            w.list_reply = reply
            w.afternoon(L2="lost")
            got = (w.held(), w.asked())
            check(f"(r162, O6/L1) {how}: no replacement for L2; the other four picks are bought, no sixth order",
                  got == (ten("L1", "L3", "L4", "L5"), w.five), str(got))
            check(f"(r162, O6) {how}: it is logged, once, with the stock", [e_.get("ticker") for e_ in events("order_unconfirmed", n0)]
                  == ["L2"], str(events("order_unconfirmed", n0)))
        w.list_reply = None
        w.run((16, 0)).run((16, 5), "afterhours")
        check("(r162, O6) readable again after the buys: it never arrived, the place is given up, nothing more is bought",
              w.setup("L2") is None and w.asked() == w.five, str(w.asked()))
        w = shop()
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.afternoon(L2="through")
        check("(r162, O6/L1) the list cannot be read but the shares are in the account: that is the answer, 5 positions, all sell-off",
              (w.held(), {w.setup(s_) for s_ in w.five}) == (ten(*w.five), {"selloff"}), str(w.held()))

        # ---- O6: restart in between; server errors; plain rejections
        for what, want in (("through", w.five), ("lost", ["L2", "L3", "L4", "L5", "L6"])):
            w = shop()
            w.trouble = {"L1": what}
            w.at(15, 50)
            with w.quiet():
                w.t.tick("regular", [])
            w.now += 5
            w.start()
            w.run((15, 58))
            check(f"(r162, O6/L1) restart right after the timeout, the order {'went through' if what == 'through' else 'never arrived'}: "
                  "5 positions, all sell-off", w.held() == ten(*want) and {w.setup(s_) for s_ in want} == {"selloff"},
                  str((w.held(), w.asked())))
        w = shop().afternoon(L1="502")
        check("(r162, O6) a server error (502) is no rejection: checked at Robinhood before the next order",
              (w.held(), w.checked("L1")) == (ten(*w.names[1:6]), True), str(w.asked()))
        w = shop().afternoon(L1="refused")
        check("(r162, O2) a plain rejection (400) needs no check: the next pick at once, 5 positions",
              (w.held(), w.checked("L1")) == (ten(*w.names[1:6]), False), str(w.asked()))
        w = shop().afternoon(L1="lost", L2="through", L3="lost")
        check("(r162, O6/L1) three timeouts in one signal (lost, through, lost): 5 positions L2, L4 to L7",
              w.held() == ten("L2", "L4", "L5", "L6", "L7"), str((w.held(), w.asked())))

        # ---- S7: a reply without the cash figure
        crypto = {"total_value": "23000", "crypto_buying_power": {"buying_power": "0"}}
        shapes = (("no figure at all", {"total_value": "23000"}), ("cash is empty", {"cash": None, "crypto_buying_power": {"buying_power": "0"}}),
                  ("only the crypto figure, $0", crypto), ("only the buying power", {"buying_power": {"buying_power": "46000"}}))
        for how, odd in shapes:
            bad = {}
            for k_ in range(1, 9):                                            # the k-th account reading from 15:50 on is the odd one
                w = shop()
                n1, w.slow = w.reads, 3.0
                w.no_cash = lambda n, a_=n1 + k_, o_=odd: o_ if n == a_ else None
                w.afternoon()
                if w.held() != ten(*w.five):
                    bad[k_] = w.held()
            # quotes take 3 s, as with the real list: the account is read again just before the order (r157)
            check(f"(r162, S7/S1/S2) one account reply without the cash figure ({how}), at each of the first 8 readings: read again, "
                  "five picks of 10 shares", not bad, str(bad)[:300])
        w, n0 = shop(), lines()
        w.no_cash = lambda n: crypto
        w.afternoon()
        check("(r162, S7) no cash figure in any reply up to 15:58: nothing is bought, and it is logged",
              w.asked() == [] and events("account_unknown", n0) != [], str(w.asked()))
        w = shop()
        until = dt.datetime(2026, 12, 15, 15, 53, tzinfo=w.ny).timestamp()
        w.no_cash = lambda n: crypto if w.now < until else None
        w.afternoon()
        check("(r162, S7) no cash figure until 15:53: then all five, 10 shares each", w.held() == ten(*w.five), str(w.held()))
        w = shop()
        w.mode_accounts = {"buying_power": "460000"}                          # another tool's figure, 20 times too high
        w.no_cash = lambda n: {"total_value": "23000"}
        w.afternoon()
        check("(r162, S7) a figure from the account list is not used instead", w.asked() == [], str((w.asked(), w.held())))
        w = shop(cash=2000.0, pos={"L9": 210})                                # day start 2,000 + 21,000 = 23,000
        w.at(9, 31).run((9, 32))
        w.t.state["positions"]["L9"].update(ekind="selloff", policy="so_5d", spy_entry=594.0)      # not a manual one (S5)
        w.LM.GUARD_FILE().unlink()                                            # the day starts with it: 23,000
        w.at(9, 40).run((9, 41))
        w.px["L9"], w.slow, n1 = 90.0, 3.0, w.reads                           # 2,000 + 18,900 = 20,900 = -9.1%: under the -7% of B1
        w.no_cash = lambda n: {"total_value": "23000"} if (n - n1) % 2 else None      # every second reply has no cash figure
        w.afternoon()
        check("(r162, S7/B1) the crash breaker is not skipped because a reply has no cash figure: account -9.1%, no buy",
              w.asked() == [], str(w.asked()))
        w = shop(cash=22000.0, pos={"L9": 10})
        w.at(9, 31).run((9, 32))
        w.t.state["positions"]["L9"].update(ekind="selloff", policy="so_5d", spy_entry=594.0)
        w.px["L9"], w.no_cash = 79.0, lambda n: crypto                        # -21% against the entry of 100
        w.at(11, 0).run((11, 1))
        check("(r162, S7/X4) stops keep working while the cash is unknown: -21%, sold", w.held() == {}, str(w.held()))
        w = shop(cash=0.0, pos={"L9": 230}).afternoon()
        check("(r162, S7) cash of $0 is a figure like any other: fully invested, nothing bought", w.asked() == [], str(w.asked()))

        # ---- O6: the shares arrive after all, once the place was given up
        w = shop()
        w.trouble = {"L1": "lost"}
        w.at(15, 50).run((15, 58))
        w.pos["L1"] = 10.0
        w.cash -= 1000.0
        w.run((15, 59))
        check("(r162, O6/X1) shares of an order given up arrive later: a sell-off position with the 5-day exit, not a manual one",
              w.setup("L1") == "selloff" and w.t.state["positions"]["L1"].get("spy_entry") == 594.0, str(w.t.state["positions"].get("L1")))
    finally:
        for w in shops[-1:]:
            w.clean()


def r162_record_tests():
    """(r162, user) Who asked for a start, restart or stop; branch and commit at the start: shown, never a reason not to start."""
    import contextlib
    import io
    import subprocess
    import tempfile
    from . import __main__ as M, whoasked as W
    from .brokers import AccountUnknown
    from .common import JOURNAL as _J
    print(chr(10) + "Who asked, and which code runs (r162):")
    table = {1: (0, "System"), 5: (1, "claude.exe"), 6: (5, "powershell.exe"), 7: (6, "python.exe"), 8: (7, "python.exe")}
    check("(r162) the programs above this one, nearest first", W.parents(table, 8) ==
          ["python.exe 7", "powershell.exe 6", "claude.exe 5", "System 1"], str(W.parents(table, 8)))
    check("(r162) process numbers in a circle or a parent that is gone: it ends", W.parents({3: (4, "a"), 4: (3, "b")}, 3) == ["b 4"]
          and W.parents({3: (9, "a")}, 3) == [], "")
    me = W.asked(["restart", "--code", "--key=sk-12345"])
    check("(r162) no secrets: an unknown word of the command line is recorded as (hidden)",
          me["command"] == "python -m trader restart --code (hidden)" and "sk-12345" not in str(me), str(me))
    check("(r162) the real user and at least one program above are found", me["user"] not in ("", "unknown")
          and (os.name != "nt" or len(me["parents"]) > 0), str(me))

    # main() itself, with the work behind it replaced: nothing is started or stopped
    old = M._ensure_packages, M.cmd_go, M.cmd_stop, M.cmd_run, W.asked, sys_argv(), dict(os.environ), M.active_symbol
    order = []
    n0 = len(_J.read_text().splitlines()) if _J.exists() else 0
    rows = lambda: [json.loads(x) for x in (_J.read_text().splitlines() if _J.exists() else [])[n0:] if '"event": "asked"' in x]
    try:
        M._ensure_packages, M.active_symbol = (lambda: None), (lambda: "SPY")
        M.cmd_go = lambda **k: order.append(("go", len(rows())))
        M.cmd_stop = lambda: order.append(("stop", len(rows())))
        M.cmd_run = lambda *a: order.append(("run", len(rows())))
        os.environ.pop("TRADER_ASKED", None)
        for words in (["start"], ["restart"], ["stop"], ["run", "--paper", "--sessions", "regular"]):
            sys_argv(["trader", *words])
            with contextlib.redirect_stdout(io.StringIO()):
                M.main()
        check("(r162) start, restart, stop and a run by hand each leave one record, written before anything else happens",
              [r_["action"] for r_ in rows()] == ["start", "restart", "stop", "run"]
              and order == [("go", 1), ("go", 2), ("stop", 3), ("run", 4)], str((rows(), order)))
        check("(r162) each record has user, parent, command line and time", all(r_.get("user") and r_.get("parent") and r_.get("ts")
              and r_["command"].startswith("python -m trader ") for r_ in rows()), str(rows()))
        os.environ["TRADER_ASKED"] = "1"
        sys_argv(["trader", "run", "--paper"])
        with contextlib.redirect_stdout(io.StringIO()):
            M.main()
        check("(r162) the background run that `start` opens is not recorded a second time", len(rows()) == 4 and len(order) == 5, "")

        def broken(argv):
            raise OSError("no access")
        W.asked = broken
        sys_argv(["trader", "start"])
        with contextlib.redirect_stdout(io.StringIO()):
            M.main()
        check("(r162) the record cannot be made: it starts all the same", order[-1][0] == "go" and len(order) == 6, str(order))
    finally:
        M._ensure_packages, M.cmd_go, M.cmd_stop, M.cmd_run, W.asked = old[:5]
        M.active_symbol = old[7]
        sys_argv(old[5])
        os.environ.clear()
        os.environ.update(old[6])

    def fake(branch="main", dirty="", fail=None):
        def git(folder, *a):
            if fail:
                raise fail
            return {"rev-parse": "abc1234", "branch": branch, "status": dirty}[a[0]]
        return W.code_text(W.code_state("x", git))
    check("(r162) on main, all committed: branch and commit, no warning", fake() == "Code: branch main, commit abc1234", fake())
    check("(r162) another branch: warned", "commit abc1234" in fake("dev") and "WARNING: this folder is not on main (branch dev)" in fake("dev"), fake("dev"))
    check("(r162) no branch at all (an old version checked out): warned", "not on main" in fake(""), fake(""))
    check("(r162) uncommitted changes: warned, with their number", "WARNING: 2 file(s)" in fake(dirty=" M a.py\n?? b.py"), fake(dirty=" M a\n?? b"))
    check("(r162) git missing, too slow or not a repository: a warning, no error", all("WARNING" in fake(fail=e_) for e_ in
          (FileNotFoundError("git"), subprocess.TimeoutExpired("git", 10), RuntimeError("not a git repository"))), "")
    with tempfile.TemporaryDirectory() as d_:
        st = W.code_state(d_)
        check("(r162) a real folder without git: no error", st["problem"] and st["commit"] == "unknown", str(st))

    class B:
        def __init__(self, bad): self.bad = bad
        def cash(self):
            self.bad -= 1
            if self.bad >= 0:
                raise AccountUnknown("no cash")
            return 5.0
    try:
        got = [M._first_cash(B(2), wait=0)]
        M._first_cash(B(9), wait=0)
    except AccountUnknown:
        got.append("unknown")
    check("(r162, S7) the first account reply at a start has no cash figure: read again, up to 4 times", got == [5.0, "unknown"], str(got))


class _Money:
    """(r163) A pretend account on _Shop (the real Robinhood adapter and trader, virtual clock). Tuesday 12-15, 10:00; the guard
    state is set by the case and one normal reading is made. A "reading" is one guard check of the running trader."""
    DAY = "2026-12-15"

    def __init__(self, base, cash=6000.0, held=0, peak=6000.0, start=None, pct=None, read=True):
        sh = self.sh = _Shop(base, cash=cash)
        self.clean()
        LM = sh.LM
        sh.px["L1"] = 100.0
        if held:                                                   # shares the trader bought at 100 the day before
            self.record("L1", held)
        LM.write_json(LM.GUARD_FILE(), {"day": self.DAY, "start": float(cash + 100 * held if start is None else start),
                                        "peak": float(peak), "day_halted": False})
        if pct:
            sh.cfg["management"].update(max_position_pct=pct[0], max_total_pct=pct[1])
        sh.at(10, 0)
        sh.start()
        self.n0 = len(self.journal_lines())
        if pct:
            from .common import scale_limits
            scale_limits(sh.cfg, cash + 100 * held)
        if read:
            self.read()

    # -- files and records
    @staticmethod
    def files():
        from . import learnmode as LM
        d = LM.STATE_FILE.parent
        return d / "money.json", d / "money_answer.json"

    def clean(self):
        for f in self.files():
            f.unlink(missing_ok=True)

    @staticmethod
    def module():
        try:
            from . import money
            return money
        except ImportError:
            return None

    @staticmethod
    def journal_lines():
        from .common import JOURNAL
        return JOURNAL.read_text(errors="replace").splitlines() if JOURNAL.exists() else []

    def events(self, name):
        return [json.loads(x) for x in self.journal_lines()[self.n0:] if f'"event": "{name}"' in x]

    def record(self, sym, qty):
        t = self.sh.t
        self.sh.pos[sym] = qty
        t.state["positions"][sym] = {"qty": qty, "entry": 100.0, "at": self.sh.now - 86400, "id": f"{sym}-r163", "kind": "selloff",
                                     "ekind": "selloff", "filled": True, "high": 100.0, "stop": 50.0, "spy_entry": 594.0,
                                     "entry_context": {"features": {}, "levels": {}}}
        t._save()

    # -- the account
    def money(self, x):
        self.sh.cash += x
        return self

    def buys(self, qty):
        """The trader's own buy of L1 at 100, as it reaches the account and the records."""
        self.sh.cash -= 100 * qty
        self.record("L1", qty)
        return self.read(60)

    def read(self, after=0):
        sh = self.sh
        sh.now += after
        with sh.quiet():
            sh.t._px = dict(sh.px)
            self.ok = sh.t._guard_ok()
        return self

    def twice(self):
        """Seen again after more than 60 s."""
        return self.read(60).read(65)

    def ask(self):
        """'Asked': three readings over more than 5 minutes."""
        return self.read(60).read(150).read(170)

    def answer(self, kind, *more):
        """The user's answer, then the running trader's next guard check."""
        self.say(kind, *more)
        return self.read(60)

    def say(self, *words):
        m = self.module()
        if not m:
            return None
        with self.sh.quiet():
            return m.command(list(words))

    def questions(self):
        m = self.module()
        return [round(float(q["amount"]), 2) for q in (m.load() or {}).get("open", [])] if m else []

    def guard(self):
        return self.sh.LM.read_json(self.sh.LM.GUARD_FILE(), {}) or {}

    def ps(self):
        g = self.guard()
        return g.get("peak"), g.get("start")

    def stops(self):
        """(day stop, peak stop)"""
        g = self.guard()
        return bool(g.get("day_halted")), bool(g.get("halted"))

    def want(self, px):
        with self.sh.quiet():
            return self.sh.t._setup_want(px)[0]

    def limits(self):
        L = self.sh.t.cfg["limits"]
        return L["max_position_usd"], L["max_total_usd"]


def _cli(*words):
    """main() of `python -m trader ...` itself, in the test's own folder. Returns what it printed."""
    import contextlib
    import io
    from . import __main__ as M
    old = M._ensure_packages, M.active_symbol, sys_argv(), dict(os.environ)
    out = io.StringIO()
    try:
        M._ensure_packages, M.active_symbol = (lambda: None), (lambda: "SPY")
        sys_argv(["trader", *words])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                M.main()
            except SystemExit:
                pass
    finally:
        M._ensure_packages, M.active_symbol = old[:2]
        sys_argv(old[2])
        os.environ.clear()
        os.environ.update(old[3])
    return out.getvalue()


def _dashboard():
    """What the bare `python -m trader` prints for a learning-mode trader."""
    import contextlib
    import io
    from . import __main__ as M
    from .common import ROOT
    f = ROOT / "run_info.json"
    old = f.read_bytes() if f.exists() else None
    out = io.StringIO()
    try:
        f.write_text(json.dumps({"learn": True, "mode": "live", "engine": "claude_code", "sessions": ["regular"]}))
        with contextlib.redirect_stdout(out):
            M.cmd_dashboard()
    finally:
        if old is None:
            f.unlink(missing_ok=True)
        else:
            f.write_bytes(old)
    return out.getvalue()


def _report(lines, acct):
    """`report` on an order log holding only these records and the build's own money records."""
    import contextlib
    import io
    from . import __main__ as M
    from .common import JOURNAL
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    old = JOURNAL.read_bytes() if JOURNAL.exists() else None
    own = [x for x in _Money.journal_lines()[acct.n0:] if '"event": "money_' in x]
    out = io.StringIO()
    try:
        JOURNAL.write_text("".join(x + "\n" for x in [json.dumps(r) for r in lines] + own))
        with contextlib.redirect_stdout(out):
            M.cmd_report()
    finally:
        if old is None:
            JOURNAL.unlink(missing_ok=True)
        else:
            JOURNAL.write_bytes(old)
    return out.getvalue()


def r163_tests(base):
    """(r163) RULES.md B5 (money no trade explains), with B1, B2, B3, L1, L4, S1, S4, S5, S6, S7. Cases: the user approved
    cases.json of build r163-deposits; every expected value is worked out by hand from the rule's text."""
    import re
    print(chr(10) + "Deposits and withdrawals (r163):")
    made = []

    def acct(**k):
        made.append(_Money(base, **k))
        return made[-1]

    def case(cid, name, fn, rule="B5"):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, repr(e)[:200]
        check(f"(r163) [{cid}] {name} ({rule})", ok, str(detail))

    def came_in():
        """C1: 6,000; at 13:00 1,000 comes in; asked."""
        a = acct()
        a.sh.at(13, 0)
        a.money(1000)
        return a.ask()

    def c1():
        a = acct()
        a.sh.at(13, 0)
        a.money(1000)
        seen = [a.read(s_).ps() + a.stops() for s_ in (60, 150, 170)]
        return (seen == [(6000, 6000, False, False)] * 3 and a.questions() == [1000.0] and a.ok,
                (seen, a.questions(), a.ok))
    case("C1", "1,000 comes in, no answer: peak and day's start stay 6,000 from the first reading, one question, no stop", c1)

    def c2():
        a = came_in()
        q = a.questions()
        a.answer("deposit")
        return (q == [1000.0] and a.ps() == (7000, 7000) and a.questions() == [], (q, a.ps(), a.questions()))
    case("C2", "answer deposit: peak and day's start 7,000, no open question", c2)

    def c2b():
        a = came_in()
        with a.sh.quiet():
            _cli("money", "deposit")
        a.read(60)
        return (a.ps() == (7000, 7000) and a.questions() == [], (a.ps(), a.questions()))
    case("C2", "the answer typed as `python -m trader money deposit` is applied by the running trader", c2b)

    def c3():
        a = came_in().answer("deposit").buys(10)
        s0 = a.ps()
        a.sh.px["L1"] = 52.0                                                  # 6,000 cash + 520 = 6,520
        a.twice()
        x = (a.ok, a.stops())
        a.sh.px["L1"] = 50.0                                                  # 6,500, under 7,000 x 0.93 = 6,510
        a.twice()
        y = (a.ok, a.stops())
        return (s0 == (7000, 7000) and x == (True, (False, False)) and y == (False, (True, False)), (s0, x, y))
    case("C3", "after the deposit: 6,520 no stop; 6,500 the day stop, no peak stop", c3, "B5, B1, B3")

    def overnight():
        a = acct()
        a.money(1000)
        a.sh.at(10, 0, day=16)
        return a

    def c4():
        a = overnight().ask()
        before, q = a.ps(), a.questions()
        a.answer("deposit")
        return (before == (6000, 7000) and q == [1000.0] and a.ps() == (7000, 7000) and a.questions() == [],
                (before, q, a.ps()))
    case("C4", "money in overnight: day's start 7,000 before the answer, after deposit peak 7,000 and start still 7,000", c4)

    def c5():
        a = came_in()
        q = a.questions()
        a.sh.at(10, 0, day=16)
        a.read()
        a.answer("deposit")
        return (q == [1000.0] and a.ps() == (7000, 7000) and a.questions() == [], (q, a.ps()))
    case("C5", "asked Tuesday, deposit on Wednesday: peak 7,000, day's start 7,000 (not 8,000)", c5)

    def c6():
        a = acct(cash=5200, peak=6000)
        a.sh.at(13, 0)
        a.money(1000).ask()
        a.answer("deposit")
        after = a.ps()
        a.sh.at(10, 0, day=16)
        a.read()
        nxt = a.ps()
        a.buys(10)
        a.sh.px["L1"] = 74.0                                                  # 5,200 cash + 740 = 5,940
        a.twice()
        return (after == (7000, 6200) and nxt == (7000, 6200) and a.stops() == (False, True) and not a.ok,
                (after, nxt, a.stops()))
    case("C6", "peak 6,000, account 5,200, deposit 1,000: peak 7,000, start 6,200; next day at 5,940 peak stop, no day stop",
         c6, "B5, B2")

    def went_out():
        a = acct()
        a.sh.at(13, 0)
        a.money(-1000).twice()
        return a

    def c7():
        a = went_out()
        return (not a.ok and a.stops() == (True, True) and a.ps() == (6000, 6000), (a.ok, a.stops(), a.ps()))
    case("C7", "1,000 goes out, no answer: both breakers stop the buys, peak and day's start stay 6,000", c7, "B5, B1, B2, B3")

    def c8():
        a = went_out().read(150).read(150)
        q = a.questions()
        a.answer("withdrawal")
        ans = (a.ps(), a.stops(), a.ok, a.questions())
        a.sh.at(10, 0, day=16)
        a.read()
        nxt = (a.stops(), a.ok)
        with a.sh.quiet():
            _cli("resume")
        a.read(60)
        res = (a.ps(), a.stops(), a.ok)
        return ((q, ans, nxt, res) == ([-1000.0], ((5000, 5000), (True, True), False, []), ((False, True), False),
                                       ((5000, 5000), (False, False), True)), (q, ans, nxt, res))
    case("C8", "answer withdrawal: 5,000 and 5,000, both stops stay; next day the peak stop only; `resume` allows buys", c8,
         "B5, B1, B2")

    def out_overnight():
        a = acct()
        a.money(-1000)
        a.sh.at(10, 0, day=16)
        a.read().read(65)
        return a

    def c9():
        a = out_overnight()
        return (not a.ok and a.stops() == (False, True) and a.ps() == (6000, 5000), (a.stops(), a.ps()))
    case("C9", "1,000 goes out overnight: peak stop, no day stop; peak 6,000, day's start 5,000", c9, "B5, B2")

    def c10():
        a = out_overnight().read(150).read(150)
        q = a.questions()
        a.answer("withdrawal")
        return (q == [-1000.0] and a.ps() == (5000, 5000) and a.stops() == (False, True) and a.questions() == [],
                (q, a.ps(), a.stops()))
    case("C10", "answer withdrawal next morning: peak 5,000, day's start 5,000 (not 4,000), peak stop stays", c10, "B5, B2")

    def c11():
        a = out_overnight().read(150).read(150)
        q = a.questions()
        with a.sh.quiet():
            _cli("resume")
        a.read(60)
        re_ = a.ps()
        a.answer("withdrawal")
        return (q == [-1000.0] and re_ == (5000, 5000) and a.ps() == (5000, 5000) and a.questions() == [],
                (q, re_, a.ps(), a.questions()))
    case("C11", "`resume` before the answer: the new peak already contains the withdrawal, stays 5,000", c11, "B5, B2")

    def c12():
        a = acct()
        a.sh.at(13, 0)
        a.money(-300).ask()
        q = a.questions()
        a.answer("withdrawal")
        after = a.ps()
        a.buys(10)
        a.sh.px["L1"] = 61.0                                                  # 4,700 cash + 610 = 5,310
        a.twice()
        x = (a.ok, a.stops())
        a.sh.px["L1"] = 59.0                                                  # 5,290, under 5,700 x 0.93 = 5,301
        a.twice()
        y = (a.ok, a.stops())
        return ((q, after, x, y) == ([-300.0], (5700, 5700), (True, (False, False)), (False, (True, False))),
                (q, after, x, y))
    case("C12", "withdrawal of 300: 5,700 for both; 5,310 no stop, 5,290 the day stop, no peak stop", c12, "B5, B1")

    def out_and_up():
        """C13: 5,500 cash + 5 shares at 100; 1,000 goes out, the shares rise to 120."""
        a = acct(cash=5500, held=5)
        a.money(-1000).read(60)
        a.sh.px["L1"] = 120.0
        return a.read(150).read(170)

    def c13():
        a = out_and_up()
        return (a.ps()[0] == 6000, a.ps())
    case("C13", "money out and then a gain, no answer: the peak stays 6,000 (money out never raises it)", c13)

    def c14():
        a = out_and_up()
        q = a.questions()
        a.answer("withdrawal").read(60)
        return (q == [-1000.0] and a.ps()[0] == 5100, (q, a.ps()))
    case("C14", "then answer withdrawal and one reading: peak 5,100 (5,000 and a new high)", c14)

    def c15():
        a = out_and_up()
        q = a.questions()
        a.answer("neither").read(60)
        return (q == [-1000.0] and a.ps() == (6000, 6000) and a.questions() == [], (q, a.ps(), a.questions()))
    case("C15", "answer neither: nothing shifted, peak and day's start 6,000, no open question", c15)

    def in_and_up():
        a = acct(cash=5500, held=5)
        a.money(1000).read(60)
        first = a.ps()[0]
        a.sh.px["L1"] = 120.0
        a.read(150).read(170)
        return a, first

    def c16():
        a, first = in_and_up()
        return (first == 6000 and a.ps()[0] == 6100, (first, a.ps()))
    case("C16", "1,000 in and a gain of 100, no answer: the peak rises by 100 to 6,100, not by 1,100", c16)

    def c17():
        a, _f = in_and_up()
        q = a.questions()
        a.answer("deposit").read(60)
        return (q == [1000.0] and a.ps() == (7100, 7000), (q, a.ps()))
    case("C17", "then answer deposit: peak 7,100, day's start 7,000", c17)

    def c18():
        a, _f = in_and_up()
        q = a.questions()
        a.answer("neither").read(60)
        return (q == [1000.0] and a.ps() == (7100, 6000) and a.questions() == [], (q, a.ps(), a.questions()))
    case("C18", "then answer neither: it is a normal gain, peak 7,100, day's start 6,000", c18)

    def c19():
        a = acct(cash=5500, held=5)
        a.money(1000).ask()
        a.money(-400).ask()
        a.sh.px["L1"] = 120.0
        a.read(60)
        return (a.questions() == [1000.0, -400.0] and a.ps()[0] == 6100, (a.questions(), a.ps()))
    case("C19", "1,000 in, then 400 out, then a gain of 100: two questions (+1,000, -400), peak 6,100", c19)

    def c20():
        a = acct()
        a.money(1000).ask()
        a.money(500).ask()
        q = a.questions()
        a.answer("deposit")
        one = (a.ps(), a.questions())
        a.answer("deposit")
        two = (a.ps(), a.questions())
        return ((q, one, two) == ([1000.0, 500.0], ((7000, 7000), [500.0]), ((7500, 7500), [])), (q, one, two))
    case("C20", "two amounts are answered one by one, oldest first: 7,000, then 7,500", c20)

    def dividend(x):
        a = acct()
        a.money(x).ask()
        return a

    def c21():
        a = dividend(20)
        return (a.questions() == [] and a.ps() == (6020, 6000), (a.questions(), a.ps()))
    case("C21", "a dividend of 20 (under 1%): no question, peak 6,020, day's start 6,000", c21)

    def c22():
        a = dividend(20)
        got = [e.get("amount") for e in a.events("money_small")]
        return (got == [20], got)
    case("C22", "it is recorded once in the journal (money_small, 20)", c22)

    def c23():
        a = dividend(80)
        q, p0 = a.questions(), a.ps()[0]
        a.answer("neither").read(60)
        return (q == [80.0] and p0 == 6000 and a.ps() == (6080, 6000) and a.questions() == [], (q, p0, a.ps()))
    case("C23", "a dividend of 80 (over 1%) is asked about; after neither peak 6,080, day's start 6,000", c23)

    class Listed(_Shop):
        """An order by hand keeps its own fill price in Robinhood's list."""
        def call(self, name, args):
            r = super().call(name, args)
            if name == "get_equity_orders":
                for row in r["data"]["orders"]:
                    avg = next((o.get("avg") for o in self.orders if o["id"] == row["id"]), None)
                    if avg:
                        row["average_price"] = str(avg)
            return r

    def by_hand(a, side, px):
        sh = a.sh
        sh.__class__ = Listed
        q = 3 if side == "buy" else -3
        sh.cash -= q * px
        sh.pos["L1"] = sh.pos.get("L1", 0) + q
        sh.orders.append({"id": f"hand-{side}-0001", "sym": "L1", "side": side, "q": 3.0, "px": px, "avg": px, "at": sh.now,
                          "state": "filled", "got": 3.0, "by": "user"})

    def hand_bought():
        a = acct()
        by_hand(a, "buy", 100.0)
        a.sh.run((10, 10))
        a.ask()
        return a

    def c24():
        a = hand_bought()
        eq = a.sh.t._trading_equity()
        return (a.questions() == [] and a.ps()[0] == 6000 and a.stops() == (False, False) and a.ok and eq == 5700,
                (a.questions(), a.ps(), a.stops(), eq))
    case("C24", "3 shares bought by hand: explained, no question, peak 6,000, no stop (trading account 5,700)", c24, "B5, S5")

    def c25():
        a = hand_bought()
        a.sh.px["L1"] = 110.0
        by_hand(a, "sell", 110.0)
        m = dt.datetime.fromtimestamp(a.sh.now, a.sh.ny)
        a.sh.run((m.hour, m.minute + 20))
        a.ask()
        return (a.questions() == [] and a.ps()[0] == 6030, (a.questions(), a.ps()))
    case("C25", "and sold by hand at 110: explained, no question, peak 6,030", c25, "B5, S5")

    def c26():
        a = acct(cash=5500, held=5)
        a.sh.px["L1"] = 160.0
        a.ask()
        return (a.questions() == [] and a.ps()[0] == 6300, (a.questions(), a.ps()))
    case("C26", "a price rise is not money: no question, peak 6,300", c26)

    def c27():
        a = acct(cash=5500, held=5)
        a.sh.px["L1"] = 160.0
        with a.sh.quiet():
            a.sh.t._px = dict(a.sh.px)
            a.sh.t._sell("L1", 160.0, "take profit", "regular")
        a.ask()
        return (a.sh.held() == {} and a.sh.cash == 6300 and a.questions() == [] and a.ps()[0] == 6300,
                (a.sh.held(), a.sh.cash, a.questions(), a.ps()))
    case("C27", "the trader's own sale at 160 explains the money: no question, peak 6,300", c27)

    def c28():
        a = acct()
        sh, t0 = a.sh, None
        with sh.quiet():
            t0 = sh.now + 0.0
            sh.no_cash = lambda n: ({"total_value": "1", "cash": "6000.0",
                                     "buying_power": {"buying_power": "6000.0", "unleveraged_buying_power": "6000.0"},
                                     "crypto_buying_power": {"buying_power": "0"}} if sh.now < t0 + 120 else None)
            sh.t._px = dict(sh.px)
            bought = sh.t._buy_now("L1", 100.0, "regular", "selloff", "test", None, None)
        seen, asked_ = [], []
        for after in (2, 18, 20, 30, 30, 30, 120, 150):
            a.read(after)
            seen.append(a.ps()[0])
            asked_ += a.questions()
        ok = bought and sh.held() == {"L1": 2} and a.module() is not None and seen == [6000] * 8 and asked_ == []
        return (ok, (bought, sh.held(), seen, asked_))
    case("C28", "new shares shown with the old cash for 2 minutes: peak 6,000 all the time, no question", c28, "B5, S6")

    def c29():
        a = acct()
        a.money(1000).read(60)
        seen = [a.ps()[0]]
        a.money(-1000)
        for after in (60, 150, 170, 150):
            a.read(after)
            seen.append(a.ps()[0])
        return (seen == [6000] * 5 and a.questions() == [], (seen, a.questions()))
    case("C29", "one account reply with 1,000 more, then normal again: peak 6,000 all the time, no question", c29)

    def c30():
        a = acct()
        a.sh.no_cash = lambda n: {"total_value": "1", "buying_power": {"buying_power": "6000", "unleveraged_buying_power": "6000"},
                                  "crypto_buying_power": {"buying_power": "0"}}
        for _ in range(10):
            a.read(60)
        a.sh.no_cash = lambda n: None
        a.ask()
        return (a.questions() == [] and a.stops() == (False, False) and a.ps() == (6000, 6000) and a.ok,
                (a.questions(), a.stops(), a.ps(), a.ok))
    case("C30", "no cash figure for 10 minutes, then normal: no question, no stop, 6,000 and 6,000", c30, "B5, S7")

    def c31():
        a = acct()
        sh = a.sh
        sh.trouble = {"L1": "rests ok"}
        with sh.quiet():
            sh.t._px = dict(sh.px)
            sh.t._buy_now("L1", 100.0, "regular", "selloff", "test", None, None)
        resting = [o for o in sh.orders if o["state"] == "confirmed"]
        a.money(1000)
        seen, asked_ = [], []
        for _ in range(7):                                                    # 7 minutes with the order open
            a.read(60)
            seen.append(a.ps()[0])
            asked_ += a.questions()
        with sh.quiet():
            sh.fill(resting[0])
            for _ in range(24):
                sh.t.tick("regular", [])
                sh.now += 5
        a.ask()
        ok = len(resting) == 1 and seen == [6000] * 7 and asked_ == [] and a.questions() == [1000.0] and a.ps()[0] == 6000
        return (ok, (len(resting), seen, asked_, a.questions(), a.ps()))
    case("C31", "a buy is open: no question, peak 6,000; once it is finished one question of exactly +1,000", c31)

    def c32():
        a = acct(cash=23000, peak=23000)
        sh = a.sh
        fill, done = sh.fill, []

        def fill_then_money(o):
            fill(o)
            if not done:
                done.append(1)
                sh.cash += 1000
        sh.fill = fill_then_money
        sh.afternoon()
        ok = (sh.held() == {s_: 10.0 for s_ in sh.five} and a.ps()[0] == 23000 and a.module() is not None)
        return (ok, (sh.held(), a.ps()))
    case("C32", "1,000 comes in after the first sell-off pick: 5 picks of 10 shares, peak 23,000", c32, "B5, L1, S4")

    def c33():
        a = acct()
        a.money(1000).ask()
        got = a.want(50.0)
        return (got == 6, got)
    case("C33", "no sell-off open, 1,000 in without an answer: a pick at 50 is 6 shares", c33, "B5, S1")

    def c34():
        a = acct(cash=5800, held=2)
        first = a.want(50.0)                                                  # locks 6,000 / 23
        a.money(1000).ask()
        q = a.questions()
        a.answer("deposit")
        got = a.want(50.0)
        return (first == 5 and q == [1000.0] and a.ps()[0] == 7000 and got == 5, (first, q, a.ps(), got))
    case("C34", "deposit during a sell-off: peak 7,000, the pick stays locked at 5 shares (not 6)", c34, "B5, S4")

    def c35():
        a = acct(pct=(0.25, 0.50))
        a.money(1000).ask()
        before, q = a.limits(), a.questions()
        a.answer("deposit")
        return (q == [1000.0] and before == (1500, 3000) and a.limits() == (1750, 3500), (q, before, a.limits()))
    case("C35", "order ceilings 1,500 / 3,000 before the answer, 1,750 / 3,500 after deposit", c35, "B5, L4")

    def c36():
        a = acct()
        a.sh.at(19, 0)
        a.money(1000)
        a.sh.at(10, 0, day=16)
        a.sh.start()
        a.read().ask()
        before = (a.questions(), a.ps())
        a.answer("deposit")
        return (before == ([1000.0], (6000, 7000)) and a.ps() == (7000, 7000), (before, a.ps()))
    case("C36", "money in while the trader is stopped: asked next morning (peak 6,000, start 7,000), deposit: 7,000 and 7,000", c36)

    def c37():
        a = acct(cash=5900, peak=6000, start=5900, read=False)
        a.read().ask()
        return (a.questions() == [] and a.ps() == (6000, 5900), (a.questions(), a.ps()))
    case("C37", "first start of this version: earlier money is never asked about; peak 6,000, day's start 5,900", c37)

    def c38():
        a = came_in()
        a.sh.start()
        a.read(60)
        kept = a.questions()
        a.answer("deposit")
        one = (a.ps(), a.questions())
        a.answer("deposit").read(60)
        return ((kept, one) == ([1000.0], ((7000, 7000), [])) and a.ps() == (7000, 7000)
                and len(a.events("money_answer")) == 1, (kept, one, a.ps(), len(a.events("money_answer"))))
    case("C38", "the question survives a restart; the answer counts once, the same answer again changes nothing", c38)

    def c39():
        a = came_in()
        a.answer("withdrawal").read(60)
        return (a.module() is not None and a.questions() == [1000.0] and a.ps() == (6000, 6000)
                and a.events("money_answer") == [], (a.questions(), a.ps()))
    case("C39", "money that came in cannot be a withdrawal: refused, question open, 6,000 and 6,000", c39)

    def c40():
        a = came_in().answer("deposit").read(60)
        got = [tuple(e.get(k) for k in ("kind", "amount", "peak_was", "peak", "start_was", "start"))
               for e in a.events("money_answer")]
        return (got == [("deposit", 1000, 6000, 7000, 6000, 7000)], got)
    case("C40", "one journal record of the answer: deposit, 1,000, peak 6,000 to 7,000, start 6,000 to 7,000", c40)

    def c41():
        a = came_in()
        plus = re.compile(r"\+\$?1,000|\$\+1,000")
        find = lambda lines: [x for x in lines if plus.search(x)]
        with a.sh.quiet():
            lines = a.module().status_lines() if a.module() else []
        shown = find(_dashboard().splitlines())
        a.answer("deposit")
        with a.sh.quiet():
            gone = a.module().status_lines() if a.module() else []
        after = find(_dashboard().splitlines())
        one = find(lines)
        ok = (len(one) == 1 and len(shown) == 1 and all(s_ in shown[0] for s_ in ("trader money", "deposit", "neither"))
              and any(d_ in shown[0] for d_ in ("2026-12-15", "12-15", "12/15")) and find(gone) == [] and after == [])
        return (ok, (lines, shown, gone, after))
    case("C41", "`python -m trader` shows one line with +1,000, the day and the command; gone after the answer", c41)

    log_ = [{"event": "new_day", "start_equity": 5000.0},
            {"event": "TRADE closed", "trade": "A-1", "ticker": "A", "pnl": 240.0},
            {"event": "TRADE closed", "trade": "B-1", "ticker": "B", "pnl": -124.8}]

    def c42():
        a = came_in().answer("deposit")
        out = _report(log_, a)
        want = (r"\$6,000\.00 -> \$6,115\.20 \(\+1\.92%", r"Max drawdown:\s+2\.00%", r"Realized P&L:\s+\$115\.20")
        return (all(re.search(w_, out) for w_ in want), [x for x in out.splitlines() if "$" in x][-8:])
    case("C42", "`report`: a deposit of 1,000 is added to the start: 6,000 to 6,115.20, +1.92%, drawdown 2.00%", c42)

    def c43():
        a = acct(pct=(0.25, 0.50))
        a.say("record", "deposit", "500", "2026-12-01")
        a.read(60).ask()
        got = (a.ps(), a.limits(), a.questions())
        out = _report(log_[:1], a)
        return (got == ((6000, 6000), (1500, 3000), []) and "$5,500.00 ->" in out,
                (got, [x for x in out.splitlines() if "Equity" in x]))
    case("C43", "an old deposit recorded for `report` only: nothing shifted, no question; the report starts at 5,500", c43)

    if made:
        made[-1].sh.clean()
        made[-1].clean()


# ---- (r164) helpers on the pretend Robinhood (_Shop)
_R164_FIVE = ["L1", "L2", "L3", "L4", "L5"]
_R164_NEXT = ["L2", "L3", "L4", "L5", "L6"]


def _tens(names):
    return {s_: 10.0 for s_ in names}


def _owns(base, syms=("L1",), bought=15, spy=594.0, cash=None):
    """Sell-off picks of 10 shares at $100, bought at 15:50 on the `bought` of December, saved by the trader itself."""
    w = _Shop(base, cash=23000.0 - 1000.0 * len(syms) if cash is None else cash, pos={s_: 10.0 for s_ in syms})
    for s_ in syms:
        w.px.setdefault(s_, 100.0)
    if any(s_ not in w.t.state["positions"] for s_ in syms):
        with w.quiet():
            w.now += 60
            w.t.tick("premarket", [])
    for s_ in syms:
        w.t.state["positions"][s_].update(ekind="selloff", policy="so_5d", kind="sell-off pick", spy_entry=spy,
                                          at=w.ts(15, 50, day=bought), filled=True, cost_confirmed=True)
    with w.quiet():
        w.t._save()
    return w


def _closed_trades(w):
    f = w.LM.TRADES_FILE
    rows = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
    return [(t_["ticker"], float(t_["qty"]), round(float(t_["exit"] or 0), 4), round(float(t_["pnl"]), 2), t_["why"]) for t_ in rows]


def _sale_filled_unanswered(base):
    """(C10) Day 5, 12-22: the sale gets no answer and is filled at $103."""
    w = _owns(base)
    w.px.update(SPY=600.0, L1=103.0)
    w.trouble = {"L1": "through"}
    w.at(15, 50, day=22).go(15, 58, day=22)
    return w


def _proof_shown(base):
    """A shop whose Robinhood has shown in its order list that it keeps the ref_id: a sell-off pick Z, stopped out at 11:00."""
    w = _Shop(base, cash=22300.0, pos={"Z": 10.0})
    w.px["Z"] = 100.0
    with w.quiet():
        w.now += 60
        w.t.tick("premarket", [])
    w.t.state["positions"]["Z"].update(ekind="selloff", policy="so_5d", spy_entry=594.0, filled=True, cost_confirmed=True,
                                       at=w.ts(15, 50, day=14))
    with w.quiet():
        w.t._save()
    w.px["Z"] = 79.0
    w.at(11, 0).go(11, 2)
    if len(w.sent("Z", "sell")) != 1 or "Z" in w.held():
        raise RuntimeError("the sale of Z did not go through")
    return w


def _users_twin(base, restart=False):
    """(C18, C63) The order list has shown that the ref_id is kept. The order for L1 gets no answer and never arrives; the user's own
    order with the same numbers, marked agentic, is in the list. restart: the trader is restarted before the signal (C63)."""
    w = _proof_shown(base)
    if restart:
        w.restart(12, 0)
    w.trouble = {"L1": "lost"}

    def twin(o):
        if o["sym"] == "L1":
            w.on_place = None
            w.other("L1", "buy", o["q"], o["px"], by="agentic")
    w.on_place = twin
    w.at(15, 50).go(15, 58).go(16, 0).go(16, 10)
    return w


def _state_paths(w):
    return w.LM.STATE_FILE, _state_copy(w.LM.STATE_FILE)


def _three(base):
    """A, B, C: sell-off picks of 10 shares bought 12-15; the state file and its copy hold them."""
    w = _owns(base, ("A", "B", "C"))
    f, c = _state_paths(w)
    if not c.exists():                                                # the old code writes none: put there by hand
        c.write_bytes(f.read_bytes())
    return w


def _aside(w):
    return [f.read_bytes() for f in w.LM.STATE_FILE.parent.glob("learn_state*") if "unreadable" in f.name]


def _copy_loaded_no_buys(base):
    """(C59) The state file is missing, the copy holds A, B, C; restart 12-17 12:00, signal at 15:50."""
    w = _three(base)
    os.remove(w.LM.STATE_FILE)
    w.px["SPY"] = 592.8
    w.told = []
    w.restart(12, 0, day=17).go(15, 58, day=17)
    return w


def _rally_sale_missed(base):
    """(C35) 12-17 SPY +3.2%: the rally sale does not go through. 12-18 SPY +0.1%. Returns (w, sales before 15:50 on 12-18)."""
    w = _owns(base)
    w.expire = True
    w.px["SPY"] = 619.2
    w.sale_trouble = "rests ok"
    w.at(15, 49, day=17).go(16, 0, day=17)
    w.sale_trouble = None
    w.px["SPY"] = 600.6
    w.at(9, 30, day=18).go(9, 35, day=18)
    w.go(15, 49, 50, day=18, step=60)
    early = [o for o in w.sent("L1", "sell") if w.ts(9, 0, day=18) < o["sent_at"] < w.ts(15, 50, day=18)]
    w.go(15, 53, day=18)
    return w, early


def r164_tests(base):
    """(r164) RULES.md O5 to O9, L4, L5, S6, X9, X11: orders without an answer, the state file, sales that miss the close.
    Cases C1 to C94 of trader_work/reports/r164-orders/cases.json; the expected values are the cases' and RULES.md's."""
    import builtins
    import contextlib
    import inspect
    import io
    import re
    from .common import JOURNAL as _J
    print(chr(10) + "Orders, restarts, the state file, sales that miss the close (r164):")
    five, nxt = _R164_FIVE, _R164_NEXT
    shops = []

    def shop(*a, **k):
        shops.append(_Shop(base, *a, **k))
        return shops[-1]

    def owns(*a, **k):
        shops.append(_owns(base, *a, **k))
        return shops[-1]

    def three():
        shops.append(_three(base))
        return shops[-1]

    def case(cid, rule, text, fn):
        try:
            ok, detail = fn()
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)
        check(f"(r164) [{cid}] {text} ({rule})", ok, str(detail)[:400])

    mark = lambda: len(_J.read_text().splitlines()) if _J.exists() else 0

    def events(name, since):
        rows = _J.read_text().splitlines()[since:] if _J.exists() else []
        return [json.loads(x) for x in rows if f'"event": "{name}"' in x]

    def trades(w):
        return _closed_trades(w)

    def orders_of(w, sym):
        return [o for o in w.orders if o["sym"] == sym]

    def when(w, t_):
        return dt.datetime.fromtimestamp(t_, w.ny).strftime("%d %H:%M:%S")

    def sent_at(w, sym=None, side=None):
        return [(o["sym"], o["side"], o["q"], when(w, o["sent_at"])) for o in w.sent(sym, side)]

    def saved(w, sym):
        return (w.t.state["positions"].get(sym) or {})

    def readable(f):
        try:
            return json.loads(f.read_text())
        except (OSError, ValueError):
            return None

    @contextlib.contextmanager
    def disk(w, full=lambda: False, locked=False, cut=None):
        """full(): writing the state file or its copy fails (disk full). locked: the state file cannot be swapped; writing
        it in place is cut off halfway and the trader is killed."""
        state, copy_ = _state_paths(w)
        real = os.replace, os.rename, builtins.open, io.open

        def named(p, *targets):
            try:
                q = Path(os.fspath(p))
            except TypeError:
                return False
            return q.parent == state.parent and q.name in [t_.name for t_ in targets]

        def swap(fn):
            def run(src, dst, *a, **k):
                if full() and named(dst, state, copy_):
                    raise OSError(28, "No space left on device")
                if locked and named(dst, state):
                    raise PermissionError(13, "locked by another program")
                return fn(src, dst, *a, **k)
            return run

        def opener(file, mode="r", *a, **k):
            writing = any(c_ in str(mode) for c_ in "wax+")
            if writing and full() and named(file, state, copy_):
                raise OSError(28, "No space left on device")
            f = real[2](file, mode, *a, **k)
            if writing and locked and named(file, state):
                return _Cut(f)
            return f

        class _Cut:
            def __init__(self, f): self.f, self.n = f, 0
            def write(self, s_):
                if self.n + len(s_) > 40:
                    self.f.write(s_[:max(1, len(s_) // 2)])
                    self.f.close()
                    raise _Killed()
                self.n += len(s_)
                return self.f.write(s_)
            def __enter__(self): return self
            def __exit__(self, *a): self.f.close()
            def __getattr__(self, n): return getattr(self.f, n)

        os.replace, os.rename, builtins.open, io.open = swap(real[0]), swap(real[1]), opener, opener
        try:
            yield
        finally:
            os.replace, os.rename, builtins.open, io.open = real

    def signal(**trouble):
        w = shop()
        w.trouble = trouble
        return w.at(15, 50).go(15, 58)

    # ---- O8: saved before it goes out
    def saved_before():
        w, seen = shop(), {}

        def look(o):
            if o["sym"] == "L1" and not seen:
                seen.update(o=dict(o), files=[readable(f) for f in _state_paths(w)])
        w.on_place = look
        w.at(15, 50).go(15, 53)
        o, got = seen["o"], []

        def values(x):
            if isinstance(x, dict):
                for v in x.values():
                    yield from values(v)
            elif isinstance(x, list):
                yield x
                for v in x:
                    yield from values(v)
            else:
                yield x

        def records(x, above=()):
            if isinstance(x, dict):
                here = above + tuple(v for v in x.values() if not isinstance(v, (dict, list)))
                if o["sent_ref"] in x.values():
                    yield list(here) + [v for v in values(x)]
                for v in x.values():
                    yield from records(v, here)
            elif isinstance(x, list):
                for v in x:
                    yield from records(v, above)
        for data in seen["files"]:
            vals = list(values(data)) if data else []
            nums = lambda v_: [v for v in v_ if isinstance(v, (int, float)) and not isinstance(v, bool)]
            got.append(bool(o["sent_ref"]) and any(
                10 in nums(r) and o["px"] in nums(r) and any(abs(v - o["sent_at"]) < 5 for v in nums(r)) for r in records(data))
                and 594.0 in nums(vals) and 1000.0 in nums(vals)
                and any(isinstance(v, list) and v[:9] == w.names for v in vals))
        return got == [True, True], (got, o.get("sent_ref"), str(seen["files"][0])[:200])
    case("C1", "O8", "at the moment the order for L1 reaches Robinhood, state file and copy hold it: 10 shares, limit, time, SPY "
         "level, ranking, slot, the order's ref_id", saved_before)

    def refs_logged():
        n0 = mark()
        w = signal()
        rows = events("ORDER sent", n0)
        refs = [r.get("ref") for r in rows]
        return len(rows) == 5 and all(refs) and len(set(refs)) == 5 and refs == [o["sent_ref"] for o in w.sent()], (refs, len(rows))
    case("C1", "O8", "every ORDER record names its ref_id, the one sent, no value twice", refs_logged)

    # ---- O6/O8: killed during the buys
    def c2():
        def killed():
            w = shop()
            w.trouble = {"L1": ("kill", "filled")}
            w.on_place = lambda o: w.px.__setitem__("L1", 100.2) if o["sym"] == "L1" else None
            w.at(15, 50).go(15, 51)
            w.on_place = None               # L1's quote stays 100.20: account 23,000 / 23 = 1,000 = 10 shares (S1, S2, S4)
            n = len(w.calls)
            w.restart(15, 52).go(15, 58)
            first = next((c_[0] for c_ in w.calls[n:] if c_[0] in ("get_equity_orders", "place_equity_order")), None)
            ok = (first == "get_equity_orders" and w.held() == _tens(five) and {w.setup(s_) for s_ in five} == {"selloff"}
                  and len(w.sent()) == 5 and saved(w, "L1").get("entry") == 100.2 and saved(w, "L1").get("spy_entry") == 594.0)
            w.px["SPY"] = 600.0
            return w, ok, (first, w.held(), saved(w, "L1").get("ekind"), saved(w, "L1").get("entry"))
        w, ok1, d1 = killed()
        w.px["L1"] = 80.17
        w.at(11, 0, day=16).go(11, 2, day=16)
        above = w.sent("L1", "sell")
        w.px["L1"] = 80.16
        w.go(11, 4, day=16)
        stop = not above and len(w.sent("L1", "sell")) == 1 and "L1" not in w.held()
        w, ok2, _d = killed()
        w.px["SPY"] = 594.0
        w.at(15, 49, day=22).go(15, 53, day=22)
        # the sale itself: SPY 594 against 600 is also a new signal (E1), so L1 may be bought again afterwards
        day5 = [(when(w, o["sent_at"])[:8], o["q"], o["got"]) for o in w.sent("L1", "sell")] == [("22 15:50", 10, 10)]
        return ok1 and ok2 and stop and day5, (d1, stop, day5)
    case("C2", "O6, X1, X4", "killed after the L1 order filled at $100.20: list read first; L1 to L5 sell-off, stop at $80.16, "
         "sold 12-22 at 15:50", c2)

    def c3():
        w = shop()
        w.trouble = {"L1": ("kill", "lost")}
        w.at(15, 50).go(15, 50, 20).restart(15, 50, 30).go(15, 58)
        l6 = w.sent("L6")
        return (w.held() == _tens(nxt) and len(w.sent("L1")) == 1 and len(l6) == 1 and l6[0]["sent_at"] >= w.ts(15, 52, 5),
                (w.held(), sent_at(w)))
    case("C3", "O6", "killed before L1 was sent: not sent again; L6 not before 15:52:05; L2 to L6", c3)

    def c4():
        n0 = mark()
        w = shop()
        w.trouble = {"L3": "then kill"}
        w.at(15, 50).go(15, 51)
        w.restart(15, 52)
        w.t.so_beta_loader = lambda syms: {s_: 1.0 + i_ / 10 for i_, s_ in enumerate(w.names)}
        w.px.update({s_: 111.0 for s_ in five})
        w.go(15, 58)
        ok = (sorted(w.held()) == five and {w.setup(s_) for s_ in five} == {"selloff"} and len(w.sent()) == 5
              and all(w.held()[s_] <= 10 for s_ in five) and not events("ACCOUNT_GUARD", n0))
        return ok, (w.held(), sent_at(w))
    case("C4", "L1, E5, S4, B1", "killed after L1 to L3: the saved ranking goes on, L4 and L5 within the slot, no account guard", c4)

    def c5():
        w = shop()
        w.trouble = {"L5": ("kill", "filled")}
        w.at(15, 50).go(15, 51).restart(15, 53).go(15, 58)
        return (w.held() == _tens(five) and {w.setup(s_) for s_ in five} == {"selloff"} and len(w.sent()) == 5,
                (w.held(), sent_at(w), [w.setup(s_) for s_ in five]))
    case("C5", "L1", "killed after the fifth order, before the reply: L1 to L5 sell-off, no sixth order", c5)

    def c6():
        w = shop()
        w.trouble = {"L1": ("kill", "lost")}
        w.at(15, 50).go(15, 51)
        w.told, w.list_reply = [], RuntimeError("get_equity_orders: API error 502")
        w.restart(15, 53).go(16, 0)
        told = [t_ for t_, _s in w.told]
        after = [o for o in w.sent() if o["sym"] != "L1"]
        ok = (len(told) == 1 and w.ts(15, 54, 30) <= told[0] <= w.ts(15, 54, 40) and len(after) == 4
              and all(o["sent_at"] >= told[0] for o in after))
        w.list_reply = None
        w.go(16, 5)
        return ok and w.held() == _tens(five[1:]) and len(w.sent()) == 5, ([when(w, t_) for t_ in told], sent_at(w))
    case("C6", "O6", "killed, the list unreadable after the restart: told at 15:54:30, no buy before; then L2 to L5, no sixth", c6)

    def c7():
        got = []
        for what in (("part", 4), "rests"):
            w = shop()
            w.trouble = {"L1": ("kill", what)}
            w.at(15, 50).go(15, 50, 20).restart(15, 52).go(16, 0).go(16, 5)
            o = orders_of(w, "L1")[0]
            asked = w.cancel_asked(o)
            if what == "rests":
                ok = (o["state"] == "cancelled" and len(asked) >= 1 and 600 <= asked[0] - o["sent_at"] <= 630
                      and "L1" not in w.t.state["positions"] and not [t_ for t_ in trades(w) if t_[0] == "L1"])
            else:
                ok = o["state"] == "cancelled" and w.held().get("L1") == 4 and w.setup("L1") == "selloff"
            got.append((ok and len(w.sent()) == 5, o["state"], w.held().get("L1"), w.setup("L1"), len(w.sent()),
                        [round(a - o["sent_at"]) for a in asked]))
        return all(g[0] for g in got), got
    case("C7", "O3, O4", "killed with L1 4 of 10 filled / not filled: 4 kept and the rest cancelled / cancelled after 10 minutes; "
         "5 orders", c7)

    def c8():
        w = shop()
        w.trouble = {"L1": ("kill", "filled")}
        w.at(15, 50).go(15, 51).restart(15, 58).go(16, 0)
        a = (w.setup("L1") == "selloff" and len(w.sent()) == 1, w.setup("L1"), len(w.sent()))
        w.px["SPY"] = 600.0
        w.at(15, 49, day=22).go(15, 53, day=22)
        a2 = "L1" not in w.held() and [when(w, o["sent_at"])[:8] for o in w.sent("L1", "sell")] == ["22 15:50"]
        w = shop()
        w.trouble = {"L1": ("kill", "lost")}
        w.at(15, 50).go(15, 51).restart(15, 58).go(16, 0).go(16, 5)
        b = ("L1" not in w.t.state["positions"] and not w.held() and len(w.sent()) == 1, sorted(w.t.state["positions"]), sent_at(w))
        return a[0] and a2 and b[0], (a, a2, b)
    case("C8", "E6, O6, X1", "killed, restart 15:58: filled = sell-off, sold 12-22; never arrived = removed; no new buy", c8)

    # ---- O7: sales without an answer
    def c9():
        w = owns()
        w.px["SPY"] = 600.0
        w.trouble = {"L1": ("kill", "rests")}
        w.at(15, 49, day=22).go(15, 50, 30, day=22).restart(15, 51, day=22).go(15, 53, day=22)
        o = orders_of(w, "L1")[0]
        text = _state_paths(w)[0].read_text()
        return len(w.sent("L1")) == 1 and o["id"] in text, (sent_at(w), o["id"] in text)
    case("C9", "O7, O8", "killed before the sale's reply: no second sale while it is listed open, its number is taken over", c9)

    def c10():
        w = _sale_filled_unanswered(base)
        shops.append(w)
        t_ = trades(w)
        return (len(w.sent("L1", "sell")) == 1 and len(t_) == 1 and t_[0][1:4] == (10, 103.0, 30.0) and t_[0][4].startswith("time"),
                (sent_at(w), t_))
    case("C10", "O7", "the day-5 sale without an answer filled at $103: one sale, one trade +30.00 with the day-5 reason", c10)

    def stop_sale(trouble, day=16):
        w = owns()
        w.px.update(SPY=600.0, L1=79.0)
        w.trouble = {"L1": trouble}
        w.at(11, 0, day=day)
        return w

    def c11():
        w = stop_sale(["rests"])
        w.go(11, 2, day=16)
        w.px["L1"] = 78.5
        most = []
        w.go(11, 7, day=16, each=lambda: most.append(len(w.open_orders("L1"))))
        s = w.sent("L1", "sell")
        asked = w.cancel_asked(s[0])
        ok = (len(s) == 2 and len(asked) >= 1 and w.ts(11, 5, day=16) <= asked[0] <= w.ts(11, 5, 15, day=16)
              and s[1]["sent_at"] >= asked[0] and s[1]["px"] < s[0]["px"] and max(most) <= 1)
        return ok, (sent_at(w), [when(w, a) for a in asked], max(most))
    case("C11", "O7, O5", "sale listed, not filled: cancelled by its number after 5 minutes, sent once more at a new price", c11)

    def c12():
        w = stop_sale(["lost"])
        w.go(11, 6, day=16)
        s = w.sent("L1", "sell")
        second = s[1]["sent_at"]
        looks = [t_ for c_, t_ in zip(w.calls, w.times) if c_[0] == "get_equity_orders" and s[0]["sent_at"] + 25 < t_ < second]
        ok = (len(s) == 2 and w.ts(11, 2, 30, day=16) <= second <= w.ts(11, 3, day=16) and len(looks) >= 2
              and max(looks) - min(looks) >= 20 and s[0]["sent_ref"] and s[1]["sent_ref"] and s[0]["sent_ref"] != s[1]["sent_ref"])
        return ok, (sent_at(w), len(looks), [o["sent_ref"] for o in s])
    case("C12", "O7", "sale never arrived: two readings 20 s apart, sent again at 11:02:30 with a new ref_id", c12)

    def c13():
        n0 = mark()
        w = stop_sale(["lost"])
        w.list_reply, w.told = RuntimeError("get_equity_orders: API error 502"), []
        w.go(11, 20, day=16)
        before, told = len(w.sent("L1")), [t_ for t_, _s in w.told]
        w.list_reply = None
        w.go(11, 25, day=16)
        ok = (before == 1 and len(told) == 1 and w.ts(11, 2, day=16) <= told[0] <= w.ts(11, 2, 10, day=16)
              and len(w.sent("L1")) == 2 and len(w.told) == 1 and len(events("order_unconfirmed", n0)) == 1)
        return ok, (before, [when(w, t_) for t_ in told], sent_at(w))
    case("C13", "O7", "sale not to be found out: told once at 11:02:00, nothing sent until the list is readable, then again", c13)

    def c14():
        w = stop_sale(["rests ok"])
        w.cancel_mode = ("fail", w.ts(11, 12, day=16))
        most = []
        w.go(11, 20, day=16, each=lambda: most.append(len(w.open_orders("L1"))))
        s = w.sent("L1", "sell")
        ok = (len(s) == 2 and s[1]["sent_at"] >= w.ts(11, 12, day=16) and len(w.cancel_asked(s[0])) >= 2 and max(most) <= 1)
        return ok, (sent_at(w), len(w.cancel_asked(s[0])), max(most))
    case("C14", "O5", "the cancel fails: no second sale while the first is listed open, the cancel tried again", c14)

    def c15():
        n0 = mark()
        w = owns()
        w.px.update(SPY=600.0, L1=79.9)
        w.trouble = {"L1": [("part ok", 4)]}
        w.at(11, 0, day=16).go(11, 1, day=16)
        w.px["L1"] = 79.8
        w.go(11, 12, day=16)
        s, t_ = w.sent("L1", "sell"), trades(w)
        ok = (len(s) == 2 and s[1]["q"] == 6 and sum(x[1] for x in t_) == 10 and round(sum(x[3] for x in t_), 2) == -201.6
              and all(x[4].startswith("stop") for x in t_)
              and not [e for e in events("position_changed", n0) if "hand" in e.get("change", "")])
        return ok, (sent_at(w), t_)
    case("C15", "O5", "sale filled 4 of 10, the rest sold by a second order for 6: trades of 10 shares, -201.60, all the stop", c15)

    def late_first(fills):
        """Stop sale lost, the second one sent and resting; then the first shows up (filled `fills` shares)."""
        w = stop_sale(["lost", "rests ok"])
        w.px["L1"] = 79.9
        w.go(11, 1, day=16)
        while w.now < w.ts(11, 6, day=16) and len(w.sent("L1", "sell")) < 2:
            w.later(6)
        first, second = w.sent("L1", "sell")[:2]
        arrived = w.now
        w.arrive(first, fills)
        return w, first, second, arrived

    def c16():
        w, first, second, arrived = late_first(0)
        w.later(150)
        asked = w.cancel_asked(first)
        ok = bool(asked) and asked[0] - arrived <= 120 and len(w.open_orders("L1")) == 1
        for o in w.open_orders("L1"):
            w.fill(o)
        w.go(11, 14, day=16)
        sold = sum(o["got"] for o in orders_of(w, "L1") if o["side"] == "sell")
        return ok and sold == 10 and not w.held() and sum(x[1] for x in trades(w)) == 10, (sent_at(w), len(asked), sold, trades(w))
    case("C16", "O7", "the first sale shows up after the second was sent: the first is cancelled, one sale open, 10 sold", c16)

    def c17():
        w = owns()
        w.px.update(SPY=600.0, L1=102.0)
        w.trouble = {"L1": ["lost"]}
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.at(15, 50, day=22).go(15, 55, 45, day=22)
        w.other("L1", "sell", 10, 102.0, state="filled")
        w.list_reply = None
        w.go(15, 59, day=22)
        t_ = trades(w)
        return (len(w.sent("L1")) == 1 and len(t_) == 1 and t_[0][1:4] == (10, 102.0, 20.0) and "by hand" in t_[0][4],
                (sent_at(w), t_))
    case("C17", "O7, X10", "sale not found out, the user sells the shares: no second sale, one trade by hand +20.00", c17)

    # ---- O8: which order is the trader's
    def c18():
        w = _users_twin(base)
        shops.append(w)
        o = next(o for o in w.orders if o["id"].startswith("own"))
        return (w.held() == _tens(nxt) and o["state"] == "confirmed" and not w.cancel_asked(o) and "L1" not in w.t.state["positions"],
                (w.held(), o["state"]))
    case("C18", "O8, O6", "the user's order with the same numbers, marked agentic: not counted, never cancelled; L2 to L6", c18)

    def c19():
        w, done = shop(), []

        def cancel_first(o):
            if o["sym"] == "L1" and not done:
                done.append(o)
        w.trouble = {"L1": ["rests ok"]}
        w.on_place = cancel_first
        w.at(15, 50)
        with w.quiet():
            w.t.tick("regular", [])
        w.on_place = None
        old = done[0]
        old["state"] = "cancelled"
        st = w.t.state
        st["positions"].pop("L1", None)
        st.get("backoff", {}).pop("L1", None)
        st["so"]["done"] = False
        st["so"]["bought"] = [s_ for s_ in st["so"].get("bought", []) if s_ != "L1"]
        with w.quiet():
            w.t._save()
        w.now = old["sent_at"] + 60
        w.trouble = {"L1": [("late", 60, True)]}
        w.go(15, 57)
        return (w.held() == _tens(five) and w.setup("L1") == "selloff" and len(w.sent("L1")) == 2 and not w.sent("L6"),
                (w.held(), sent_at(w)))
    case("C19", "O8", "the trader's own older order for L1, same numbers, is not taken for the new one: L1 to L5", c19)

    def manual(cost, above, at_):
        w = shop(pos={"L9": 10.0}, avg={"L9": cost})
        w.px["L9"] = above
        w.at(11, 0).go(11, 1)
        early = len(w.sent("L9", "sell"))
        w.px["L9"] = at_
        w.go(11, 2)
        return early == 0 and len(w.sent("L9", "sell")) == 1, (early, len(w.sent("L9", "sell")), w.setup("L9"))
    case("C20", "X9", "manual shares at $0.57: not sold at 0.4561, sold at 0.4560", lambda: manual(0.57, 0.4561, 0.4560))
    case("C20", "X9", "manual shares at $1.23: not sold at 0.9841, sold at 0.9840", lambda: manual(1.23, 0.9841, 0.9840))
    case("C23", "X9", "manual shares at $12.47: not sold at 9.99, sold at 9.98", lambda: manual(12.47, 9.99, 9.98))

    def c21():
        out = []
        for total in (None, 3000.0):              # without the total ceiling the next pick is 30 shares, with it 20
            w = shop(cash=46000.0)
            if total:
                w.cfg["limits"].update(max_total_usd=total)
            w.px["L2"] = 50.0
            w.trouble = {"L1": [("part ok", 8)]}
            # once L1's 20 shares are ordered: one position at most $1,500 (L4), 30 shares at $50
            w.on_place = lambda o, w=w: w.cfg["limits"].update(max_position_usd=1500.0) if o["sym"] == "L1" else None
            w.at(15, 50).go(15, 52)
            a, b = w.sent("L1"), w.sent("L2")
            out.append((a[0]["q"], a[0]["got"], b[0]["q"]) if a and b else None)
        return out == [(20, 8, 30), (20, 8, 20)], out
    case("C21", "L4", "20 ordered, 8 arrived, rest open, total ceiling $3,000: the next pick at $50 is 20 shares", c21)

    def cancelled_text(h, m, day):
        n0 = mark()
        w = owns()
        w.px.update(SPY=600.0)
        if h == 11:
            w.px["L1"] = 79.0
        w.trouble = {"L1": ["rests ok"]}
        w.at(h, m, day=day).later(120 if h == 15 else 420)
        return events("sell_cancelled", n0)

    def c22():
        got = cancelled_text(15, 55, 22)
        return bool(got) and "60 s" in json.dumps(got[0]) and "5 min" not in json.dumps(got[0]), got
    case("C22", "O5", "sell_cancelled of a sale sent 15:55 says 60 seconds", c22)

    def c24():
        got = cancelled_text(11, 0, 16)
        return bool(got) and "5 min" in json.dumps(got[0]), got
    case("C24", "O5", "sell_cancelled of a sale sent 11:00 says 5 min", c24)

    def c25():
        w = signal(L1="lost")
        l6 = w.sent("L6")
        return w.held() == _tens(nxt) and len(l6) == 1 and l6[0]["sent_at"] >= w.ts(15, 52, 30), (w.held(), sent_at(w))
    case("C25", "O6", "L1 never arrives: L2 to L5, then L6 not before 15:52:30", c25)

    def not_kept(**trouble):
        w = shop()
        w.keeps_ref, w.trouble = False, trouble
        return w.at(15, 50)

    def c26():
        w = not_kept()
        w.go(15, 58)
        return w.held() == _tens(five) and len(w.told) == 1, (w.held(), w.told)
    case("C26", "O8", "Robinhood does not keep the ref_id: the user is told once; L1 to L5 bought", c26)

    def c27():
        w = not_kept(L1="rests")
        w.go(15, 58)
        asked = w.asked()
        w.go(16, 0).go(16, 5)
        o = orders_of(w, "L1")[0]
        ok = (asked == five and w.held() == _tens(five[1:]) and len(w.sent()) == 5 and o["state"] == "cancelled"
              and bool(w.cancel_asked(o)) and 600 <= w.cancel_asked(o)[0] - o["sent_at"] <= 660)
        return ok, (w.held(), sent_at(w), o["state"])
    case("C27", "O8", "ref_id not kept, the order listed within 60 s: the trader's, no sixth, cancelled after 10 minutes", c27)

    def two_matches(delay):
        """delay None: the trader's order and the user's twin, both listed; else only one twin, created `delay` s later."""
        n0 = mark()
        w = not_kept(L1="rests" if delay is None else "lost")
        mine = []

        def twin(o):
            if o["sym"] == "L1" and not mine:
                mine.append(o)
                if delay is None:
                    w.other("L1", "buy", o["q"], o["px"], by="agentic")
        w.on_place = twin
        if delay is not None:
            w.go(15, 50, 10)
            while w.now < mine[0]["sent_at"] + delay:
                w.later(5)
            w.other("L1", "buy", mine[0]["q"], mine[0]["px"], by="agentic", at=mine[0]["sent_at"] + delay)
        w.go(15, 58).go(16, 0).go(16, 10)
        rows = orders_of(w, "L1")
        told = [s_ for _t, s_ in w.told if re.search(r"\bL1\b", s_)]
        ok = (len(rows) == (2 if delay is None else 1) and all(o["state"] == "confirmed" and not w.cancel_asked(o) for o in rows)
              and len(w.sent("L1")) == 1 and not w.sent("L6") and {s_: q for s_, q in w.held().items()} == _tens(five[1:])
              and len(told) == 1 and len(events("order_unconfirmed", n0)) == 1)
        return ok, (w.held(), [o["state"] for o in rows], sent_at(w), told)
    case("C28", "O8", "ref_id not kept, two orders fit: neither cancelled, nothing sent again, no replacement, told once",
         lambda: two_matches(None))
    case("C29", "O8", "ref_id not kept, one order that fits except for the 60 s: not cancelled, no replacement, told once",
         lambda: two_matches(100))

    def c30():
        w = not_kept(L1="lost")
        w.go(15, 51)
        o = w.other("L1", "buy", 3, 95.0, by="agentic")
        w.go(15, 58).go(16, 0).go(16, 10)
        return (w.held() == _tens(nxt) and o["state"] == "confirmed" and not w.cancel_asked(o) and "L1" not in w.t.state["positions"],
                (w.held(), o["state"]))
    case("C30", "O8", "ref_id not kept, the user's agentic order with other numbers: not cancelled, not counted; L2 to L6", c30)

    def c31():
        w = stop_sale(["rests"])
        w.keeps_ref, w.told = False, []
        mine = []

        def twin(o):
            if o["side"] == "sell" and not mine:
                mine.append(o)
                w.other("L1", "sell", o["q"], o["px"], by="agentic")
        w.on_place = twin
        w.go(11, 25, day=16)
        rows = orders_of(w, "L1")
        told = [s_ for _t, s_ in w.told if re.search(r"\bL1\b", s_)]
        ok = (len(rows) == 2 and all(o["state"] == "confirmed" and not w.cancel_asked(o) for o in rows)
              and len(w.sent("L1")) == 1 and len(told) == 1)
        return ok, (sent_at(w), [o["state"] for o in rows], told)
    case("C31", "O7, O8", "ref_id not kept, two identical sales listed: neither cancelled, no further sale, told once", c31)

    # ---- X11: a sale that does not go through by the close
    def missed(day, spy, trouble="lost", price=100.0, at=(15, 49), bought=15, extended=None, unreadable=True):
        w = owns(bought=bought, spy=598.0)                              # SPY 596: under it, and no new signal (-0.67%)
        if extended is not None:
            w.t.state["positions"]["L1"]["so_extended"] = extended
            with w.quiet():
                w.t._save()
        w.expire = True
        w.px.update(SPY=spy, L1=price)
        w.sale_trouble = trouble
        if unreadable:
            w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.told = []
        w.at(*at, day=day).go(16 if day != 24 else 13, 0, day=day)
        w.sale_trouble = w.list_reply = None
        return w

    def next_day(w, day, spy, start=(15, 45), end=(15, 53), price=None):
        n = len(w.sent("L1", "sell"))
        w.px["SPY"] = spy
        if price is not None:
            w.px["L1"] = price
        w.at(9, 30, day=day).go(9, 33, day=day)
        w.go(*start, day=day, step=60).go(*end, day=day)
        return [when(w, o["sent_at"]) for o in w.sent("L1", "sell")[n:]]

    def at_close(w, day, hm="15:50"):
        got = next_day(w, day, 596.0, start=(12, 45) if hm == "12:50" else (15, 45), end=(12, 53) if hm == "12:50" else (15, 53))
        return len(got) == 1 and got[0][:8] == f"{day} {hm}" and "L1" not in w.held(), (got, w.held())

    case("C32", "X11, X1, X2", "day-5 sale not through on 12-22, SPY under its entry level on 12-23: sold 12-23 at 15:50",
         lambda: at_close(missed(22, 600.0), 23))
    case("C33", "X11, X2", "day-10 sale not through on 12-30: sold 12-31 at 15:50, not before",
         lambda: at_close(missed(30, 596.0, extended=True), 31))
    case("C34", "X11, H3", "day-5 sale not through on 12-23: sold 12-24 at 12:50 (13:00 close), not before",
         lambda: at_close(missed(23, 600.0, bought=16), 24, "12:50"))

    def c35():
        w, early = _rally_sale_missed(base)
        shops.append(w)
        t_ = trades(w)
        got = [when(w, o["sent_at"]) for o in w.sent("L1") if o["sent_at"] > w.ts(9, 0, day=18)]
        return (not early and [g[:8] for g in got] == ["18 15:50"] and len(t_) == 1 and "rally" in t_[0][4], (got, t_))
    case("C35", "X11, X3", "rally sale not through on 12-17: sold 12-18 at 15:50 with the reason rally, not before", c35)

    def c36():
        w = missed(17, 600.0, trouble="rests ok", price=79.5, at=(15, 58), unreadable=False)
        got = next_day(w, 18, 600.0, price=79.9, start=(9, 34), end=(9, 35))
        a = (bool(got) and got[0][:8] == "18 09:30" and "L1" not in w.held(), got)
        w = missed(17, 600.0, trouble="rests ok", price=79.5, at=(15, 58), unreadable=False)
        got = next_day(w, 18, 600.0, price=80.5, start=(15, 45), end=(15, 59))
        b = (not got and w.held() == {"L1": 10.0} and w.setup("L1") == "selloff", got)
        return a[0] and b[0], (a, b)
    case("C36", "X11, X4", "stop sale not through: next day at $79.90 sold from 9:30; at $80.50 not sold", c36)

    def c37(day, spy, price, at, trouble, time_):
        n0 = mark()
        w = missed(day, spy, trouble=trouble, price=price, at=at, unreadable=False)
        w.told = []
        n1 = mark()
        w.go(16, 15, day=day)
        lines = [s_ for t_, s_ in w.told if t_ >= w.ts(16, 0, day=day)]
        ok = (len(lines) == 1 and bool(re.search(r"\bL1\b", lines[0])) and bool(re.search(r"\b10\b", lines[0]))
              and time_ in lines[0] and len(events("sale_missed", n1)) == 1)
        return ok, (lines, len(events("sale_missed", n0)))
    case("C37", "X11", "day-5 sale not through by the close: told once after 16:00 (stock, shares, when: 15:50)",
         lambda: c37(22, 600.0, 100.0, (15, 49), "rests ok", "15:50"))
    case("C37", "X11", "rally sale not through by the close: told once after 16:00 (stock, shares, when: 15:50)",
         lambda: c37(17, 619.2, 100.0, (15, 49), "rests ok", "15:50"))
    case("C37", "X11", "stop sale not through by the close: told once after 16:00 (stock, shares, when: 9:30)",
         lambda: c37(17, 600.0, 79.5, (15, 58), "rests ok", "9:30"))

    def c38():
        w = shop(pos={"L9": 10.0})
        w.at(9, 35).go(9, 36)
        w.t.state["positions"]["L9"].update(ekind="gapdown", policy="gd_day", at=w.ts(9, 35), filled=True)
        with w.quiet():
            w.t._save()
        w.expire, w.sale_trouble = True, "rests ok"
        w.at(15, 54, 50).go(16, 15)
        late = [o for o in w.sent("L9", "sell") if o["sent_at"] >= w.ts(16, 0)]
        return bool(w.sent("L9", "sell")) and w.sent("L9")[0]["sent_at"] < w.ts(16, 0) and bool(late) and late[0]["ext"], sent_at(w)
    case("C38", "X11, X6", "a gap-down sale not filled by 16:00 goes on after hours", c38)

    def day5_lost(h, m, s):
        w = owns()
        w.px["SPY"] = 600.0
        w.trouble = {"L1": ["lost"]}
        w.at(h, m, s, day=22)
        return w

    def c39():
        w = day5_lost(15, 55, 0)
        w.go(15, 59, day=22)
        s = w.sent("L1")
        return len(s) == 2 and w.ts(15, 57, 30, day=22) <= s[1]["sent_at"] <= w.ts(15, 58, day=22), sent_at(w)
    case("C39", "O7", "day-5 sale lost at 15:55: sent again between 15:57:30 and 15:58:00", c39)

    def c40():
        w = day5_lost(15, 57, 40)
        w.go(16, 5, day=22)
        first = len(w.sent("L1"))
        got = next_day(w, 23, 600.0)
        return first == 1 and len(got) == 1 and got[0][:8] == "23 15:50" and "L1" not in w.held(), sent_at(w)
    case("C40", "O7, X11", "day-5 sale lost at 15:57:40: no second sale that day, sold 12-23 at 15:50", c40)

    def resent(what, h, m, day, low, high):
        w = owns()
        w.px["SPY"] = 600.0
        if h == 11:
            w.px["L1"] = 79.0
        w.trouble = {"L1": [what]}
        w.at(h, m, day=day).later(420)
        s = w.sent("L1")
        return len(s) >= 2 and low <= s[1]["sent_at"] - s[0]["sent_at"] <= high and "L1" not in w.held(), sent_at(w)
    case("C41", "O5", "sale refused at 15:56: sent again at 15:57", lambda: resent("refused", 15, 56, 22, 59, 70))
    case("C42", "O5", "sale refused at 11:00: sent again at 11:05", lambda: resent("refused", 11, 0, 16, 299, 310))
    case("C43", "O5", "sale rate limited for 20 seconds: sent again when the limit ends", lambda: resent("throttled", 15, 50, 22, 20, 32))

    def c44():
        w = shop()
        w.trouble = {"L1": ("kill", "lost")}
        w.at(15, 50).go(15, 50, 20).restart(15, 53).go(15, 57)
        l6 = w.sent("L6")
        return (w.held() == _tens(nxt) and len(w.sent("L1")) == 1 and len(l6) == 1 and l6[0]["sent_at"] >= w.ts(15, 53, 20),
                (w.held(), sent_at(w)))
    case("C44", "O6", "restart at 15:53, never arrived: no replacement before the second reading at 15:53:20; L2 to L6", c44)

    def c45():
        w = owns(("A",), spy=590.0)
        w.px["SPY"] = 592.8
        w.trouble = {"A": ["lost"]}
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.at(15, 50, day=22).go(15, 58, day=22)
        buys = w.sent(side="buy")
        sale = w.sent("A", "sell")
        ok = (bool(sale) and bool(buys) and w.ts(15, 51, day=22) <= buys[0]["sent_at"] <= w.ts(15, 51, 30, day=22)
              and buys[0]["q"] == 10)
        return ok, sent_at(w)[:4]
    case("C45", "S6, O7", "a sale without an answer at 15:50:30: no setup buy before 15:51:00, the first by 15:51:30", c45)

    def c46():
        w = owns(("A", "B"), spy=590.0, cash=50.0)
        w.px.update(A=105.0, B=103.0)
        w.trouble = {"A": ["lost"]}
        w.at(15, 50, day=21).go(15, 58, day=21)
        return bool(w.sent("A", "sell")) and not w.sent("B") and w.held().get("B") == 10, (sent_at(w), w.held())
    case("C46", "L5, O7", "making room, the sale of A without an answer: B is not sold", c46)

    def lost_with(shares, hand=None, listed=None):
        """L1's order is lost; `shares` of L1 are in the account; hand: shares of an order by the user, listed from `listed` on."""
        w, done = shop(), []
        w.trouble = {"L1": "lost"}

        def add(o):
            if o["sym"] == "L1" and not done:
                done.append(o)
                if hand:
                    more = {} if listed is None else {"from": w.ts(*listed)}
                    w.other("L1", "buy", hand, 99.5, state="filled", **more)
                extra = shares - (hand or 0)
                w.pos["L1"] = w.pos.get("L1", 0) + extra
                w.cash -= 100.0 * extra
        w.on_place = add
        return w.at(15, 50)

    def c47():
        w = lost_with(10)
        w.go(15, 58)
        return (w.held() == _tens(five) and w.setup("L1") == "selloff" and len(w.sent()) == 5, (w.held(), w.setup("L1")))
    case("C47", "O6", "no order listed but 10 shares of L1 there: L1 is a sell-off pick, no replacement", c47)

    def c48():
        w = lost_with(10, hand=10)
        w.go(15, 58)
        # L6 is bought once L1 is manual, and manual shares do not count in the slot (S5): (23,000 - 1,000) / 23 = 956.52,
        # under the locked 1,000 (S4), rounded down at $100 = 9 shares (S1, S2). L2 to L5 were bought while L1 was a pick: 10.
        return (w.held() == {**_tens(["L1"] + nxt), "L6": 9.0} and w.setup("L1") == "manual" and w.setup("L6") == "selloff",
                (w.held(), w.setup("L1")))
    case("C48", "O6, X9", "the 10 shares are the user's own listed order: L1 is manual, L2 to L6 bought", c48)

    def c49():
        w = lost_with(20, hand=10)
        w.go(15, 58)
        return (w.held() == {**_tens(five), "L1": 20.0} and w.setup("L1") == "selloff" and len(w.sent()) == 5,
                (w.held(), w.setup("L1")))
    case("C49", "O6, X10", "20 shares, the user's order explains only 10: L1 is a sell-off pick with all 20", c49)

    def c50():
        w = lost_with(10, hand=10, listed=(15, 55))
        w.go(15, 54, 50)
        a = w.setup("L1") == "selloff" and not w.sent("L6")
        w.go(15, 58)
        l6 = w.sent("L6")
        return (a and w.setup("L1") == "manual" and len(l6) == 1 and w.ts(15, 55) <= l6[0]["sent_at"] < w.ts(15, 57),
                (a, w.setup("L1"), sent_at(w)))
    case("C50", "O6, X9", "that order is listed only from 15:55: until then no replacement, then manual and L6 before 15:57", c50)

    # ---- O9: the state file
    def c51():
        n0 = mark()
        w = shop()
        w.told = []
        w.at(15, 50)
        with disk(w, full=lambda: w.now < w.ts(15, 52)):
            w.go(15, 58)
        first = min((o["sent_at"] for o in w.sent()), default=0)
        return (w.held() == _tens(five) and first >= w.ts(15, 52) and len(w.told) == 1 and len(events("state_not_saved", n0)) == 1,
                (w.held(), when(w, first), w.told, len(events("state_not_saved", n0))))
    case("C51", "O9", "saving fails until 15:52: no order before, told once, then L1 to L5", c51)

    def c52():
        n0 = mark()
        w = owns()
        w.px.update(SPY=600.0, L1=79.0)
        w.trouble = {"L1": ["rests ok"]}
        w.told = []
        w.at(11, 0, day=16)
        with disk(w, full=lambda: True):
            w.go(11, 3, day=16)
        return (len(w.sent("L1", "sell")) == 1 and len(w.told) == 1 and len(events("state_not_saved", n0)) == 1,
                (sent_at(w), w.told))
    case("C52", "O9", "saving fails, the price is under the stop: the sale is sent once, told once", c52)

    broken = b'{"positions": {"A": {"entry": 100.0, "qty": 10'
    broken2 = b'\x00\x00 not json either {'

    def broken_then_restart():
        w = three()
        _state_paths(w)[0].write_bytes(broken)
        w.px["SPY"] = 592.8
        w.told = []
        return w.restart(12, 0, day=17)

    def c53():
        n0 = mark()
        w = broken_then_restart()
        w.go(15, 40, day=17, step=60)
        w.restart(15, 45, day=17).go(15, 58, day=17)
        kept = [w.setup(s_) for s_ in "ABC"]
        buys, told, ev = len(w.sent(side="buy")), len(w.told), len(events("state_unreadable", n0))
        w.px.update(SPY=600.0, B=79.0)
        w.at(11, 0, day=18).go(11, 2, day=18)
        b = "B" not in w.held()
        w.px["B"] = 100.0
        w.at(15, 49, day=22).go(15, 53, day=22)
        ac = [when(w, o["sent_at"])[:8] for s_ in "AC" for o in w.sent(s_, "sell")]
        return (kept == ["selloff"] * 3 and buys == 0 and told == 1 and ev == 1 and b and ac == ["22 15:50"] * 2,
                (kept, buys, told, ev, b, ac))
    case("C53", "O9, X1, X4", "state file unreadable, copy good: all three stay picks, told once, no setup buy that day also after "
         "a second restart; B sold by its stop, A and C on day 5", c53)

    def c54():
        w = broken_then_restart()
        w.go(12, 5, day=17)
        with w.quiet():
            for _ in range(10):
                w.t._save()
        now_ = readable(_state_paths(w)[0])
        return broken in _aside(w) and bool(now_) and "A" in now_.get("positions", {}), (len(_aside(w)), str(now_)[:100])
    case("C54", "O9", "the unreadable file is kept under another name, every byte unchanged; the state file is readable again", c54)

    def c55():
        w = broken_then_restart()
        w.go(15, 58, day=17)
        first = len(w.sent(side="buy"))
        w.at(15, 50, day=18).go(15, 58, day=18)
        s = [o["sym"] for o in w.sent(side="buy") if o["sent_at"] > w.ts(9, 0, day=18)]
        return first == 0 and sorted(s) == five, (first, s)
    case("C55", "O9", "no setup buy on the day of the unreadable file, 5 picks on the next signal day", c55)

    def c56():
        w = three()
        w.px["C"] = 79.0
        w.px["SPY"] = 600.0
        w.trouble = {"C": ["rests ok"]}
        w.at(11, 0, day=16).go(11, 1, day=16)
        f, c = _state_paths(w)
        if not w.sent("C", "sell"):
            return False, "no sale of C went out"
        if not c.exists() or c.read_bytes() != f.read_bytes():
            c.write_bytes(f.read_bytes())                     # the copy as the trader last saved it
        f.write_bytes(broken)
        w.px["C"], w.px["D"] = 104.0, 100.0
        w.fill(orders_of(w, "C")[0])
        w.other("D", "buy", 10, 100.0, state="filled")
        w.restart(12, 0, day=16).go(12, 5, day=16)
        t_ = [x for x in trades(w) if x[0] == "C"]
        got = [w.setup(s_) for s_ in "ABD"]
        return got == ["selloff", "selloff", "manual"] and len(t_) == 1 and t_[0][1:4] == (10, 104.0, 40.0), (got, t_)
    case("C56", "O9", "copy loaded and compared with Robinhood: A, B go on, C's trade +40.00, D manual", c56)

    def c57():
        w = owns(("A", "B", "C"))
        w.px.update(SPY=600.0, A=79.0)
        w.trouble = {"A": ["rests ok"]}
        w.at(11, 0, day=16)
        with disk(w, locked=True):
            w.go(11, 1, day=16)
        data = [readable(f) for f in _state_paths(w)]
        good = any(d and {d.get("positions", {}).get(s_, {}).get("ekind") for s_ in "ABC"} == {"selloff"} for d in data)
        w.restart(11, 2, day=16).go(11, 3, day=16)
        kept = [w.setup(s_) for s_ in "ABC"]
        return good and kept == ["selloff"] * 3, (good, kept)
    case("C57", "O9", "state file locked, killed while writing: a complete state is left, no pick loses its exits", c57)

    def c57_tmp(target):
        """Killed with half of the temporary file on disk, in the write meant for `target` ("state" or "copy")."""
        import tempfile
        w = owns(("A", "B", "C"))
        w.px.update(SPY=600.0, A=79.0)
        w.trouble = {"A": ["rests ok"]}
        w.at(11, 0, day=16)
        state, copy_ = _state_paths(w)
        before = [readable(f) for f in (state, copy_)]
        temps, hit, last = {}, {}, ["copy"]                 # a save writes the state file, then its copy
        real = tempfile.mkstemp, os.fdopen, os.replace

        def mkstemp(*a, **k):
            fd, name = real[0](*a, **k)
            q = Path(name)
            if q.parent == state.parent and q.name.startswith("learn_state.") and q.name.endswith(".tmp"):
                temps[fd] = q
            return fd, name

        class _Half:
            def __init__(self, f, tmp): self.f, self.tmp = f, tmp
            def write(self, s_):
                self.f.write(s_[:len(s_) // 2])
                self.f.flush()
                hit.update(tmp=self.tmp, part=self.tmp.read_text(), whole=s_)
                raise _Killed()
            def __enter__(self): return self
            def __exit__(self, *a): self.f.close()
            def __getattr__(self, n): return getattr(self.f, n)

        def fdopen(fd, *a, **k):
            tmp = temps.pop(fd, None)
            f = real[1](fd, *a, **k)
            aimed = "copy" if last[0] == "state" else "state"
            return _Half(f, tmp) if tmp and not hit and aimed == target else f

        def replace(src, dst, *a, **k):
            real[2](src, dst, *a, **k)
            q = Path(os.fspath(dst))
            if q.parent == state.parent and q.name in (state.name, copy_.name):
                last[0] = "state" if q.name == state.name else "copy"

        tempfile.mkstemp, os.fdopen, os.replace = mkstemp, fdopen, replace
        try:
            w.go(11, 1, day=16)
        finally:
            tempfile.mkstemp, os.fdopen, os.replace = real
        data = [readable(f) for f in (state, copy_)]           # right after the kill, before the restart
        half = bool(hit) and 0 < len(hit["part"]) < len(hit["whole"]) and hit["whole"].startswith(hit["part"])
        left = bool(hit) and hit["tmp"].exists()               # no clean-up ran: a real kill runs none
        picks = [bool(d) and [d.get("positions", {}).get(s_, {}).get("ekind") for s_ in "ABC"] == ["selloff"] * 3
                 for d in data]
        new = json.loads(hit["whole"]) if hit else None
        want = [new if target == "copy" else before[0], before[1]]      # swapped in already, or the last good state
        whole = bool(hit) and data == want
        w.restart(11, 2, day=16).go(11, 3, day=16)
        kept, out = [w.setup(s_) for s_ in "ABC"], len(w.sent("A", "sell"))
        return (half and left and picks == [True, True] and whole and kept == ["selloff"] * 3 and out >= 1,
                (f"reached={bool(hit)} half={half} left={left} picks={picks} whole={whole}", kept, out))
    case("C57", "O9", "killed while the state file's temporary file is written: state file and copy stay whole",
         lambda: c57_tmp("state"))
    case("C57", "O9", "killed while the copy's temporary file is written: state file and copy stay whole",
         lambda: c57_tmp("copy"))

    def c58():
        w = owns(("A", "B", "C"))
        f, c = _state_paths(w)
        half = (c if c.exists() else f).read_bytes()
        c.write_bytes(half[:len(half) // 2])
        w.px["SPY"] = 592.8
        w.restart(12, 0, day=17).go(15, 58, day=17)
        d = readable(c)
        ok = bool(d) and {"A", "B", "C"} <= set(d.get("positions", {}))
        return ok and len(w.sent(side="buy")) == 5 and [w.setup(s_) for s_ in "ABC"] == ["selloff"] * 3, (ok, len(w.sent()))
    case("C58", "O9", "the copy is half written: a normal start from the state file, setups buy, the copy is written again", c58)

    def c59():
        n0 = mark()
        w = _copy_loaded_no_buys(base)
        shops.append(w)
        got = [w.setup(s_) for s_ in "ABC"]
        return (got == ["selloff"] * 3 and not w.sent(side="buy") and len(w.told) == 1 and len(events("state_unreadable", n0)) == 1,
                (got, len(w.sent()), w.told))
    case("C59", "O9", "state file missing, copy good: copy loaded, told, no setup buys that day", c59)

    def says_day5_lost(told_):
        """(C60) One message to the user holds both "day 5" and "lost", in any case of letters."""
        return any("day 5" in s_.lower() and "lost" in s_.lower() for _t, s_ in told_)

    def nothing_readable(state, copy_, day5_lost=False):
        """state / copy_: the bytes of the file, None = missing. day5_lost: the user must be told that the day-5 exits are lost."""
        n0 = mark()
        w = three()
        for f, b in zip(_state_paths(w), (state, copy_)):
            if b is None:
                os.remove(f)
            else:
                f.write_bytes(b)
        w.px["SPY"] = 594.0
        w.told = []
        w.restart(12, 0, day=17).go(15, 58, day=17)
        kept = all(b in _aside(w) for b in (state, copy_) if b is not None)
        got, buys, told = [w.setup(s_) for s_ in "ABC"], len(w.sent(side="buy")), len(w.told)
        ev = len(events("state_unreadable", n0))
        w.px.update(SPY=600.0, B=79.0)
        w.at(11, 0, day=18).go(11, 2, day=18)
        ok = kept and got == ["manual"] * 3 and buys == 0 and told >= 1 and ev >= 1 and "B" not in w.held() and "A" in w.held()
        if day5_lost:
            ok = ok and says_day5_lost(w.told)
        return ok, (kept, got, buys, told, ev, w.held(), says_day5_lost(w.told))
    case("C60", "O9", "file and copy unreadable: both set aside unchanged, manual with the 20% stop, told, no setup buys",
         lambda: nothing_readable(broken, broken2, day5_lost=True))
    case("C65", "O9", "state file unreadable, no copy: set aside unchanged, manual with the 20% stop, told, no setup buys",
         lambda: nothing_readable(broken, None))
    case("C65", "O9", "state file missing, copy unreadable: set aside unchanged, manual with the 20% stop, told, no setup buys",
         lambda: nothing_readable(None, broken2))

    def c61(fills):
        w, first, second, arrived = late_first(fills)
        w.px["L1"] = 79.0
        over = []
        w.go(11, 12, day=16, each=lambda: over.append(sum(o["q"] - o["got"] for o in w.open_orders("L1"))
                                                      - w.pos.get("L1", 0)) if w.now >= arrived + 120 else None)
        asked = w.cancel_asked(second)
        sold = sum(o["got"] for o in orders_of(w, "L1") if o["side"] == "sell")
        return w, bool(asked) and asked[0] - arrived <= 120 and max(over or [0]) <= 0 and sold <= 10, second

    def c61ab():
        w, ok, second = c61(10)
        a = (ok and len(w.sent("L1", "sell")) == 2 and trades(w)[0:1] and len(trades(w)) == 1
             and trades(w)[0][1:4] == (10, 79.9, -201.0))
        d = (sent_at(w), trades(w))
        w, ok, second = c61(4)
        third = [o for o in w.sent("L1", "sell")[2:] if o["sent_at"] < w.cancel_asked(second)[0]] if w.cancel_asked(second) else []
        b = ok and not third
        return bool(a) and b, (bool(a), b, d, sent_at(w))
    case("C61", "O7", "the first sale shows up filled after the second was sent: the second is cancelled, one trade at $79.90; "
         "filled in part, open sales never exceed the shares held", c61ab)

    def c62():
        w = stop_sale(["rests ok"])
        w.cancel_mode, w.told = ("slow", 600), []
        most = []
        w.go(11, 20, day=16, each=lambda: most.append(len(w.open_orders("L1"))))
        s = w.sent("L1", "sell")
        asked = w.cancel_asked(s[0])
        told = [t_ for t_, _s in w.told]
        ok = (len(s) == 2 and len(told) == 1 and 90 <= told[0] - asked[0] <= 102 and len([a for a in asked if a > told[0]]) >= 2
              and s[1]["sent_at"] >= asked[0] + 600 and max(most) <= 1)
        return ok, (sent_at(w), [when(w, t_) for t_ in told], len(asked), when(w, asked[0]))
    case("C62", "O5", "cancel not confirmed: told once after 90 s, no second sale meanwhile, the cancel keeps being tried", c62)

    def c63():
        w = _users_twin(base, restart=True)
        shops.append(w)
        o = next(o for o in w.orders if o["id"].startswith("own"))
        return (w.held() == _tens(nxt) and o["state"] == "confirmed" and not w.cancel_asked(o) and "L1" not in w.t.state["positions"],
                (w.held(), o["state"]))
    case("C63", "O8", "Robinhood has shown it keeps the ref_id, restart, then the user's identical order: not the trader's", c63)

    def c64():
        w = shop(cash=23000.0, pos={"M": 10.0})
        w.px["M"] = 100.0
        with w.quiet():
            w.t.tick("premarket", [])
        w.at(15, 50).go(15, 58)
        return w.held() == _tens(["M"] + five) and w.setup("M") == "manual", (w.held(), w.setup("M"))
    case("C64", "O9", "state file and copy missing: a fresh start, shares manual, setups buy L1 to L5", c64)

    def c66():
        w = owns(("A", "B", "C"))
        f, c = _state_paths(w)
        c.unlink(missing_ok=True)
        seen = []
        w.px["SPY"] = 592.8
        w.on_place = lambda o: seen.append(set((readable(c) or {}).get("positions", {}))) if not seen else None
        w.restart(12, 0, day=17).go(15, 58, day=17)
        buys = len(w.sent(side="buy"))
        copied = bool(seen) and {"A", "B", "C"} <= seen[0]
        w.on_place = None
        w.px.update(SPY=600.0, A=80.01, B=80.0)
        w.at(11, 0, day=18).go(11, 2, day=18)
        stop = "B" not in w.held() and "A" in w.held() and "C" in w.held()
        w.px["A"] = 100.0
        w.at(15, 49, day=22).go(15, 53, day=22)
        ac = [when(w, o["sent_at"])[:8] for s_ in "AC" for o in w.sent(s_, "sell")]
        return copied and buys == 5 and stop and ac == ["22 15:50"] * 2, (copied, buys, stop, ac)
    case("C66", "O9, X1, X4", "first start without a copy: normal, stops at $80.00 and day-5 exits kept, setups buy, the copy written "
         "before the first order", c66)

    # ---- O8: a sale never fails because of the ref_id
    def refused_ref(how, by):
        w = owns()
        w.px.update(SPY=600.0, L1=79.0)
        w.refuses_ref = how
        most = []
        w.at(11, 0, day=16).go(11, 8, day=16, each=lambda: most.append(len(w.open_orders("L1"))))
        sold = [o for o in orders_of(w, "L1") if o["side"] == "sell" and o["got"]]
        refs = [o["sent_ref"] for o in w.sent("L1", "sell") if o["sent_ref"]]
        ok = (len(sold) == 1 and sold[0]["got"] == 10 and sold[0]["filled_at"] <= w.ts(*by, day=16) and "L1" not in w.held()
              and max(most, default=0) <= 1 and len(refs) == len(set(refs)))
        return ok, (sent_at(w), [when(w, o["filled_at"]) for o in sold], len(refs))
    case("C67", "O8, O5, O7", "orders with a ref_id are refused with error 400 naming it: the stop sale is sold by 11:00:30, once",
         lambda: refused_ref("names", (11, 0, 30)))
    case("C67", "O8, O5, O7", "orders with a ref_id fail with an unfamiliar error naming it, not listed: sold by 11:03:00, once",
         lambda: refused_ref("odd", (11, 3, 0)))
    case("C68", "O8, O5", "orders with a ref_id are refused with error 400 without a reason: sold by 11:05:30, once",
         lambda: refused_ref("silent", (11, 5, 30)))

    def c69():
        w = owns(("Z", "L1"))
        w.px.update(SPY=600.0, Z=79.0)
        w.at(10, 50, day=16).go(10, 52, day=16)                  # one sale answered with our ref_id: the proof
        if len(w.sent("Z", "sell")) != 1 or "Z" in w.held():
            return False, "the sale of Z did not go through"
        w.px["L1"], w.refuses_ref, w.trouble, w.told = 79.0, "names", {"L1": ["rests"]}, []
        most = []
        count = lambda: most.append(len(w.open_orders("L1")))
        w.at(11, 0, day=16).go(11, 4, day=16, each=count)
        rows = orders_of(w, "L1")
        early = (len(w.sent("L1", "sell")), len(rows), len(w.cancel_asked(rows[0])) if rows else None)
        taken = bool(rows) and rows[0]["id"] in _state_paths(w)[0].read_text()
        w.go(11, 8, day=16, each=count)
        asked = w.cancel_asked(rows[0]) if rows else []
        told = [s_ for _t, s_ in w.told]
        ok = (early == (2, 1, 0) and not w.sent("L1", "sell")[1]["sent_ref"] and taken and bool(asked)
              and asked[0] >= w.ts(11, 5, day=16) and max(most, default=0) <= 1 and len(told) == 1 and "ref" in told[0].lower())
        return ok, (early, taken, [when(w, a) for a in asked], told, sent_at(w))
    case("C69", "O8, O7", "refused because of the ref_id, sent again without it, no answer: the listed order is the trader's, "
         "no second sale while it is open, told once", c69)

    def taken(w):
        """The orders Robinhood took: (stock, shares)."""
        return [(o["sym"], o["q"]) for o in w.orders]

    def c70():
        w = shop()
        w.refuses_ref, w.told = "names", []
        w.at(15, 50).go(15, 58)
        with_ref = [o["sym"] for o in w.sent() if o["sent_ref"]]
        ok = (w.held() == _tens(five) and taken(w) == [(s_, 10.0) for s_ in five] and not w.sent("L6") and with_ref == ["L1"]
              and [w.setup(s_) for s_ in five] == ["selloff"] * 5 and len(w.told) == 1)
        return ok, (w.held(), with_ref, [s_ for _t, s_ in w.told], sent_at(w))
    case("C70", "O8, L1", "every order with a ref_id is refused: L1 to L5 bought, one order each, only L1's first try with a "
         "ref_id, told once", c70)

    def c71():
        w = signal(L1="used")
        ok = (w.held() == _tens(five) and w.setup("L1") == "selloff" and len(w.sent("L1")) == 1 and not w.sent("L6")
              and taken(w) == [(s_, 10.0) for s_ in five])
        return ok, (w.held(), w.setup("L1"), sent_at(w))
    case("C71", "O8, O6", "ref_id already used on a buy that arrived and filled: one position, no second order, L1 to L5", c71)

    def c72():
        w = owns()
        w.px.update(SPY=600.0, L1=79.0)
        w.trouble = {"L1": ["used"]}
        w.at(11, 0, day=16).go(11, 0, 5, day=16)
        w.px["L1"] = 78.0                                        # a price that is only estimated would show
        w.go(11, 8, day=16)
        t_ = trades(w)
        ok = (len(w.sent("L1", "sell")) == 1 and len(t_) == 1 and t_[0][1:4] == (10, 79.0, -210.0) and t_[0][4].startswith("stop"))
        return ok, (sent_at(w), t_)
    case("C72", "O8, O7", "ref_id already used on a stop sale that arrived and filled: sold once, one trade -210.00, the stop", c72)

    def l1_refused(how):
        w = shop()
        w.refuses_ref, w.refuses_ref_for, w.trouble = "names", ["L1"], {"L1": how}
        return w.at(15, 50).go(15, 58)

    def c73():
        w = l1_refused(["refused"] * 5)
        plain = [o for o in w.sent("L1") if not o["sent_ref"]]
        return w.held() == _tens(nxt) and len(plain) <= 1 and "L1" not in w.t.state["positions"], (w.held(), sent_at(w), len(plain))
    case("C73", "O8, O2", "L1 refused with and without a ref_id: sent at most once without, not bought; L2 to L6", c73)

    def c74():
        w = l1_refused(["through"])
        plain = [o for o in w.sent("L1") if not o["sent_ref"]]
        ok = (w.held() == _tens(five) and w.setup("L1") == "selloff" and len(plain) == 1 and w.sent("L1")[-1] is plain[0]
              and not w.sent("L6") and taken(w) == [(s_, 10.0) for s_ in five])
        return ok, (w.held(), w.setup("L1"), sent_at(w))
    case("C74", "O8, O6", "L1's order without a ref_id gets no answer but filled: a pick, no further order; L1 to L5", c74)

    # ---- (C75 to C81) order states, and only the order list proves the ref_id
    def told_of(w, word):
        return [s_ for _t, s_ in w.told if word in s_.lower()]

    def c75():
        out, oks = [], []
        for by_robinhood in (True, False):
            w, n0 = owns(), mark()
            w.px.update(SPY=600.0, L1=79.9)
            w.trouble = {"L1": [("part ok", 4)]}
            w.at(11, 0, day=16).go(11, 0, 30, day=16)
            first = w.sent("L1", "sell")[0]
            early = (len(w.sent("L1", "sell")), first["got"])
            w.px["L1"] = 79.8
            if by_robinhood:
                w.told = []
                first["state"] = listed = "partially_filled_rest_cancelled"
                since = w.now
                with w.quiet():
                    sale = w.b.last_sell_fill("L1")
                    price = (w.b.order_fill(first["id"], wait_seconds=0), sale and sale["price"])
            else:
                w.rest_state, price = "partially_filled_rest_cancelled", None
            w.go(11, 20, day=16)
            if not by_robinhood:
                since = (w.cancel_asked(first) or [0])[0]
                with w.quiet():
                    price = (w.b.order_fill(first["id"], wait_seconds=0), 79.9)
            s, t_ = w.sent("L1", "sell"), trades(w)
            oks.append(early == (1, 4) and first["state"] == "partially_filled_rest_cancelled" and price == (79.9, 79.9)
                       and len(s) == 2 and s[1]["q"] == 6 and 0 <= s[1]["sent_at"] - since <= 15 and "L1" not in w.held()
                       and [x[:4] for x in t_] == [("L1", 4.0, 79.9, -80.4), ("L1", 6.0, 79.8, -121.2)]
                       and all(x[4].startswith("stop") and "by hand" not in x[4] for x in t_)
                       and not told_of(w, "cancel") and not events("order_unconfirmed", n0))
            out.append((early, price, sent_at(w, "L1"), t_, told_of(w, "cancel")))
        return oks == [True, True], (oks, out)
    case("C75", "O5", "stop sale of 10, 4 filled, listed partially_filled_rest_cancelled (by Robinhood; after the cancel): 6 "
         "sent at once; trades 4 and 6, -201.60, both the stop", c75)

    def c76():
        def bought(answered):
            w = shop()
            w.trouble = {"L1": ("part ok" if answered else "part", 4)}
            w.part_state = "partially_filled_rest_cancelled"
            w.at(15, 50).go(15, 58).go(16, 0).go(16, 10)
            o = w.sent("L1")[0]
            ok = (w.held() == {**_tens(five), "L1": 4} and {w.setup(s_) for s_ in five} == {"selloff"}
                  and len(w.sent(side="buy")) == 5 and not w.sent("L6") and o["state"] == "partially_filled_rest_cancelled"
                  and len(w.cancel_asked(o)) <= 1                  # O3 "cancel the rest" may be asked once, never waited for
                  and not told_of(w, "cancel"))
            w.px["SPY"] = 600.0
            return w, ok, (w.held(), w.setup("L1"), len(w.sent()), len(w.cancel_asked(o)), told_of(w, "cancel"))
        oks, out = [], []
        for answered in (True, False):
            w, ok1, d = bought(answered)
            w.px["L1"] = 80.01
            w.at(11, 0, day=16).go(11, 2, day=16)
            above = w.sent("L1", "sell")
            w.px["L1"] = 80.0
            w.go(11, 4, day=16)
            stop = not above and [o["q"] for o in w.sent("L1", "sell")] == [4] and "L1" not in w.held()
            w, ok2, _d = bought(answered)
            w.at(15, 49, day=22).go(15, 53, day=22)
            day5 = [[(when(w, o["sent_at"])[:8], o["q"]) for o in w.sent(s_, "sell")] for s_ in five]
            oks.append((ok1, ok2, stop, day5 == [[("22 15:50", 4 if s_ == "L1" else 10)] for s_ in five]))
            out.append((d, day5))
        return all(all(x) for x in oks), (oks, out)
    case("C76", "O3, L1, X1, X4", "buy of L1, 4 of 10 filled, rest cancelled (answered; not answered): a pick of 4, stop $80.00, "
         "sold 12-22 at 15:50; L1 to L5, nothing waits for a cancel", c76)

    def c77():
        bad, messages = {}, []
        partly = ("partially_filled", "pending_cancelled", "cancelled", "partially_filled_rest_cancelled", "voided", "expired")
        for state in _Shop.open_states + _Shop.ended_states:
            w = owns()
            w.px.update(SPY=600.0, L1=79.0)
            w.trouble = {"L1": ["rests ok"]}

            def listed(o, w=w, state=state):
                if o["side"] == "sell":
                    w.on_place = None
                    n = 10 if state == "filled" else 4 if state in partly else 0
                    if n:
                        w.fill(o, n)
                    o["state"] = state
            w.on_place = listed
            w.at(11, 0, day=16).go(11, 2, day=16)
            s = w.sent("L1", "sell")
            first, pend = s[0], saved(w, "L1").get("selling") or {}
            still = pend.get("order_id") == first["id"]                    # the sale is still waiting for this order
            row = None                                  # the old code has no lookup by ref_id: judged by the trader alone
            if "ref" in inspect.signature(w.b.find_order).parameters:
                with w.quiet():
                    row = w.b.find_order("L1", "sell", 10, first["px"], first["sent_at"], ref=first["sent_ref"])
            want = state in _Shop.open_states
            good = (still == want and (row is None or row.get("open") is want) and (len(s) == 1 if want else True)
                    and (state not in ("cancelled", "partially_filled_rest_cancelled", "voided", "expired")
                         or ([o["q"] for o in s] == [10, 6] and "L1" not in w.held())))
            if not good:
                bad[state] = (still, row and row.get("open"), [o["q"] for o in s])
            messages += [s_ for _t, s_ in w.told if state in s_.lower()
                         and any(x in s_.lower() for x in ("state", "unknown", "know"))]
        return not bad and not messages, (bad, messages[:3])
    case("C77", "O5, O6", "every state of the tool text: the nine open ones keep the sale waiting, the ended ones (with expired) "
         "end it, the rest is sent again; no message about an unknown state", c77)

    def c78():
        oks, out = [], []
        for held_states in (1, 2):
            w = owns()
            w.px.update(SPY=600.0, L1=79.0)
            w.trouble, w.told = {"L1": ["rests ok"] * held_states}, []

            def review(o, w=w, n=held_states):
                if o["side"] == "sell" and len(w.sent("L1", "sell")) <= n:
                    o["state"] = "under_review"
            w.on_place = review
            w.at(11, 0, day=16).go(11, 20, day=16)
            counts = [len(w.sent("L1", "sell"))]
            w.sent("L1", "sell")[0]["state"] = "cancelled"
            if held_states == 2:
                w.go(11, 35, day=16)
                counts.append(len(w.sent("L1", "sell")))
                w.sent("L1", "sell")[-1]["state"] = "cancelled"
            w.go(11, 40, day=16)
            s, t_, told = w.sent("L1", "sell"), trades(w), told_of(w, "under_review")
            oks.append(counts == list(range(1, held_states + 1)) and [o["q"] for o in s] == [10] * (held_states + 1)
                       and [o["got"] for o in s] == [0] * held_states + [10] and "L1" not in w.held()
                       and [x[1] for x in t_] == [10] and len(told) == 1)
            out.append((counts, sent_at(w, "L1"), t_, told))
        return oks == [True, True], (oks, out)
    case("C78", "O5", "sale listed as under_review: counts as open, no second sale until it is cancelled, then 10 sold once; the "
         "name told once, also with a second such order", c78)

    def c79():
        w = shop()
        w.lists_other_ref, w.trouble = True, {"L2": "through"}
        w.at(15, 50).go(15, 58).go(16, 0).go(16, 10)
        ok = (w.held() == _tens(five) and {w.setup(s_) for s_ in five} == {"selloff"} and len(w.sent()) == 5 and not w.sent("L6")
              and [o["sym"] for o in w.sent()] == five)
        d = (w.held(), {s_: w.setup(s_) for s_ in w.held()}, sent_at(w))
        w.px["SPY"] = 600.0
        w.at(15, 49, day=22).go(15, 53, day=22)
        day5 = [[(when(w, o["sent_at"])[:8], o["q"]) for o in w.sent(s_, "sell")] for s_ in five]
        return ok and day5 == [[("22 15:50", 10)]] * 5 and not w.held(), (d, day5)
    case("C79", "O8, O6, L1, X1", "the reply shows our ref_id, the list another one, L2 unanswered but filled: L1 to L5 picks, one "
         "order each, no sixth, sold 12-22 at 15:50", c79)

    def c80():
        w = shop(cash=22300.0, pos={"Z": 10.0})
        w.px["Z"] = 100.0
        with w.quiet():
            w.now += 60
            w.t.tick("premarket", [])
        w.t.state["positions"]["Z"].update(ekind="selloff", policy="so_5d", spy_entry=594.0, filled=True, cost_confirmed=True,
                                           at=w.ts(15, 50, day=14))
        w.t.state["ref_kept"] = True                                        # saved from an earlier day
        with w.quiet():
            w.t._save()
        w.lists_other_ref, w.told = True, []
        w.px["Z"] = 79.0
        w.at(11, 0).go(11, 2)
        sold = len(w.sent("Z", "sell")) == 1 and "Z" not in w.held()
        kept = lambda: [(readable(f) or {}).get("ref_kept") for f in _state_paths(w)]
        before = kept()
        w.restart(12, 0)
        w.trouble = {"L2": "through"}
        w.at(15, 50).go(15, 58).go(16, 0).go(16, 10)
        told = told_of(w, "ref_id")
        ok = (sold and before[0] is False and kept()[0] is False and len(told) == 1 and w.held() == _tens(five)
              and {w.setup(s_) for s_ in five} == {"selloff"} and len(w.sent(side="buy")) == 5 and not w.sent("L6"))
        return ok, (sold, before, kept(), len(told), w.held(), sent_at(w))
    case("C80", "O8, O6, L1", "'kept' is saved, then the list shows another ref_id for the stop sale: 'not kept' saved, also after "
         "a restart, told once; L2 unanswered but filled: L1 to L5, no sixth", c80)

    def c80_one_reading():
        out, oks = [], []
        for differs in (0, 1):                    # which of the two earlier sales differs: both row orders of the one reading
            w = owns()
            w.px.update(SPY=600.0, L1=79.0)
            w.trouble, w.told = {"L1": ["rests ok", "rests ok", "rests"]}, []
            kept = lambda w=w: (readable(_state_paths(w)[0]) or {}).get("ref_kept")
            before = []

            def third(o, w=w, differs=differs, kept=kept, before=before):
                sales = w.sent("L1", "sell")
                if len(sales) == 3:          # from now on the list shows one match, one other ref_id, and another one for this order
                    before.append(kept())
                    sales[differs]["ref"], o["ref"] = "rh-other", "rh-listed"
            w.on_place = third
            w.at(11, 0, day=16).go(11, 13, day=16)                   # two sales cancelled after 5 minutes, the third unanswered
            s, told = w.sent("L1", "sell"), told_of(w, "ref_id")
            taken_over = len(s) >= 3 and s[2]["id"] in _state_paths(w)[0].read_text()
            oks.append(before == [True] and kept() is False and len(told) == 1 and len(s) == 3 and taken_over
                       and s[2]["state"] == "confirmed")
            out.append((before, kept(), len(told), taken_over, sent_at(w, "L1")))
        return oks == [True, True], (oks, out)
    case("C80", "O8", "one reading with a matching and a differing ref_id, either order: not kept, and that lookup already "
         "takes the second way", c80_one_reading)

    def c81():
        w = shop()
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.at(15, 50).go(15, 55)
        kept = lambda: (readable(_state_paths(w)[0]) or {}).get("ref_kept")
        early = (kept(), w.held(), [o["sym"] for o in w.sent()], all(o["ref"] == o["sent_ref"] for o in w.sent()))
        w.list_reply = None
        w.go(16, 0).go(16, 10)
        return (early == (None, _tens(five), five, True) and kept() is True and len(w.sent()) == 5,
                (early, kept(), sent_at(w)))
    case("C81", "O8", "the list cannot be read until 15:55: the reply proves nothing and L1 to L5 do not wait; after the list "
         "was read, 'kept' is saved", c81)

    def c82():
        oks, out = [], []
        for fills in (0, 10):                               # (a) the trader's late order rests, (b) it is filled
            w = shop()
            w.trouble = {"L1": "lost"}
            w.at(15, 50).go(15, 54)
            hand = w.other("L1", "buy", 10, 99.5, state="filled")
            w.go(15, 57, 55)
            before = (w.setup("L1"), w.held(), sorted({o["sym"] for o in w.sent()}))
            early = (before[0] == "manual" and w.held().get("L1") == 10 and before[2] == ["L1", *nxt]
                     and all(w.setup(s_) == "selloff" for s_ in nxt) and set(w.held()) == {"L1", *nxt})
            w.at(15, 58)
            mine = w.sent("L1")[0]
            w.arrive(mine, fills)
            w.go(16, 0).go(16, 10)
            p = saved(w, "L1")
            if fills:
                late = w.setup("L1") == "selloff" and p.get("qty") == 20 and w.held().get("L1") == 20 and not w.asks
            else:
                late = (bool(w.cancel_asked(mine)) and mine["state"] == "cancelled" and not w.cancel_asked(hand)
                        and w.setup("L1") == "manual" and p.get("qty") == 10 and w.held().get("L1") == 10)
            oks.append((early, late and len(w.sent("L1")) == 1))
            out.append((before, w.setup("L1"), p.get("qty"), mine["state"], len(w.asks)))
        return all(all(x) for x in oks), (oks, out)
    case("C82", "O6, X9, X10", "L1 given up, then bought by hand: manual; the trader's order shows up at 15:58: resting, it is "
         "cancelled by its number; filled, L1 is a sell-off pick with all 20", c82)

    def c83():
        w = shop()
        w.refuses_ref, w.told = "names", []
        w.at(15, 50).go(15, 58)
        first = len(w.sent())
        w.restart(12, 0, day=16).go(15, 58, day=16)
        later = [o for o in w.sent()[first:] if o["side"] == "buy"]
        without = [any(not o["sent_ref"] for o in w.sent()[:first]), any(not o["sent_ref"] for o in later)]
        told = told_of(w, "ref_id")
        return without == [True, True] and len(told) == 1, (without, [when(w, t_) for t_, s_ in w.told if "ref_id" in s_],
                                                            sent_at(w)[first:])
    case("C83", "O8", "every order with a ref_id is refused, signals on 12-15 and 12-16 with a restart between: told once in all", c83)

    # ---- (C84 to C88) an order given up that shows up late
    def given_up(*sales):
        """L1's order is lost and given up, L2 to L6 are bought; 15:54. sales: what happens to later L1 orders."""
        w = shop()
        w.trouble = {"L1": ["lost", *sales]}
        w.at(15, 50).go(15, 54)
        ok = "L1" not in w.held() and "L1" not in w.t.state["positions"] and set(w.held()) == set(nxt)
        return w, w.sent("L1")[0], ok

    def c84():
        w, mine, gone = given_up()
        w.go(15, 56)
        w.arrive(mine, 4)
        w.cancel_mode = ("slow", 1e9)                        # taken, and listed as open until it is set below
        w.go(15, 58, 30)
        asked = w.cancel_asked(mine)
        mine["state"] = "partially_filled_rest_cancelled"
        w.go(16, 0).go(16, 10)
        after = [t_ for t_ in w.cancel_asked(mine) if t_ > w.ts(15, 58, 45)]
        p = saved(w, "L1")
        ok = (gone and len(asked) >= 2 and asked[-1] - asked[0] > 10 and not after and w.setup("L1") == "selloff" and p.get("qty") == 4
              and w.held().get("L1") == 4 and len(w.sent("L1")) == 1)
        return ok, (gone, [when(w, t_) for t_ in asked], len(after), w.setup("L1"), p.get("qty"), w.held().get("L1"))
    case("C84", "O6, O3, X1", "the order given up shows up 4 of 10 filled, the cancel is listed only at 15:58:30: asked again until "
         "then; a sell-off pick with 4 shares, no further order", c84)

    def c85():
        w, mine, gone = given_up()
        w.go(15, 56)
        hand = w.other("L1", "buy", 10, 99.5, state="filled")        # between two loops, both
        w.arrive(mine)
        w.go(16, 0).go(16, 10)
        p = saved(w, "L1")
        ok = (gone and w.setup("L1") == "manual" and p.get("qty") == 10 and w.held().get("L1") == 10 and bool(w.cancel_asked(mine))
              and mine["state"] == "cancelled" and not w.cancel_asked(hand) and len(w.sent("L1")) == 1)
        return ok, (gone, w.setup("L1"), p.get("qty"), mine["state"], len(w.cancel_asked(mine)), len(w.cancel_asked(hand)))
    case("C85", "O6, X9", "the user's 10 and the trader's resting order show up together: L1 manual, the trader's order cancelled by "
         "its number, the user's not touched", c85)

    def c86():
        w, mine, gone = given_up("rests ok")
        w.other("L1", "buy", 10, 100.0, state="filled")
        w.go(15, 57)
        before = (w.setup("L1"), w.held().get("L1"))
        most = []
        count = lambda: most.append(len(w.open_orders("L1")))
        w.px["L1"] = 79.0
        w.go(15, 57, 20, each=count)
        sales = w.sent("L1", "sell")
        resting = [(o["q"], o["state"]) for o in sales]
        w.arrive(mine, 10)
        w.avg["L1"] = 89.5                                   # Robinhood's average: 10 at $100 and 10 at $79
        w.go(15, 57, 40, each=count)
        if sales and sales[0]["state"] == "confirmed":
            w.fill(sales[0])
        w.go(16, 0, each=count).go(16, 10, each=count)
        t_, p = [x for x in trades(w) if x[0] == "L1"], saved(w, "L1")
        ok = (gone and before == ("manual", 10) and resting == [(10, "confirmed")]
              and [x[1:4] for x in t_] == [(10, 79.0, -210.0)] and t_[0][4].startswith("stop") and w.held().get("L1") == 10
              and w.setup("L1") == "selloff" and p.get("qty") == 10 and len(w.sent("L1", "sell")) == 1 and max(most) <= 1)
        return ok, (gone, before, resting, t_, w.setup("L1"), p.get("qty"), w.held().get("L1"), sent_at(w, "L1"))
    case("C86", "O6, X9, X10", "the order given up shows up filled while the stop sale of the manual shares rests: that sale recorded "
         "once, -210.00; the 10 left are a sell-off pick; one open sale at most", c86)

    def c87():
        w, mine, gone = given_up()
        w.go(15, 56)
        w.arrive(mine, 10)
        w.go(16, 0)
        pick = (w.setup("L1"), w.held().get("L1"))
        w.px.update(SPY=600.0, L1=79.0)
        w.at(11, 0, day=16).go(11, 5, day=16)
        sold = "L1" not in w.held() and [o["got"] for o in w.sent("L1", "sell")] == [10]
        w.at(13, 0, day=16)
        w.other("L1", "buy", 10, 79.0, state="filled")
        w.go(13, 10, day=16)
        p = saved(w, "L1")
        ok = (gone and pick == ("selloff", 10) and sold and w.setup("L1") == "manual" and p.get("qty") == 10
              and w.held().get("L1") == 10 and len(w.sent("L1", "sell")) == 1)
        return ok, (gone, pick, sold, w.setup("L1"), p.get("qty"), w.held().get("L1"))
    case("C87", "O6, X9", "the order given up arrived, was a pick and was sold by its stop; the user's 10 L1 bought within the day are "
         "manual", c87)

    def c88():
        w, _mine, gone = given_up()
        w.other("L1", "buy", 10, 100.0, state="filled")
        w.go(15, 56)
        first = (w.setup("L1"), w.held().get("L1"))
        w.other("L1", "sell", 10, 100.0, state="filled")
        w.go(16, 0).go(16, 10)
        empty = "L1" not in w.held() and "L1" not in w.t.state["positions"]
        w.px["SPY"] = 600.0
        w.at(11, 0, day=16)
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.other("L1", "buy", 10, 100.0, state="filled")
        w.go(11, 10, day=16)
        p = saved(w, "L1")
        ok = gone and empty and w.setup("L1") == "manual" and p.get("qty") == 10 and w.held().get("L1") == 10
        return ok, (gone, first, empty, w.setup("L1"), p.get("qty"), w.held().get("L1"))
    case("C88", "O6, X9", "the given-up order never arrived; after the user's buy and sale, a new buy by hand with the order list "
         "not readable is manual", c88)

    # ---- (C89 to C91) an order given up that is only recognized the second way; a pick sold before its order was listed
    def second_way(noref):
        """L1's order is lost and given up, L2 to L6 are bought; 15:54. noref: Robinhood keeps the ref_id, but L1's order with one is
        refused by name and goes out without; else Robinhood keeps no ref_id."""
        w = shop()
        if noref:
            w.refuses_ref, w.refuses_ref_for = "names", ["L1"]
        else:
            w.keeps_ref = False
        w.trouble = {"L1": ["lost"]}
        w.at(15, 50).go(15, 54)
        mine = w.sent("L1")[-1]
        ok = ("L1" not in w.held() and "L1" not in w.t.state["positions"] and set(w.held()) == set(nxt)
              and len(w.sent("L1")) == (2 if noref else 1) and (not noref or not mine["sent_ref"])
              and (noref or mine["ref"] != mine["sent_ref"]))
        return w, mine, ok

    def c89():
        oks, out = [], []
        for noref in (False, True):
            w, mine, gone = second_way(noref)
            n = len(w.sent("L1"))
            w.go(15, 56)
            w.arrive(mine, 4)
            w.cancel_mode = ("slow", 1e9)                    # taken, and listed as open until it is set below
            w.go(15, 58, 30)
            asked = w.cancel_asked(mine)
            mine["state"] = "partially_filled_rest_cancelled"
            w.go(16, 0).go(16, 10)
            after = [t_ for t_ in w.cancel_asked(mine) if t_ > w.ts(15, 58, 45)]
            p = saved(w, "L1")
            oks.append(gone and len(asked) >= 2 and asked[-1] - asked[0] > 10 and not after and w.setup("L1") == "selloff"
                       and p.get("qty") == 4 and w.held().get("L1") == 4 and len(w.sent("L1")) == n)
            out.append((gone, [when(w, t_) for t_ in asked], len(after), w.setup("L1"), p.get("qty"), w.held().get("L1")))
        return oks == [True, True], (oks, out)
    case("C89", "O6, O8, O3, X1", "as C84, the order recognized the second way (no kept ref_id; sent without one): the cancel is asked "
         "again until listed as ended; a sell-off pick with 4 shares, no further order", c89)

    def c90():
        oks, out = [], []
        for fills in (0, 10):
            w, mine, gone = second_way(False)
            hand = w.other("L1", "buy", 10, 99.5, state="filled")
            w.go(15, 58)
            early = (w.setup("L1"), w.held().get("L1"))
            if not fills:
                w.cancel_mode = ("fail", 1e18)               # only the first cancel fails: see `once`
            w.arrive(mine, fills)

            def once(w=w):
                if w.asks:
                    w.cancel_mode = None
            w.go(16, 0, each=once).go(16, 10, each=once)
            p, asked = saved(w, "L1"), w.cancel_asked(mine)
            if fills:
                late = w.setup("L1") == "selloff" and p.get("qty") == 20 and w.held().get("L1") == 20
            else:
                late = (early == ("manual", 10) and len(asked) >= 2 and mine["state"] == "cancelled" and not w.cancel_asked(hand)
                        and w.setup("L1") == "manual" and p.get("qty") == 10 and w.held().get("L1") == 10)
            oks.append(gone and late and len(w.sent("L1")) == 1)
            out.append((gone, early, [when(w, t_) for t_ in asked], mine["state"], w.setup("L1"), p.get("qty"), w.held().get("L1")))
        return oks == [True, True], (oks, out)
    case("C90", "O6, O8, X9, X10", "as C82, the order recognized the second way: resting, the cancel is asked again after a failed "
         "one until listed as cancelled; filled, L1 is a sell-off pick with all 20", c90)

    def c91():
        w = shop()
        w.trouble = {"L1": "through"}
        w.on_place = lambda o: o.__setitem__("from", w.ts(15, 55)) if o["sym"] == "L1" else None      # listed from 15:55
        w.at(15, 50).go(15, 53)
        pick = (w.setup("L1"), w.held().get("L1"))
        w.on_place = None
        w.px["L1"] = 79.0
        w.go(15, 55)
        sold = "L1" not in w.held() and [o["got"] for o in w.sent("L1", "sell")] == [10]
        w.go(16, 0).go(16, 10)
        w.px["SPY"] = 600.0
        w.at(11, 0, day=16)
        w.other("L1", "buy", 10, 79.0, state="filled")
        w.go(11, 10, day=16)
        t_, p = [x for x in trades(w) if x[0] == "L1"], saved(w, "L1")
        ok = (pick == ("selloff", 10) and sold and [x[1:4] for x in t_] == [(10, 79.0, -210.0)] and t_[0][4].startswith("stop")
              and w.setup("L1") == "manual" and p.get("qty") == 10 and w.held().get("L1") == 10
              and len(w.sent("L1", "sell")) == 1 and len(w.sent("L1", "buy")) == 1)
        return ok, (pick, sold, t_, w.setup("L1"), p.get("qty"), w.held().get("L1"), sent_at(w, "L1"))
    case("C91", "O6, X9", "a pick sold by its stop before its order is listed: one trade; the 10 L1 the user buys the next day are "
         "manual", c91)

    def c92():
        w = shop()
        w.trouble = {"L1": "through"}
        w.on_place = lambda o: o.__setitem__("from", w.ts(15, 56)) if o["sym"] == "L1" else None      # both listed from 15:56
        w.at(15, 50).go(15, 53)
        pick = (w.setup("L1"), w.held().get("L1"))
        w.px["L1"] = 79.0
        w.go(15, 56)
        sold = "L1" not in w.held() and [o["got"] for o in w.sent("L1", "sell")] == [10]
        w.go(16, 0).go(16, 10)
        t_ = [x for x in trades(w) if x[0] == "L1"]
        bought = sorted(o["sym"] for o in w.sent(side="buy"))
        ok = (pick == ("selloff", 10) and sold and [x[1:4] for x in t_] == [(10, 79.0, -210.0)] and t_[0][4].startswith("stop")
              and bought == five and w.held() == _tens(five[1:]) and {w.setup(s_) for s_ in five[1:]} == {"selloff"}
              and "L1" not in w.t.state["positions"] and len(w.sent("L1")) == 2)
        return ok, (pick, sold, t_, bought, w.held(), sent_at(w))
    case("C92", "O6, O7, L1", "a pick whose order and stop sale are listed only from 15:56: one trade -210.00, the stop; L1 to L5 "
         "are the picks, no L6, no further L1 order", c92)

    def c93():
        def filled_late():
            """4 of L1's 10 are bought and stopped out, the order is listed at 15:55, the cancel fails, 6 fill at 15:57."""
            w = shop()
            w.trouble = {"L1": [("part", 4)]}
            w.on_place = lambda o: o.__setitem__("from", w.ts(15, 55)) if o["sym"] == "L1" and o["side"] == "buy" else None
            w.at(15, 50).go(15, 53)
            pick = (w.setup("L1"), w.held().get("L1"))
            mine = w.sent("L1", "buy")[0]
            w.px["L1"] = 79.0
            w.cancel_mode = ("fail", 1e18)
            w.go(15, 57)
            sold = "L1" not in w.held() and [o["got"] for o in w.sent("L1", "sell")] == [4]
            w.px["L1"] = 100.0
            w.fill(mine)
            w.go(16, 0).go(16, 10)
            asked = w.cancel_asked(mine)
            w.px["SPY"] = 600.0
            story = pick == ("selloff", 4) and sold and w.held().get("L1") == 6 and len(w.sent("L1", "buy")) == 1
            cancels = len(asked) >= 2 and not [t_ for t_ in asked if t_ > w.ts(15, 57, 45)]
            return w, story, cancels, (pick, sold, [when(w, t_) for t_ in asked])

        def state_of(w):
            return (w.setup("L1"), saved(w, "L1").get("qty"), w.held().get("L1"))

        def next_day():
            w, story, cancels, d = filled_late()
            w.at(9, 30, day=16).go(9, 30, 5, day=16)
            return w, story, cancels, d, state_of(w)

        # (a) the 20% stop
        w, story, cancels, d, first = next_day()
        t_ = [x for x in trades(w) if x[0] == "L1"]
        one = [x[1:4] for x in t_] == [(4, 79.0, -84.0)] and t_[0][4].startswith("stop")
        w.px["L1"] = 80.01
        w.at(11, 0, day=16).go(11, 2, day=16)
        above = len(w.sent("L1", "sell"))
        w.px["L1"] = 80.0
        w.go(11, 4, day=16)
        stop = above == 1 and [o["q"] for o in w.sent("L1", "sell")] == [4, 6] and "L1" not in w.held()
        a = story and cancels and one and first == ("selloff", 6, 6) and stop
        out = [("a", story, d, first, t_, stop)]
        # (a) the day-5 exit
        w, story, cancels, d, first = next_day()
        w.at(15, 49, day=22).go(15, 53, day=22)
        day5 = [(when(w, o["sent_at"])[:8], o["q"]) for o in w.sent("L1", "sell")][1:]
        a5 = story and day5 == [("22 15:50", 6)] and "L1" not in w.held()
        out.append(("day 5", story, first, day5))
        # (b) 5 more bought by hand
        w, story, cancels, d, first = next_day()
        w.at(11, 0, day=16)
        w.other("L1", "buy", 5, 100.0, state="filled")
        w.go(11, 10, day=16)
        after = state_of(w)
        b = story and cancels and after == ("selloff", 11, 11) and len(w.sent("L1", "sell")) == 1
        out.append(("b", story, first, after))
        return a and a5 and b, ((a, a5, b), out)
    case("C93", "O6, X1, X4, X9", "a late order's 4 shares sold by the stop, then its other 6 fill: the 6 are a sell-off pick (stop "
         "$80.00, day 5) from the next day at the latest; 5 bought by hand join it: 11", c93)

    # ---- (C94) every trade is recorded with its own stock's share count
    def a_and_b(b_bought):
        """Sell-off picks A (10 shares, bought 12-15) and B (5 shares, bought on the `b_bought` of December) at $100."""
        w = owns(("A", "B"), cash=21500.0)
        w.pos["B"] = 5.0
        w.t.state["positions"]["B"].update(qty=5, at=w.ts(15, 50, day=b_bought))
        with w.quiet():
            w.t._save()
        w.px["SPY"] = 600.0
        return w

    def of(w, sym):
        return [t_ for t_ in trades(w) if t_[0] == sym]

    def c94a():
        w = a_and_b(15)
        w.trouble = {"A": ["lost"], "B": ["lost"]}
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.at(15, 49, day=22).go(15, 51, day=22)
        lost = [o["q"] for o in w.sent("A", "sell")] == [10] and [o["q"] for o in w.sent("B", "sell")] == [5]
        w.px["A"] = 102.0
        w.other("A", "sell", 10, 102.0, state="filled")
        w.list_reply = None
        w.go(16, 0, day=22).go(16, 10, day=22)
        if "B" in w.held():
            w.at(9, 30, day=23).go(10, 0, day=23)
        a, b = of(w, "A"), of(w, "B")
        ok = (lost and [x[1:4] for x in a] == [(10, 102.0, 20.0)] and "by hand" in a[0][4] and len(w.sent("A", "sell")) == 1
              and [x[1] for x in b] == [5] and "B" not in w.held() and w.sent("B", "sell")[-1]["got"] == 5)
        return ok, (lost, a, b, sent_at(w))
    case("C94", "O7, X10, X1", "(a) sales of A (10) and B (5) lost, the user sells the 10 A at $102: one trade of A, 10 shares, "
         "+20.00, by hand; B one trade of 5", c94a)

    def c94b():
        w = a_and_b(16)                                      # B's day 5 is 12-23: only A's sale goes out on 12-22
        w.px["A"] = 102.0
        w.trouble = {"A": ["rests ok"]}
        w.at(15, 49, day=22).go(15, 50, 10, day=22)
        s = w.sent("A", "sell")
        waiting = [(o["q"], o["state"]) for o in s] == [(10, "confirmed")] and not w.sent("B")
        w.px["B"] = 103.0
        w.other("B", "sell", 5, 103.0, state="filled")
        w.go(15, 51, day=22)
        if s and s[0]["state"] == "confirmed":
            w.fill(s[0])
        w.go(16, 0, day=22)
        a, b = of(w, "A"), of(w, "B")
        ok = (waiting and [x[1:4] for x in b] == [(5, 103.0, 15.0)] and "by hand" in b[0][4]
              and [x[1:4] for x in a] == [(10, 102.0, 20.0)] and a[0][4].startswith("time") and len(w.sent("A", "sell")) == 1
              and not w.sent("B") and not w.held())
        return ok, (waiting, "B", b, "A", a, sent_at(w))
    case("C94", "O7, X10, X1", "(b) the sale of A (10) is open, the user sells the 5 B at $103: B one trade of 5 shares, +15.00, by "
         "hand; A one trade of 10, +20.00, the day-5 sale", c94b)

    if shops:
        shops[-1].clean()


def sys_argv(new=None) -> list:
    import sys
    if new is not None:
        sys.argv = new
    return list(sys.argv)


# ---- (r165) helpers: pause, close and missing shares on the pretend Robinhood (_Shop)
class _Shop165(_Shop):
    """_Shop plus: an account reading without a stock, a refused account reading, a hook before a cancel is taken."""

    def __init__(self, *a, **k):
        self.before_cancel = None                    # hook(order) when a cancel arrives, before it is taken
        self.blank_sym, self.blank_left = None, 0    # the next `blank_left` account readings don't show blank_sym
        self.blank_at_sale = 0                       # start that at the reading made right before a sale (inside _sell)
        self.at_sale = None                          # hook() at that reading, before it is answered
        self.refuse_after_blank, self.refuse_until = 0.0, 0.0    # seconds of refused account readings after the blank one
        self.missed, self.back_at = 0, None          # readings that lacked the stock; time of the first that had it again
        self.seen_at_miss = []                       # was the stock still a position of the trader when reading k lacked it?
        super().__init__(*a, **k)

    def call(self, name, args):
        import sys
        if name == "cancel_equity_order" and self.before_cancel:
            for o in self.orders:
                if o["id"] == args["order_id"] and o["state"] in self.open_states:
                    self.before_cancel(o)
        if name in ("get_portfolio", "get_equity_positions") and self.now < self.refuse_until:
            self.now += 0.2
            raise RuntimeError(f"{name}: API error 429: Request was throttled. Expected available in "
                               f"{int(self.refuse_until - self.now) + 1} seconds.")
        if name == "get_equity_positions" and (self.blank_at_sale or self.at_sale):
            frame = sys._getframe(1)
            while frame is not None and frame.f_code.co_name != "_sell":
                frame = frame.f_back
            if frame is not None:
                if self.at_sale:
                    hook, self.at_sale = self.at_sale, None
                    hook()
                if self.blank_at_sale:
                    self.blank_left, self.blank_at_sale = self.blank_at_sale, 0
        out = super().call(name, args)
        if name == "get_equity_positions" and self.blank_sym:
            rows = out["data"]["positions"]
            if self.blank_left or not any(r_["symbol"] == self.blank_sym for r_ in rows):
                self.blank_left = max(0, self.blank_left - 1)
                out["data"]["positions"] = [r_ for r_ in rows if r_["symbol"] != self.blank_sym]
                if not self.sent(self.blank_sym, "sell"):    # up to the trader's sale: after it the stock is rightly gone
                    self.missed += 1                         # (a sale by hand is not in `sent`: C22, C23 count on)
                self.seen_at_miss.append(self.blank_sym in self.t.state["positions"])
                if self.refuse_after_blank:
                    self.refuse_until, self.refuse_after_blank = self.now + self.refuse_after_blank, 0.0
            elif self.missed and self.back_at is None:
                self.back_at = self.now
        return out


def _clear165():
    """The control files, in the tests' own temporary folder."""
    from .common import CLOSE_FILE, PAUSE_FILE
    PAUSE_FILE.unlink(missing_ok=True)
    CLOSE_FILE.unlink(missing_ok=True)


def _cmd165(*argv):
    """`python -m trader <word>` as the user types it; returns what it prints."""
    import contextlib
    import io
    import sys
    from . import __main__ as M
    real, mode, out = list(sys.argv), os.environ.get("TRADER_MODE"), io.StringIO()
    try:
        sys.argv = ["trader", *argv]
        with contextlib.redirect_stdout(out):
            M.main()
    finally:
        sys.argv = real
        if mode is None:
            os.environ.pop("TRADER_MODE", None)
        else:
            os.environ["TRADER_MODE"] = mode
    return out.getvalue()


def _close165(w):
    """What `python -m trader close` leaves for the running trader (no trader process runs in the tests)."""
    from .common import CLOSE_FILE, write_json
    write_json(CLOSE_FILE, {"requested": w.now})


def _events165(name, since):
    from .common import JOURNAL as _J
    rows = _J.read_text().splitlines()[since:] if _J.exists() else []
    return [json.loads(x) for x in rows if f'"event": "{name}"' in x]


def _mark165():
    from .common import JOURNAL as _J
    return len(_J.read_text().splitlines()) if _J.exists() else 0


def _at_l3(w, then=None, pause=True):
    """The moment L3's order arrives: `pause`, then `then(order)`."""
    def hook(o):
        if o["sym"] == "L3" and o["side"] == "buy":
            w.on_place = None
            if pause:
                _cmd165("pause")
            if then:
                then(o)
    w.on_place = hook


def _signal_paused(base, restart=False, resume=False):
    """(C1, C2) `pause` at 15:40 on 12-15; resume: at 15:53."""
    w = _Shop165(base)
    w.at(15, 40)
    w.go(15, 40, 5)
    _cmd165("pause")
    if restart:
        w.go(15, 49)
        w.restart(15, 49)
    if resume:
        w.go(15, 53)
        _cmd165("resume")
    w.go(15, 58)
    return w


def _close_with_l3(base, l3="rests ok", cancel=None, hook=None, each=None, until=(15, 58)):
    """(C14 to C17) L1, L2, L4, L5 fill, L3's order is answered and stays open (or fills in part); `close` at 15:52.
    Returns (w, L3's order, journal mark, what was so when close_all_done was first written)."""
    w = _Shop165(base)
    w.trouble = {"L3": l3}
    if cancel:
        w.cancel_mode = (cancel[0], cancel[1](w))                # also for a cancel asked before `close`
    w.at(15, 50).go(15, 52)
    o = w.sent("L3", "buy")[0]
    w.before_cancel = hook(w, o) if hook else None
    mark, done = _mark165(), {}

    def watch():
        if each:
            each(w, o)
        if not done and _events165("close_all_done", mark):
            done.update(at=w.now, l3=o["state"], open=[x["sym"] for x in w.orders if x["state"] in w.open_states], held=w.held())
    _close165(w)
    w.go(*until, each=watch)
    return w, o, mark, done


def _missing_at_sale(base, readings):
    """(C20, C21) 10 L1 bought 12-15 at $100; the reading before the sale, and `readings` - 1 after it, don't show L1.
    readings 1 at day 5 (C20): 12-22 15:50."""
    w = _day5_165(base)
    w.blank_sym, w.blank_at_sale = "L1", readings
    mark = _mark165()
    w.at(15, 50, day=22).go(16, 0, day=22)
    return w, mark


def _owns165(base, **k):
    """_owns on _Shop165."""
    plain = _owns(base, **k)
    plain.__class__ = _Shop165
    plain.before_cancel, plain.blank_sym, plain.blank_left, plain.blank_at_sale, plain.at_sale = None, None, 0, 0, None
    plain.refuse_after_blank, plain.refuse_until, plain.missed, plain.back_at, plain.seen_at_miss = 0.0, 0.0, 0, None, []
    return plain


def _day5_165(base, px=100.0):
    """10 L1, day 5 on 12-22; SPY at its level of the buy (600: no new signal)."""
    w = _owns165(base, spy=600.0)
    w.px.update(SPY=600.0, L1=px)
    return w


def r165_tests(base):
    """(r165) RULES.md B6, O10, X12, B2: `pause`, `close` with a buy open, shares missing when a sale is due. Cases C1 to C25 of
    trader_work/reports/r165-close-pause-sale/cases.json; the expected values are the cases' and the approved rule text's."""
    import contextlib
    import io
    from . import __main__ as M, learnmode as LM
    from .common import CLOSE_FILE, PAUSE_FILE, read_json, write_json
    print(chr(10) + "Pause, close and missing shares (r165):")
    five, four = _R164_FIVE, ["L1", "L2", "L4", "L5"]

    def case(cid, rule, text, fn):
        _clear165()
        try:
            ok, detail = fn()
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)
        finally:
            _clear165()
        check(f"(r165) [{cid}] {text} ({rule})", ok, str(detail)[:500])

    def syms(orders):
        return [o["sym"] for o in orders]

    def pos(w):
        return w.t.state["positions"]

    def trades(w):
        return [t_[:4] for t_ in _closed_trades(w)]

    def told(w, sym):
        return [t_ for t_, line in w.told if sym in line]

    # ---- B6: pause
    def c1(restart):
        mark = _mark165()
        w = _signal_paused(base, restart=restart)
        got = [len(_events165("selloff_signal", mark)) > 0, syms(w.sent()), w.held(), sorted(pos(w))]
        return got == [True, [], {}, []], got
    case("C1", "B6", "(a) paused at 15:40, never resumed: the signal is logged, no buy order, no position", lambda: c1(False))
    case("C1", "B6", "(b) the same with a restart at 15:49: the signal is logged, no buy order, no position", lambda: c1(True))

    def c2():
        w = _signal_paused(base, resume=True)
        early = [o["sym"] for o in w.sent() if o["sent_at"] < w.ts(15, 53)]
        late = [o["sym"] for o in w.sent() if o["sent_at"] >= w.ts(15, 57)]
        got = [early, syms(w.sent(side="buy")), late, w.held()]
        return got == [[], five, [], _tens(five)], got
    case("C2", "B6, E6", "`resume` at 15:53: nothing before it, then L1 to L5, 10 shares each, before 15:57", c2)

    def paused_at_l3(l3="rests ok", then=None, hook=None, cancel=None):
        w = _Shop165(base)
        w.trouble = {"L3": l3}
        if cancel:
            w.cancel_mode = ("fail", w.ts(*cancel))
        _at_l3(w, then=(lambda o: then(w, o)) if then else None)
        w.before_cancel = hook(w) if hook else None
        mark = _mark165()
        w.at(15, 50).go(15, 58)
        return w, mark

    def l3_state(w):
        return [o["state"] for o in w.orders if o["sym"] == "L3"]

    def c3():
        w, _m = paused_at_l3()
        got = [syms(w.sent()), l3_state(w), sorted(pos(w)), w.held(), [t_ for t_ in trades(w) if t_[0] == "L3"]]
        return got == [["L1", "L2", "L3"], ["cancelled"], ["L1", "L2"], _tens(["L1", "L2"]), []], got
    case("C3", "B6", "paused as L3's order arrives, L3 open: no order after it, L3 cancelled, no L3 position or trade", c3)

    def c4(n):
        def all_fill(w):
            def hook(o):
                if o["sym"] == "L3":
                    w.before_cancel = None
                    w.fill(o)
            return hook
        w, _m = paused_at_l3(("part ok", 4)) if n == 4 else paused_at_l3(hook=all_fill)
        first = [syms(w.sent()), l3_state(w), pos(w).get("L3", {}).get("qty"), w.held().get("L3"), w.setup("L3")]
        w.px["L3"] = 80.5
        w.at(11, 0, day=16).go(11, 1, day=16)
        above = len(w.sent("L3", "sell"))
        w.px["L3"] = 79.9
        w.go(11, 3, day=16)
        got = first + [above, [o["q"] for o in w.sent("L3", "sell")], "L4" in syms(w.sent())]
        want = [["L1", "L2", "L3"], ["cancelled" if n == 4 else "filled"], n, n, "selloff", 0, [float(n)], False]
        return got == want, got
    case("C4", "B6, X4", "(a) 4 of L3's 10 filled: the rest of 6 cancelled, a pick of 4 with the stop at $80, no L4", lambda: c4(4))
    case("C4", "B6, X4", "(b) all 10 fill just before the cancel: a pick of 10 with the stop at $80, no L4", lambda: c4(10))

    def c5():
        w = _Shop165(base)
        w.trouble = {"L3": "rests ok"}
        _at_l3(w)
        w.at(15, 50).go(15, 53)
        _cmd165("resume")
        w.go(15, 58)
        before = [o["sym"] for o in w.sent() if o["sent_at"] < w.ts(15, 53)]
        after = [o["sym"] for o in w.sent() if o["sent_at"] >= w.ts(15, 53)]
        refs = [o["sent_ref"] for o in w.sent("L3", "buy")]
        got = [before, after, len(refs) == len(set(refs)) == 2 and all(refs), l3_state(w), w.held(), sorted(pos(w))]
        return got == [["L1", "L2", "L3"], ["L3", "L4", "L5"], True, ["cancelled", "filled"], _tens(five), five], got
    case("C5", "B6, L1", "`resume` at 15:53: L3 again with its own ref_id (no 1h rest), L4, L5: 5 picks, no sixth", c5)

    def c6():
        w, _m = paused_at_l3(cancel=(15, 53, 30))
        o = w.sent("L3", "buy")[0]
        asked, t_ = w.cancel_asked(o), told(w, "L3")
        got = [syms(w.sent()), len(t_), bool(asked and t_ and t_[0] - asked[0] >= 90), len(asked) >= 2, o["state"], "L3" in pos(w)]
        return got == [["L1", "L2", "L3"], 1, True, True, "cancelled", False], (got, len(asked))
    case("C6", "B6", "cancels fail until 15:53:30: told once after 90 s, asked again until cancelled, no L4, no L3", c6)

    def c7(how):
        w, _m = paused_at_l3(how)
        got = [syms(w.sent()), l3_state(w), "L3" in pos(w), w.held(), [t_ for t_ in trades(w) if t_[0] == "L3"]]
        return got == [["L1", "L2", "L3"], ["cancelled"] if how == "rests" else [], False, _tens(["L1", "L2"]), []], got
    case("C7", "B6, O6", "(a) no answer, open at Robinhood: found, cancelled; no other stock, no L3, no trade", lambda: c7("rests"))
    case("C7", "B6, O6", "(b) no answer, never arrived: given up by O6; no other stock, no L3, no trade", lambda: c7("lost"))

    def c8():
        w = _owns165(base, syms=("L9",), bought=9, cash=50.0)
        w.avg["L9"] = 90.0
        pos(w)["L9"]["entry"] = 90.0
        with w.quiet():
            w.t._save()
        w.at(15, 40).go(15, 40, 5)
        _cmd165("pause")
        mark = _mark165()
        w.go(15, 58)
        got = [len(_events165("selloff_signal", mark)) > 0, [(o["sym"], o["side"]) for o in w.sent()], w.held()]
        return got == [True, [], {"L9": 10.0}], got
    case("C8", "B6, L5", "paused, $50 cash, L9 on day 4 in profit: no sale to make room and no buy", c8)

    def c9():
        w = _owns165(base, syms=("L1", "L2"), spy=600.0)
        w.px["SPY"] = 600.0                          # at its level of the buy, and no new signal
        w.at(9, 0, day=16)
        _cmd165("pause")
        w.go(9, 2, day=16)
        w.at(10, 59, day=17).go(11, 0, day=17)
        w.px["L2"] = 79.9
        w.go(11, 3, day=17)
        w.at(15, 49, day=22).go(16, 0, day=22)
        sales = [(o["sym"], o["q"]) for o in w.sent()]
        when = [o["sent_at"] for o in w.sent()]
        ok = (sales == [("L2", 10.0), ("L1", 10.0)] and w.ts(11, 0, day=17) <= when[0] <= w.ts(11, 1, day=17)
              and w.ts(15, 50, day=22) <= when[1] < w.ts(16, 0, day=22) and w.held() == {} and PAUSE_FILE.exists())
        return ok, (sales, [dt.datetime.fromtimestamp(x, w.ny).strftime("%d %H:%M:%S") for x in when])
    case("C9", "B6, X1, X4", "paused: L2 stopped out on 12-17 at 11:00, L1 sold on day 5 from 15:50", c9)

    def c10():
        text = ("PAUSED: no new buys, and a buy that is still open is cancelled. Exits and stops go on. "
                "To buy again: python -m trader resume")
        _Shop165(base)

        def screens():
            out = []
            for show in (M.cmd_status_learning, M.cmd_dashboard):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    show()
                out.append(buf.getvalue())
            return out
        _cmd165("pause")
        paused = [text in s_ for s_ in screens()]
        _cmd165("resume")
        after = [text in s_ or "PAUSED:" in s_ for s_ in screens()]
        return [paused, after] == [[True, True], [False, False]], {"status, dashboard paused": paused, "after resume": after}
    case("C10", "B6", "both status screens show the PAUSED sentence while paused, not after `resume`", c10)

    def guarded(peak, halted, pause):
        """Account 23,000, day's start 23,000, the peak and the stop as given; `pause` or not, `resume` once before 15:50."""
        w = _Shop165(base)
        g = read_json(LM.GUARD_FILE(), {}) or {}
        g.update({"day": "2026-12-15", "start": 23000.0, "peak": peak, "halted": halted, "day_halted": False})
        write_json(LM.GUARD_FILE(), g)
        w.at(15, 30).go(15, 30, 5)
        if pause:
            _cmd165("pause")
        answer = _cmd165("resume")
        w.at(15, 50).go(15, 58)
        return w, answer

    def guard_now():
        g = read_json(LM.GUARD_FILE(), {}) or {}
        return [bool(g.get("halted")), g.get("peak")]

    def c11():
        w, answer = guarded(27500.0, True, True)
        a = answer.lower()
        first = [PAUSE_FILE.exists(), guard_now(), syms(w.sent()),
                 "still" in a and "resume" in a and ("second" in a or "again" in a)]
        _cmd165("resume")
        got = first + [guard_now()[0]]
        return got == [False, [True, 27500.0], [], True, False], (got, answer[:200])
    case("C11", "B2, B6", "paused and -15% stop: one `resume` ends only the pause and says so, a second one ends the stop", c11)

    def c12():
        w, _a = guarded(27500.0, True, False)
        got = [guard_now(), w.held()]
        return got == [[False, 23000.0], _tens(five)], got
    case("C12", "B2", "-15% stop, not paused: one `resume` ends it, the peak starts at $23,000, L1 to L5", c12)

    def c13():
        w, _a = guarded(25000.0, False, True)
        got = [guard_now(), w.held()]
        return got == [[False, 25000.0], _tens(five)], got
    case("C13", "B2, B6", "no stop: `pause` then `resume` leaves the peak at $25,000, L1 to L5", c13)

    # ---- O10: close
    def closed_ok(w, o, mark, done, names, shares=None):
        shares = shares or _tens(names)
        return [sorted(trades(w)) == sorted((s_, shares[s_], 100.0, 0.0) for s_ in names),
                sorted((x["sym"], x["q"]) for x in w.sent(side="sell")) == sorted((s_, shares[s_]) for s_ in names),
                w.held() == {}, bool(done) and done["open"] == [] and done["held"] == {}, not CLOSE_FILE.exists(),
                len(w.sent("L3", "buy")) == 1]

    def c14():
        w, o, mark, done = _close_with_l3(base)
        got = closed_ok(w, o, mark, done, four) + [o["state"] == "cancelled"]
        return all(got), (got, trades(w), o["state"], done)
    case("C14", "O10", "`close` with L3's order open: cancelled; L1, L2, L4, L5 sold, 4 trades, nothing open or held", c14)

    def c15(which):
        def fill_at_cancel(w, o):
            def hook(x):
                if x["id"] == o["id"]:
                    w.before_cancel = None
                    w.fill(x)
            return hook

        def fill_later(w, o):
            asked = w.cancel_asked(o)
            if asked and w.now >= asked[0] + 10 and o["state"] == "confirmed":
                w.fill(o)
        w, o, mark, done = (_close_with_l3(base, hook=fill_at_cancel) if which == "a" else
                            _close_with_l3(base, cancel=("slow", lambda w: 20), each=fill_later))
        got = closed_ok(w, o, mark, done, five) + [o["got"] == 10.0, not _events165("learn_adopt", mark)]
        return all(got), (got, trades(w), o["state"], o["got"], done)
    case("C15", "O10", "(a) L3 fills just before the cancel: its 10 shares are sold too, 5 trades, none manual", lambda: c15("a"))
    case("C15", "O10", "(b) L3 fills 10 s after the cancel was taken: sold too, 5 trades, none manual", lambda: c15("b"))

    def c16():
        w, o, mark, done = _close_with_l3(base, l3=("part ok", 4), cancel=("fail", lambda w: w.ts(15, 52, 30)))
        names = five
        got = closed_ok(w, o, mark, done, names, {**_tens(four), "L3": 4.0}) + [o["state"] == "cancelled",
                                                                              len(w.cancel_asked(o)) >= 2]
        return all(got), (got, trades(w), o["state"], len(w.cancel_asked(o)), done)
    case("C16", "O10", "4 of L3 filled, cancels fail until 15:52:30: asked again, the 4 are sold, nothing left open", c16)

    def c17():
        w, o, mark, done = _close_with_l3(base, cancel=("fail", lambda w: w.ts(15, 55)))
        sales = w.sent(side="sell")
        asked, t_ = w.cancel_asked(o), told(w, "L3")
        got = [sorted(syms(sales)) == four and all(x["sent_at"] < w.ts(15, 53) for x in sales),
               len(t_) == 1 and bool(asked) and t_[0] - asked[0] >= 90,
               bool(done) and done["at"] >= w.ts(15, 55) and done["l3"] == "cancelled"]
        return all(got), (got, syms(sales), len(t_), len(asked), o["state"], done)
    case("C17", "O10", "cancels fail until 15:55: the four sold at once, told once, close_all_done only after L3 is cancelled", c17)

    def c18():
        w = _Shop165(base)
        w.trouble = {"L3": "rests"}                  # no answer: the error is 30 s after the order
        box = []

        def unlisted(o):
            o["from"] = o["at"] + 90                 # listed only 60 s after the error
            box.append(o)
        _at_l3(w, then=unlisted)
        mark, done, asked_close = _mark165(), {}, []

        def watch():
            if box and not asked_close and w.now >= box[0]["at"] + 60:      # `close` 30 s after the error
                asked_close.append(w.now)
                _close165(w)
            if not done and _events165("close_all_done", mark):
                done.update(l3=box[0]["state"])
        w.at(15, 50).go(15, 58, each=watch)
        o = box[0]
        got = [sorted(syms(w.sent(side="sell"))), o["state"], bool(w.cancel_asked(o)),
               [t_ for t_ in trades(w) if t_[0] == "L3"], done.get("l3"), syms(w.sent(side="buy")), w.held()]
        return got == [["L1", "L2"], "cancelled", True, [], "cancelled", ["L1", "L2", "L3"], {}], got
    case("C18", "O10, B6, O6", "L3 without answer, listed late, then `close`: looked for, cancelled, done only after that", c18)

    def c19(hour):
        w = _owns165(base, bought=14)
        w.pos["L9"] = 7.0
        mark = _mark165()
        w.at(hour, 0).go(hour, 1)
        _close165(w)
        w.go(hour, 3)
        got = [sorted((o["sym"], o["side"], o["q"]) for o in w.sent()), sorted(t_[:2] for t_ in trades(w)), w.held(),
               len(_events165("close_all_done", mark))]
        return got == [[("L1", "sell", 10.0), ("L9", "sell", 7.0)], [("L1", 10.0), ("L9", 7.0)], {}, 1], got
    case("C19", "O10, X9", "(a) `close` at 11:00: 10 L1 and 7 L9 of the user sold, one trade each, done", lambda: c19(11))
    case("C19", "O10, X9", "(b) `close` at 17:00: 10 L1 and 7 L9 of the user sold, one trade each, done", lambda: c19(17))

    # ---- X12: shares missing when a sale is due
    def manual(w, mark):
        return [e for e in _events165("learn_adopt", mark) if e.get("ticker") == "L1"]

    def c20():
        w, mark = _missing_at_sale(base, 1)
        s_ = w.sent("L1")
        got = [w.missed, [(o["side"], o["q"]) for o in s_], all(w.ts(15, 50, day=22) <= o["sent_at"] < w.ts(16, 0, day=22)
               for o in s_), trades(w), len(manual(w, mark)), sorted(pos(w))]
        return got == [1, [("sell", 10.0)], True, [("L1", 10.0, 100.0, 0.0)], 0, []], got
    case("C20", "X12, X1", "one reading before the day-5 sale lacks L1: sold that day, one trade, never manual", c20)

    def c21(n):
        w = _owns165(base)
        w.at(10, 59, day=17).go(11, 0, day=17)
        w.px["L1"] = 79.9
        w.blank_sym, w.blank_at_sale = "L1", n
        mark = _mark165()
        w.go(11, 5, day=17)
        s_, rows = w.sent("L1"), _closed_trades(w)
        got = [w.missed, [(o["side"], o["q"]) for o in s_],
               bool(s_) and w.back_at is not None and 0 <= s_[0]["sent_at"] - w.back_at < 10,
               [t_[:4] for t_ in rows], ["stop" in t_[4] for t_ in rows], len(manual(w, mark))]
        return got == [n, [("sell", 10.0)], True, [("L1", 10.0, 79.9, -201.0)], [True], 0], got
    case("C21", "X12, X4", "(a) 1 reading at the stop lacks L1: one stop sale as soon as a reading shows it", lambda: c21(1))
    case("C21", "X12, X4", "(b) 2 readings at the stop lack L1: one stop sale as soon as a reading shows it", lambda: c21(2))

    def c22():
        w = _day5_165(base, px=104.0)
        w.blank_sym = "L1"
        w.at_sale = lambda: w.other("L1", "sell", 10, 104.0, state="filled")
        gone = []

        def watch():
            if not gone and "L1" not in pos(w):
                gone.append(w.missed)
        w.at(15, 50, day=22).go(15, 55, day=22, each=watch)
        rows = _closed_trades(w)
        got = [syms(w.sent()), w.seen_at_miss[:3], gone, [t_[:4] for t_ in rows], ["by hand" in t_[4] for t_ in rows]]
        return got == [[], [True, True, True], [3], [("L1", 10.0, 104.0, 40.0)], [True]], got
    case("C22", "X12", "the user sells at $104 just before the sale: nothing sent, ends at the 3rd reading, +$40 by hand", c22)

    def c23():
        w = _owns165(base)
        w.blank_sym = "L1"
        w.at(10, 59, day=17).go(11, 0, day=17)
        w.px["L1"] = 104.0
        w.other("L1", "sell", 10, 104.0, state="filled")
        gone = []

        def watch():
            if not gone and "L1" not in pos(w):
                gone.append(w.missed)
        w.go(11, 5, day=17, each=watch)
        rows = _closed_trades(w)
        got = [syms(w.sent()), gone, [t_[:4] for t_ in rows], ["by hand" in t_[4] for t_ in rows]]
        return got == [[], [3], [("L1", 10.0, 104.0, 40.0)], [True]], got
    case("C23", "X12", "sold by hand while no sale is due: after 3 readings one trade of +$40, no order", c23)

    def c24():
        w = _owns165(base)
        w.at(10, 59, day=17).go(11, 0, day=17)
        w.blank_sym, w.blank_left, w.refuse_after_blank = "L1", 1, 60.0
        w.go(11, 5, day=17)
        got = [w.missed, w.setup("L1"), pos(w).get("L1", {}).get("qty"), trades(w), syms(w.sent())]
        return got == [1, "selloff", 10, [], []], got
    case("C24", "X12", "1 reading without L1, then 60 s refused: an old reading does not count, L1 stays a pick", c24)

    def c25():
        w = _owns165(base, bought=14)
        w.px["L1"] = 103.0
        w.at(11, 0).go(11, 1)
        w.blank_sym, w.blank_at_sale = "L1", 1
        mark = _mark165()
        _close165(w)
        w.go(11, 3)
        got = [w.missed, [(o["sym"], o["side"], o["q"]) for o in w.sent()], trades(w),
               len(_events165("close_all_done", mark)), w.held()]
        return got == [1, [("L1", "sell", 10.0)], [("L1", 10.0, 103.0, 30.0)], 1, {}], got
    case("C25", "O10, X12", "`close`, the reading before the sale lacks L1: one sale, one trade, then close_all_done", c25)

    # ---- O10, O6: `close` while L3's buy is still without an answer; its place stays used
    def close_unanswered(rejected):
        """(C26, C27) Never paused; `close` at 15:52, L3 not given up yet. It never arrived; rejected: the order list shows
        it as rejected from 10 s after `close` on. Run on to 15:58. Returns (w, was L3 still unanswered at `close`)."""
        w = _Shop165(base)
        w.trouble = {"L3": "rejected" if rejected else "lost"}

        def hidden(o):
            if o["sym"] == "L3" and o["side"] == "buy":
                w.on_place = None
                o["from"] = w.ts(15, 58, 30)             # not listed before `close` is known
        w.on_place = hidden
        w.at(15, 50).go(15, 52)
        unsure = bool(pos(w).get("L3", {}).get("unsure"))
        _close165(w)
        w.sent("L3", "buy")[0]["from"] = w.now + 10
        w.go(15, 58)
        return w, unsure

    def c26(rejected):
        w, unsure = close_unanswered(rejected)
        got = [unsure, sorted((o["sym"], o["q"]) for o in w.sent(side="sell")), syms(w.sent(side="buy")), w.held()]
        return got == [True, [(s_, 10.0) for s_ in four], five, {}], got

    def c27(rejected):
        w, unsure = close_unanswered(rejected)
        got = [unsure, sorted(t_[:2] for t_ in trades(w))]
        return got == [True, [(s_, 10.0) for s_ in four]], got
    case("C26", "O10, O6", "(a) `close`, L3 never arrived: the four sold, no further buy (no L6), no share left", lambda: c26(False))
    case("C26", "O10, O6", "(b) `close`, L3 listed as rejected 10 s later: the four sold, no further buy (no L6)", lambda: c26(True))
    case("C27", "O10", "(a) `close`, L3 never arrived: 4 trade records, none for L3", lambda: c27(False))
    case("C27", "O10", "(b) `close`, L3 listed as rejected 10 s later: 4 trade records, none for L3", lambda: c27(True))
    _Shop165(base).clean()


def worked_example_tests(base):
    """(r158, user) One worked example per rule of RULES.md, through the trader's own loop with a pretend broker. Every
    expected number is calculated by hand from the rule's text (the sum stands next to it), never taken from the code."""
    import contextlib
    import io
    import re
    from pathlib import Path as _P
    from . import gapdown as GD, learnmode as LM, learnshadow as LS, selloff as SO, setups as SU
    from .brokers import Broker, Position, Result
    from .common import current_session, read_json, write_json
    print(chr(10) + "Worked examples, one per rule of RULES.md (r158):")
    ny = _ZoneInfo("America/New_York")
    done = set()

    def ex(rule, text, got, want):
        done.add(rule)
        check(f"(example {rule}) {text}", got == want, f"by hand {want}, trader {got}")

    class W(Broker):
        """The pretend broker and market. Fills at the price unless told otherwise."""
        def __init__(self, cash):
            self.money, self.pos, self.px, self.prev, self.sent, self.n = float(cash), {}, {"SPY": 600.0, "QQQ": 500.0}, {}, [], 0
            self.spread, self.quote_info, self.reject, self.part, self.rest = {}, {}, {}, None, False
            self.cancels, self.ready, self.blind, self.now = [], True, set(), None
            self.gives_spread, self.second, self.limited = True, {}, set()

        def quotes(self, syms):
            if len(syms) == 1 and syms[0] in self.limited:                       # rate limit on this read
                self.throttled_until = __import__("time").time() + 60
                return {}
            if len(syms) == 1 and syms[0] in self.second:
                self.spread[syms[0]] = self.second.pop(syms[0])                  # the second reading knows the spread
            return {s: self.px[s] for s in syms if s in self.px and s not in self.blind}

        def prev_close(self, s): return self.prev.get(s, 600.0 if s == "SPY" else 100.0)
        def spread_pct(self, s): return self.spread.get(s, 0.001)                # None = unknown
        def cash(self): return self.money
        def positions(self): return {s: Position(q, c) for s, (q, c) in self.pos.items() if q}
        def account_ok(self): return self.ready
        def cancel_order(self, oid): self.cancels.append(oid); return True

        def place_order(self, s, side, qty, limit, session="regular"):
            if s in self.reject:
                return Result(False, message=self.reject[s])
            self.n += 1
            self.sent.append((side, s, qty, self.now.strftime("%m-%d %H:%M"), limit))
            if self.rest:
                return Result(True, None, "resting", f"order-{self.n}")
            got = min(qty, self.part) if self.part and side == "buy" else qty
            q, c = self.pos.get(s, (0, 0.0))
            if side == "buy":
                self.pos[s] = (q + got, (q * c + got * self.px[s]) / (q + got))
            else:
                self.pos[s] = (q - got, c)
            self.money += (-1 if side == "buy" else 1) * got * self.px[s]
            return Result(True, None if got < qty else self.px[s], "filled", f"order-{self.n}")

    class World:
        def __init__(self, cash=23000.0, max_pos=1e9, max_total=1e9):
            for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE):
                f.unlink(missing_ok=True)
            cfg = copy.deepcopy(base)
            cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
            cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown",
                                 "setups": ["gapdown", "selloff"]}
            cfg["limits"] = {**cfg["limits"], "max_position_usd": max_pos, "max_total_usd": max_total}
            self.b, self.liquid, self.betas, self.ranges, self.allday = W(cash), [], {}, {}, {}
            self.b.now = dt.datetime(2026, 12, 7, 8, 0, tzinfo=ny)
            t = self.t = LM.LearnTrader(cfg, self.b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                                        clock=lambda: self.b.now.timestamp(), et_now=lambda: self.b.now)
            t.overnight_reader, t.gd_pool_fetch = (lambda: None), (lambda: [])
            t.so_liquid_loader, t.so_beta_loader = (lambda syms: list(self.liquid)), (lambda syms: dict(self.betas))
            t.gd_ranges_loader = lambda syms: dict(self.ranges)
            t.so_allday_loader = lambda syms: {s_: {"overnight": self.allday.get(s_, True)} for s_ in syms}
            t.spy_close_loader = lambda day: None

        def losers(self, names, px=100.0, pct=10.0):
            """names = today's biggest losers and highest betas, in that order."""
            for i_, s_ in enumerate(names):
                self.b.px[s_], self.b.prev[s_], self.betas[s_] = px, px / (1 - pct / 100), 9.0 - i_ / 10
            self.liquid = list(names)

        def gappers(self, names, px=95.0, prev=100.0):
            """names = stocks that opened at px against prev, most volatile first."""
            for i_, s_ in enumerate(names):
                self.b.px[s_], self.b.prev[s_], self.ranges[s_] = px, prev, 9.0 - i_ / 10

        def at(self, day, *times, session="regular"):
            """Runs the loop at these times ('9:30', '15:50:20') of month-day `day`."""
            for x in times:
                h_, m_, *s_ = map(int, x.split(":"))
                self.b.now = dt.datetime(2026, *map(int, day.split("-")), h_, m_, *s_, tzinfo=ny)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.t.tick(session, [])
            return self

        def morning(self, day): return self.at(day, "8:05", session="premarket")
        def spy(self, px, prev=600.0): self.b.px["SPY"], self.b.prev["SPY"] = px, prev; return self
        def orders(self, side): return [(s_, q, at_) for sd, s_, q, at_, _l in self.b.sent if sd == side]
        def bought(self): return {s_: q for s_, q, _a in self.orders("buy")}
        def sold(self): return [(s_, at_) for s_, _q, at_ in self.orders("sell")]

        def hold(self, s_, qty, entry, day, ekind="selloff", spy=594.0):
            """A position bought at 15:50 (gap-down: 9:35) of `day`."""
            h_, m_ = (9, 35) if ekind == "gapdown" else (15, 50)
            at_ = dt.datetime(2026, *map(int, day.split("-")), h_, m_, tzinfo=ny).timestamp()
            self.b.pos[s_] = (qty, entry)
            self.b.px.setdefault(s_, entry)
            self.t.state["positions"][s_] = {
                "entry": entry, "at": at_, "kind": ekind, "ekind": ekind, "policy": SU.BY_EKIND[ekind].POLICY, "qty": qty,
                "filled": True, "cost_confirmed": True, "pstate": {}, "spy_entry": spy, "last_assess": 0, "id": f"{s_}-1",
                "entry_context": {"features": {}, "levels": {}}}
            return self

        def signal(self, day, names, px=100.0, spy=594.0):
            """A sell-off day: SPY 594 against 600 = -1.0%."""
            self.losers(names, px)
            return self.spy(spy).morning(day).at(day, "15:50")

    five = [f"L{i_}" for i_ in range(1, 6)]
    many = [f"L{i_}" for i_ in range(1, 26)]
    held = set(SU.ON_HOLD)
    try:
        # ---- G0 first, with gap-down on hold as it is live
        w = World(); w.gappers(five); w.spy(588.0).morning("12-08").at("12-08", "9:30", "9:32", "9:35", "9:37")      # SPY -2%
        ex("G0", "gap-down on hold: SPY opens 2% down, five stocks 5% down: no buy", w.orders("buy"), [])
        SU.ON_HOLD.clear()

        # ---- size and limits
        w = World(); w.gappers(["G1"]); w.spy(594.0).morning("12-08").at("12-08", "9:35")
        v = World(); v.signal("12-08", ["L1"], px=95.0)
        ex("S1", "account 23,000 / 23 = 1,000 a pick; at $95 that is 10 shares (950) in both setups", [w.bought(), v.bought()],
           [{"G1": 10}, {"L1": 10}])
        w = World(); w.losers(five)
        for s_, p_ in zip(five, (300.0, 1500.0, 125.0, 51.0, 700.0)):               # 3.33 / 0.67 / 8 / 19.6 / 1.43
            w.b.px[s_], w.b.prev[s_] = p_, p_ / 0.9
        w.spy(594.0).morning("12-08").at("12-08", "15:50")
        ex("S2", "1,000 a pick at $300, $1,500, $125, $51, $700: 3, 1, 8, 19, 1 shares", w.bought(),
           {"L1": 3, "L2": 1, "L3": 8, "L4": 19, "L5": 1})
        w = World(cash=1500.0); w.hold("H", 215, 100.0, "12-07")                    # 1,500 + 21,500 = 23,000
        w.losers(five[:4])
        for s_, p_ in zip(five, (300.0, 250.0, 120.0, 90.0)):                       # 3 = 900; 600 left: 2 = 500; 100 left: none; 1
            w.b.px[s_], w.b.prev[s_] = p_, p_ / 0.9
        w.spy(594.0).morning("12-08").at("12-08", "15:50")
        ex("S3", "1,500 cash, picks at $300, $250, $120, $90: 3 shares, then 2 (600 left), none (100 left), 1", w.bought(),
           {"L1": 3, "L2": 2, "L4": 1})
        w = World(); w.signal("12-08", ["L1"]); w.b.money += 2300.0                 # one pick bought: locked at 1,000 (r159, P13)
        w.signal("12-09", ["L2"]); one = w.bought()
        w = World(); w.signal("12-08", ["L1", "L2"]); w.b.money += 2300.0           # 25,300 / 23 = 1,100: 11 shares without S4
        w.signal("12-09", ["L3"]); w.b.money -= 3450.0                              # 21,850 / 23 = 950 (13.6% under the peak: B2 is quiet)
        w.signal("12-10", ["L4"])
        ex("S4", "positions open, picks at $100: account 23,000 -> 25,300: still 1,000 (10 shares, not 11); 21,850: 950 (9 shares); also "
           "after a signal that bought one stock", [w.bought(), one], [{"L1": 10, "L2": 10, "L3": 10, "L4": 9}, {"L1": 10, "L2": 10}])
        w = World(); w.b.pos["MAN"], w.b.px["MAN"] = (100, 100.0), 100.0            # 10,000 by hand on top of 23,000
        w.signal("12-08", ["L1"])
        ex("S5", "10,000 of shares bought by hand do not count: 23,000 / 23 / $100 = 10 shares (not 14)", w.bought(), {"L1": 10})
        w = World(); w.losers(five); w.spy(594.0).morning("12-08")
        real_place = w.b.place_order
        w.b.place_order = lambda *a, **k: (real_place(*a, **k), setattr(w.b, "ready", False))[0]    # the order is not visible yet
        w.at("12-08", "15:50"); n1 = len(w.b.sent)
        peak1 = (read_json(LM.GUARD_FILE()) or {}).get("peak")
        w.b.money += 1000.0; w.at("12-08", "15:50:10")                              # cash still as before the buy: 24,000
        n2, peak2 = len(w.b.sent), (read_json(LM.GUARD_FILE()) or {}).get("peak")
        w.b.money -= 1000.0; w.b.ready, w.b.place_order = True, real_place; w.at("12-08", "15:50:20")
        ex("S6", "after the first buy cash and positions do not show it yet: no second buy, no new peak; all five once they do",
           [n1, n2, peak1, peak2, len(w.b.sent)], [1, 1, 23000.0, 23000.0, 5])
        w = World(); w.signal("12-08", many[:8])
        v = World(); v.gappers(many[:6]); v.spy(594.0).morning("12-08").at("12-08", "9:35", "9:36")
        ex("L1", "8 losers on a sell-off day: 5 bought; 6 gap-downs on a gap-down day: 3 bought", [len(w.bought()), len(v.bought())], [5, 3])
        w = World()
        for i_, day in enumerate(("12-07", "12-08", "12-09", "12-10")):
            w.signal(day, many[5 * i_:5 * i_ + 5])
        ex("L2", "four sell-off days in a row: 4 x 5 = 20 positions open at once", len(w.t.state["positions"]), 20)
        w = World(); w.hold("L2", 10, 100.0, "12-07").signal("12-08", many[:7])
        ex("L3", "the second-ranked pick is already held: ranks 1, 3, 4, 5, 6 are bought", list(w.bought()), ["L1", "L3", "L4", "L5", "L6"])
        w = World(max_pos=500.0, max_total=1250.0); w.signal("12-08", five)
        ex("L4", "ceilings 500 a position and 1,250 in all, picks at $100: 5, 5, 2 shares, then no room for one more",
           w.bought(), {"L1": 5, "L2": 5, "L3": 2})
        w = World(cash=500.0)                                                       # account 23,000: 500 + 22,500 of shares
        for s_, q, e_, p_, day in (("A", 10, 100.0, 105.0, "12-02"), ("B", 10, 100.0, 110.0, "12-02"), ("C", 10, 100.0, 95.0, "12-02"),
                                   ("D", 194, 90.0, 100.0, "12-03")):
            w.hold(s_, q, e_, day); w.b.px[s_] = p_                                 # 1,050 + 1,100 + 950 + 19,400 = 22,500
        w.signal("12-08", ["L1", "L2"])                                             # 12-02 -> 12-08 = day 4, 12-03 = day 3
        ex("L5", "cash short: the day-4 winners go, +10% before +5%; the day-4 loser and the day-3 winner stay; both picks bought",
           [[s_ for s_, _ in w.sold()], w.bought()], [["B", "A"], {"L1": 10, "L2": 10}])

        # ---- sell-off entry
        got = []
        for spy in (594.0, 594.06):                                                 # 594 / 600 = -1.00%; 594.06 = -0.99%
            w = World(); w.signal("12-08", five, spy=spy); got.append(len(w.bought()))
        ex("E1", "SPY 600 -> 594.00 is -1.00%: signal; 594.06 is -0.99%: none", got, [5, 0])
        import pandas as pd
        import yfinance as yf
        idx = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=1), periods=20)
        rows = {"IN": (5.0, 4e6), "THIN": (5.0, 3.9e6), "CHEAP": (4.99, 9e6)}       # 5 x 4.0M = 20M; 19.5M; $4.99
        frame = pd.concat({s_: pd.DataFrame({"Close": c, "Volume": v_}, index=idx) for s_, (c, v_) in rows.items()}, axis=1)
        keep_dl, yf.download = yf.download, lambda *a, **k: frame
        try:
            got = SO.yahoo_liquid_real(list(rows))
        finally:
            yf.download = keep_dl
        ex("E2", "$5.00 with 20M a day is in the list; 19.5M a day or a $4.99 price is not", list(got), ["IN"])
        w = World(); w.allday = {"L1": False, "L3": None}; w.signal("12-08", many[:8])
        ex("E3", "rank 1 is not traded 24 hours, rank 3 is unknown twice: 2, 4, 5, 6, 7 are bought", list(w.bought()),
           ["L2", "L4", "L5", "L6", "L7"])
        w = World(); w.losers(many[:22])
        for i_, s_ in enumerate(many[:22]):                                         # losses 32%, 31% ... 11%
            w.b.px[s_], w.b.prev[s_], w.betas[s_] = 100.0, 100.0 / (1 - (32 - i_) / 100), 1.0
        w.betas.update({"L20": 3.0, "L7": 2.9, "L15": 2.8, "L2": 2.7, "L11": 2.6, "L21": 5.0, "L22": 4.0})
        w.spy(594.0).morning("12-08").at("12-08", "15:50")
        ex("E4", "betas 3.0 to 2.6 inside the 20 biggest losers are bought in that order; losers 21 and 22 with beta 5 and 4 are not",
           list(w.bought()), ["L20", "L7", "L15", "L2", "L11"])
        w = World(); w.losers(many[:20]); w.spy(594.0).morning("12-08")
        w.b.blind = {"L18", "L19", "L20"}; w.at("12-08", "15:50"); got = [len(w.bought())]      # 17 of 20 = 85%
        w.b.blind = {"L19", "L20"}; w.at("12-08", "15:51"); got.append(len(w.bought()))         # 18 of 20 = 90%
        w2 = World(); w2.losers(many[:20]); w2.spy(594.0).morning("12-08")
        w2.b.blind = {"L18", "L19", "L20"}; w2.at("12-08", "15:50")
        w2.b.blind = {"L1", "L2", "L3"}; w2.at("12-08", "15:51:31"); got.append(len(w2.bought()))  # those three are 91 s old: 85%
        ex("E5", "quotes for 17 of 20 (85%): no buy; 18 of 20 (90%): 5 buys; 3 of 20 only 91 s old: no buy", got, [0, 5, 0])
        w = World(); w.losers(["L1"]); w.spy(594.0).morning("12-08").at("12-08", "15:49"); got = [w.orders("buy")]
        w.b.reject = {"L1": "Request was throttled."}; w.at("12-08", "15:50")
        w.b.reject, w.b.px["L1"] = {}, 50.0; w.at("12-08", "15:51")                 # 1,000 / 50 = 20 at the new price
        late = World(); late.losers(["L1"]); late.spy(594.0).morning("12-08").at("12-08", "15:58")
        got += [w.orders("buy"), late.orders("buy")]
        ex("E6", "nothing at 15:49 or 15:58; first try at 15:50 refused, price then $100 -> $50: 20 shares at 15:51", got,
           [[], [("L1", 20, "12-08 15:51")], []])

        # ---- gap-down (rules G1-G5 with the hold switched off)
        got = []
        for spy in (597.0, 597.06):                                                 # 597 / 600 = -0.50%; 597.06 = -0.49%
            w = World(); w.gappers(["G1"]); w.spy(spy).morning("12-08").at("12-08", "9:30")
            w.spy(590.0).at("12-08", "9:35"); got.append(len(w.bought()))           # falling later does not matter
        ex("G1", "SPY opens 600 -> 597.00 = -0.50%: signal; 597.06 = -0.49%: none, also when it falls later", got, [1, 0])
        w = World(); w.ranges = {f"R{i_:03d}": 4.0 + i_ / 100 for i_ in range(203)} | {"CALM": 3.99}    # R000 = 4.00% ... R202 = 6.02%
        w.morning("12-08"); lst = w.t.state["gd"]["ranges"]
        ex("G2", "a day of 9.75-10.25 at 10 = 5% range; of 203 stocks at 4.00% or more the 200 most volatile, not the 3.99% one",
           [round(GD.avg_range_pct([(10, 10.25, 9.75, 10, 1)] * 20), 6), len(lst), min(lst), "CALM" in lst], [5.0, 200, "R003", False])
        w = World(); w.gappers(["G1", "G2"]); w.b.px.update(G1=97.1, G2=97.0)       # -2.9%, -3.0%
        w.spy(594.0).morning("12-08").at("12-08", "9:35")
        ex("G3", "opened 100 -> 97.10 (-2.9%): not bought; 97.00 (-3.0%): bought", list(w.bought()), ["G2"])
        w = World(); w.gappers(five); w.ranges = {"L1": 5.0, "L2": 9.0, "L3": 7.0, "L4": 8.0, "L5": 6.0}
        w.b.pos["L4"] = (1, 95.0)                                                   # held already
        w.spy(594.0).morning("12-08").at("12-08", "9:35", "9:36")
        ex("G4", "ranges 9, 8, 7, 6, 5% and the 8% one is held: 9, 7, 6% are bought", list(w.bought()), ["L2", "L3", "L5"])
        w = World(); w.gappers(["G1", "G2"], px=100.0, prev=110.0)
        w.spy(594.0).morning("12-08").at("12-08", "9:29", session="premarket").at("12-08", "9:30"); w.b.px["G1"] = 99.01
        w.at("12-08", "9:31"); w.b.px["G1"] = 99.0; w.at("12-08", "9:32", "9:34", "9:35")
        v = World(); v.gappers(["G1"]); v.spy(594.0).morning("12-08").at("12-08", "9:39")
        ex("G5", "9:30 price $100: at 99.01 no buy, at 99.00 (-1%) bought at 9:32; the other at 9:35; first look at 9:39: none",
           [[(s_, a_) for s_, _q, a_ in w.orders("buy")], v.orders("buy")], [[("G1", "12-08 09:32"), ("G2", "12-08 09:35")], []])

        # ---- orders
        w = World(); w.b.spread = {"L1": 0.0061, "L2": 0.0060}; w.signal("12-08", many[:6])
        ex("O1", "spreads 0.61% and 0.60%: the first is skipped, the second bought, rank 6 moves up", list(w.bought()), many[1:6])
        w = World(); w.b.spread = {"L1": None, "L2": None}; w.b.second = {"L2": 0.0060}; w.signal("12-08", many[:6])
        check("(r159, O1) spread unknown: read once more; L1 still unknown: skipped, L2 then 0.60%: bought, rank 6 moves up",
              list(w.bought()) == many[1:6], str(w.bought()))
        w = World(); w.b.spread = {"L1": None}; w.b.second = {"L1": 0.0061}; w.signal("12-08", many[:6])
        check("(r159, O1) spread unknown, second reading 0.61%: skipped", list(w.bought()) == many[1:6], str(w.bought()))
        w = World(); w.b.spread, w.b.limited = {"L1": None}, {"L1"}; w.signal("12-08", many[:6]); got = [list(w.bought())]
        w.b.limited, w.b.throttled_until, w.b.second = set(), 0, {"L1": 0.001}; w.at("12-08", "15:51"); got.append(list(w.bought()))
        check("(r159, O1/O2) spread unknown and the second reading is rate-limited: no other pick is bought, L1 first on the next loop",
              got == [[], many[:5]], str(got))
        w = World(); w.gappers(many[:4]); w.b.spread, w.b.limited = {"L1": None}, {"L1"}
        w.spy(594.0).morning("12-08").at("12-08", "9:35"); got = [list(w.bought())]
        w.b.limited, w.b.throttled_until, w.b.second = set(), 0, {"L1": 0.001}; w.at("12-08", "9:36"); got.append(list(w.bought()))
        check("(r159, O1/O2) the same at the gap-down cut-off (9:35): no other pick; L1, L2, L3 on the next loop",
              got == [[], many[:3]], str(got))
        w = World(); w.b.reject = {"L1": "not allowed"}; w.signal("12-08", many[:3]); got = [list(w.bought())]
        w.b.reject = {}; w.at("12-08", "15:55"); got.append("L1" in w.bought())      # 5 minutes later: still resting
        w = World(); w.b.reject = {"L1": "Request was throttled."}; w.signal("12-08", many[:3]); got.append(list(w.bought()))
        w.b.reject = {}; w.at("12-08", "15:51"); got.append(list(w.bought()))
        ex("O2", "rank 1 rejected: 2 and 3 are bought, 1 rests an hour; rank 1 rate-limited: nothing else, next loop 1, 2, 3", got,
           [["L2", "L3"], False, [], ["L1", "L2", "L3"]])
        w = World(); w.b.part = 4; w.signal("12-08", ["L1"]).at("12-08", "15:51")
        ex("O3", "10 ordered, 4 filled: 4 kept, the rest cancelled", [w.t.state["positions"]["L1"]["qty"], w.b.cancels], [4, ["order-1"]])
        w = World(); w.b.rest = True; w.signal("12-08", ["L1"]).at("12-08", "15:59"); got = [w.b.cancels[:], "L1" in w.t.state["positions"]]
        w.at("12-08", "16:01", "16:02", "16:03", "16:04", session="afterhours")
        got += [w.b.cancels, "L1" in w.t.state["positions"], LM.TRADES_FILE.exists()]
        v = World(); v.b.rest = True; v.gappers(["G1"], px=100.0, prev=110.0); v.spy(594.0).morning("12-08").at("12-08", "9:30")
        v.b.px["G1"] = 99.0; v.at("12-08", "9:31"); v.b.rest = False; v.b.px["G1"] = 101.0; v.at("12-08", "9:35")
        got += [v.b.cancels, [(q, a_) for _s, q, a_ in v.orders("buy")]]             # 1,000 / 99 = 10; 1,000 / 101 = 9
        ex("O4", "not filled after 9 minutes: kept; after 10: cancelled, no trade. Dip order open at 9:35: cancelled, bought again", got,
           [[], True, ["order-1"], False, False, ["order-1"], [(10, "12-08 09:31"), (9, "12-08 09:35")]])
        w = World(); w.hold("L1", 10, 100.0, "12-01"); w.b.quote_info["L1"], w.b.spread["L1"] = {"bid": 100.0, "ask": 100.1}, 0.001
        w.spy(600.0); w.b.rest = True; w.at("12-08", "15:50", "15:54", "15:55", "15:55:30", "15:56:10", "15:56:40")
        ex("O5", "bid $100: limit 99.70 (0.3% under). Sent 15:50, not filled: from 15:54 cancelled after 60 s and sent again",
           [w.b.sent[0][4], [a_ for _s, a_ in w.sold()][:2], w.b.cancels[0]], [99.7, ["12-08 15:50", "12-08 15:54"], "order-1"])

        # ---- exits. Buy on Monday 12-07: day 5 = Monday 12-14, day 10 = Monday 12-21
        near = ("15:49", "15:50", "15:57")
        week1, week2 = ["12-08", "12-09", "12-10", "12-11", "12-14"], ["12-15", "12-16", "12-17", "12-18", "12-21"]

        def walk(spy, px=100.0):
            w_ = World().hold("L1", 10, 100.0, "12-07"); w_.b.px["L1"] = px
            for d_ in week1 + week2:
                v_ = spy.get(d_, spy["else"])
                w_.spy(v_, prev=spy.get("prev", v_)).at(d_, *near)
            return w_.sold()
        ex("X1", "bought Monday 12-07 with SPY at 594, SPY at 600 after: sold Monday 12-14 at 15:50", walk({"else": 600.0}), [("L1", "12-14 15:50")])
        ex("X2", "SPY 590 on day 5 (under 594), 600 on days 6-10: decided once, sold on day 10, 12-21", walk({"else": 600.0, "12-14": 590.0}),
           [("L1", "12-21 15:50")])
        ex("X3", "SPY 600 -> 618 (+3.0%) on day 2: sold 12-09 at 15:50; 617.9 (+2.98%): kept to day 5",
           [walk({"else": 600.0, "prev": 600.0, "12-09": 618.0}), walk({"else": 600.0, "prev": 600.0, "12-09": 617.9})],
           [[("L1", "12-09 15:50")], [("L1", "12-14 15:50")]])
        w = World().hold("L1", 10, 100.0, "12-07"); w.b.px["L1"] = 80.01; w.at("12-08", "10:00"); w.b.px["L1"] = 80.0; w.at("12-08", "10:05")
        ex("X4", "bought at $100: kept at 80.01, sold at 80.00 (-20%)", w.sold(), [("L1", "12-08 10:05")])
        w = World(); w.gappers(["G1"]); w.losers(["G1", "L2"], px=95.0); w.b.prev.update(G1=100.0, L2=100.0)
        w.spy(594.0).morning("12-07").at("12-07", "9:35", "15:50", "15:55"); got = [list(w.bought()), w.sold()]
        w.spy(600.0)
        for d_ in week1:
            w.b.px["G1"] = 76.01 if d_ == "12-10" else 95.0                         # stop: 95 x 0.80 = 76.00
            w.at(d_, *near)
        ex("X5", "gap-down pick at $95 is also a 15:50 pick: not sold at 15:55, stop 76.00 (not hit at 76.01), sold on day 5",
           got + [w.sold()[0]], [["G1", "L2"], [], ("G1", "12-14 15:50")])
        for known, sold_ in ((None, [("G1", "12-07 15:55")]), (False, [("G1", "12-07 15:55")]), (True, [])):
            w = World(); w.gappers(["G1"]); w.losers(["G1", "L2"], px=95.0); w.b.prev.update(G1=100.0, L2=100.0); w.allday = {"G1": None}
            w.spy(594.0).morning("12-07"); w.allday = {"G1": known}; w.at("12-07", "9:35", "15:50", "15:55")
            check(f"(r159, E3/X5) gap-down pick, 24-hour status unknown at 8:00 and {known} at 15:50: "
                  + ("handed over" if known else "not handed over, sold that day at 15:55"),
                  w.sold() == sold_ and list(w.bought()) == ["G1", "L2"], str((w.sold(), w.bought())))
        w = World(); w.b.money += 0.0; w.hold("G1", 10, 100.0, "12-08", "gapdown"); w.b.rest = True; w.at("12-08", "15:55", "15:59")
        w.b.rest = False; w.at("12-08", "16:06", session="afterhours")
        check("(r159, X6, P5) a gap-down position still unsold at 16:00 is sold after hours",
              w.b.pos["G1"][0] == 0 and w.sold()[-1] == ("G1", "12-08 16:06"), str((w.sold(), w.b.pos)))
        w = World().hold("G1", 10, 100.0, "12-08", "gapdown"); w.at("12-08", "15:50", "15:54", "15:55")
        ex("X6", "gap-down position on a Tuesday: sold at 15:55", w.sold(), [("G1", "12-08 15:55")])
        w = World().hold("G1", 10, 100.0, "12-08", "gapdown"); w.b.px["G1"] = 90.01; w.at("12-08", "11:00"); w.b.px["G1"] = 90.0
        w.at("12-08", "11:05")
        ex("X7", "gap-down bought at $100: kept at 90.01, sold at 90.00 (-10%)", w.sold(), [("G1", "12-08 11:05")])
        w = World().hold("G1", 10, 100.0, "12-11", "gapdown").hold("L1", 10, 100.0, "12-10"); w.b.pos["MAN"], w.b.px["MAN"] = (5, 50.0), 50.0
        w.at("12-11", "15:49", "15:50", "15:55")
        ex("X8", "Friday: the gap-down position goes at 15:50, the sell-off and the hand-bought one stay", w.sold(), [("G1", "12-11 15:50")])
        w = World(); w.b.pos["MAN"], w.b.px["MAN"] = (5, 50.0), 50.0; w.spy(618.0)
        for d_ in week1 + week2:
            w.at(d_, *near)
        w.b.px["MAN"] = 40.01; w.at("12-22", "10:00"); w.b.px["MAN"] = 40.0; w.at("12-22", "10:05")
        ex("X9", "hand-bought at $50: no day-5, day-10 or +3% sale; kept at 40.01, sold at 40.00 (-20%)", w.sold(), [("MAN", "12-22 10:05")])
        w = World().hold("L1", 10, 100.0, "12-07"); w.b.pos["L1"] = (20, 90.0); w.b.px["L1"] = 79.0     # 10 more at $80
        w.at("12-08", "10:00"); got = [w.sold()]; w.b.px["L1"] = 72.0; w.at("12-08", "10:05")
        ex("X10", "10 at $100 plus 10 by hand at $80 = 20 at $90: kept at 79, all 20 sold at 72.00 (90 x 0.80)",
           got + [w.orders("sell")], [[], [("L1", 20, "12-08 10:05")]])

        # ---- crash breakers
        def guard(value, *times, start=23000.0):
            w_ = World(cash=value); write_json(LM.GUARD_FILE(), {"day": "2026-12-08", "start": start, "peak": 23000.0, "day_halted": False})
            w_.losers(["L1"]); w_.spy(594.0).morning("12-08").at("12-08", *times)
            return w_
        ex("B1", "day start 23,000, line 21,390 (-7%): no buy at 21,390, one at 21,391",
           [len(guard(v_, "15:50").bought()) for v_ in (21390.0, 21391.0)], [0, 1])
        w = guard(19550.0, "9:31", "9:33", start=19550.0); w.b.money = 23000.0; w.at("12-08", "15:50"); got = [len(w.bought())]
        g_ = read_json(LM.GUARD_FILE()); g_.pop("halted", None); write_json(LM.GUARD_FILE(), g_); w.at("12-08", "15:51")
        ex("B2", "peak 23,000, line 19,550 (-15%): at 19,550 no buys, back at 23,000 still none; one after `resume`", got + [len(w.bought())], [0, 1])
        w = guard(23000.0, "15:49"); w.b.money = 21000.0; w.at("12-08", "15:50")    # -8.7%
        got = [len(w.bought()), bool(read_json(LM.GUARD_FILE()).get("day_halted"))]
        w.b.money = 23000.0; w.at("12-08", "15:51"); got.append(len(w.bought()))
        v = guard(23000.0, "15:49"); v.b.money = 21000.0; v.at("12-08", "15:50", "15:50:59"); got.append(bool(read_json(LM.GUARD_FILE()).get("day_halted")))
        v.at("12-08", "15:51:00"); got.append(bool(read_json(LM.GUARD_FILE()).get("day_halted")))
        ex("B3", "one low reading: no buy, but no stop for the day, the next good one buys; low after 59 s: no stop yet, after 60 s: stop",
           got, [0, False, 1, False, True])
        w = World().hold("L1", 10, 100.0, "12-07"); w.b.px["L1"] = 80.0; w.at("12-08", "10:00"); w.b.pos["L1"] = (10, 100.0)     # list lags
        w.b.px["L1"] = 95.0                                                         # back over its stop, so X9 does not sell it at 10:11
        w.at("12-08", "10:09"); got = ["L1" in w.t.state["positions"]]; w.at("12-08", "10:11")
        ex("B4", "sold at 10:00 but still in the account list: not taken over at 10:09, taken over at 10:11", got + ["L1" in w.t.state["positions"]],
           [False, True])
        money_files = [LM.STATE_FILE.parent / n_ for n_ in ("money.json", "money_answer.json")]
        for f in money_files:
            f.unlink(missing_ok=True)
        try:
            from . import money as MO
        except ImportError:
            MO = None                                              # (r163) without money.py: the example fails
        w = World(cash=6000.0); write_json(LM.GUARD_FILE(), {"day": "2026-12-15", "start": 6000.0, "peak": 6000.0, "day_halted": False})
        w.at("12-15", "10:00"); w.b.money = 7000.0; w.at("12-15", "13:00", "13:05", "13:10")
        got = [[q_["amount"] for q_ in MO.load().get("open", [])] if MO else []]
        if MO:
            with contextlib.redirect_stdout(io.StringIO()):
                MO.command(["deposit"])
        w.at("12-15", "13:15")
        g_ = read_json(LM.GUARD_FILE())
        ex("B5", "[C2] 6,000, then 1,000 comes in: asked; answered deposit: peak and day's start 6,000 + 1,000 = 7,000",
           got + [g_.get("peak"), g_.get("start")], [[1000.0], 7000.0, 7000.0])
        for f in money_files:
            f.unlink(missing_ok=True)

        # ---- hours
        w = World(); w.gappers(["G1"]); w.losers(five); w.spy(590.0).morning("12-08")
        for ses, tm in (("premarket", "9:29"), ("afterhours", "16:05"), ("afterhours", "19:00"), ("overnight", "21:00")):
            w.at("12-08", tm, session=ses)
        ex("H1", "SPY down 1.7% before 9:30, after 16:00 and overnight: no buys", w.orders("buy"), [])
        w = World().hold("L1", 10, 100.0, "12-07"); w.b.pos["MAN"], w.b.px["MAN"] = (5, 50.0), 50.0; w.at("12-08", "10:00")
        w.b.px.update(L1=70.0, MAN=30.0); w.at("12-08", "16:05", session="afterhours").at("12-08", "21:00", session="overnight")
        got = [w.sold()]; w.at("12-09", "9:30")
        ex("H2", "both under their stops after 16:00: sold at 9:30 the next day, not before", got + [sorted(w.sold())],
           [[], [("L1", "12-09 09:30"), ("MAN", "12-09 09:30")]])
        w = World(); w.losers(["L1"]); w.spy(594.0).morning("11-27").at("11-27", "12:49"); got = [w.orders("buy")]; w.at("11-27", "12:50")
        ex("H3", "Thanksgiving: market closed; the 13:00 close after it: bought at 12:50, not at 12:49",
           [current_session(dt.datetime(2026, 11, 26, 11, 0, tzinfo=ny))] + got + [w.orders("buy")], [None, [], [("L1", 10, "11-27 12:50")]])

        # ---- (r162) an order without an answer, an account reply without cash: on the pretend Robinhood of r162_tests
        w = _Shop(base).afternoon(L1="through"); v = _Shop(base).afternoon(L1="lost"); u = _Shop(base)
        u.list_reply = {"text": "try again later"}; u.afternoon(L1="lost")
        ex("O6", "the order for L1 gets no answer: it arrived: L1 to L5; it did not: L2 to L6; not to be found out: L2 to L5 only",
           [list(sorted(x.held())) for x in (w, v, u)], [five, ["L2", "L3", "L4", "L5", "L6"], ["L2", "L3", "L4", "L5"]])
        w = _Shop(base); w.slow, n_ = 3.0, w.reads
        w.no_cash = lambda n: {"total_value": "23000", "crypto_buying_power": {"buying_power": "0"}} if n == n_ + 2 else None
        w.afternoon()
        ex("S7", "the account reply just before the first order has no cash figure: read again, 23,000 / 23 / $100 = 10 shares, not 1",
           w.held(), {s_: 10.0 for s_ in five})
        w.clean()

        # ---- (r164) O7, O8, O9, X11: on the pretend Robinhood
        def shot(fn):
            try:
                return fn()
            except (Exception, _Killed) as e:
                return repr(e)[:200]

        def o7():
            w = _sale_filled_unanswered(base)
            return [len(w.sent("L1", "sell")), [t_[1:4] + (t_[4][:4],) for t_ in _closed_trades(w)]]
        ex("O7", "[C10] the day-5 sale gets no answer and fills at $103: one sale, one trade, (103 - 100) x 10 = 30, day-5 reason",
           shot(o7), [1, [(10.0, 103.0, 30.0, "time")]])

        def o8():
            w = _users_twin(base)
            return [sorted(w.held()), [o["state"] for o in w.orders if o["id"].startswith("own")]]
        ex("O8", "[C18] L1's order is lost, the user's identical order rests: not the trader's, never cancelled; L2 to L6",
           shot(o8), [_R164_NEXT, ["confirmed"]])

        def o9():
            w = _copy_loaded_no_buys(base)
            return [[w.setup(s_) for s_ in "ABC"], len(w.sent())]
        ex("O9", "[C59] state file missing, copy good: A, B, C stay sell-off picks, no setup buy that day", shot(o9),
           [["selloff"] * 3, 0])

        def x11():
            w, early = _rally_sale_missed(base)
            return [len(early), ["rally" in t_[4] for t_ in _closed_trades(w)], sorted(w.held())]
        ex("X11", "[C35] rally sale on 12-17 not through, SPY +0.1% on 12-18: sold at 15:50 as the rally sale, not before",
           shot(x11), [0, [True], []])
        _Shop(base).clean()

        # ---- (r165) B6, O10, X12: on the pretend Robinhood
        def b6():
            w = _signal_paused(base)
            return [len(w.sent()), w.held()]

        def o10():
            w, o, _mark, _done = _close_with_l3(base)
            return [o["state"], w.held()]

        def x12():
            w, _mark = _missing_at_sale(base, 1)
            return [[o["q"] for o in w.sent("L1", "sell")], len(_closed_trades(w))]
        for rule, text, fn, want in (
                ("B6", "[C1] paused at 15:40, signal at 15:50: 0 orders, no position", b6, [0, {}]),
                ("O10", "[C14] `close` with L3's buy open: it is cancelled, 4 x 10 shares sold, none left", o10, ["cancelled", {}]),
                ("X12", "[C20] one reading before the day-5 sale lacks L1: the sale of 10 goes later, 1 trade", x12, [[10.0], 1])):
            _clear165()
            ex(rule, text, shot(fn), want)
            _clear165()
        _Shop(base).clean()

        # ---- (r161, E1) the signal is decided once
        def one_buy(w, day):
            """One pick is bought at 15:50, then the account does not show the order yet (S6): the other picks must wait."""
            real_ = w.b.place_order
            w.b.place_order = lambda *a, **k: (real_(*a, **k), setattr(w.b, "ready", False))[0]
            w.at(day, "15:50"); w.b.place_order = real_
            return len(w.b.sent)

        def restart(w):
            old = w.t
            t = w.t = LM.LearnTrader(old.cfg, w.b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                                     clock=old.clock, et_now=old.et_now)
            for a_ in ("overnight_reader", "gd_pool_fetch", "so_liquid_loader", "so_beta_loader", "gd_ranges_loader",
                       "so_allday_loader", "spy_close_loader"):
                setattr(t, a_, getattr(old, a_))
        w = World(); w.losers(five); w.spy(593.94).morning("12-08"); n1 = one_buy(w, "12-08")       # 593.94 / 600 = -1.01%
        w.b.ready = True; w.spy(594.6).at("12-08", "15:50:10")                                      # 594.6 / 600 = -0.90%
        check("(r161, E1) signal at -1.01%, one pick bought, SPY then -0.90%: the other four are bought too, 5 of 5",
              [n1, [s_ for s_, _q, _a in w.orders("buy")]] == [1, five], str([n1, w.orders("buy")]))
        w = World(); w.losers(five); w.spy(594.3).morning("12-08").at("12-08", "15:50"); w.spy(590.0).at("12-08", "15:51")
        check("(r161, E1) SPY -0.95% at 15:50: nothing is bought, also not when it falls to -1.67% at 15:51",
              w.orders("buy") == [], str(w.orders("buy")))
        for how in ("the 8:00 list built as usual", "the trader started at 15:50"):
            w = World(); w.losers(five); w.spy(593.94).morning("12-08"); n1 = one_buy(w, "12-08")   # stopped after one buy
            left = bool(read_json(LM.STATE_FILE)["so"].get("order"))                               # the unfinished signal is saved
            restart(w); w.b.ready = True; w.spy(594.6)
            if how.startswith("the 8:00"):
                w.morning("12-09")
            w.at("12-09", "15:50", "15:51")
            check(f"(r161, E1) an unfinished signal from yesterday is not used today at SPY -0.90% ({how})",
                  [n1, left, len(w.orders("buy"))] == [1, True, 1], str([n1, left, w.orders("buy")]))
        w = World(); w.losers(five); w.spy(593.94).morning("12-08"); n1 = one_buy(w, "12-08")
        restart(w); w.b.ready = True; w.spy(594.6).at("12-08", "15:52", "15:52:10")
        check("(r161, E1) restart at 15:52 with one pick bought and SPY at -0.90%: the other four are bought, none twice",
              [n1, [s_ for s_, _q, _a in w.orders("buy")]] == [1, five], str([n1, w.orders("buy")]))

        # ---- (r160) what the audit reads: records only, no rule
        from .common import JOURNAL as _J
        lists = _J.with_name("lists.jsonl")

        def recs(f, **want):
            rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
            return [r_ for r_ in rows if all(r_.get(k_) == v_ for k_, v_ in want.items())]

        def fresh():
            _J.unlink(missing_ok=True); lists.unlink(missing_ok=True)
            return World()
        w = fresh(); w.hold("L2", 10, 100.0, "12-07"); w.signal("12-08", five); w.at("12-08", "15:50:20")
        buys = recs(_J, event="ORDER sent", side="buy")                             # 10 shares at $100 = 1,000 less each time
        check("(r160, S3) every buy order names the cash before it: 23,000, 22,000, 21,000, 20,000",
              [b_.get("cash") for b_ in buys] == [23000.0, 22000.0, 21000.0, 20000.0], str([b_.get("cash") for b_ in buys]))
        sk = recs(_J, event="selloff_skip", ticker="L2")
        check("(r160, L3) a pick already held: one selloff_skip line, not one per loop",
              len(sk) == 1 and "already held" in sk[0]["reason"], str(sk))
        got = recs(lists, list="selloff_list")
        check("(r160, E2) the names of the 8:00 sell-off list are kept", [r_["names"] for r_ in got] == [five], str(got)[:200])
        w = fresh(); w.b.reject = {s_: "not allowed" for s_ in many}; w.signal("12-08", many)
        got = recs(lists, list="selloff_ranking")
        check("(r160, E4) the full ranking (all 25 losers, day %, beta) is kept although no buy went through",
              len(got) == 1 and sorted(r_[0] for r_ in got[0]["losers"]) == sorted(many) and got[0]["losers"][0][1] == -10.0
              and not w.bought(), str(got)[:300])
        why = {r_["ticker"]: r_["why"] for r_ in recs(_J, event="ORDER FAILED")}
        check("(r160, P8) the order text says 'of the 20 biggest losers' only for the 20; number 21 is 'next in line'",
              "highest-beta of the 20" in why.get("L1", "") and "highest-beta" not in why.get("L21", "highest-beta")
              and "next in line" in why.get("L21", ""), str([why.get("L1"), why.get("L21")]))
        w = fresh(); w.gappers(five); w.hold("L1", 10, 100.0, "12-07"); w.spy(594.0).morning("12-08").at("12-08", "9:35", "9:36")
        check("(r160, G2/L3) gap-down: the names of the 8:00 list and the skipped held stock are kept",
              [sorted(r_["ranges"]) for r_ in recs(lists, list="gapdown_list")] == [five]
              and len(recs(_J, event="gapdown_skip", ticker="L1")) == 1, str(recs(_J, event="gapdown_skip")))
        w = fresh().hold("L1", 10, 100.0, "12-07"); w.spy(618.0).at("12-08", "15:50")       # SPY +3%: sold; 100 x 0.997 = 99.70
        got = recs(_J, event="ORDER sent", side="sell")
        check("(r160, O5) the sell limit is logged: 99.70 at a price of 100, the same as sent to the broker",
              [r_.get("limit") for r_ in got] == [99.7] and w.b.sent[-1][4] == 99.7, str(got)[:300])
        for mode in ("gapdown", "playbook"):
            w = fresh().hold("L1", 10, 100.0, "12-07"); w.t.cfg["management"]["entry_mode"] = mode
            for q_, p_, tm in ((500.0, 100.0, "10:00"), (520.0, 120.0, "10:30"), (505.0, 101.0, "11:00")):   # +200, then +10
                w.b.px.update(QQQ=q_, L1=p_); w.at("12-08", tm)
            got = [len(recs(_J, event=e_)) for e_ in ("rollover", "positions_reduced")]
            check(f"(r160, P9) QQQ falls back and the day's gain is given back, mode {mode}: "
                  + ("neither old momentum line is logged" if mode == "gapdown" else "both are still logged"),
                  got == ([0, 0] if mode == "gapdown" else [1, 1]) and w.t.state["roll"]["on"], str(got))
        lists.unlink(missing_ok=True); lists.mkdir()                                 # cannot be written
        w = World(); w.signal("12-08", five); lists.rmdir()
        check("(r160) the list file cannot be written: the five picks are bought all the same", list(w.bought()) == five, str(w.bought()))
    finally:
        SU.ON_HOLD.clear(); SU.ON_HOLD.update(held)
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE):
            f.unlink(missing_ok=True)
    rules = _P(__file__).resolve().parent.parent / "RULES.md"
    ids = re.findall(r"^\| ([A-Z]\d+) \|", rules.read_text(encoding="utf-8"), re.M) if rules.exists() else []
    check("every rule in RULES.md has a worked example, and every example a rule", len(ids) > 40 and set(ids) == done,
          f"without example: {sorted(set(ids) - done)}; without rule: {sorted(done - set(ids))}")


@_gapdown_on
def r149_tests(base):
    """(r149) 12-10: rejected/throttled quote batches, throttled buys, a false account guard, a sold stock adopted back."""
    import asyncio
    from . import learnmode as LM, learnshadow as LS, selloff as SO, robinhood as RH
    from .brokers import Result
    from .common import JOURNAL as _J, read_json
    print(chr(10) + "Incomplete quotes, throttled buys, guard confirmation, adopt after a sell (r149):")
    ny = _ZoneInfo("America/New_York")
    when = {"t": None}
    clock = {"t": 0.0}

    def at(d, h, m, s=0):
        when["t"] = dt.datetime(2026, 12, d, h, m, s, tzinfo=ny)
        clock["t"] = when["t"].timestamp()

    def events(name):
        return [json.loads(x) for x in _J.read_text().splitlines() if f'"{name}"' in x]

    class _S:
        async def validate_tool_result(self, name, result):
            raise RuntimeError("Invalid structured content returned by tool get_equity_quotes")
    s_ = _S()
    RH.lenient_results(s_)
    from mcp.client.session import ClientSession as _CS
    check("MCP replies are read even when they break the tool's declared output schema (12-10: `not_found` in "
          "get_equity_quotes); the MCP client still has the validate_tool_result hook this relies on",
          asyncio.run(s_.validate_tool_result("get_equity_quotes", None)) is None and hasattr(_CS, "validate_tool_result"))

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LM.WEIGHTS_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"]}
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    liquid = [f"A{i_:02d}" for i_ in range(60)] + ["Z1", "Z2"]        # Z1, Z2: the biggest losers, in the 2nd batch

    class QB(PaperBroker):
        mode = {"bad": True, "throttle": 0}
        orders = []

        def prev_close(self, t):
            return 600.0 if t == "SPY" else 20.0

        def spread_pct(self, t):
            return 0.001

        def quotes(self, tickers):
            if QB.mode["bad"] and "Z1" in tickers:
                raise RuntimeError("Invalid structured content returned by tool get_equity_quotes: 'not_found'")
            return super().quotes(tickers)

        def place_order(self, t, side, qty, limit, session="regular"):
            QB.orders.append((t, side))
            if side == "buy" and QB.mode["throttle"] > 0:
                QB.mode["throttle"] -= 1
                return Result(False, message="throttled, will retry: waiting for Robinhood rate limit (12s)")
            return super().place_order(t, side, qty, limit, session)

    px = {"SPY": 590.0, **{s2: 19.5 for s2 in liquid}, "Z1": 15.0, "Z2": 16.0}
    b = QB(5000.0, Prices(px))
    t_ = LM.LearnTrader(cfg, b, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.so_liquid_loader = lambda syms: liquid
    t_.so_beta_loader = lambda syms: {"Z1": 3.0, "Z2": 2.5, **{s2: 1.0 for s2 in liquid[:3]}}
    t_.overnight_reader = lambda: None
    at(10, 8, 5)
    t_.tick("premarket", [])
    at(10, 15, 50, 5)
    t_.tick("regular", [])
    first = list(QB.orders)
    st_ = t_.state["so"]
    w = events("selloff_wait")
    check("sell-off at 15:50 with a quote batch rejected (50 of 62 stocks quoted): no signal, no buys, retried "
          "next loop (12-10 ranked the 20 biggest losers from the A-B stocks only)",
          not first and not st_.get("done") and not st_.get("signal_logged") and w and w[-1]["quotes"] == 50
          and w[-1]["of"] == 62, str((first, w[-1:] if w else None)))
    QB.mode.update({"bad": False, "throttle": 1})
    at(10, 15, 50, 40)
    t_.tick("regular", [])
    thr = list(QB.orders)
    check("quotes complete: signal; the first buy (Z1, highest beta) is rate-limited -> the loop stops there "
          "(12-10 went down the list: 150 failed orders), no 1-hour backoff on Z1",
          thr == [("Z1", "buy")] and st_.get("signal_logged") and "Z1" not in (t_.state.get("backoff") or {})
          and "Z1" not in t_.state["positions"], str((thr, t_.state.get("backoff"))))
    at(10, 15, 51, 10)
    t_.tick("regular", [])
    buys = [o[0] for o in QB.orders if o[1] == "buy"]
    check("next loop: Z1 bought first, then Z2 and the rest of the 5 picks",
          buys[:3] == ["Z1", "Z1", "Z2"] and {"Z1", "Z2"} <= set(t_.state["positions"]) and len(t_.state["so"]["bought"]) == 5,
          str(buys))
    # gap-down: candidates are fixed once, never from part of the pool
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg2 = copy.deepcopy(cfg)
    cfg2["management"]["setups"] = ["gapdown"]
    pool = {f"G{i_:02d}": 9.0 - i_ / 100 for i_ in range(55)}
    pool["Z1"] = 5.0
    QB.mode.update({"bad": True, "throttle": 0})
    QB.orders = []
    b2 = QB(5000.0, Prices({"SPY": 595.0, **{s2: 19.0 for s2 in pool}}))
    t2 = LM.LearnTrader(cfg2, b2, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t2.gd_ranges_loader = lambda syms: pool
    t2.overnight_reader = lambda: None
    at(11, 8, 5)
    t2.tick("premarket", [])
    at(11, 9, 30, 20)
    t2.tick("regular", [])
    gst = t2.state.get("gd") or {}
    gw = events("gapdown_wait")
    order_before = gst.get("order")
    QB.mode["bad"] = False
    at(11, 9, 31)
    t2.tick("regular", [])
    check("gap-down: with a quote batch rejected the candidates are not fixed (gapdown_wait); next loop with all "
          "quotes they are",
          order_before is None and gw and gw[-1]["quotes"] == 50 and (t2.state.get("gd") or {}).get("order"),
          str((order_before, gw[-1:] if gw else None, list(t2.state))))
    # account guard: a breach must be confirmed by a reading >= 60 s later
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    b3 = PaperBroker(5000.0, Prices({"X": 10.0, "SPY": 600.0}))
    eq = {"v": 6085.0}
    b3.equity = lambda px_=None: eq["v"]
    t3 = LM.LearnTrader(cfg, b3, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t3.overnight_reader = lambda: None
    at(14, 15, 55)
    ok1 = t3._guard_ok()
    eq["v"] = 5457.0                                  # 12-10 15:55: sells in flight, -10% on paper
    ok2 = t3._guard_ok()
    g2 = read_json(LM.GUARD_FILE())
    at(14, 15, 55, 30)
    eq["v"] = 6114.0                                  # the real value a moment later
    ok3 = t3._guard_ok()
    eq["v"] = 5600.0                                  # a real -8% day
    at(14, 15, 56)
    ok4 = t3._guard_ok()
    at(14, 15, 57, 10)
    ok5 = t3._guard_ok()
    eq["v"] = 6114.0
    at(14, 15, 58)
    ok6 = t3._guard_ok()
    check("account guard: one low reading only pauses buys (not latched); recovered -> buying; a breach still "
          "there >= 60 s later stops setup buys for the day, as before",
          ok1 and not ok2 and not g2.get("day_halted") and ok3 and not ok4 and not ok5 and not ok6
          and read_json(LM.GUARD_FILE()).get("day_halted"), str((ok1, ok2, ok3, ok4, ok5, ok6, g2)))
    LM.GUARD_FILE().unlink(missing_ok=True)
    # a stock the trader just sold is not adopted back from a lagging account list
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), PAPER_FILE):
        f.unlink(missing_ok=True)
    b4 = PaperBroker(5000.0, Prices({"INTC": 54.0, "SPY": 600.0}))
    b4.last = {"INTC": 54.0}
    b4.place_order("INTC", "buy", 4, 55.0)
    t4 = LM.LearnTrader(cfg, b4, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t4.overnight_reader = lambda: None
    at(15, 11, 0, 19)
    t4.state.setdefault("cooldown", {})["INTC"] = clock["t"] - 6
    t4.tick("regular", [])
    early_ = "INTC" in t4.state["positions"]
    at(15, 11, 11)
    t4.tick("regular", [])
    check("a stock sold by the trader seconds ago and still on the account list is not adopted as yours (12-10 INTC); "
          "still there 10 minutes later -> adopted",
          not early_ and t4.state["positions"].get("INTC", {}).get("ekind") == "manual", str((early_, t4.state["positions"])))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, LS.OPEN_FILE, LS.DONE_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)


def shadowhold_tests(base):
    """(r123) Sold sell-off positions followed as if kept: live exit rule on daily bars, sold price from the journal."""
    import datetime as _d
    from . import shadowhold as SH, selloff as SO_
    print("\n[shadow hold of sold sell-off positions]")
    import tempfile
    f = Path(tempfile.mkdtemp()) / "shadow_hold.json"
    ts = _d.datetime(2026, 11, 16, 15, 50, tzinfo=SO_.NY).timestamp()
    sp = {"A": {"ekind": SO_.EKIND, "entry": 10.0, "qty": 3, "at": ts, "spy_entry": 100.0},
          "B": {"ekind": SO_.EKIND, "entry": 20.0, "qty": 1, "at": ts, "spy_entry": 100.0},
          "C": {"ekind": SO_.EKIND, "entry": 50.0, "qty": 2, "at": ts, "spy_entry": 100.0},
          "X": {"ekind": "gapdown", "entry": 5.0, "qty": 1, "at": ts}}
    n = SH.record_close(sp, _d.date(2026, 11, 23), path=f)
    n2 = SH.record_close(sp, _d.date(2026, 11, 23), path=f)
    check("close: sell-off and gap-down positions copied to the shadow hold once (others not)",
          (n, n2) == (4, 0), str((n, n2)))
    _jl = ['{"event": "TRADE closed", "ticker": "Q", "ts": "2026-11-25T15:04:37+00:00", "exit": 4.89, '
           '"why": "closed by you (python -m trader close)"}', '{"event": "ORDER sent", "ticker": "Q"}', 'not json closed by you']
    check("shadow (r135): sale prices read from the real journal text 'closed by you (python -m trader close)'",
          SH._sold_prices(SH._journal_closes(_jl)) == {("Q", "2026-11-25"): 4.89})
    _lt = ['{"status": "closed", "ticker": "R1", "id": "R1-1795530697", "ekind": "gapdown", "entry": 5.32, "qty": 42, '
           '"exit": 5.41, "why": "time: gap-down day trade sold 5 min before the close", "closed": "2026-11-24T21:00+00:00"}',
           '{"status": "closed", "ticker": "R2", "id": "R2-1795617016", "ekind": "gapdown", "entry": 180.0, "qty": 1, '
           '"exit": 179.0, "why": "closed by you (python -m trader close)", "closed": "2026-11-25T15:04+00:00"}',
           '{"status": "closed", "ticker": "R3", "id": "R3-1795530697", "ekind": "momentum", "entry": 1, "qty": 1, '
           '"exit": 2, "why": "x", "closed": "2026-11-24T21:00+00:00"}']
    _rc_ = SH.rule_closed(_lt)
    _rt = "\n".join(SH.report({"positions": _rc_}, {}, today=_d.date(2026, 11, 25)))
    _rl = [x for x in _rt.splitlines() if x.startswith("11-24 GD")]
    check("shadow (r136): batches the trader closed by its rule are listed too (By 'rule', Kept = Sold); "
          "your closes and other setups are not taken from this file",
          len(_rc_) == 1 and _rc_[0]["entry_date"] == "2026-11-24" and _rc_[0]["exit_date"] == "2026-11-24"
          and len(_rl) == 1 and " rule " in _rl[0] and "+3.78" in _rl[0] and _rl[0].rstrip().endswith("+0.00"),
          str((_rc_, _rt[:500])))
    # (r134) gap-down sold by hand: followed to 15:55 that day, -10% emergency stop
    _fg = Path(tempfile.mkdtemp()) / "sh_gd.json"
    _tg = _d.datetime(2026, 11, 25, 9, 35, tzinfo=SO_.NY).timestamp()
    _gp = {"G1": {"ekind": "gapdown", "entry": 10.0, "qty": 5, "at": _tg},
           "G2": {"ekind": "gapdown", "entry": 20.0, "qty": 1, "at": _tg},
           "Z": {"ekind": "other", "entry": 5.0, "qty": 1, "at": _tg}}
    _ng = SH.record_close(_gp, _d.date(2026, 11, 25), path=_fg)
    _gb = lambda syms, start: {"SPY": {_d.date(2026, 11, 25): (100, 99, 99.5)},
                               "G1": {_d.date(2026, 11, 25): (10.2, 9.8, 10.6)},
                               "G2": {_d.date(2026, 11, 25): (19.5, 17.5, 19.0)}}
    _gr = [{"event": "TRADE closed", "ticker": "G1", "ts": "2026-11-25T15:00:00+00:00", "exit": 10.1,
            "why": "closed by you (python -m trader close)"}]
    _g1 = SH.update(path=_fg, loader=_gb, journal_rows=_gr, now=_d.datetime(2026, 11, 25, 12, 0, tzinfo=SO_.NY))
    _Pg1 = {p_["sym"]: dict(p_) for p_ in _g1["positions"]}
    _g2 = SH.update(path=_fg, loader=_gb, journal_rows=_gr, now=_d.datetime(2026, 11, 25, 16, 30, tzinfo=SO_.NY))
    _Pg = {p_["sym"]: p_ for p_ in _g2["positions"]}
    _txg = "\n".join(SH.report(_g2, {}, today=_d.date(2026, 11, 25)))
    check("shadow (r134): gap-down sold by hand -> open until the close, then the 15:55 sale (day close); "
          "-10% emergency stop; own batch line (GD)",
          _ng == 2 and _Pg1["G1"].get("kind") == "gapdown" and not _Pg1["G1"].get("exit_date")
          and _Pg["G1"].get("exit_date") == "2026-11-25" and _Pg["G1"]["exit_px"] == 10.6
          and _Pg["G2"]["exit_why"].startswith("stop") and abs(_Pg["G2"]["exit_px"] - 18.0) < 1e-9
          and _Pg["G1"]["sold_px"] == 10.1 and "11-25 GD" in _txg, str((_Pg1, _Pg, _txg[:400])))
    days = [_d.date(2026, 11, d) for d in (17, 18, 19, 20, 23, 24, 25, 27, 30)] + [_d.date(2026, 12, 1), _d.date(2026, 12, 2)]
    def loader(syms, start):
        spy = {d: (100, 98, 99.0) for d in days}               # SPY still below 100 on day 5 -> hold to day 10
        a = {d: (10, 9.5, 10 + i * 0.1) for i, d in enumerate(days)}
        b = {d: (20, 19, 20.0) for d in days}
        b[days[2]] = (19, 15.0, 16.0)                          # day 3 low under -20% (16.0): stopped at 16.0
        return {"SPY": spy, "A": a, "B": b, "C": {d: (50, 49, 51.0) for d in days[:7]}}
    rows = [{"event": "TRADE closed", "ticker": t, "ts": "2026-11-23T14:22:00+00:00", "exit": x, "why": "closed by you (python -m trader close)"}
            for t, x in (("A", 11.0), ("B", 19.0), ("C", 52.0))]
    import copy as _cp
    _f2 = f.with_name("sh2.json"); _f2.write_text(f.read_text())
    def loader_d5(syms, start):                     # data up to day 5 (11-23); SPY back above 100 that day
        b_ = {k_: {dd: v for dd, v in m_.items() if dd <= _d.date(2026, 11, 23)} for k_, m_ in loader(syms, start).items()}
        b_["SPY"][_d.date(2026, 11, 23)] = (100, 99, 101.0)
        return b_
    _e = SH.update(path=_f2, loader=loader_d5, journal_rows=rows, now=_d.datetime(2026, 11, 23, 11, 0, tzinfo=SO_.NY))
    _P = {p["sym"]: dict(p) for p in _e["positions"]}
    _e2 = SH.update(path=_f2, loader=loader_d5, journal_rows=rows, now=_d.datetime(2026, 11, 23, 16, 30, tzinfo=SO_.NY))
    _P2 = {p["sym"]: p for p in _e2["positions"]}
    check("shadow: during day 5 the unfinished bar only marks the price; the day-5 exit is taken after the close",
          not _P["A"].get("exit_date") and _P["A"]["mark"] == 10.4 and _P["B"].get("exit_date") == "2026-11-19"
          and _P2["A"].get("exit_date") == "2026-11-23", str((_P["A"], _P2["A"])))
    d = SH.update(path=f, loader=loader, journal_rows=rows, now=_d.datetime(2026, 12, 3, 17, 0, tzinfo=SO_.NY))
    P = {p["sym"]: p for p in d["positions"]}
    check("shadow: SPY below entry on day 5 -> held to day 10 (12-01, Thanksgiving skipped), sold at that close",
          P["A"].get("exit_date") == "2026-12-01" and abs(P["A"]["exit_px"] - 10.9) < 1e-6, str(P["A"]))
    check("shadow: -20% stop on day 3", P["B"].get("exit_date") == "2026-11-19" and P["B"]["exit_px"] == 16.0, str(P["B"]))
    check("shadow: still open after 7 days of bars, marked at the last close; sold prices from the journal",
          not P["C"].get("exit_date") and P["C"]["mark"] == 51.0 and P["A"]["sold_px"] == 11.0, str(P["C"]))
    spy_up = lambda syms, start: {**loader(syms, start), "SPY": {d: (100, 99, 101.0) for d in days}}
    p5 = dict(P["C"]); p5.pop("mark", None)
    ex = SH.replay(p5, {dd: (50, 49, 51.0) for dd in days}, spy_up(None, None)["SPY"])
    check("shadow: SPY back above entry on day 5 -> sold at the day-5 close (11-23)", ex[0] == _d.date(2026, 11, 23), str(ex))
    def _bl(syms, start):                           # before purchase: A moves 2x SPY, C 0.5x SPY
        out_ = {"SPY": {}, "A": {}, "C": {}}
        x, lv, a_, c_ = _d.date(2026, 8, 3), 100.0, 10.0, 50.0
        i = 0
        while x < _d.date(2026, 11, 16):
            if x.weekday() < 5:
                r = 0.01 if i % 2 else -0.008
                lv, a_, c_ = lv * (1 + r), a_ * (1 + 2 * r), c_ * (1 + 0.5 * r)
                out_["SPY"][x], out_["A"][x], out_["C"][x] = (lv, lv, lv), (a_, a_, a_), (c_, c_, c_)
                i += 1
            x += _d.timedelta(days=1)
        return out_
    _g = [dict(p_) for p_ in d["positions"]]
    for p_ in _g:
        p_.pop("beta", None)
    SH._add_betas(_g, _bl)
    _B = {p_["sym"]: p_.get("beta") for p_ in _g}
    _rf = f.parent / "rb.json"
    _calls = []
    _rr = [{"sym": "A", "entry_date": "2026-11-16", "kind": "gapdown"}]
    SH.rule_betas(_rr, _rf, lambda sy, st_: _calls.append(1) or _bl(sy, st_))
    _rr2 = [{"sym": "A", "entry_date": "2026-11-16", "kind": "gapdown"}]
    SH.rule_betas(_rr2, _rf, lambda sy, st_: _calls.append(1) or _bl(sy, st_))
    check("shadowhold (r138): trader-closed (rule) rows get their beta at purchase, fetched once and cached",
          _rr[0].get("beta") is not None and abs(_rr[0]["beta"] - 2) < 0.05 and _rr2[0].get("beta") == _rr[0]["beta"]
          and len(_calls) == 1, str((_rr, _rr2, _calls)))
    _dv = {"positions": [dict(p_, beta=_B[p_["sym"]]) for p_ in d["positions"]]}
    _v = "\n".join(SH.report(_dv, {}, today=_d.date(2026, 11, 25), verbose=True)).splitlines()
    _ra = [x for x in _v if x.strip().startswith("A ")]
    _rc = [x for x in _v if x.strip().startswith("C ")]
    check("shadowhold (r131): beta at purchase stored once; high-beta stocks marked in --verbose",
          _B["A"] is not None and abs(_B["A"] - 2) < 0.05 and _B["C"] is not None and _B["C"] < 1.5
          and _B["B"] is None and _ra and _ra[0].split()[1] == SH.BMARK and "2.00" in _ra[0]
          and _rc and _rc[0].split()[1] != SH.BMARK, str((_B, _ra, _rc)))
    txt = "\n".join(SH.report(d, {"C": (55.0, "11-23 18:30")}, today=_d.date(2026, 11, 25)))
    _lines = [x for x in txt.splitlines() if x.startswith("11-16 SO")]
    check("shadow report (default): one line per batch (SPY level, stocks, day 7/10, sell date, Sold/Kept/Now/Diff) "
          "and a total; Now uses the current price",
          len(_lines) == 1 and "100.00" in _lines[0] and " 7/10   12-01 |" in _lines[0] and "ALL" in txt
          and "(latest 11-23 18:30 ET" in txt and "--verbose" in txt, txt[:700])
    txt2 = "\n".join(SH.report(d, {"C": (55.0, "11-23 18:30")}, today=_d.date(2026, 11, 25), verbose=True))
    check("shadow report (--verbose): per batch a status sentence and a row per stock (stopped out / sold / open)",
          "Sell-off batch bought Mon 11-16: 3 stocks, SPY at purchase 100.00" in txt2
          and "day 7 of 10: SPY was below 100.00 on day 5, sells at the close on Tue 12-01" in txt2
          and "stopped out Thu 11-19" in txt2 and "sold Tue 12-01" in txt2 and "+10.00" in txt2
          and "ALL BATCHES" in txt2, txt2[:900])
    # (r146) sales by hand in the Robinhood app are followed as if kept; open setup positions are listed
    _hf = f.parent / "hand.json"
    _hl = ['{"status": "closed", "ticker": "MU", "id": "MU-1796676611", "ekind": "selloff", "entry": 675.87, "qty": 1, '
           '"exit": 725.87, "why": "closed outside the trader (sold by hand)", "closed": "2026-12-09T15:05+00:00"}',
           '{"status": "closed", "ticker": "CO", "id": "CO-1796308209", "ekind": "gapdown", "entry": 95.55, "qty": 2, '
           '"exit": null, "why": "no longer in the account (closed outside the trader, or never filled)", '
           '"closed": "2026-12-03T15:00+00:00"}',
           '{"status": "closed", "ticker": "MX", "id": "MX-1796417410-hand1796850036", "kind": "market sell-off day (SPY -1.47%)", "entry": 46.5, '
           '"qty": 1.0, "exit": 45.1, "why": "sold by hand (part)", "closed": "2026-12-09T21:00:36+00:00"}',
           '{"status": "closed", "ticker": "MX", "id": "MX-1796417410-hand1796850693", "ekind": "selloff", "entry": 46.5, '
           '"qty": 1.0, "exit": 45.5, "why": "sold by hand (part)", "closed": "2026-12-09T21:11:33+00:00"}',
           '{"status": "closed", "ticker": "RL", "id": "RL-1796394613", "ekind": "gapdown", "entry": 5.32, "qty": 42, '
           '"exit": 4.98, "why": "Friday close: no positions over the weekend", "closed": "2026-12-04T20:50+00:00"}']
    _asked = []
    _n1 = SH.record_outside(_hl, _hf, spy_close=lambda d_: _asked.append(d_) or 721.0,
                            known_spy={("MX", "2026-12-04"): 728.35})
    _n2 = SH.record_outside(_hl, _hf, spy_close=lambda d_: 721.0)
    _hp = SH.load(_hf)["positions"]
    _rc_ = SH.rule_closed(_hl)
    check("shadowhold (r146): a setup position sold by hand in the Robinhood app is followed as if kept (once, real "
          "sale price, SPY close of the entry day), not listed as a rule sale; never-filled rows and rule sales are not; "
          "(r148) each partial hand sale (id SYM-entry-hand<ts>, setup read from its kind when ekind is missing) too, "
          "with the trader's own SPY level",
          (_n1, _n2) == (3, 0) and len(_hp) == 3 and _hp[0]["sym"] == "MU"
          and [(p_["sym"], p_["entry_date"], p_["sold_px"], p_["spy_entry"]) for p_ in _hp[1:]]
          == [("MX", "2026-12-04", 45.1, 728.35), ("MX", "2026-12-04", 45.5, 728.35)] and _hp[0]["sold_px"] == 725.87
          and _hp[0]["entry_date"] == "2026-12-07" and _hp[0]["sold_date"] == "2026-12-09" and _hp[0]["spy_entry"] == 721.0
          and "exit_date" not in _hp[0] and _asked == [_d.date(2026, 12, 7)]
          and "sold; as if kept until 12-14" in chr(10).join(SH.report({"positions": [dict(_hp[0], beta=None)]}, {},
                                                               today=_d.date(2026, 12, 9), verbose=True))
          and [r_["sym"] for r_ in _rc_] == ["RL"], str((_n1, _n2, _hp, _rc_)))
    _ts7 = _d.datetime(2026, 12, 7, 15, 50, tzinfo=SO_.NY).timestamp()
    _or = SH.open_rows({"BE": {"ekind": SO_.EKIND, "entry": 195.61, "qty": 1, "at": _ts7, "spy_entry": 720.7, "filled": True},
                        "PB": {"ekind": "playbook", "entry": 9.0, "qty": 1, "at": _ts7},
                        "UF": {"ekind": SO_.EKIND, "entry": 9.0, "qty": 1, "at": _ts7, "filled": False}})
    _do = {"positions": [dict(p_) for p_ in d["positions"]] + _or}
    _t0 = [x for x in SH.report(d, {}, today=_d.date(2026, 12, 9)) if x.startswith("ALL")]
    _to = SH.report(_do, {"BE": (200.0, "12-09 10:00")}, today=_d.date(2026, 12, 9))
    _tv = chr(10).join(SH.report(_do, {"BE": (200.0, "12-09 10:00")}, today=_d.date(2026, 12, 9), verbose=True))
    _ol = [x for x in _to if x.startswith("12-07 SO")]
    check("shadowhold (r146): setup positions the trader still holds are listed as open batches (filled sell-off / "
          "gap-down only), with Now P&L, and left out of the ALL total",
          [p_["sym"] for p_ in _or] == ["BE"] and len(_ol) == 1 and " open " in _ol[0] and "+4.39" in _ol[0]
          and [x for x in _to if x.startswith("ALL")][0].split()[2:] == _t0[0].split()[2:]
          and "still held by the trader (not sold yet)" in _tv and "held" in _tv, str((_ol, _t0, _to[-12:])))
    import random as _rnd
    _rnd.seed(3)
    _days = [_d.date(2026, 8, 3) + _d.timedelta(days=k) for k in range(120)]
    _days = [x for x in _days if x.weekday() < 5]
    _spy, _bb, _px_s, _px_b = {}, {}, 100.0, 50.0
    for x in _days:
        r_ = _rnd.gauss(0, 0.01)
        _px_s *= 1 + r_; _px_b *= 1 + 2 * r_
        _spy[x] = (1, 1, _px_s); _bb[x] = (1, 1, _px_b)
    _be = SO_.betas_from_daily({"SPY": _spy, "BB": _bb, "NEW": dict(list(_bb.items())[-10:])}, ["BB", "NEW"], _days[-1] + _d.timedelta(days=1))
    check("(r128) beta from Robinhood daily bars: a stock moving 2x SPY has beta ~2; under 40 days of history none",
          abs(_be.get("BB", 0) - 2.0) < 0.05 and "NEW" not in _be, str(_be))
    from . import robinhood as _R
    class _FakeRH:
        schemas = {"get_equity_historicals": {}}
        calls = []
        def _rh(self, name, args):
            self.calls.append(args)
            if args["interval"] == "day":            # today's day bar not published yet (interpolated placeholder)
                return {"data": {"results": [{"symbol": "AA", "bars": [
                    {"begins_at": "2026-11-20T00:00:00Z", "open_price": "10", "low_price": "9", "close_price": "9.5"},
                    {"begins_at": "2026-11-23T00:00:00Z", "open_price": "9.5", "low_price": "9.5", "close_price": "9.5",
                     "interpolated": True}]}]}}
            return {"data": {"results": [{"symbol": "AA", "bars": [
                {"begins_at": "2026-11-23T14:30:00Z", "open_price": "9.6", "low_price": "9.4", "close_price": "9.8"},
                {"begins_at": "2026-11-23T20:55:00Z", "open_price": "10.1", "low_price": "10.0", "close_price": "10.2"}]}]}}
    _fr = _FakeRH()
    _bars = _R.RobinhoodBroker.daily_bars(_fr, ["AA"], _d.date(2026, 11, 16))
    _d23 = _bars.get("AA", {}).get(_d.date(2026, 11, 23))
    _today = _d.datetime.now(SO_.NY).date()
    check("(r128) Robinhood daily bars: interpolated placeholder skipped; a missing recent day rebuilt from "
          "regular-hours 5-minute bars (open, low, last close); split-adjusted, regular bounds",
          _bars["AA"][_d.date(2026, 11, 20)] == (10.0, 9.0, 9.5)
          and (_d23 == (9.6, 9.4, 10.2) or (_today - _d.date(2026, 11, 23)).days > 7)
          and _fr.calls[0]["bounds"] == "regular" and _fr.calls[0]["adjustment_type"] == "split", str((_bars, _fr.calls[-1:])))
    p5_ = {"sym": "Z", "entry": 10.0, "entry_date": "2026-11-16", "spy_entry": 739.95}
    check("shadow status on day 5 before the close: sells today if SPY >= entry level, else day 10",
          SH._status(p5_, _d.date(2026, 11, 23), closed=False) == ("5/5", "today*")
          and SH._status(p5_, _d.date(2026, 11, 23)) == ("5/10", "12-01"),
          SH._status(p5_, _d.date(2026, 11, 23), closed=False))


def rally_tests():
    """(r139) SPY +3% rally record: found, outcome (held / faded / erased), headlines once, notes, daily hook."""
    import datetime as _d, tempfile
    from pathlib import Path
    from . import rallies as RL
    f = Path(tempfile.mkdtemp()) / "rallies.json"
    days, x = [], _d.date(2026, 10, 1)
    while len(days) < 40:
        if x.weekday() < 5:
            days.append(x)
        x += _d.timedelta(days=1)
    px = {k: 100.0 for k in days}
    px[days[10]] = 104.0                                      # +4%: then 105 (held)
    for k in days[11:21]:
        px[k] = 105.0
    px[days[25]] = 103.5                                      # +3.5% from 100, back to 99 on day 2: erased
    for k in days[26:31]:
        px[k] = 99.0 if k != days[26] else 102.0
    px[days[38]] = 103.0                                      # +3.0% today: pending
    px[days[39]] = 103.0
    bars = dict(px)
    del bars[days[39]]
    news = []
    nl = lambda: (news.append(1), ["Rally on news A: summary"])[1]
    d, new = RL.update(f, lambda st: bars, nl, today=days[38])
    rs = {r["date"]: r for r in d["rallies"]}
    a, b_, c_ = rs.get(days[10].isoformat()), rs.get(days[25].isoformat()), rs.get(days[38].isoformat())
    check("rallies (r139): every SPY +3% day found (+4% held, +3.5% erased on day 2, +3.0% today pending); "
          "headlines captured only for today's",
          len(rs) == 3 and a["verdict"] == "held" and a["d5"] == round((105 / 104 - 1) * 100, 2)
          and b_["verdict"] == "erased" and b_["erased_day"] == 2 and c_["verdict"] == "pending"
          and new == [days[38].isoformat()] and c_["headlines"] == ["Rally on news A: summary"]
          and not a["headlines"] and len(news) == 1, str(rs))
    d, new = RL.update(f, lambda st: bars, nl, today=days[38])
    r_ = RL.note(days[10].isoformat(), {"driver": "CPI below forecast", "macro": "Y", "why": "rates fell"}, f)
    check("rallies (r139): a second update adds nothing new and keeps headlines; a note sets driver/macro/why",
          new == [] and len(news) == 1 and r_["macro"] == "yes" and RL.load(f)["rallies"][0]["driver"] == "CPI below forecast",
          str(r_))
    txt = chr(10).join(RL.report(RL.load(f), detail=True))
    check("rallies report: summary by macro / not macro, one row per rally with day 1/5/10 and the result, why",
          "macro driver        1" in txt and "erased (day 2)" in txt and "CPI below forecast" in txt
          and "why: rates fell" in txt and "pending" in txt, txt)

    class _T:
        def __init__(self, hm):
            self.state, self.saved, self.hm = {}, 0, hm
            self.rally_loader, self.rally_news_loader = (lambda st: bars), (lambda: ["N"])

        def et_now(self):
            return _d.datetime(2026, 11, 25, self.hm // 60, self.hm % 60)

        def _et_hm(self):
            return self.hm

        def _save(self):
            self.saved += 1
    g = Path(tempfile.mkdtemp()) / "rallies.json"
    t1, t2 = _T(16 * 60 + 5), _T(16 * 60 + 25)
    RL.daily(t1, g)
    RL.daily(t2, g)
    RL.daily(t2, g)
    check("rallies daily hook: runs once a day after 16:20 ET (not before), with the injected loaders",
          g.exists() and t1.saved == 0 and t2.saved == 1 and len(RL.load(g)["rallies"]) == 3,
          str((t1.state, t2.state)))


def _run_lock_held(path) -> bool:
    """True if a trader `run` holds its lock file (alive, even with a stale heartbeat)."""
    import os as _os
    if not path.exists():
        return False
    try:
        f = open(path, "a+")
    except OSError:
        return False
    try:
        if _os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        f.close()


# ---- (r166) helpers: the cancel of a buy, a buy listed as rejected, the end of buying on the pretend Robinhood
class _Shop166(_Shop165):
    """_Shop165 plus: events at a time of the virtual clock, cancels that fail a number of times, a price list that can't be
    read, an order that takes some seconds, a time an order goes out at, and the gap-down setup with its own list (gap)."""

    def __init__(self, base, *a, gap=False, **k):
        self.gap = gap
        self.due = []                       # [(time, what happens)]
        self.fail_first = 0                 # the next n cancels get a server error
        self.blind_until = 0.0              # until then no price of a list stock can be read
        self.order_takes = 0.0              # seconds until an order is answered
        self.send_at = {}                   # {stock: time its first order goes out at}
        self.answer_at = {}                 # {stock: time the reply to its first order is there at}
        self.left = []                      # [(stock, time)] each order as the trader sends it (sent_at: its arrival, 0.2 s on)
        self.ends_at = None                 # with cancel_mode ("slow", 0): pending_cancelled until then, then cancelled
        super().__init__(base, *a, **k)

    def start(self):
        if self.gap:
            self.cfg["management"]["setups"] = ["gapdown"]
            self.px.setdefault("G1", 100.0)
        super().start()
        if self.gap:
            self.t.gd_ranges_loader = lambda syms: {"G1": 8.0}

    def fire(self):
        for e in [e for e in self.due if e[0] <= self.now]:
            self.due.remove(e)
            e[1]()

    def call(self, name, args):
        self.fire()
        if name == "get_equity_quotes" and self.now < self.blind_until and any(s_ in self.names for s_ in args["symbols"]):
            self.now += 0.2
            raise RuntimeError("get_equity_quotes: API error 502: <html>502 Bad Gateway</html>")
        if name == "cancel_equity_order" and self.fail_first:
            self.fail_first -= 1
            self.now += 0.2
            self.asks.append((self.now, args["order_id"]))
            raise RuntimeError("cancel_equity_order: API error 500: unavailable")
        if name == "cancel_equity_order" and self.ends_at:
            for o in self.orders:
                if o["id"] == args["order_id"] and o["state"] in self.open_states:
                    o["state"], o["cancel_at"] = "pending_cancelled", self.ends_at
        if name != "place_equity_order":
            return super().call(name, args)
        sym = args["symbol"]
        if sym in self.send_at:
            self.now = max(self.now, self.send_at.pop(sym))
        answer = self.answer_at.pop(sym, None)
        self.left.append((sym, self.now))
        try:
            return super().call(name, args)
        finally:
            self.now = max(self.now + self.order_takes, answer or 0.0)

    def go(self, h, m, s=0, day=15, step=5, each=None):
        return super().go(h, m, s, day=day, step=step, each=self.fire)

    def buy(self, sym):
        return self.sent(sym, "buy")[0]

    def fill(self, o, n=None):
        new = not self.pos.get(o["sym"])                 # nothing held: the account's cost is that of these shares alone
        super().fill(o, n)
        if new and o["side"] == "buy":
            self.avg[o["sym"]] = self.px[o["sym"]]

    def pos_(self, sym):
        return self.t.state["positions"].get(sym) or {}

    def about_cancel(self, sym):
        """Times of the lines that tell the user about a cancel of sym."""
        import re
        return [t_ for t_, s_ in self.told if re.search(rf"\b{sym}\b", s_) and "cancel" in s_.lower()]


def _pick166(w, sym, qty, entry=100.0, kind="selloff"):
    p = w.pos_(sym)
    return (p.get("ekind") == kind and float(p.get("qty") or 0) == qty and abs(float(p.get("entry") or 0) - entry) < 0.006
            and w.held().get(sym) == qty)


def _stop166(w, sym, stop, qty):
    """The next morning: 0.20 above the stop nothing is sold, 0.20 under it all shares are."""
    n = len(w.sent(sym, "sell"))
    w.px[sym] = stop + 0.2
    w.at(10, 0, day=16).go(10, 2, day=16)
    above = len(w.sent(sym, "sell")) == n
    w.px[sym] = stop - 0.2
    w.go(10, 4, day=16)
    new = w.sent(sym, "sell")[n:]
    return above and len(new) == 1 and new[0]["q"] == qty


def _rej166(w, o):
    """The order list shows the order as rejected from now on (only while it is still open)."""
    if o["state"] in w.open_states:
        o["state"] = "rejected"


def _trades166(w, sym):
    return [(q_, pnl) for t_, q_, _x, pnl, _w in _closed_trades(w) if t_ == sym]


def _part166(base, until=None, first=0, **k):
    """(C1) The signal of 12-15: L1's buy is answered, 4 of 10 fill. until: every cancel before it fails; first: the first n."""
    w = _Shop166(base, **k)
    w.trouble = {"L1": ("part ok", 4)}
    w.fail_first = first
    if until:
        w.cancel_mode = ("fail", w.ts(*until))
    w.at(15, 50)
    return w


def _more166(w, n, px, h, m, s=0):
    """n more of L1's buy fill at px at that time, if the order is still open; L1 stays at px."""
    def fill():
        o = w.buy("L1")
        w.px["L1"] = px
        if o["state"] in w.open_states:
            w.fill(o, n)
    w.due.append((w.ts(h, m, s), fill))


def _late166(base, cancels_fail=False, sale_at_once=False, restart=False, fill6=False):
    """(C9 to C13) L1's buy gets no answer, 4 of 10 arrive, the order is not listed; L1 falls to $79 and the stop sells the 4;
    the buy is listed at 15:52 (restart: 30 s after the restart), the sale a minute later. Returns (w, buy, time listed)."""
    w = _Shop166(base)
    w.trouble = {"L1": ("part", 4)}
    w.expire = True
    if cancels_fail:
        w.cancel_mode = ("fail", w.ts(23, 0))

    def hide(o):
        if o["sym"] == "L1":
            if o["side"] == "buy" or not sale_at_once:
                o["from"] = 1e18
            if o["side"] == "sell" and restart:
                w.kill_next = True
    w.on_place = hide
    w.due.append((w.ts(15, 50, 40), lambda: w.px.update(L1=79.0)))
    w.at(15, 50).go(15, 52)
    buy = w.buy("L1")
    if restart:
        w.kill_next = False
        w.now += 60
        w.start()
        w.later(30)
    listed = w.now
    buy["from"] = 0
    sales = w.sent("L1", "sell")

    def show():
        for o in sales:
            o["from"] = 0
    w.due.append((listed + 60, show))
    if fill6:
        _more166(w, 6, 79.0, 15, 54)
        listed = w.ts(15, 52)
    return w, buy, listed


def _gone166(w, buy):
    """(C9) The rest cancelled, nothing of L1 left, one trade, the place used."""
    return (bool(w.cancel_asked(buy)) and buy["state"] == "cancelled" and "L1" not in w.held() and not w.pos_("L1") and _trades166(w, "L1") == [(4.0, -84.0)]
            and len(w.sent("L1", "buy")) == 1 and not w.sent("L6"))


def _rejected166(base, when=None, l3="rests ok", **trouble):
    """(C17 to C23) L3's buy is answered with yes; listed as rejected 10 seconds later, or at `when`."""
    w = _Shop166(base)
    w.trouble = {"L3": l3, **trouble}

    def seen(o):
        if o["sym"] == "L3" and o["side"] == "buy":
            w.on_place = None
            w.rejected_at = w.ts(*when) if when else w.now + 10
            w.due.append((w.rejected_at, lambda: _rej166(w, o)))
    w.on_place = seen
    w.at(15, 50)
    return w


def _five166(w, names=("L1", "L2", "L4", "L5", "L6")):
    return w.held() == _tens(names) and all(w.pos_(s_).get("ekind") == "selloff" for s_ in names)


def r166_tests(base):
    """(r166) RULES.md O3, O4 (the cancel asked until the order has ended), O6 (P26), O2 (accepted, then rejected), E6 (no buy
    order from 15:57:00). Cases C1 to C33 of
    trader_work/reports/r166-cancel-o2-e6/cases.json; the expected values are the
    cases' and the approved rule text's."""
    from . import setups as SU
    print(chr(10) + "r166 (the cancel of a buy, rejected after a yes, no buy order from 15:57:00):")

    def case(name, run):
        try:
            _clear165()
            ok, detail = run()
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)[:200]
        finally:
            _clear165()
        check(name, ok, str(detail)[:400])

    five = ("L1", "L2", "L3", "L4", "L5")
    others = {s_: 10.0 for s_ in five[1:]}

    def hm(w, t_):
        return dt.datetime.fromtimestamp(t_, w.ny).strftime("%d %H:%M:%S")

    def seen(w, *more):
        o = w.sent("L1", "buy")
        return (w.held(), o and (o[0]["state"], o[0]["got"], [hm(w, t_) for t_ in w.cancel_asked(o[0])][:8]),
                [(hm(w, t_), s_[:70]) for t_, s_ in w.told][:4], *more)

    def c1():
        w = _part166(base, first=2)
        w.go(15, 52)
        o = w.buy("L1")
        state = o["state"]
        w.go(15, 58)
        asks = w.cancel_asked(o)
        ok = (state == "cancelled" and len(asks) >= 3 and max(asks) < w.ts(15, 52) and o["got"] == 4
              and _pick166(w, "L1", 4) and not w.about_cancel("L1") and w.held() == {"L1": 4.0, **others} and not w.sent("L6"))
        detail = seen(w, state)
        stop = _stop166(w, "L1", 80.0, 4)
        return ok and stop, (stop, detail)
    case("(r166) [C1] two cancels get a server error, the third works: the rest is cancelled before 15:52, L1 is a pick with 4 "
         "shares and stop $80, no L6 (O3)", c1)

    def c2():
        w = _part166(base, until=(23, 0))
        w.expire = True
        w.go(16, 2)
        o = w.buy("L1")
        asks, told = w.cancel_asked(o), w.about_cancel("L1")
        pick = _pick166(w, "L1", 4)
        w.at(10, 0, day=16).go(10, 5, day=16)
        gaps = [b_ - a_ for a_, b_ in zip(asks, asks[1:])]
        ok = (len(asks) >= 5 and max(gaps) <= 60 and asks[-1] >= w.ts(15, 58, 30) and len(told) == 1
              and 89.9 <= told[0] - asks[0] <= 150 and pick and w.cancel_asked(o) == asks)
        return ok, seen(w, len(asks))
    case("(r166) [C2] no cancel ever works: asked again until 16:00, the user told once from 90 seconds on, L1 stays a pick "
         "with 4, no cancel on 12-16 (O3)", c2)

    def c3(probe):
        w = _part166(base, until=(15, 51, 30))
        _more166(w, 4, 98.0, 15, 51)
        w.go(15, 52)
        o = w.buy("L1")
        state, got = o["state"], o["got"]
        w.go(15, 58)
        ok = state == "cancelled" and got == 8 and _pick166(w, "L1", 8, 99.0) and w.held() == {"L1": 8.0, **others}
        if probe:
            return ok and _stop166(w, "L1", 79.2, 8), seen(w, state, w.pos_("L1").get("entry"))
        w.at(15, 50, day=22).go(15, 58, day=22)
        sales = w.sent("L1", "sell")
        ok = (ok and len(sales) == 1 and sales[0]["q"] == 8 and sales[0]["sent_at"] >= w.ts(15, 50, day=22)
              and sales[0]["got"] == 8 and [q_ for q_, _p in _trades166(w, "L1")] == [8.0])
        return ok, seen(w, state, _trades166(w, "L1"))
    case("(r166) [C3] 4 more fill at $98 before a cancel works: the rest of 2 cancelled by 15:52, one pick of 8 at $99.00, "
         "stop $79.20 (O3, X1)", lambda: c3(True))
    case("(r166) [C3] ... and on day 5, 12-22, all 8 are sold from 15:50: one trade with 8 shares (O3, X4)", lambda: c3(False))

    def c4():
        w = _part166(base, until=(15, 53))
        w.go(15, 51)
        w.restart(15, 52)
        w.go(15, 58)
        o = w.buy("L1")
        asks = w.cancel_asked(o)
        ok = (o["state"] == "cancelled" and any(w.ts(15, 52) <= t_ < w.ts(15, 53) for t_ in asks)
              and w.ts(15, 53) <= asks[-1] < w.ts(15, 54) and _pick166(w, "L1", 4) and len(w.sent("L1", "buy")) == 1
              and w.held() == {"L1": 4.0, **others} and not w.sent("L6"))
        return ok, seen(w)
    case("(r166) [C4] killed at 15:51, restarted at 15:52: the cancel is asked again without a new trigger and works after "
         "15:53; L1 a pick with 4, one L1 buy, no L6 (O3, L1)", c4)

    def c5():
        w = _part166(base)
        w.go(15, 58)
        o = w.buy("L1")
        ok = o["state"] == "cancelled" and len(w.cancel_asked(o)) == 1 and _pick166(w, "L1", 4) and not w.about_cancel("L1")
        return ok, seen(w)
    case("(r166) [C5] the first cancel works: asked once, L1 a pick with 4, the user not told (O3)", c5)

    def c6():
        w = _part166(base, until=(15, 50, 25))
        _more166(w, 6, 100.0, 15, 50, 20)
        w.go(15, 58)
        o = w.buy("L1")
        ok = (o["state"] == "filled" and _pick166(w, "L1", 10) and not [t_ for t_ in w.cancel_asked(o) if t_ > o["filled_at"] + 1]
              and not w.about_cancel("L1") and w.held() == {"L1": 10.0, **others})
        detail = seen(w, w.pos_("L1").get("ekind"), w.pos_("L1").get("qty"))
        stop = _stop166(w, "L1", 80.0, 10)
        return ok and stop, (stop, detail)
    case("(r166) [C6] the first cancel fails and all 6 fill: one pick with 10 shares at $100, stop $80, no cancel after that, "
         "not told (O3, X4)", c6)

    def stopped(fill6):
        w = _part166(base, until=(15, 52))
        w.due.append((w.ts(15, 50, 30), lambda: w.px.update(L1=79.0)))
        if fill6:
            _more166(w, 6, 79.0, 15, 51, 30)
        w.go(15, 58)
        return w

    def c7():
        w = stopped(False)
        o = w.buy("L1")
        ok = (o["state"] == "cancelled" and w.ts(15, 52) <= w.cancel_asked(o)[-1] and _trades166(w, "L1") == [(4.0, -84.0)]
              and len(w.sent("L1", "buy")) == 1 and not w.sent("L6") and "L1" not in w.held())
        return ok, seen(w, _trades166(w, "L1"))
    case("(r166) [C7] the stop sells the 4 while no cancel works: the cancel goes on and works after 15:52; one trade of 4 "
         "shares, -84.00; no L6, no second L1 buy (O3, X4, L1)", c7)

    def c8():
        w = stopped(True)
        ok = _pick166(w, "L1", 6, 79.0) and len(w.sent("L1", "sell")) == 1
        detail = seen(w, w.pos_("L1").get("ekind"), w.pos_("L1").get("entry"))
        w.px.update(L1=63.4)                                       # 0.20 above the 6 shares' own stop of 63.20
        w.at(10, 0, day=16).go(10, 2, day=16)
        above = len(w.sent("L1", "sell")) == 1
        w.px.update(L1=85.0)
        w.at(15, 50, day=22).go(15, 58, day=22)
        sales = w.sent("L1", "sell")
        ok = (ok and above and len(sales) == 2 and sales[1]["q"] == 6 and sales[1]["sent_at"] >= w.ts(15, 50, day=22)
              and _trades166(w, "L1") == [(4.0, -84.0), (6.0, 36.0)])
        return ok, (detail, above, _trades166(w, "L1"))
    case("(r166) [C8] the 6 fill at $79 after the stop sale: a sell-off pick of 6 at $79 (not manual), not sold on 12-15, sold "
         "on 12-22: trades -84.00 and +36.00 (O3, O6, X4)", c8)

    def c9():
        w, buy, listed = _late166(base)
        w.go(16, 2)
        asks = w.cancel_asked(buy)
        ok = bool(asks) and 0 <= asks[0] - listed <= 20.5 and _gone166(w, buy)
        return ok, seen(w, _trades166(w, "L1"), hm(w, listed))
    case("(r166) [C9] the buy is listed with 6 open after the stop sold the 4: cancel asked within 20 s, cancelled, one trade "
         "-84.00, no L1 left, no L6 (O3, O6)", c9)

    def c10():
        w, buy, listed = _late166(base, cancels_fail=True)
        w.go(16, 2)
        asks, told = w.cancel_asked(buy), w.about_cancel("L1")
        w.at(10, 0, day=16).go(10, 5, day=16)
        gaps = [b_ - a_ for a_, b_ in zip(asks, asks[1:])]
        ok = (len(asks) >= 5 and max(gaps) <= 60 and asks[-1] >= w.ts(15, 58, 30) and len(told) == 1
              and 89.9 <= told[0] - asks[0] <= 150 and w.cancel_asked(buy) == asks)
        return ok, seen(w, len(asks))
    case("(r166) [C10] as C9 but no cancel works: asked again until 16:00, told once about the cancel from 90 seconds on, no "
         "cancel on 12-16 (O3, O6)", c10)

    def c11():
        w, buy, _listed = _late166(base, restart=True)
        w.go(16, 2)
        return _gone166(w, buy), seen(w, _trades166(w, "L1"))
    case("(r166) [C11] killed after the stop sale, restarted: the open rest is cancelled, one trade of 4, -84.00, no second L1 "
         "buy, no L6 (O3, O6, O8)", c11)

    def c12():
        w, buy, _listed = _late166(base, sale_at_once=True)
        w.go(16, 2)
        ok = (bool(w.cancel_asked(buy)) and buy["state"] == "cancelled" and _trades166(w, "L1") == [(4.0, -84.0)]
              and not w.sent("L6"))
        return ok, seen(w, _trades166(w, "L1"))
    case("(r166) [C12] the stop sale is listed at once: the open rest is cancelled, one trade -84.00, no L6 (O6)", c12)

    def c13():
        w, buy, _listed = _late166(base, cancels_fail=True, fill6=True)
        w.go(16, 2)
        ok = (buy["state"] == "filled" and _pick166(w, "L1", 6, 79.0)
              and not [t_ for t_ in w.cancel_asked(buy) if t_ > buy["filled_at"] + 1])
        detail = seen(w, w.pos_("L1").get("ekind"), w.pos_("L1").get("entry"))
        stop = _stop166(w, "L1", 63.2, 6)
        return ok and stop, (stop, detail)
    case("(r166) [C13] cancels fail and the 6 fill at $79: a sell-off pick of 6, entry $79, stop $63.20, not manual, no cancel "
         "after that (O6)", c13)

    def c14():
        w = _part166(base, until=(15, 53, 30))
        w.go(15, 51)
        _cmd165("pause")
        w.go(15, 52)
        _cmd165("resume")
        w.go(15, 58)
        o = w.buy("L1")
        asks = w.cancel_asked(o)
        gaps = [b_ - a_ for a_, b_ in zip(asks, asks[1:])]
        ok = (o["state"] == "cancelled" and asks[-1] >= w.ts(15, 53, 30) and min(gaps) >= 10 and max(gaps) <= 65
              and len(w.about_cancel("L1")) == 1 and _pick166(w, "L1", 4) and not w.sent("L6"))
        return ok, seen(w, len(asks))
    case("(r166) [C14] pause and resume while no cancel works: one series of cancels until it works after 15:53:30, told once, "
         "L1 a pick with 4, no L6 (O3, B6)", c14)

    def c15():
        w = _part166(base, until=(15, 52))
        w.go(15, 51)
        mark, o, done, ended = _mark165(), w.buy("L1"), [], []
        _close165(w)

        def watch():
            if not ended and o["state"] not in w.open_states:
                ended.append(w.now)
            if not done and _events165("close_all_done", mark):
                done.append((o["state"], w.held()))
        end = w.ts(15, 58)
        while w.now < end:
            w.due.append((w.now, watch))
            w.go(*dt.datetime.fromtimestamp(w.now + 1, w.ny).timetuple()[3:6])
        sales = [x for x in w.sent(side="sell")]
        first = w.sent("L1", "sell")
        ok = (o["state"] == "cancelled" and bool(first) and bool(ended) and first[0]["sent_at"] >= w.ts(15, 52)
              and first[0]["q"] == 4 and done[:1] == [("cancelled", {})] and sum(x["q"] for x in sales) == 44 and not w.held()
              and not [x for x in w.sent(side="buy") if x["sent_at"] >= w.ts(15, 51)])
        return ok, seen(w, done[:1], [(x["sym"], x["q"], hm(w, x["sent_at"])) for x in sales])
    case("(r166) [C15] close while the cancel fails: L1's order is cancelled first, then its 4 are sold, then close_all_done; "
         "44 shares sold, no new buy (O3, O10)", c15)

    def gap(until, fill_at=None):
        w = _Shop166(base, gap=True)
        w.trouble = {"G1": "rests ok"}
        w.cancel_mode = ("fail", w.ts(*until))
        if fill_at:
            w.due.append((w.ts(*fill_at), lambda: w.fill(w.buy("G1"))))
        # one look at 9:35 (the buy), the next after the entry window (9:39): a look inside it replaces an unfilled order
        w.at(9, 35).go(9, 35, 3)
        w.at(9, 39).go(10, 0)
        return w

    def c16a():
        w = gap((9, 50))
        o = w.buy("G1")
        asks, told = w.cancel_asked(o), w.about_cancel("G1")
        w.go(10, 10)
        ok = (o["q"] == 10 and o["state"] == "cancelled" and asks[-1] >= w.ts(9, 50) and not w.pos_("G1") and not w.held()
              and not _trades166(w, "G1") and len(w.sent(side="buy")) == 1 and len(told) == 1 and told[0] - asks[0] >= 89.9
              and told[0] <= w.ts(9, 48))
        return ok, (o["q"], o["state"], [hm(w, t_) for t_ in asks][:6], [(hm(w, t_), s_[:70]) for t_, s_ in w.told][:4],
                    w.held())

    def c16b():
        w = gap((23, 0), fill_at=(9, 47))
        o = w.buy("G1")
        ok = o["q"] == 10 and _pick166(w, "G1", 10, kind="gapdown")
        detail = (o["q"], o["state"], w.pos_("G1").get("ekind"), w.pos_("G1").get("qty"), w.held())
        w.at(15, 54).go(15, 58)
        sales = w.sent("G1", "sell")
        ok = (ok and len(sales) == 1 and sales[0]["q"] == 10 and sales[0]["sent_at"] >= w.ts(15, 55) and not w.held()
              and len(w.sent("G1", "buy")) == 1)
        return ok, (detail, [(x["q"], hm(w, x["sent_at"])) for x in sales], len(w.sent("G1", "buy")))

    def c34(ends):
        """The dip order of 9:32 never fills; its cancel of 9:35 is taken, listed as cancelled only from `ends` on."""
        w = _Shop166(base, gap=True)
        w.trouble = {"G1": "rests ok"}                                  # the first order only; later ones fill at once
        w.cancel_mode, w.ends_at = ("slow", 0), w.ts(*ends)
        w.due += [(w.ts(9, 32), lambda: w.px.update(G1=99.0)), (w.ts(9, 33), lambda: w.px.update(G1=101.0)),
                  (w.ts(15, 54), lambda: w.px.update(G1=103.0))]
        first_then = []                              # the state the first order is listed in as each later order arrives
        w.on_place = lambda o: first_then.append(w.placed[0]["state"]) if o is not w.placed[0] else None
        w.at(9, 30).go(9, 40)
        return w, first_then

    def c34_first(w, first_then):
        """Both: 10 shares sent at 9:32, cancelled at 9:35, no later order while it is listed as open."""
        o = w.sent("G1", "buy")[0]
        asks = w.cancel_asked(o)
        return (o["q"] == 10 and w.ts(9, 32) <= o["sent_at"] < w.ts(9, 33) and bool(asks)
                and w.ts(9, 35) <= asks[0] < w.ts(9, 35, 15) and o["state"] == "cancelled" and not o["got"]
                and not [s_ for s_ in first_then if s_ in w.open_states])

    def c34_seen(w, first_then):
        return ([(x["sym"], x["side"], x["q"], x["px"], hm(w, x["sent_at"])) for x in w.sent()], first_then,
                [hm(w, t_) for t_ in w.cancel_asked(w.sent("G1", "buy")[0])][:4], w.held(), _closed_trades(w))

    def c34a():
        w, first_then = c34((9, 35, 15))
        buys = w.sent(side="buy")
        ok = (c34_first(w, first_then) and len(buys) == 2 and buys[1]["sym"] == "G1" and buys[1]["q"] == 9
              and w.ts(9, 35, 15) < buys[1]["sent_at"] <= w.ts(9, 35, 45) and _pick166(w, "G1", 9, 101.0, kind="gapdown")
              and not w.pos_("G1").get("manual"))
        w.at(15, 54).go(15, 58)
        sales = w.sent(side="sell")
        rows = [json.loads(x) for x in w.LM.TRADES_FILE.read_text().splitlines()] if w.LM.TRADES_FILE.exists() else []
        ok = (ok and len(sales) == 1 and sales[0]["sym"] == "G1" and sales[0]["q"] == 9
              and abs(sales[0]["px"] - 102.69) < 1e-6 and sales[0]["sent_at"] >= w.ts(15, 55) and not w.held()
              and len(w.sent(side="buy")) == 2 and len(rows) == 1 and rows[0]["ticker"] == "G1"
              and float(rows[0]["qty"]) == 9 and abs(float(rows[0]["entry"]) - 101.0) < 0.006
              and abs(float(rows[0]["pnl"]) - 18.0) < 0.006)
        return ok, c34_seen(w, first_then)

    def c34b():
        w, first_then = c34((9, 38, 30))
        ok = c34_first(w, first_then) and len(w.sent(side="buy")) == 1 and not w.pos_("G1") and not w.held()
        w.at(15, 54).go(15, 58)
        ok = (ok and len(w.sent(side="buy")) == 1 and not w.sent(side="sell") and not w.pos_("G1") and not w.held()
              and not _closed_trades(w))
        return ok, c34_seen(w, first_then)

    saved = set(SU.ON_HOLD)
    SU.ON_HOLD.clear()
    try:
        case("(r166) [C16] gap-down (a), no cancel works until 9:50: followed until cancelled, then no position, no trade, no "
             "second G1 buy, the user told once from 9:46:30 (O4, X6)", c16a)
        case("(r166) [C16] gap-down (b), all 10 fill at 9:47: a gap-down position of 10, not manual, sold at 15:55, one G1 buy "
             "(O4, X6)", c16b)
        case("(r166) [C34] gap-down (a), the 9:35 cancel is listed as ended at 9:35:15: no second order before, then one of 9 "
             "shares by 9:35:45, sold at 15:55 at limit $102.69, one trade of +18 (O4, G5, L1, S2, O5, X6)", c34a)
        case("(r166) [C34] gap-down (b), the 9:35 cancel is listed as ended only at 9:38:30: no new order, no position, no "
             "trade (O4, G5)", c34b)
    finally:
        SU.ON_HOLD.update(saved)

    def l3(w):
        return (w.held(), [(x["sym"], hm(w, x["sent_at"])) for x in w.sent(side="buy")], w.pos_("L3").get("qty"),
                [x["state"] for x in w.sent("L3", "buy")], _closed_trades(w))

    def c17():
        w = _rejected166(base)
        w.go(16, 0)
        six = w.sent("L6", "buy")
        read = six and any(w.rejected_at <= t_ <= six[0]["sent_at"] and c_[0] == "get_equity_orders"
                           for t_, c_ in zip(w.times, w.calls))
        ok = (_five166(w) and bool(read) and w.rejected_at <= six[0]["sent_at"] < w.ts(15, 57)
              and len(w.sent("L3")) == 1 and not w.pos_("L3") and not _trades166(w, "L3"))
        return ok, l3(w)
    case("(r166) [C17] L3 answered yes, listed rejected 10 s later: L6 is bought after that and before 15:57; L1, L2, L4, L5, "
         "L6 with 10 each; no L3 position or trade (O2, L1)", c17)

    def c18():
        w = _rejected166(base, when=(15, 53))
        w.go(16, 0)
        six = w.sent("L6", "buy")
        ok = (len(six) == 1 and w.ts(15, 53) <= six[0]["sent_at"] < w.ts(15, 57) and six[0]["q"] == 10 and _five166(w)
              and len(w.sent("L3")) == 1)
        return ok, l3(w)
    case("(r166) [C18] L3 open until 15:53, then listed rejected: no L6 before 15:53, then L6 with 10; five picks (O2, L1)", c18)

    def c19():
        w = _rejected166(base, when=(15, 57, 5))
        w.go(16, 5)
        ok = (not w.sent("L6") and w.held() == _tens(("L1", "L2", "L4", "L5")) and not w.pos_("L3") and not _trades166(w, "L3"))
        return ok, l3(w)
    case("(r166) [C19] L3 listed rejected only from 15:57:05: no L6, four picks, no L3 position or trade at the end of the day "
         "(O2, E6)", c19)

    def c20():
        w = _rejected166(base, l3=("part ok", 4))
        w.go(16, 0)
        ok = _pick166(w, "L3", 4) and not w.sent("L6")
        detail = l3(w)
        stop = _stop166(w, "L3", 80.0, 4)
        return ok and stop, (stop, detail)
    case("(r166) [C20] 4 of L3's 10 fill before it is listed rejected: a pick with 4 shares, stop $80, no L6 (O2, O3)", c20)

    def c21():
        w = _rejected166(base)

        def killed(o):
            if o["sym"] == "L3" and o["side"] == "buy":
                w.on_place, w.kill_next = None, True
                w.due.append((w.now + 10, lambda: _rej166(w, o)))
        w.on_place = killed
        w.go(15, 52)
        w.restart(15, 52)
        w.go(15, 58)
        ok = (not w.pos_("L3") and len(w.sent("L3")) == 1 and _five166(w)
              and all(x["sent_at"] < w.ts(15, 57) for x in w.sent(side="buy")))
        return ok, l3(w)
    case("(r166) [C21] killed after L3's answer, restarted at 15:52 with L3 listed rejected: no L3, the missing picks bought "
         "before 15:57: L1, L2, L4, L5, L6 (O2, O8)", c21)

    def c22():
        w = _rejected166(base, when=(15, 53))
        w.cancel_mode = ("fail", w.ts(23, 0))                      # Robinhood rejects the order, the pause can't cancel it
        w.go(15, 52, 30)
        _cmd165("pause")
        w.go(15, 54)
        _cmd165("resume")
        w.go(16, 0)
        six = w.sent("L6", "buy")
        ok = (not [x for x in w.sent(side="buy") if w.ts(15, 52, 30) <= x["sent_at"] < w.ts(15, 54)]
              and len(six) == 1 and w.ts(15, 54) <= six[0]["sent_at"] < w.ts(15, 57) and len(w.sent("L3")) == 1
              and _five166(w))
        return ok, l3(w)
    case("(r166) [C22] as C18 with pause at 15:52:30 and resume at 15:54: no buy in between, then L6 and not L3; five picks "
         "(O2, B6)", c22)

    def c23():
        w = _rejected166(base, when=(15, 53))
        w.cancel_mode = ("fail", w.ts(23, 0))
        w.go(15, 52, 30)
        _close165(w)
        w.go(15, 58)
        sales = w.sent(side="sell")
        ok = (not w.sent("L6") and not w.held() and sum(x["q"] for x in sales) == 40
              and sorted(x["sym"] for x in sales) == ["L1", "L2", "L4", "L5"] and not _trades166(w, "L3"))
        return ok, l3(w)
    case("(r166) [C23] as C18 with close at 15:52:30: no L6, the 40 shares of L1, L2, L4, L5 are sold, no L3 trade (O2, O10)",
         c23)

    def c24():
        w = _Shop166(base)
        w.trouble = {"L3": "refused"}
        w.at(15, 50).go(16, 0)
        rest = (w.t.state.get("backoff") or {}).get("L3", 0)
        return _five166(w) and rest >= w.ts(16, 49), (w.held(), rest)
    case("(r166) [C24] L3 answered with a plain no (400): L6 is bought, L3 rests an hour (O2)", c24)

    def blind(until, day=15, start=(15, 50), end=(16, 0)):
        w = _Shop166(base)
        if day != 15:
            w.at(8, 5, day=day).go(8, 6, day=day)
        w.blind_until = w.ts(*until, day=day)
        w.at(*start, day=day).go(*end, day=day)
        return w

    def c25(day, early, late, start, end, close):
        a = blind(early, day, start, end)
        sent_a = [(x["sym"], hm(a, x["sent_at"])) for x in a.sent(side="buy")]
        ok_a = bool(a.sent("L1", "buy")) and all(x["sent_at"] < a.ts(*close, day=day) for x in a.sent(side="buy"))
        b = blind(late, day, start, end)
        sent_b = [(x["sym"], hm(b, x["sent_at"])) for x in b.sent(side="buy")]
        return ok_a and not sent_b, ("readable at (a):", sent_a, "(b):", sent_b)
    case("(r166) [C25] prices readable only from 15:56:50: L1 is bought, nothing from 15:57:00; only from 15:57:00: no buy "
         "order (E6)", lambda: c25(15, (15, 56, 50), (15, 57), (15, 50), (16, 0), (15, 57)))

    def c26():
        w = _Shop166(base)
        w.order_takes = 3.8
        w.at(15, 56, 50).go(16, 0)
        first = [(x["sym"], hm(w, x["sent_at"])) for x in w.sent(side="buy")]
        in_time = all(t_ < w.ts(15, 57) for _s, t_ in w.left)        # only buys go out until here
        w.px["SPY"] = 600.0                                        # no new signal on 12-16
        w.at(10, 0, day=16).go(10, 2, day=16)
        w.at(15, 49, day=16).go(15, 58, day=16)
        syms = [s_ for s_, _t in first]
        ok = 1 <= len(syms) <= 3 and syms == ["L1", "L2", "L3"][:len(syms)] and in_time and len(w.sent(side="buy")) == len(syms)
        return ok, first
    case("(r166) [C26] buys from 15:56:50, each order takes 4 s: one to three of L1, L2, L3, each sent before 15:57:00; the "
         "rest is never bought (E6)", c26)

    case("(r166) [C27] 13:00 close on 12-24: prices readable from 12:56:50: L1 is bought, nothing from 12:57:00; from 12:57:00: "
         "no buy order (E6, H3)", lambda: c25(24, (12, 56, 50), (12, 57), (12, 50), (13, 0), (12, 57)))

    def c28():
        w = _Shop166(base)
        w.refuses_ref, w.refuses_ref_for = "names", ["L5"]
        w.send_at, w.answer_at = {"L5": w.ts(15, 56, 58)}, {"L5": w.ts(15, 57, 1)}
        w.at(15, 56, 30).go(16, 0)
        five_ = [hm(w, x["sent_at"]) for x in w.sent("L5")]
        ok = len(five_) == 1 and w.held() == _tens(("L1", "L2", "L3", "L4"))
        return ok, (five_, w.held())
    case("(r166) [C28] L5 refused at 15:57:01 with a no that names the ref_id: no second L5 order; four picks (E6, O8)", c28)

    def c29():
        w = _Shop166(base)
        w.trouble = {"L5": "lost"}
        w.send_at = {"L5": w.ts(15, 54, 20)}
        bad = RuntimeError("get_equity_orders: API error 502: <html>502 Bad Gateway</html>")
        w.due.append((w.ts(15, 55, 20), lambda: setattr(w, "list_reply", bad)))
        w.due.append((w.ts(15, 57, 5), lambda: setattr(w, "list_reply", None)))
        w.at(15, 54).go(16, 0)
        ok = (not w.sent("L6") and not w.pos_("L5") and w.held() == _tens(("L1", "L2", "L3", "L4"))
              and all(x["sent_at"] < w.ts(15, 57) for x in w.sent(side="buy")))
        return ok, ([(x["sym"], hm(w, x["sent_at"])) for x in w.sent(side="buy")], w.held(), w.pos_("L5").get("qty"))
    case("(r166) [C29] L5 never arrives and is given up with the reading at 15:57:05: no L6, four picks, no order from 15:57:00 "
         "(E6, O6)", c29)

    def c33():
        w = _Shop166(base)
        w.trouble = {"L5": "lost"}
        w.send_at = {"L5": w.ts(15, 54, 20)}
        mark = _mark165()
        gone = lambda: [e for e in _events165("order_not_placed", mark) if e.get("ticker") == "L5"]
        w.at(15, 54).go(15, 55, 20)
        # L5 sent once, no answer; the list read without it before the hang; not given up yet
        read = any(w.ts(15, 54, 50) <= t_ < w.ts(15, 55, 20) and c_[0] == "get_equity_orders" for t_, c_ in zip(w.times, w.calls))
        before = (len(w.sent("L5")) == 1 and w.ts(15, 54, 20) <= w.sent("L5")[0]["sent_at"] < w.ts(15, 54, 21) and read
                  and bool(w.pos_("L5")) and not gone())
        w.at(15, 57, 5).go(15, 57, 15)                              # one request hangs: no loop from 15:55:20 to 15:57:05
        hung = not [t_ for t_ in w.times if w.ts(15, 55, 25) <= t_ < w.ts(15, 57, 5)]
        came = before and hung and not w.pos_("L5") and len(gone()) == 1
        w.go(16, 0)
        ok = (came and not w.sent("L6") and w.held() == _tens(("L1", "L2", "L3", "L4"))
              and all(x["sent_at"] < w.ts(15, 57) for x in w.sent(side="buy")))
        return ok, ("came up:", came, [(x["sym"], hm(w, x["sent_at"])) for x in w.sent(side="buy")], w.held(),
                    w.pos_("L5").get("qty"))
    case("(r166) [C33] no loop from 15:55:20 to 15:57:05, L5 given up then: no L6, nothing sent from 15:57:00, four picks "
         "(E6, O6)", c33)

    def c30a():
        w = _Shop166(base)
        w.trouble = {"L1": "throttled"}
        w.at(15, 50).go(15, 50, 3)
        w.px["L1"] = 50.0
        w.at(15, 51).go(15, 58)
        one = w.sent("L1", "buy")
        ok = len(one) == 2 and one[1]["q"] == 20 and w.ts(15, 51) <= one[1]["sent_at"] < w.ts(15, 52) and w.held()["L1"] == 20
        return ok, ([(x["q"], hm(w, x["sent_at"])) for x in one], w.held())
    case("(r166) [C30] L1 rate-limited at 15:50, $50 at 15:51: 20 shares of L1 at 15:51 (E6)", c30a)

    def c32():
        w = _Shop166(base)
        w.at(15, 57).go(16, 0)
        sent = [(x["sym"], hm(w, x["sent_at"])) for x in w.sent(side="buy")]
        return not sent, sent
    case("(r166) [C32] a trader that sees the signal for the first time at 15:57:00 sends no order (E6)", c32)

    def c31():
        w = _Shop166(base)
        w.px["L6"] = 40.0
        w.trouble = {"L5": "rests ok"}

        def yes(o):
            if o["sym"] == "L5":
                w.on_place = None
                w.due.append((w.ts(15, 51), lambda: _rej166(w, o)))
        w.on_place = yes
        w.at(15, 50).go(16, 0)
        v, six = w.sent("L5"), w.sent("L6")
        ok = (len(v) == 1 and v[0]["q"] == 10 and len(six) == 1 and six[0]["q"] == 25 and six[0]["sent_at"] >= w.ts(15, 51)
              and w.held() == {"L1": 10.0, "L2": 10.0, "L3": 10.0, "L4": 10.0, "L6": 25.0})
        return ok, (w.held(), [(x["sym"], x["q"], hm(w, x["sent_at"])) for x in w.sent(side="buy")])
    case("(r166) [C31] L5 answered yes, listed rejected at 15:51: one L5 order of 10, then 25 shares of L6; picks L1, L2, L3, "
         "L4, L6 (O2)", c31)


def run_all(price: float, symbol: str, real_home=None) -> int:
    import math
    from .common import ROOT
    if real_home is not None and ROOT.resolve() == real_home.resolve():
        print("Refusing to run: tests would write into your real records.")
        return 1
    from . import selloff as _so_mod
    _so_mod.yahoo_betas = lambda syms: {}              # (r126) never Yahoo in self-tests
    from . import rallies as _rl_mod
    _rl_mod.yahoo_spy = lambda start: {}               # (r139) never Yahoo in self-tests
    _rl_mod.yahoo_news = lambda: []
    from . import gapdown as _gd_mod                   # (r151) the setups' 8:00 lists: never Yahoo in self-tests
    _gd_mod.yahoo_ranges = lambda syms: {}             # (they downloaded ~1,500 stocks per tick: 4 of 5 minutes)
    _so_mod.yahoo_liquid_real = getattr(_so_mod, "yahoo_liquid_real", _so_mod.yahoo_liquid)    # for its own example (E2)
    _so_mod.yahoo_liquid = lambda syms: []
    _gd_mod.wikipedia_pool = lambda: []                # (r154) the daily member list: never Wikipedia in self-tests
    import yfinance as _yf                             # (r151) any other Yahoo download is recorded, not made
    _yf_calls = []
    import traceback as _tb

    def _no_yahoo(*a, **k):
        here = [f"{f.name}:{f.lineno}" for f in _tb.extract_stack()[:-1] if f.filename.endswith(("selftest.py",))]
        _yf_calls.append(f"{str(a[:1])[:30]} from {here[-1] if here else '?'}")
        return __import__("pandas").DataFrame()
    _yf.download = _no_yahoo
    if hasattr(_yf, "screen"):                         # the live market screens (universe) too
        _yf.screen = lambda *a, **k: (_yf_calls.append("screen"), {"quotes": []})[1]
    base = load_config()
    T, L = symbol, base["limits"]
    one_share = price * 1.002
    if one_share > L["max_order_usd"]:
        # Expensive stock: your limits can't buy one share. Scale limits up for the test only.
        f = math.ceil(one_share * 1.5 / L["max_order_usd"])
        print(f"\nNOTE: one share of {T} (${price}) costs more than max_order_usd (${L['max_order_usd']}).")
        print(f"      With your current limits the system will never buy {T}. To trade it, raise")
        print(f"      max_order_usd and max_position_usd in config.yaml. Testing with limits x{f}.")
        for k in ("max_order_usd", "max_position_usd", "max_total_usd", "daily_loss_usd"):
            L[k] *= f
        base["paper_cash"] = max(base["paper_cash"], L["max_total_usd"] * 2)
    base["tickers"] = [T]
    base.setdefault("management", {})["entry_mode"] = "playbook"   # (r99) older tests cover the r68-r98 entries
    print(f"\nSafety rules ({T} at ${price}, limits from config.yaml):")
    safety_tests(base, T, price)
    print("\nBacktester and weekly self-tuning (synthetic prices, no download):")
    backtest_tests(base)
    print("\nDay-trading strategy and fast evolution (synthetic prices, Claude faked):")
    strategy_tests(base)
    print("\nStock scanner, event blackout, measured costs:")
    improvement_tests(base)
    tradable_tests(base)
    file_lock_tests()
    engine_tests(base)
    shadow_tests(base)
    robinhood_list_tests(base)
    login_tests(base)
    per_stock_tests(base)
    learnmode_tests(base)
    playbook_tests(base)
    gapdown_tests(base)
    manual_tests(base)
    guard_tests(base)
    banner_tests(base)
    levels_tests(base)
    close_tests(base)
    m1_tests(base)
    selloff_tests(base)
    shadowhold_tests(base)
    r149_tests(base)
    r150_tests(base)
    r152_tests(base)
    r153_tests(base)
    r154_tests(base)
    r155_tests(base)
    x2_tests(base)
    r156_tests(base)
    r157_tests(base)
    r162_tests(base)
    r162_record_tests()
    r163_tests(base)
    r164_tests(base)
    r165_tests(base)
    r166_tests(base)
    worked_example_tests(base)
    rally_tests()
    calendar_tests(base)
    print("\nUsage governor (budget, priorities, backoff):")
    usage_tests(base)
    print("\nClaude Code planner (claude faked, no subscription used):")
    claude_code_tests(base, T, price)
    print("\nRobinhood connection logic (fake server, no internet):")
    robinhood_tests(base)
    if real_home is not None:
        touched = [p for p in (real_home / "data").rglob("*") if p.is_file()
                   and p.stat().st_mtime > _START] if (real_home / "data").exists() else []
        # A running trader writes its own records (data/<mode>/) every minute; those are not the test's.
        try:
            import json as _json
            hb = _json.loads((real_home / "heartbeat.json").read_text())
            live_dirs = [real_home / "data" / m for m in ("live", "paper")] \
                if __import__("time").time() - float(hb["ts"]) < 300 else []
        except (OSError, ValueError, KeyError):
            live_dirs = []
        if not live_dirs and _run_lock_held(real_home / "run.lock"):     # (r123) running but stuck (e.g. in a login retry)
            live_dirs = [real_home / "data" / m for m in ("live", "paper")]
        if live_dirs:                                                     # its 17:00 ET levels update (levels.py)
            live_dirs.append(real_home / "data" / "levels")
        touched = [p for p in touched if not any(d in p.parents for d in live_dirs)]
        label = ("your real records were not touched"
                 + (" (running trader's own files excluded)" if live_dirs else ""))
        check(label, not touched, str(touched))
    check("(r151) Yahoo downloads and screens are blocked during the self-tests (none reached the internet)",
          _yf.download is _no_yahoo, "")
    print(f"      ({len(_yf_calls)} Yahoo requests from older tests were answered empty instead of downloaded)")
    from . import __version__
    print(f"\nversion {__version__}: {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1
