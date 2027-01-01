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

from .brokers import PaperBroker
from .common import PAUSE_FILE, PAPER_FILE, load_config, round_px
from .robinhood import RobinhoodBroker, SchemaError, build_args

results = []
_START = __import__("time").time()


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail and not ok else ""))


def _entries(cfg):
    """entries_text of the main program; before r169 it also took (learn, auto)."""
    import inspect
    from .__main__ import entries_text
    return entries_text(cfg, *[True] * (len(inspect.signature(entries_text).parameters) - 1))


def _friday(LM, at):
    """friday_rule as the trader's loop asks it; before r171 it took playbook=True for that."""
    import inspect
    two = "playbook" in inspect.signature(LM.friday_rule).parameters
    return LM.friday_rule(at, **({"playbook": True} if two else {}))


class Prices:
    def __init__(self, px): self.px = dict(px)
    def quotes(self, tickers): return {t: self.px[t] for t in tickers if t in self.px}


def safety_tests(base, T, PX):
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
    JOURNAL.unlink(missing_ok=True)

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

    # the price as it goes out to Robinhood (the live trader's limit is round_px of the price plus 0.2%)
    from .robinhood import ACCOUNT_FILE
    conn = FakeRobinhood([{"account_number": "5QA99887", "agentic_allowed": True}])     # the account this fake accepts
    RobinhoodBroker(base, conn=conn).place_order("GRML", "buy", 1, round_px(0.355 * 1.002))
    sent = [a_ for n_, a_ in conn.calls if n_ == "place_equity_order"]
    check("prices under $1 keep 4 decimals",
          bool(sent) and float(sent[0]["limit_price"]) == round(0.355 * 1.002, 4), str(sent))
    ACCOUNT_FILE.unlink(missing_ok=True)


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


def tradable_tests(base):
    """The universe lists."""
    cfg = copy.deepcopy(base)
    from . import universe as U
    import io as _io, contextlib as _cl
    buf = _io.StringIO()
    with _cl.redirect_stdout(buf), _cl.redirect_stderr(buf):
        with U.quiet():
            print("['MPW']: possibly delisted; no price data found")
    check("Yahoo's raw warnings never reach the screen", buf.getvalue() == "")


def engine_tests(base):
    """`start` / `restart` and the version warning."""
    from . import __main__ as M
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
    tr = b.tradability(["AAA", "BBB", "CCC"])
    check("reads Robinhood's per-session eligibility (CCC not in the overnight session)",
          tr["AAA"]["overnight"] is True and tr["CCC"]["overnight"] is False, str({k: v["overnight"] for k, v in tr.items()}))
    check("detects that orders require your manual approval", b.approvals_required() is True)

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


def playbook_tests(base):
    """(r90, r144) positions changed by hand in the account, and stock splits."""
    from . import engine as LM
    from .brokers import PaperBroker, Result
    print("\nPositions changed by hand (r90) and splits (r144):")
    cfg = copy.deepcopy(base)
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfg.setdefault("management", {})["exit_mode"] = "policy"
    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 16, 9, 0, tzinfo=ny).timestamp()}
    when = {"t": dt.datetime(2026, 11, 16, 9, 0, tzinfo=ny)}

    def reset():
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
            f.unlink(missing_ok=True)

    def at(h, m):
        when["t"] = dt.datetime(2026, 11, 16, h, m, tzinfo=ny)
        clock["t"] = when["t"].timestamp()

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
        t_ = LM.Engine(cfg, b, intraday_loader=lambda s_: (bars or {}).get(s_, []), daily_loader=lambda s_: [],
                            clock=lambda: clock["t"], et_now=lambda: when["t"])
        return t_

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
    hand = [t for t in LM.trades() if t.get("why") == "changed by Robinhood (part)"]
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
    bsp = broker({"SPL": 143.0, "SPR": 20.0, "SPY": 600.0, "QQQ": 600.0},
                 {"SPL": 143.0, "SPR": 20.0, "SPY": 600.0, "QQQ": 600.0})
    trp = trader(bsp)
    held_s = {"SPL": _Pos(1, 428.97), "SPR": _Pos(10, 2.0)}
    bsp.positions = lambda: dict(held_s)
    bsp.cash = lambda: 5000.0
    base_p = {"at": clock["t"] - 600, "kind": "x", "filled": True, "cost_confirmed": True, "last_assess": 0,
              "entry_context": {"features": {}, "levels": {}}, "policy": "patient", "pstate": {}, "ekind": "momentum"}
    trp.state["positions"]["SPL"] = {**base_p, "id": "SPL-1", "entry": 428.97, "qty": 1, "ref_px": 428.08, "bt_px": 428.08,
                                     "high": 432.92, "stop": 390.36}
    trp.state["positions"]["SPR"] = {**base_p, "id": "SPR-1", "entry": 2.0, "qty": 10, "ref_px": 2.0, "bt_px": 2.0}
    n_tr = len(LM.trades())
    held_s.update({"SPL": _Pos(3, 142.99), "SPR": _Pos(1, 20.0)})
    trp._px = {"SPL": 143.0, "SPR": 20.0}
    for sym_, p_ in trp.state["positions"].items():
        trp._sync_position(sym_, p_, held_s[sym_])
    ps_ = trp.state["positions"]
    spl, spr = ps_.get("SPL", {}), ps_.get("SPR", {})
    fc = LM.fill_cost(spl, None) or {}
    check("(r144) [N5] a 3-for-1 split (1 share at $428.97 -> 3 at $142.99) and a 1-for-10 reverse split (10 at $2 -> 1 at $20) "
          "rescale the stored prices; no shares-sold-by-hand trade",
          spl.get("qty") == 3 and abs(spl.get("entry", 0) - 142.99) < 1e-9 and abs(spl.get("ref_px", 0) - 142.69) < 0.011
          and abs(spl.get("stop", 0) - 130.12) < 0.011 and abs(fc.get("entry_vs_quote_pct", 99)) < 0.5
          and spr.get("qty") == 1 and abs(spr.get("entry", 0) - 20.0) < 1e-9 and abs(spr.get("ref_px", 0) - 20.0) < 1e-6
          and len(LM.trades()) == n_tr, str((spl, spr))[:600])
    trh.state["positions"]["MAN2"] = {"entry": 20.0, "at": clock["t"] - 600, "kind": "x", "qty": 1, "filled": True,
                                      "cost_confirmed": True, "entry_context": {"features": {}, "levels": {}},
                                      "last_assess": 0, "id": "MAN2-1", "policy": "patient", "pstate": {}}
    bm.positions = lambda: {}
    bm.last_sell_fill = lambda s_: {"time": dt.datetime.fromtimestamp(clock["t"], dt.timezone.utc).isoformat(), "price": 21.5}
    for _ in range(3):
        trh.tick("regular", [])
    closed_m2 = [t for t in LM.trades() if t.get("ticker") == "MAN2"]
    check("(r90) a position closed by hand is recorded at the real sale price (+$1.50), not $0",
          closed_m2 and abs(closed_m2[-1]["pnl"] - 1.5) < 1e-9 and "changed by Robinhood" in closed_m2[-1]["why"],
          str(closed_m2[-1:]))
    reset()


def manual_tests(base):
    """(r111, user) Shares bought by hand or transferred in: adopted, kept, -20% stop under the average cost."""
    from . import engine as LM, setups as SU
    from .brokers import Position as _Pos
    print(chr(10) + "Manual / transferred positions (r111): adopted, held, stop -20% under the average cost:")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": 0.0}
    when = {"t": None}

    def at(d, h, m):
        when["t"] = dt.datetime(2026, 11, d, h, m, tzinfo=ny)
        clock["t"] = when["t"].timestamp()

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": []}
    b = PaperBroker(5000.0, Prices({"TRF": 100.0, "SO1": 50.0, "SPY": 600.0, "QQQ": 600.0}))
    held = {"TRF": _Pos(10, 100.0)}                     # 10 shares transferred in at $100
    b.positions = lambda: dict(held)
    sold = []
    real_po = b.place_order
    b.place_order = lambda t_, side, qty, limit, session="regular": (sold.append((t_, side, qty)), real_po(t_, side, qty, limit, session))[1]
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.overnight_reader = lambda: None
    at(17, 11, 0)                                       # Tuesday
    t_.tick("regular", [])
    p_ = t_.state["positions"].get("TRF") or {}
    why_ = [str(SU.SETUPS["selloff"].exit(t_, dict(p_), px_, "regular") or "") for px_ in (80.0, 80.01)] if p_ else []
    check("[C7] a transferred position is taken over as a sell-off position with the -20% stop ($80 on $100) (X9, X4)",
          p_.get("ekind") == "selloff" and p_.get("policy") == "so_5d" and "stop" in why_[0] and not why_[1],
          str((p_, why_)))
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
    from . import engine as LM
    from .brokers import Position as _Pos
    from .common import CLOSE_FILE, write_json
    print(chr(10) + "Close all (r118):")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 18, 11, 0, tzinfo=ny).timestamp()}
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE, CLOSE_FILE):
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
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    from . import engine as LM
    print(chr(10) + "Account guards and fill cost (r114):")
    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 18, 15, 51, tzinfo=ny).timestamp()}
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": []}
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    b = PaperBroker(5000.0, Prices({"X": 10.0, "SPY": 600.0, "QQQ": 600.0}))
    eq = {"v": 5000.0}
    b.equity = lambda px_=None: eq["v"]
    b.spread_pct = lambda t_: 0.001
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    from . import engine as LM, gapdown as GD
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
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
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
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    t2 = LM.Engine(cfg, b2, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    t3 = LM.Engine(cfg, b3, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, PAPER_FILE):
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
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, PAPER_FILE):
            f.unlink(missing_ok=True)
        GB.orders.clear()
        RB.cancels.clear()
        RB.rest = {"V3": rest_n}
        px4 = {"SPY": 600.0, **{s_: 20.0 for s_ in stocks}}
        b4 = RB(5000.0, Prices(px4))
        t4 = LM.Engine(cfg, b4, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    GB.orders = []
    b5 = GB(5000.0, Prices({"SPY": 600.0, **{s_: 20.0 for s_ in stocks}}))
    t5 = LM.Engine(cfg, b5, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)


@_gapdown_on
def calendar_tests(base):
    """(r102) NYSE calendar: holidays (no trading), 13:00 early closes (close-relative rules move 3 hours earlier)."""
    from . import common as C, engine as LM, selloff as SO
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
    fr = [_friday(LM, et(*x)) for x in ((2026, 11, 25, 15, 51), (2026, 11, 24, 15, 51), (2026, 11, 27, 12, 31),
                                           (2026, 11, 27, 12, 51), (2026, 12, 24, 12, 51), (2026, 11, 20, 15, 51),
                                           (2026, 11, 26, 15, 51))]
    check("weekend rule on the last trading day before any break (Wed before Thanksgiving, Thu Dec 24), at "
          "close-relative times on early closes", fr == ["flatten", None, "no_buys", "flatten", "flatten", "flatten", None], str(fr))
    # Fridays: keep trading, still flat for the weekend
    fri = lambda h, m: dt.datetime(2026, 11, 13, h, m, tzinfo=ny)
    fr = [_friday(LM, fri(*x)) for x in ((14, 45), (15, 35), (15, 51), (17, 0), (19, 35), (19, 46))]
    check("Fridays (playbook): trading until 3:30 pm and again after hours; flat before 4 pm and before 8 pm",
          fr == [None, "no_buys", "flatten", None, "no_buys", "flatten"], str(fr))
    e = et(2026, 11, 20, 15, 51).timestamp()
    check("sell-off hold counts trading days: Fri 11-20 -> Mon 11-30 is 5 (Thanksgiving skipped)",
          SO.days_held(e, dt.date(2026, 11, 25)) == 3 and SO.days_held(e, dt.date(2026, 11, 27)) == 4
          and SO.days_held(e, dt.date(2026, 11, 30)) == 5)
    # Friday 11-27 (13:00 close): gap-down picks sold before 13:00; sell-off buys at 12:51, not at 15:51
    clock, when = {"t": 0.0}, {"t": None}

    def at(h, m):
        when["t"] = et(2026, 11, 27, h, m)
        clock["t"] = when["t"].timestamp()

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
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
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    from . import engine as LM, selloff as SO, setups as SU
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
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base)
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown"}
    cfg["management"].pop("setups", None)
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}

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
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t_.gd_ranges_loader = lambda syms: stocks
    t_.so_liquid_loader = lambda syms: liquid
    beta_asked = []
    t_.so_beta_loader = lambda syms: (beta_asked.append(list(syms)) or
                                      {"L1": 1.0, "L2": 2.5, "L3": 2.0, "L4": 0.5, "L5": 1.5, "L6": 3.0, "V1": 1.2})
    t_.overnight_reader = lambda: None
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
    tr = [json.loads(x) for x in open(LM.TRADES_FILE) if x.strip()]
    check("closed trades record their setup (ekind) for per-setup results; no Claude explanation for them (r105)",
          {x["ekind"] for x in tr} == {"gapdown", "selloff"} and len(tr) == 7
          and [x["ekind"] for x in tr if x["ticker"] == "V1"] == ["selloff"], str([(x["ticker"], x.get("ekind")) for x in tr]))
    # no signal: SPY -0.6% at 15:50 -> no buys; cash short -> skipped and logged, next pick not forced
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), PAPER_FILE):
        f.unlink(missing_ok=True)
    SB.orders = []
    b2 = SB(30.0, Prices({"SPY": 596.4, **{s_: 15.0 for s_ in liquid}}))
    t2 = LM.Engine(cfg, b2, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    tp = LM.Engine(cfg, bp, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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


def learnmode_tests(base):
    from . import engine as LM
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
    from . import engine as LM, __main__ as M
    from .common import JOURNAL
    ny = ZoneInfo("America/New_York")
    at = lambda d, h, m=0: dt.datetime(2026, 11, d, h, m, tzinfo=ny).timestamp()
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    print("\nCycles and learning-mode status:")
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
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        M.cmd_status_learning()
    out = buf.getvalue()
    check("learning-mode status: positions, size, cooldown; no strategy leftovers (plans/challenger/activity/shadow)",
          "Positions:" in out and not any(s_ in out for s_ in ("Challenger", "Activity", "Plans")),
          out[:300])
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)


def _learnmode_tests(base, LM):
    from .brokers import PaperBroker
    base = copy.deepcopy(base)
    base.setdefault("management", {})["exit_mode"] = "classic"     # these tests cover the classic exits
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    cfg = copy.deepcopy(base); cfg["sessions"] = ["regular"]
    cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
    clock = {"t": 1_000_000.0}
    mom_on = {"on": True, "closes_below_ema20": 0, "atr": 0.1}
    strong = {"features": {"inside_lvn": False},
              "levels": {"support": 19.8, "resistance": 22.0, "daily_range": 0.03, "vwap": 19.9, "price": 20.0},
              "momentum": mom_on}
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
    tr2 = LM.Engine(cfg, rj, clock=lambda: clock["t"])
    tr2._ctx = lambda s_, px=None: strong
    tr2.tick("regular", [])
    tr2._sell("CHEAP", 20.0, "t", "afterhours")
    tr2._sell("CHEAP", 20.0, "t", "afterhours")
    check("sells send whole shares as integers (1, not 1.0) and wait 5 min after a rejection",
          Rejecting.sent == [1] and isinstance(Rejecting.sent[0], int), str(Rejecting.sent))
    # a setup buy, as the sell-off sends it
    def buy(t_, sym, px):
        t_._spread = lambda s_: 0.001
        t_._px = t_.broker.quotes([sym])                  # the simulated broker fills at its last quote
        return t_._buy_now(sym, px, "regular", "selloff", "test", None, 0.006)

    def fresh(px_, broker=PaperBroker):
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
            f.unlink(missing_ok=True)
        b_ = broker(5000.0, Prices(px_))
        return b_, LM.Engine(cfg, b_, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: clock["t"])

    # r60: a rejected buy is not retried every few seconds (the RH x33 case)
    class RB(PaperBroker):
        tries = 0
        def place_order(self, t, side, qty, limit, session="regular"):
            if side == "buy":
                RB.tries += 1
                from .brokers import Result
                return Result(False, message='API error 400: {"detail":"You can only purchase 0 shares of NEW."}')
            return super().place_order(t, side, qty, limit, session)
    b_, t2 = fresh({"NEW": 10.0}, RB)
    for _ in range(5):
        clock["t"] += 6
        buy(t2, "NEW", 10.0)
    check("a rejected buy: that stock rests for an hour (one attempt, not 33)",
          RB.tries == 1 and t2.state.get("pick") is None and "NEW" in t2.state.get("backoff", {}), str(RB.tries))
    # ---- r63: buying-power shortfalls are logged and counted (no silent skips)
    from .common import JOURNAL as _J

    def n_ev(name):
        if not _J.exists():
            return 0
        return sum(1 for l_ in _J.read_text(errors="replace").splitlines() if f'"event": "{name}"' in l_)
    b_, t2 = fresh({"NEW": 10.0})
    b_.acct["cash"] = 5.0
    before = n_ev("buy_skipped_cash")
    for _ in range(3):
        clock["t"] += 60
        buy(t2, "NEW", 10.0)
    once = n_ev("buy_skipped_cash") - before
    clock["t"] += 31 * 60
    buy(t2, "NEW", 10.0)
    again = n_ev("buy_skipped_cash") - before
    check("cash short: the skipped buy is logged (once per stock per 30 min, not every loop)",
          once == 1 and again == 2 and "NEW" not in b_.positions(), f"{once},{again}")
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    PAPER_FILE.unlink(missing_ok=True)
    PAPER_FILE.unlink(missing_ok=True)                      # the low-cash test account must not carry over
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    # spread rule: a stop sells at once, however wide the quote
    class SB(PaperBroker):
        def spread_pct(self, t):
            return 0.03
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    sw = SB(5000.0, Prices({"HELD": 20.0}))
    sw.acct["positions"] = {"HELD": {"qty": 1, "avg_cost": 20.0}}
    th = LM.Engine(cfg, sw, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: clock["t"])
    th.tick("regular", [])
    held_ = "HELD" in sw.positions()
    sw.prices.px["HELD"] = 15.0
    sw.quote_info = {"HELD": {"bid": 14.78, "ask": 15.23}}
    clock["t"] += 60
    th.tick("regular", [])
    check("spread rule: a stop never waits, even on a 3% spread", held_ and "HELD" not in sw.positions())
    # untracked shares adopted; never sell what isn't held
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)
    sb = PaperBroker(500.0, Prices({"CHEAP": 20.0, "OTHER": 30.0}))
    sb.acct["positions"] = {"CHEAP": {"qty": 1.0, "avg_cost": 20.0}, "OTHER": {"qty": 1.0, "avg_cost": 30.0}}
    ts = LM.Engine(cfg, sb, clock=lambda: clock["t"])
    ts._ctx = lambda s_, px=None: strong
    ts.tick("regular", ["CHEAP", "OTHER"])
    check("shares already in the account are adopted and managed", set(ts.state["positions"]) == {"CHEAP", "OTHER"})
    sb.acct["positions"]["OTHER"]["qty"] = 0                             # you close it yourself
    sb.prices.px["OTHER"] = 40.0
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
    tl = LM.Engine(cfg, lb, clock=lambda: clock["t"])
    tl._ctx = lambda s_, px=None: strong
    buy(tl, "AFRM", 67.31)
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
    tk = LM.Engine(cfg, fk, clock=lambda: clock["t"])
    tk._ctx = lambda s_, px=None: strong
    tk.tick("regular", [])
    Flicker.hide = True
    clock["t"] += 5; tk.tick("regular", [])
    Flicker.hide = False
    clock["t"] += 5; tk.tick("regular", [])
    check("one incomplete account read doesn't drop the position", "UAL" in tk.state["positions"] and not LM.trades())
    tk.state["positions"].pop("UAL")                           # even if tracking were lost...
    refused = buy(tk, "UAL", 113.0) is False and fk.positions()["UAL"].qty == 1
    fk.acct["positions"]["UAL"]["qty"] = 0                     # the control: not held, the same buy goes out
    LM.GUARD_FILE().unlink(missing_ok=True)                    # (the account is smaller without the share)
    control = buy(tk, "UAL", 113.0)
    check("...it never buys a stock already held in the account (no doubling)", refused and control is True,
          str((refused, control)))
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
    tc = LM.Engine(c5, cb, clock=lambda: clock["t"])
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
    record(20, 0.6, 1.0)
    for f in (LM.STATE_FILE,):
        f.unlink(missing_ok=True)
    sb2 = PaperBroker(500.0, Prices({"B": 20.0}))
    sb2.acct["positions"] = {"B": {"qty": 2.0, "avg_cost": 20.0}}
    t2 = LM.Engine(cfg, sb2, clock=lambda: clock["t"])
    t2._ctx = lambda s_, px=None: strong
    t2.tick("regular", [])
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
    tp_ = LM.Engine(cfg, ss, clock=lambda: clock["t"])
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
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    fb2 = PaperBroker(500.0, Prices({"W1": 20.0, "W2": 30.0, "NEW": 10.0}))
    fb2.acct["positions"] = {"W1": {"qty": 1.0, "avg_cost": 19.0}, "W2": {"qty": 1.0, "avg_cost": 31.0}}
    when = {"t": fri(14, 45)}
    tf = LM.Engine(cfg, fb2, clock=lambda: when["t"].timestamp(), et_now=lambda: when["t"])
    tf._ctx = lambda s_, px=None: strong
    for s_, cost in (("W1", 19.0), ("W2", 31.0)):              # two gap-down positions of that day
        tf.state["positions"][s_] = {"entry": cost, "at": fri(14, 45).timestamp(), "kind": "gap-down", "ekind": "gapdown",
                                     "policy": "gapdown_close", "qty": 1, "filled": True, "cost_confirmed": True,
                                     "entry_context": {"features": {}, "levels": {}}, "last_assess": 0, "id": f"{s_}-1"}
    tf.tick("regular", ["NEW"])
    both = set(fb2.positions()) == {"W1", "W2"}
    when["t"] = fri(15, 51)
    tf.tick("regular", ["NEW"])
    check("Friday 3:51 pm: every position sold before the weekend", both and not fb2.positions(), str((both, fb2.positions())))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
        f.unlink(missing_ok=True)
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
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
    et = _entries(cfg_)
    check("(r153) started record names the setup size rule, not the momentum one ('1 share per new position')",
          "1/23 of the account per pick" in et and "rounded down" in et and "at least 1" in et
          and "share per new position" not in et, et)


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
    from . import engine as LM
    from .common import JOURNAL as _J
    print(chr(10) + "Sell-off picks only from stocks Robinhood trades 24 hours (r150):")
    ny = _ZoneInfo("America/New_York")
    when = {"t": None}
    clock = {"t": 0.0}

    def at(d, h, m, s=0):
        when["t"] = dt.datetime(2026, 12, d, h, m, s, tzinfo=ny)
        clock["t"] = when["t"].timestamp()

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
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
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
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
    from . import __main__ as MN, engine as LM, setups as SU
    from .common import JOURNAL as _J
    print(chr(10) + "Gap-down on hold (r154):")
    ny = _ZoneInfo("America/New_York")
    clock, when = {"t": 0.0}, {"t": None}

    def at(d, h, m):
        when["t"] = dt.datetime(2026, 12, d, h, m, tzinfo=ny)          # 12-15 is a Tuesday
        clock["t"] = when["t"].timestamp()

    def clean():
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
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
        t = LM.Engine(cfg, b_, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    et, bn = _entries(cfg), [x for x in buf.getvalue().splitlines() if "gap-down day (" in x]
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
    from . import engine as LM, robinhood as RH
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
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, RH.ACCOUNT_FILE):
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
        t = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: vt["t"],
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
    from . import setups as SU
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


def r156_tests(base):
    """(r156) RULES.md X6/X8 (P2) and B2 (P3): behaviour kept by the user on 2026-12-22, now with a test each."""
    from . import engine as LM
    from .common import read_json, write_json
    print(chr(10) + "Gap-down sale before a weekend, peak breaker (r156):")
    ny = _ZoneInfo("America/New_York")
    when = {"t": None}
    clean = lambda: [f.unlink(missing_ok=True) for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE,
                                                         PAPER_FILE)]
    cfg = copy.deepcopy(base)
    cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"]}

    class B(PaperBroker):
        def prev_close(self, t):
            return 600.0 if t == "SPY" else 20.0

    def trader():
        clean()
        b = B(5000.0, Prices({"SPY": 600.0, "V1": 20.0}))
        t = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
    from . import engine as LM, robinhood as RH, selloff as SO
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
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, RH.ACCOUNT_FILE):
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
            t = LM.Engine(cfg, b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [], clock=lambda: vt["t"],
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
        from . import engine as LM, robinhood as RH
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
        # (r164) what is told and sent; orders a test hooks into; cancels; expiry at the close
        self.told, self.placed, self.asks, self.times, self.errors, self.avg = [], [], [], [], [], dict(avg)
        self.on_place, self.sale_trouble, self.cancel_mode = None, None, None
        self.kill_next, self.expire = False, False
        # (r164, C75 to C78) what a partly filled order is listed as once its rest is cancelled: by the trader's cancel
        # (rest_state), at once by Robinhood (part_state)
        self.rest_state, self.part_state = None, None
        self.ny, self.LM, self.RH = _ZoneInfo("America/New_York"), LM, RH
        self.files = (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, RH.ACCOUNT_FILE)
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
        t = self.t = self.LM.Engine(self.cfg, self.b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
                                         "ref_id": o.get("ref", "hand-" + o["id"]),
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
        queue = self.trouble.get(args["symbol"])                  # (r164) a list: one entry per order of the stock
        what = (queue.pop(0) if queue else None) if isinstance(queue, list) else self.trouble.pop(args["symbol"], None)
        if what is None and args["side"].lower() == "sell":
            what = self.sale_trouble
        o = {"id": f"order-{len(self.orders):05d}", "sym": args["symbol"], "side": args["side"].lower(), "q": float(args["quantity"]),
             "px": float(args["limit_price"]), "at": self.now, "state": "confirmed", "got": 0.0,
             "sent_ref": args.get("ref_id"), "sent_at": self.now, "ext": bool(args.get("extended_hours"))}
        o["ref"] = o["sent_ref"] or f"rh-{len(self.placed):05d}"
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
        check("(r162, O6) [N6] one reading 20 s or more after the timeout is enough: the next order not before it, and well before 15:57",
              looks >= 1 and 20 <= gap < 90, str((looks, gap)))
        w = shop()
        w.hide = 42.0                                                         # listed 42 s after it was sent, 12 s after the timeout
        w.afternoon(L1="through")
        check("(r162, O6/L1) the order shows up in the list only seconds after the timeout: still 5 positions, L1 to L5",
              w.held() == ten(*w.five), str((w.held(), w.asked())))
        for s_ in ("L1", "L5"):
            bad = {}
            for sec in (45,):
                w = shop().afternoon(**{s_: ("late", sec, True)})
                if w.held() != ten(*w.five) or {w.setup(x) for x in w.five} != {"selloff"}:
                    bad[sec] = w.held()
            check(f"(r162, O6/L1) [N7] the order for {s_} reaches Robinhood only 45 s after it was sent: 5 positions, not 6",
                  not bad, str(bad))
        w = shop().afternoon(L1="lost")
        at_ = {o["sym"]: o["at"] - dt.datetime(2026, 12, 15, 15, 50, 30, tzinfo=w.ny).timestamp() for o in w.orders}
        check("(r162, O6) [N1] it never arrives: nothing else is bought until 20 s after the timeout, then L2 to L6, no 2 minutes",
              all(v_ >= 20 for v_ in at_.values()) and "L6" in at_ and at_["L6"] < 90, str(at_))
        for when, h_, m_ in (("at 15:51, the trader's already nonexistent", 15, 51), ("at 15:55", 15, 55)):
            for q_, p_ in ((3, 95.0), (10, 100.0)):
                w = shop()
                w.trouble = {"L1": "lost"}
                w.at(15, 50).run((h_, m_)).by_hand(h_, m_, q_, p_).run((15, 58))
                w.run((16, 0)).run((16, 10), "afterhours")
                check(f"(r162, O6) [N8] the user's own order for L1 ({q_} at ${p_:.0f}) {when}: never cancelled, not taken for the trader's; "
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
              "at the $500 / $1,000 of the settings", len(w.asked()) == 5 and w.held()["L1"] == 10.0, str(w.held()))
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
            check(f"(r162, O6/L1) [N2] {how}: L2 has no acknowledgement: nothing else is bought",
                  got == (ten("L1"), ["L1", "L2"]), str(got))
            check(f"(r162, O6) {how}: it is logged, once, with the stock", [e_.get("ticker") for e_ in events("order_unconfirmed", n0)]
                  == ["L2"], str(events("order_unconfirmed", n0)))
        w.list_reply = None
        w.run((16, 0)).run((16, 5), "afterhours")
        check("(r162, O6) readable again after the buys: it never arrived, the place is given up, nothing more is bought",
              w.setup("L2") is None and w.asked() == ["L1", "L2"], str(w.asked()))
        w = shop()
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.afternoon(L2="through")
        check("(r162, O6/L1) [N3] the list cannot be read but the shares are in the account: L2 is a sell-off pick, nothing else is bought",
              (w.held(), w.asked(), w.setup("L2")) == (ten("L1", "L2"), ["L1", "L2"], "selloff"), str((w.held(), w.asked())))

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
        w.t.state["positions"]["L9"].update(ekind="selloff", policy="so_5d", spy_entry=594.0)      # bought by the sell-off setup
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
    finally:
        for w in shops[-1:]:
            w.clean()


def r162_cash_tests():
    """(r162, S7) The first account reply at a start without a cash figure."""
    from . import __main__ as M
    from .brokers import AccountUnknown
    print(chr(10) + "The cash figure at a start (r162):")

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
        from . import engine as LM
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
    old = M._ensure_packages, getattr(M, "active_symbol", None), sys_argv(), dict(os.environ)       # active_symbol: gone since r169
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
        return (a.questions() == [] and a.ps()[0] == 6000 and a.stops() == (False, False) and a.ok and eq == 6000,
                (a.questions(), a.ps(), a.stops(), eq))
    case("C1", "3 shares bought by hand: explained, no question, peak 6,000, no stop; the slot counts the whole account, 6,000",
         c24, "B5, S1")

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

        for data in seen["files"]:
            vals = list(values(data)) if data else []
            nums = lambda v_: [v for v in v_ if isinstance(v, (int, float)) and not isinstance(v, bool)]
            rec = nums(values((data or {}).get("positions", {}).get("L1", {})))
            got.append(10 in rec and o["px"] in rec and any(abs(v - o["sent_at"]) < 5 for v in rec)
                       and 594.0 in nums(vals) and 1000.0 in nums(vals)
                       and any(isinstance(v, list) and v[:9] == w.names for v in vals))
        return got == [True, True], (got, str(seen["files"][0])[:200])
    case("C1", "O6", "at the moment the order for L1 reaches Robinhood, state file and copy hold it: 10 shares, limit, time, SPY "
         "level, ranking, slot", saved_before)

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
        return (w.held() == _tens(nxt) and len(w.sent("L1")) == 1 and len(l6) == 1 and l6[0]["sent_at"] >= w.ts(15, 50, 30),
                (w.held(), sent_at(w)))
    case("C3", "O6", "killed before L1 was sent: not sent again; L6 not before the restart at 15:50:30; L2 to L6", c3)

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
        ok = len(told) == 1 and w.ts(15, 54, 30) <= told[0] <= w.ts(15, 54, 40) and not after
        w.list_reply = None
        w.go(16, 5)
        return ok and not w.held() and len(w.sent()) == 1, ([when(w, t_) for t_ in told], sent_at(w))
    case("C6", "O6, E6", "killed, the list unreadable after the restart: told at 15:54:30, no other buy, none after it is readable",
         c6)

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
        ok = (len(s) == 2 and s[0]["sent_at"] + 50 <= second < w.ts(11, 2, day=16)       # the error 30 s after sending
              and any(t_ >= s[0]["sent_at"] + 50 for t_ in looks))
        return ok, (sent_at(w), len(looks))
    case("C12", "O6", "sale never arrived: sent again after a reading 20 s or more after the error, before 11:02", c12)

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
              and not [e for e in events("position_changed", n0) if "changed by Robinhood" in json.dumps(e)])
        return ok, (sent_at(w), t_)
    case("C15", "O5", "sale filled 4 of 10, the rest sold by a second order for 6: trades of 10 shares, -201.60, all the stop", c15)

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
        return (len(w.sent("L1")) == 1 and len(t_) == 1 and t_[0][1:4] == (10, 102.0, 20.0)
                and "changed by Robinhood" in t_[0][4], (sent_at(w), t_))
    case("C17", "O6, X10", "sale not found out, the user sells the shares: no second sale, one trade +20.00, changed by Robinhood",
         c17)

    # ---- O6: which order is the trader's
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
        w.trouble = {"L1": [("late", 45, True)]}             # listed 15 s after the error: not yet nonexistent (O6)
        w.go(15, 57)
        return (w.held() == _tens(five) and w.setup("L1") == "selloff" and len(w.sent("L1")) == 2 and not w.sent("L6"),
                (w.held(), sent_at(w)))
    case("C19", "O8", "the trader's own older order for L1, same numbers, is not taken for the new one: L1 to L5", c19)

    def stop_at(cost, above, at_):
        w = shop(pos={"L9": 10.0}, avg={"L9": cost})
        w.px["L9"] = above
        w.at(11, 0).go(11, 1)
        early = len(w.sent("L9", "sell"))
        w.px["L9"] = at_
        w.go(11, 2)
        return early == 0 and len(w.sent("L9", "sell")) == 1, (early, len(w.sent("L9", "sell")), w.setup("L9"))
    case("C20", "X9", "manual shares at $0.57: not sold at 0.4561, sold at 0.4560", lambda: stop_at(0.57, 0.4561, 0.4560))
    case("C20", "X9", "manual shares at $1.23: not sold at 0.9841, sold at 0.9840", lambda: stop_at(1.23, 0.9841, 0.9840))
    case("C15", "X9", "shares no setup bought, at $12.47: not sold at 9.98, sold at 9.97", lambda: stop_at(12.47, 9.98, 9.97))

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
        first = w.sent("L1")[0]["sent_at"]                         # the error 30 s later, nonexistent 20 s after it
        ok = (w.held() == _tens(nxt) and len(l6) == 1
              and all(o["sent_at"] >= first + 50 for o in w.sent(side="buy") if o["sym"] != "L1"))
        return ok, (w.held(), sent_at(w))
    case("C25", "O6, O2", "L1 never arrives: no other buy until it is nonexistent, 20 s after the error; then L2 to L6", c25)

    def c27():
        w = shop()
        w.trouble = {"L1": "rests"}
        w.at(15, 50).go(15, 58)
        asked = w.asked()
        w.go(16, 0).go(16, 5)
        o = orders_of(w, "L1")[0]
        ok = (asked == five and w.held() == _tens(five[1:]) and len(w.sent()) == 5 and o["state"] == "cancelled"
              and bool(w.cancel_asked(o)) and 600 <= w.cancel_asked(o)[0] - o["sent_at"] <= 660)
        return ok, (w.held(), sent_at(w), o["state"])
    case("C27", "O6", "no answer, the order listed within 60 s: the trader's, no sixth, cancelled after 10 minutes", c27)

    def c29():
        n0, mine = mark(), []
        w = shop()
        w.trouble = {"L1": "lost"}
        w.on_place = lambda o: mine.append(o) if o["sym"] == "L1" and not mine else None
        w.at(15, 50).go(15, 50, 10)
        while w.now < mine[0]["sent_at"] + 100:
            w.later(5)
        w.other("L1", "buy", mine[0]["q"], mine[0]["px"], by="agentic", at=mine[0]["sent_at"] + 100)
        w.go(15, 58).go(16, 0).go(16, 10)
        rows = orders_of(w, "L1")
        told = [s_ for _t, s_ in w.told if re.search(r"\bL1\b", s_)]
        ok = (len(rows) == 1 and rows[0]["state"] == "confirmed" and not w.cancel_asked(rows[0]) and len(w.sent("L1")) == 1
              and w.held() == _tens(nxt) and not told and not events("order_unconfirmed", n0))
        return ok, (w.held(), [o["state"] for o in rows], sent_at(w), told)
    case("C29", "O6, O2", "no answer, one order that fits except for the 60 s: not cancelled; L1 is not bought, L2 to L6, not told",
         c29)

    def c30():
        w = shop()
        w.trouble = {"L1": "lost"}
        w.at(15, 50).go(15, 51)
        o = w.other("L1", "buy", 3, 95.0, by="agentic")
        w.go(15, 58).go(16, 0).go(16, 10)
        return (w.held() == _tens(nxt) and o["state"] == "confirmed" and not w.cancel_asked(o) and "L1" not in w.t.state["positions"],
                (w.held(), o["state"]))
    case("C30", "O6", "no answer, the user's agentic order with other numbers: not cancelled, not counted; L2 to L6", c30)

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
        return len(s) == 2 and w.ts(15, 55, 50, day=22) <= s[1]["sent_at"] <= w.ts(15, 56, 10, day=22), sent_at(w)
    case("C39", "O6", "day-5 sale lost at 15:55: sent again between 15:55:50 and 15:56:10", c39)

    def c40():
        w = day5_lost(15, 59, 40)
        w.go(16, 5, day=22)
        first = len(w.sent("L1"))
        got = next_day(w, 23, 600.0)
        return first == 1 and len(got) == 1 and got[0][:8] == "23 15:50" and "L1" not in w.held(), sent_at(w)
    case("C40", "O6, X11", "day-5 sale lost at 15:59:40: no second sale that day, sold 12-23 at 15:50", c40)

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
        return (w.held() == _tens(nxt) and len(w.sent("L1")) == 1 and len(l6) == 1 and l6[0]["sent_at"] >= w.ts(15, 53),
                (w.held(), sent_at(w)))
    case("C44", "O6", "restart at 15:53, never arrived: the replacement from the reading after the restart on; L2 to L6", c44)

    def c45():
        w = owns(("A",), spy=590.0)
        w.px["SPY"] = 592.8
        w.trouble = {"A": ["lost"]}
        w.list_reply = RuntimeError("get_equity_orders: API error 502")
        w.at(15, 50, day=22).go(15, 58, day=22)
        buys = w.sent(side="buy")
        sale = w.sent("A", "sell")
        return bool(sale) and not buys, sent_at(w)[:4]
    case("C45", "S6, O6", "a sale without an answer, the list unreadable: no setup buy", c45)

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

    def c49():
        w = lost_with(20, hand=10)
        w.go(15, 58)
        return (w.held() == {**_tens(five), "L1": 20.0} and w.setup("L1") == "selloff" and len(w.sent()) == 5,
                (w.held(), w.setup("L1")))
    case("C49", "O6, X10", "20 shares, the user's order explains only 10: L1 is a sell-off pick with all 20", c49)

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
        return got == ["selloff"] * 3 and len(t_) == 1 and t_[0][1:4] == (10, 104.0, 40.0), (got, t_)
    case("C5", "O9", "copy loaded and compared with Robinhood: A, B go on, C's trade +40.00, D a sell-off position", c56)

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

    def says_days_from_today(told_):
        """(O9) One message to the user says that the days count from today, in any case of letters."""
        return any("count" in s_.lower() and "today" in s_.lower() for _t, s_ in told_)

    def nothing_readable(state, copy_):
        """state / copy_: the bytes of the file, None = missing."""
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
        ok = (kept and got == ["selloff"] * 3 and buys == 0 and told >= 1 and ev >= 1 and "B" not in w.held() and "A" in w.held()
              and says_days_from_today(w.told))
        return ok, (kept, got, buys, told, ev, w.held(), says_days_from_today(w.told))
    case("C4", "O9", "file and copy unreadable: both set aside unchanged, sell-off positions with the 20% stop, told their days "
         "count from today, no setup buys", lambda: nothing_readable(broken, broken2))
    case("C4", "O9", "state file unreadable, no copy: set aside unchanged, sell-off positions with the 20% stop, told their "
         "days count from today, no setup buys", lambda: nothing_readable(broken, None))
    case("C4", "O9", "state file missing, copy unreadable: set aside unchanged, sell-off positions with the 20% stop, told "
         "their days count from today, no setup buys", lambda: nothing_readable(None, broken2))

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

    def c64():
        w = shop(cash=23000.0, pos={"M": 10.0})
        w.px["M"] = 100.0
        with w.quiet():
            w.t.tick("premarket", [])
        w.at(15, 50).go(15, 58)
        return w.held() == _tens(["M"] + five) and w.setup("M") == "selloff", (w.held(), w.setup("M"))
    case("C5", "O9", "state file and copy missing: a fresh start, shares a sell-off position, setups buy L1 to L5", c64)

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

    def c74():
        w = signal(L1="through")
        ok = (w.held() == _tens(five) and w.setup("L1") == "selloff" and len(w.sent("L1")) == 1 and not w.sent("L6")
              and [(o["sym"], o["q"]) for o in w.orders] == [(s_, 10.0) for s_ in five])
        return ok, (w.held(), w.setup("L1"), sent_at(w))
    case("C74", "O6", "L1's order gets no answer but filled: a pick, no further order; L1 to L5", c74)

    # ---- (C75 to C78) order states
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
                       and all(x[4].startswith("stop") and "changed by Robinhood" not in x[4] for x in t_)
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
            row = None                                  # the old code has no lookup by number: judged by the trader alone
            if "number" in inspect.signature(w.b.find_order).parameters:
                with w.quiet():
                    row = w.b.find_order("L1", "sell", 10, first["px"], first["sent_at"], known=set(), number=first["id"])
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

    # ---- (C88) a buy that is not in the list
    def given_up():
        """L1's order is lost and nonexistent, L2 to L6 are bought; 15:54."""
        w = shop()
        w.trouble = {"L1": ["lost"]}
        w.at(15, 50).go(15, 54)
        ok = "L1" not in w.held() and "L1" not in w.t.state["positions"] and set(w.held()) == set(nxt)
        return w, w.sent("L1")[0], ok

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
        ok = gone and empty and w.setup("L1") == "selloff" and p.get("qty") == 10 and w.held().get("L1") == 10
        return ok, (gone, first, empty, w.setup("L1"), p.get("qty"), w.held().get("L1"))
    case("C7", "O6, X9", "the given-up order never arrived; after the user's buy and sale, a new buy by hand with the order list "
         "not readable is a sell-off position", c88)

    # ---- a pick sold before its order was listed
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
              and w.setup("L1") == "selloff" and p.get("qty") == 10 and w.held().get("L1") == 10
              and len(w.sent("L1", "sell")) == 1 and len(w.sent("L1", "buy")) == 1)
        return ok, (pick, sold, t_, w.setup("L1"), p.get("qty"), w.held().get("L1"), sent_at(w, "L1"))
    case("C7", "O6, X9", "a pick sold by its stop before its order is listed: one trade; the 10 L1 the user buys the next day are "
         "a sell-off position", c91)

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
        ok = (lost and [x[1:4] for x in a] == [(10, 102.0, 20.0)] and "changed by Robinhood" in a[0][4]
              and len(w.sent("A", "sell")) == 1 and [x[1] for x in b] == [5] and "B" not in w.held()
              and w.sent("B", "sell")[-1]["got"] == 5)
        return ok, (lost, a, b, sent_at(w))
    case("C94", "O6, X10, X1", "(a) sales of A (10) and B (5) lost, the user sells the 10 A at $102: one trade of A, 10 shares, "
         "+20.00, changed by Robinhood; B one trade of 5", c94a)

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
        ok = (waiting and [x[1:4] for x in b] == [(5, 103.0, 15.0)] and "changed by Robinhood" in b[0][4]
              and [x[1:4] for x in a] == [(10, 102.0, 20.0)] and a[0][4].startswith("time") and len(w.sent("A", "sell")) == 1
              and not w.sent("B") and not w.held())
        return ok, (waiting, "B", b, "A", a, sent_at(w))
    case("C94", "O6, X10, X1", "(b) the sale of A (10) is open, the user sells the 5 B at $103: B one trade of 5 shares, +15.00, "
         "changed by Robinhood; A one trade of 10, +20.00, the day-5 sale", c94b)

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
    from . import __main__ as M, engine as LM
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
        got = [before, after, len(w.sent("L3", "buy")), l3_state(w), w.held(), sorted(pos(w))]
        return got == [["L1", "L2", "L3"], ["L3", "L4", "L5"], 2, ["cancelled", "filled"], _tens(five), five], got
    case("C5", "B6, L1", "`resume` at 15:53: L3 again (no 1h rest), L4, L5: 5 picks, no sixth", c5)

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
            o["from"] = o["at"] + 45                 # listed 15 s after the error: not yet nonexistent (O6)
            box.append(o)
        _at_l3(w, then=unlisted)
        mark, done, asked_close = _mark165(), {}, []

        def watch():
            if box and not asked_close and w.now >= box[0]["at"] + 30:      # `close` right at the error
                asked_close.append(w.now)
                _close165(w)
            if not done and _events165("close_all_done", mark):
                done.update(l3=box[0]["state"])
        w.at(15, 50).go(15, 58, each=watch)
        o = box[0]
        got = [sorted(syms(w.sent(side="sell"))), o["state"], bool(w.cancel_asked(o)),
               [t_ for t_ in trades(w) if t_[0] == "L3"], done.get("l3"), syms(w.sent(side="buy")), w.held()]
        return got == [["L1", "L2"], "cancelled", True, [], "cancelled", ["L1", "L2", "L3"], {}], got
    case("C18", "O10, B6, O6", "L3 without answer, `close`, listed within 20 s of the error: looked for, cancelled, done only "
         "after that", c18)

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
    def taken_over(w, mark):
        return [e for e in _events165("learn_adopt", mark) if e.get("ticker") == "L1"]

    def c20():
        w, mark = _missing_at_sale(base, 1)
        s_ = w.sent("L1")
        got = [w.missed, [(o["side"], o["q"]) for o in s_], all(w.ts(15, 50, day=22) <= o["sent_at"] < w.ts(16, 0, day=22)
               for o in s_), trades(w), len(taken_over(w, mark)), sorted(pos(w))]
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
               [t_[:4] for t_ in rows], ["stop" in t_[4] for t_ in rows], len(taken_over(w, mark))]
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
        got = [syms(w.sent()), w.seen_at_miss[:3], gone, [t_[:4] for t_ in rows], ["changed by Robinhood" in t_[4] for t_ in rows]]
        return got == [[], [True, True, True], [3], [("L1", 10.0, 104.0, 40.0)], [True]], got
    case("C22", "X12", "the user sells at $104 just before the sale: nothing sent, ends at the 3rd reading, +$40, changed by "
         "Robinhood", c22)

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
        got = [syms(w.sent()), gone, [t_[:4] for t_ in rows], ["changed by Robinhood" in t_[4] for t_ in rows]]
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
        """(C26, C27) Never paused; L5's buy gets no answer and `close` comes right after the error, within the 20 s in which
        L5 is not yet nonexistent (O6). It never arrived; rejected: the order list shows it as rejected from 10 s after
        `close` on. Run on to 15:58. Returns (w, was L5 still unanswered at `close`)."""
        w = _Shop165(base)
        w.trouble = {"L5": "rejected" if rejected else "lost"}
        asked = []

        def hidden(o):
            if o["sym"] == "L5" and o["side"] == "buy":
                w.on_place = None
                o["from"] = w.ts(15, 58, 30)             # not listed before `close` is known

        def watch():
            if not asked and pos(w).get("L5", {}).get("unsure"):
                asked.append(w.now)
                _close165(w)
                w.sent("L5", "buy")[0]["from"] = w.now + 10
        w.on_place = hidden
        w.at(15, 50).go(15, 58, each=watch)
        return w, bool(asked) and asked[0] < w.sent("L5", "buy")[0]["sent_at"] + 50

    def c26(rejected):
        w, unsure = close_unanswered(rejected)
        got = [unsure, sorted((o["sym"], o["q"]) for o in w.sent(side="sell")), syms(w.sent(side="buy")), w.held()]
        return got == [True, [(s_, 10.0) for s_ in five[:4]], five, {}], got

    def c27(rejected):
        w, unsure = close_unanswered(rejected)
        got = [unsure, sorted(t_[:2] for t_ in trades(w))]
        return got == [True, [(s_, 10.0) for s_ in five[:4]]], got
    case("C26", "O10, O6", "(a) `close`, L5 never arrived: the four sold, no further buy (no L6), no share left", lambda: c26(False))
    case("C26", "O10, O6", "(b) `close`, L5 listed as rejected 10 s later: the four sold, no further buy (no L6)", lambda: c26(True))
    case("C27", "O10", "(a) `close`, L5 never arrived: 4 trade records, none for L5", lambda: c27(False))
    case("C27", "O10", "(b) `close`, L5 listed as rejected 10 s later: 4 trade records, none for L5", lambda: c27(True))
    _Shop165(base).clean()


def worked_example_tests(base):
    """(r158, user) One worked example per rule of RULES.md, through the trader's own loop with a pretend broker. Every
    expected number is calculated by hand from the rule's text (the sum stands next to it), never taken from the code."""
    import contextlib
    import io
    import re
    from pathlib import Path as _P
    from . import gapdown as GD, engine as LM, selloff as SO, setups as SU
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
        def __init__(self, cash=23000.0):
            for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
                f.unlink(missing_ok=True)
            cfg = copy.deepcopy(base)
            cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
            cfg["management"] = {**cfg.get("management", {}), "exit_mode": "policy", "entry_mode": "gapdown",
                                 "setups": ["gapdown", "selloff"]}
            cfg["limits"] = {**cfg["limits"], "max_position_usd": 1e9, "max_total_usd": 1e9}
            self.b, self.liquid, self.betas, self.ranges, self.allday = W(cash), [], {}, {}, {}
            self.b.now = dt.datetime(2026, 12, 7, 8, 0, tzinfo=ny)
            t = self.t = LM.Engine(cfg, self.b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
        got = []
        for up in (False, True):                        # taken over on 12-08: day 5 = 12-15; SPY +3% on 12-09 (600 -> 618)
            w = World(); w.b.pos["MAN"], w.b.px["MAN"] = (5, 50.0), 50.0; w.spy(600.0).at("12-08", "15:49", "15:50", "15:57")
            if up:
                w.spy(618.0).at("12-09", *near)
            else:
                for d_ in week1[1:] + week2[:1]:
                    w.at(d_, *near)
            got.append(w.sold())
        w = World(); w.b.pos["MAN"], w.b.px["MAN"] = (5, 50.0), 40.01; w.spy(600.0).at("12-08", "10:00")
        w.b.px["MAN"] = 40.0; w.at("12-08", "10:05"); got.append(w.sold())
        ex("X9", "[C22] 5 shares no setup bought, at $50, are a sell-off position: sold on day 5, or on a +3% day; kept at 40.01, "
           "sold at 40.00 (-20%)", got, [[("MAN", "12-15 15:50")], [("MAN", "12-09 15:50")], [("MAN", "12-08 10:05")]])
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
        ex("X10", "[N9] sold at 10:00 but still in the account list: not taken over at 10:09, taken over at 10:11", got + ["L1" in w.t.state["positions"]],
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
        ex("O6", "[N4] the order for L1 gets no answer: it arrived: L1 to L5; it did not: L2 to L6; not to be found out: nothing bought",
           [list(sorted(x.held())) for x in (w, v, u)], [five, ["L2", "L3", "L4", "L5", "L6"], []])
        w = _Shop(base); w.slow, n_ = 3.0, w.reads
        w.no_cash = lambda n: {"total_value": "23000", "crypto_buying_power": {"buying_power": "0"}} if n == n_ + 2 else None
        w.afternoon()
        ex("S7", "the account reply just before the first order has no cash figure: read again, 23,000 / 23 / $100 = 10 shares, not 1",
           w.held(), {s_: 10.0 for s_ in five})
        w.clean()

        # ---- (r164) O6, O9, X11: on the pretend Robinhood
        def shot(fn):
            try:
                return fn()
            except (Exception, _Killed) as e:
                return repr(e)[:200]

        def o7():
            w = _sale_filled_unanswered(base)
            return [len(w.sent("L1", "sell")), [t_[1:4] + (t_[4][:4],) for t_ in _closed_trades(w)]]
        ex("O6", "[C10] the day-5 sale gets no answer and fills at $103: one sale, one trade, (103 - 100) x 10 = 30, day-5 reason",
           shot(o7), [1, [(10.0, 103.0, 30.0, "time")]])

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
            t = w.t = LM.Engine(old.cfg, w.b, intraday_loader=lambda s_: [], daily_loader=lambda s_: [],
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
        lists.unlink(missing_ok=True); lists.mkdir()                                 # cannot be written
        w = World(); w.signal("12-08", five); lists.rmdir()
        check("(r160) the list file cannot be written: the five picks are bought all the same", list(w.bought()) == five, str(w.bought()))
    finally:
        SU.ON_HOLD.clear(); SU.ON_HOLD.update(held)
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE):
            f.unlink(missing_ok=True)
    rules = _P(__file__).resolve().parent.parent / "RULES.md"
    ids = re.findall(r"^\| ([A-Z]\d+) \|", rules.read_text(encoding="utf-8"), re.M) if rules.exists() else []
    check("every rule in RULES.md has a worked example, and every example a rule", len(ids) > 40 and set(ids) == done,
          f"without example: {sorted(set(ids) - done)}; without rule: {sorted(done - set(ids))}")


@_gapdown_on
def r149_tests(base):
    """(r149) 12-10: rejected/throttled quote batches, throttled buys, a false account guard, a sold stock adopted back."""
    import asyncio
    from . import engine as LM, selloff as SO, robinhood as RH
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

    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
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
    t_ = LM.Engine(cfg, b, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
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
    t2 = LM.Engine(cfg2, b2, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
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
    t3 = LM.Engine(cfg, b3, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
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
    t4 = LM.Engine(cfg, b4, intraday_loader=lambda s2: [], daily_loader=lambda s2: [],
                        clock=lambda: clock["t"], et_now=lambda: when["t"])
    t4.overnight_reader = lambda: None
    at(15, 11, 0, 19)
    t4.state.setdefault("cooldown", {})["INTC"] = clock["t"] - 6
    t4.tick("regular", [])
    early_ = "INTC" in t4.state["positions"]
    at(15, 11, 11)
    t4.tick("regular", [])
    check("[C7] a stock sold by the trader seconds ago and still on the account list is not taken over (12-10 INTC); "
          "still there 10 minutes later -> a sell-off position",
          not early_ and t4.state["positions"].get("INTC", {}).get("ekind") == "selloff", str((early_, t4.state["positions"])))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)


def daily_bars_tests(base):
    """(r128) Beta at purchase and Robinhood's daily bars."""
    import datetime as _d
    from . import selloff as SO_
    print("\n[daily bars and beta]")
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


def r168_tests(base):
    """(r168) "smaller", run 1: the research helpers and the record of who asked are gone; what the commands do stays."""
    import ast
    import contextlib
    import io
    from . import __main__ as M
    print(chr(10) + "Research helpers and the start record removed (r168):")

    def typed(words):
        """main() with these words as the command line; what it refused with, or "" when it did not refuse."""
        sys_argv(["trader", *words])
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                M.main()
        except SystemExit as e:
            return str(e)
        except Exception as e:
            return "error: " + repr(e)
        return ""

    gone = ("levels", "m1collect", "rallies", "whoasked")
    folder = Path(__file__).resolve().parent
    there = [f"{n}.py" for n in gone if (folder / f"{n}.py").exists()]
    imports = []
    for f in sorted(folder.glob("*.py")):
        if f.stem in gone:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Import):
                named = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                named = [node.module or ""] + [a.name for a in node.names]
            else:
                continue
            imports += [f"{f.name}:{node.lineno} {x}" for x in named if x.split(".")[-1] in gone]
    old = M._ensure_packages, M.cmd_go, M.cmd_stop, M.cmd_run, sys_argv(), dict(os.environ), getattr(M, "active_symbol", None)
    known, went = {}, []
    try:
        M._ensure_packages, M.active_symbol = (lambda: None), (lambda: "SPY")
        M.cmd_go = lambda *a, **k: went.append(("start", k.get("restart")))
        M.cmd_stop = lambda *a, **k: went.append(("stop",))
        M.cmd_run = lambda *a, **k: went.append(("run",))
        if not there and not imports:          # the old commands are only typed once their files are gone (they would run)
            for word in ("stats", "rallies"):
                said = typed([word])
                if "Unknown command" not in said:
                    known[word] = said
        try:
            with _Cmd177() as h:          # no position, no record of a sale, no shadow_hold.json; Wednesday 17:00
                h.state({})
                h.now = dt.datetime(2026, 12, 30, 17, 0, tzinfo=_ZoneInfo("America/New_York"))
                answers = [h.type("shadowhold")[0], h.type("shadowhold", "--verbose")[0]]
        except Exception as e:
            answers = [repr(e)]
        check("(r168) [C4] levels, m1collect, rallies and whoasked are not in trader/, nothing imports them, stats and "
              "rallies are unknown commands, and shadowhold, also with --verbose, is a known one",
              not there and not imports and not known and answers == ["", ""],
              str((there, imports[:8], known, answers)))
        said = [typed(w) for w in (["start"], ["restart"], ["stop"], ["run", "--paper", "--sessions", "regular"])]
        check("(r168) [C2] start, restart, stop and run each reach their own function exactly once, restart with its "
              "restart sign and start without",
              went == [("start", False), ("start", True), ("stop",), ("run",)] and said == [""] * 4, str((went, said)))
    finally:
        M._ensure_packages, M.cmd_go, M.cmd_stop, M.cmd_run = old[:4]
        if old[6] is None:
            del M.active_symbol
        else:
            M.active_symbol = old[6]
        sys_argv(old[4])
        os.environ.clear()
        os.environ.update(old[5])


def r169_tests(base):
    """(r169) "smaller", run 2: the old strategy engine and the Claude calls are gone; start and the trade record stay."""
    import ast
    import contextlib
    import inspect
    import io
    import subprocess
    from . import __main__ as M
    print(chr(10) + "Old strategy engine and Claude calls removed (r169):")

    def typed(words):
        """main() with these words as the command line; what it refused with, or "" when it did not refuse."""
        sys_argv(["trader", *words])
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                M.main()
        except SystemExit as e:
            return str(e)
        except Exception as e:
            return "error: " + repr(e)
        return ""

    gone = ("executor", "risk", "plan", "placement", "strategy", "strategy_default", "evolve", "scanner", "shadow",
            "activity", "learning", "analyst", "usage")
    folder = Path(__file__).resolve().parent
    there = [f"{n}.py" for n in gone if (folder / f"{n}.py").exists()]
    imports = []
    for f in sorted(folder.glob("*.py")):
        if f.stem in gone:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Import):
                named = [a.name.split(".")[1] for a in node.names if a.name.startswith("trader.")]
            elif isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").split(".")[0] == "trader"):
                mod = (node.module or "").split(".")
                mod = mod[1:] if mod[0] == "trader" else mod
                named = [mod[0]] if mod and mod[0] else [a.name for a in node.names]
            else:
                continue
            imports += [f"{f.name}:{node.lineno} {x}" for x in named if x in gone]
    old = M._ensure_packages, sys_argv(), dict(os.environ)
    known = {}
    try:
        M._ensure_packages = lambda: None
        if not there and not imports:          # the old commands are only typed once their files are gone (they would run)
            for word in ("symbol", "scan", "setup", "analyze", "lessons", "review", "backtest", "tune", "evolve", "quote"):
                said = typed([word])
                if "Unknown command" not in said:
                    known[word] = said
    finally:
        M._ensure_packages = old[0]
        sys_argv(old[1])
        os.environ.clear()
        os.environ.update(old[2])
    check("(r169) [C1] the files of the old strategy engine and of the Claude calls are not in trader/, nothing imports them, "
          "and symbol, scan, setup, analyze, lessons, review, backtest, tune, evolve and quote are unknown commands",
          not there and not imports and not known, str((there, imports[:8], known)))

    # [C2] the arguments `start` gives the background trader (pretend process), then `run` with them (pretend run function)
    launched, ran, err = [], [], ""

    class Proc:
        pid = 1
        def __init__(self, args, **kw): launched.append(list(args))
        def poll(self): return None
    run_sig = inspect.signature(M.cmd_run)
    old = (M._ensure_packages, M.cmd_run, M.run_in_progress, subprocess.Popen, sys_argv(), dict(os.environ),
           getattr(M, "active_symbol", None))
    try:
        M._ensure_packages = lambda: None
        M.active_symbol = lambda: "SPY"                # the old `run` wants a chosen stock first
        M.run_in_progress = lambda: False
        M.cmd_run = lambda *a, **k: ran.append(run_sig.bind(*a, **k).arguments)
        subprocess.Popen = Proc
        os.environ["TRADER_START_WAIT"] = "0"
        os.environ["TRADER_MODE"] = "live"
        params = inspect.signature(M.cmd_start).parameters
        with contextlib.redirect_stdout(io.StringIO()):
            M.cmd_start(**{k: True for k in ("live", "auto") if k in params})
        args = launched[0]
        err = typed(args[args.index("run"):])
    except (Exception, SystemExit) as e:
        err = repr(e)
    finally:
        M._ensure_packages, M.cmd_run, M.run_in_progress, subprocess.Popen = old[:4]
        if old[6] is None:
            del M.active_symbol
        else:
            M.active_symbol = old[6]
        sys_argv(old[4])
        os.environ.clear()
        os.environ.update(old[5])
    got = ran[0] if len(ran) == 1 else {}
    cfg = got.get("cfg") or {}
    # then the real run function with these arguments, a pretend account and a pretend trader: which trader does it open and loop?
    from . import common as C, engine as LM, universe as U
    account, opened, looped = types.SimpleNamespace(account="TEST0001", equity=lambda prices: 5000.0, positions=lambda: {},
                                                    quotes=lambda tickers: {}), [], []

    class Trader:
        def __init__(self, cfg_, broker, **kw): opened.append((cfg_ is cfg, broker is account))
        def tick(self, session, candidates):
            looped.append(session)
            raise SystemExit                           # one loop is enough
    old = M.lock_run, M._connect, LM.Engine, C.current_session, getattr(U, "BROKER", None), dict(os.environ)     # BROKER: gone with r171
    try:
        M.lock_run, M._connect, LM.Engine = (lambda: None), (lambda *a, **k: account), Trader
        C.current_session = lambda *a, **k: "regular"
        with contextlib.redirect_stdout(io.StringIO()):
            M.cmd_run(**got)
    except (Exception, SystemExit) as e:
        err = err or repr(e)
    finally:
        M.lock_run, M._connect, LM.Engine, C.current_session = old[:4]
        if hasattr(U, "BROKER"):
            U.BROKER = old[4]
        os.environ.clear()
        os.environ.update(old[5])
    learn = opened == [(True, True)] and looped == ["regular"]
    check("(r169) [C2] `run` with the arguments `start` gives it calls the run function once: live, with the learning-mode "
          "trader, in premarket, regular, after hours and overnight",
          len(launched) == 1 and len(ran) == 1 and got.get("live") is True and learn is True
          and list(cfg.get("sessions") or []) == ["premarket", "regular", "afterhours", "overnight"],
          str((err, len(ran), got.get("live"), opened, looped, cfg.get("sessions"))))

    # [C3] 10 L1 bought at $100, sold at the stop at $79.76; no text by Claude is wanted or possible
    rows, errors = [], []
    try:
        w = _owns(base, syms=("L1",))
        w.px["L1"] = 79.76
        w.at(10, 0, day=16).go(10, 3, day=16)
        errors = w.errors[:3]
        rows = [json.loads(x) for x in w.LM.TRADES_FILE.read_text().splitlines()]
    except Exception as e:
        errors.append(repr(e)[:200])
    got = [(t_["ticker"], float(t_["qty"]), float(t_["entry"]), float(t_["exit"]), round(float(t_["pnl"]), 2)) for t_ in rows]
    check("(r169) [C3] a sell-off position of 10 L1 bought at $100 and sold at the stop at $79.76 is recorded as one trade with "
          "its result of -$202.40, without any text by Claude",
          got == [("L1", 10.0, 100.0, 79.76, -202.4)] and str(rows[0].get("why", "")).startswith("stop"),
          str((got, errors)))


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

    def c7():
        w = _part166(base, until=(15, 52))
        w.due.append((w.ts(15, 50, 30), lambda: w.px.update(L1=79.0)))
        w.go(15, 58)
        o, sales = w.buy("L1"), w.sent("L1", "sell")
        ok = (o["state"] == "cancelled" and w.ts(15, 52) <= w.cancel_asked(o)[-1] and len(sales) == 1 and sales[0]["q"] == 4
              and sales[0]["sent_at"] >= w.ts(15, 52) and _trades166(w, "L1") == [(4.0, -84.0)]
              and len(w.sent("L1", "buy")) == 1 and not w.sent("L6") and "L1" not in w.held())
        return ok, seen(w, _trades166(w, "L1"), [hm(w, x["sent_at"]) for x in sales])
    case("(r166) [C7] the stop fires while no cancel works: no sale while the buy is open; the cancel works after 15:52, then "
         "the 4 are sold: one trade of 4 shares, -84.00; no L6, no second L1 buy (O6, O3, X4)", c7)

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
              and w.ts(9, 35, 15) < buys[1]["sent_at"] <= w.ts(9, 35, 45) and _pick166(w, "G1", 9, 101.0, kind="gapdown"))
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
        w.trouble = {"L5": "refused"}                              # a plain no
        w.send_at, w.answer_at = {"L5": w.ts(15, 56, 58)}, {"L5": w.ts(15, 57, 1)}
        w.at(15, 56, 30).go(16, 0)
        five_ = [hm(w, x["sent_at"]) for x in w.sent("L5")]
        ok = len(five_) == 1 and w.held() == _tens(("L1", "L2", "L3", "L4"))
        return ok, (five_, w.held())
    case("(r166) [C28] L5 refused at 15:57:01 with a plain no: no second L5 order; four picks (E6, O2)", c28)

    def c29():
        w = _Shop166(base)
        w.trouble = {"L5": "lost"}
        w.send_at = {"L5": w.ts(15, 54, 20)}
        bad = RuntimeError("get_equity_orders: API error 502: <html>502 Bad Gateway</html>")
        w.due.append((w.ts(15, 55, 0), lambda: setattr(w, "list_reply", bad)))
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
        w.at(15, 54).go(15, 55, 5)
        # L5 sent once, no answer; the list read without it before the hang; not given up yet (20 s after the error: 15:55:10)
        read = any(w.ts(15, 54, 50) <= t_ < w.ts(15, 55, 10) and c_[0] == "get_equity_orders" for t_, c_ in zip(w.times, w.calls))
        before = (len(w.sent("L5")) == 1 and w.ts(15, 54, 20) <= w.sent("L5")[0]["sent_at"] < w.ts(15, 54, 21) and read
                  and bool(w.pos_("L5")) and not gone())
        w.at(15, 57, 5).go(15, 57, 15)                              # one request hangs: no loop from 15:55:05 to 15:57:05
        hung = not [t_ for t_ in w.times if w.ts(15, 55, 10) <= t_ < w.ts(15, 57, 5)]
        came = before and hung and not w.pos_("L5") and len(gone()) == 1
        w.go(16, 0)
        ok = (came and not w.sent("L6") and w.held() == _tens(("L1", "L2", "L3", "L4"))
              and all(x["sent_at"] < w.ts(15, 57) for x in w.sent(side="buy")))
        return ok, ("came up:", came, [(x["sym"], hm(w, x["sent_at"])) for x in w.sent(side="buy")], w.held(),
                    w.pos_("L5").get("qty"))
    case("(r166) [C33] no loop from 15:55:05 to 15:57:05, L5 given up then: no L6, nothing sent from 15:57:00, four picks "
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


def r170_tests(base):
    """(r170) "smaller", run 3: the old momentum entries and market readings are gone; only the setups buy."""
    import ast
    import contextlib
    import io
    from . import engine as LM, __main__ as M
    from .brokers import PaperBroker, Position as _Pos
    print(chr(10) + "Old momentum entries and market readings removed (r170):")

    def typed(words):
        """main() with these words as the command line; what it refused with and what it printed."""
        sys_argv(["trader", *words])
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                M.main()
        except SystemExit as e:
            return str(e), out.getvalue()
        except Exception as e:
            return "error: " + repr(e), out.getvalue()
        return "", out.getvalue()

    gone = ("playbook", "macro", "overnight", "riskview")
    folder = Path(__file__).resolve().parent
    there = [f"{n}.py" for n in gone if (folder / f"{n}.py").exists()]
    imports = []
    for f in sorted(folder.glob("*.py")):
        if f.stem in gone:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Import):
                named = [a.name.split(".")[1] for a in node.names if a.name.startswith("trader.")]
            elif isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").split(".")[0] == "trader"):
                mod = (node.module or "").split(".")
                mod = mod[1:] if mod[0] == "trader" else mod
                named = [mod[0]] if mod and mod[0] else [a.name for a in node.names]
            else:
                continue
            imports += [f"{f.name}:{node.lineno} {x}" for x in named if x in gone]
    old = M._ensure_packages, sys_argv(), dict(os.environ)
    known = {}
    try:
        M._ensure_packages = lambda: None
        if not there and not imports:          # the old commands are only typed once their files are gone (they would run)
            for word in ("macro", "mag7"):
                said, printed = typed([word])
                if "Unknown command" not in said or printed:
                    known[word] = (said, printed[:200])
    finally:
        M._ensure_packages = old[0]
        sys_argv(old[1])
        os.environ.clear()
        os.environ.update(old[2])
    check("(r170) [C1] playbook, macro, overnight and riskview are not in trader/, nothing imports them, and macro and mag7 "
          "are unknown commands", not there and not imports and not known, str((there, imports[:8], known)))

    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 18, 11, 0, tzinfo=ny).timestamp()}           # a Wednesday, regular hours

    def trader(px, held):
        """A trader with the settings as delivered (both setups), a paper account and nothing from outside."""
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
            f.unlink(missing_ok=True)
        cfg = copy.deepcopy(base)
        cfg["sessions"] = ["regular"]
        cfg["management"] = {k: v for k, v in cfg.get("management", {}).items() if k not in ("setups", "entry_mode", "exit_mode")}
        b = PaperBroker(5000.0, Prices(px))
        b.positions = lambda: dict(held)
        b.prev_close = lambda s_: px.get(s_, 0) * 0.97
        b.spread_pct = lambda s_: 0.001
        sent = []
        real = b.place_order
        b.place_order = lambda s_, side, qty, limit, session="regular": (sent.append((s_, side, qty)),
                                                                         real(s_, side, qty, limit, session))[1]
        bars = [(10 + k * 0.01, 10 + k * 0.01 + 0.02, 10 + k * 0.01 - 0.02, 10 + k * 0.01, 1e5, "2026-11-18") for k in range(80)]
        t = LM.Engine(cfg, b, intraday_loader=lambda s_: bars, daily_loader=lambda s_: [],
                           clock=lambda: clock["t"], et_now=lambda: dt.datetime.fromtimestamp(clock["t"], ny))
        t.gd_ranges_loader = t.so_liquid_loader = t.so_beta_loader = lambda syms: {}
        t.overnight_reader, t.gd_pool_fetch, t.login_expiry_reader = (lambda: None), (lambda: []), (lambda: None)
        return t, b, sent

    names = [f"U{k:02d}" for k in range(12)]
    err, sent, state = "", [], {}
    try:
        t, b, sent = trader({**{s_: 10.8 for s_ in names}, "SPY": 600.0, "QQQ": 600.0}, {})
        t.tick("regular", names)
        state = t.state["positions"]
    except Exception as e:
        err = repr(e)[:200]
    check("(r170) [C2] one loop at 11:00 with no position, no sell-off signal and rising candidates sends no order",
          not err and not sent and not state, str((err, sent, list(state))))

    got, errs = [], []
    for px in (79.90, 80.10):
        sent = None
        try:
            prices = {"H1": 100.0, "SPY": 600.0, "QQQ": 600.0}
            held = {"H1": _Pos(5, 100.0)}                                            # 5 H1 the trader did not buy
            t, b, sent = trader(prices, held)
            t.tick("regular", [])                                                    # followed from now on
            b.prices.px["H1"] = px
            clock["t"] += 60
            t.tick("regular", [])
        except Exception as e:
            errs.append(repr(e)[:200])
        got.append(sent)
    check("(r170) [C3] 5 H1 bought by hand at $100: at $79.90 one sell order for 5, at $80.10 no order (X9)",
          not errs and got == [[("H1", "sell", 5)], []], str((got, errs)))

    # C4: the order history names a last buy at another price than the average cost, with the price history of that time
    days = [(dt.date(2026, 11, 17), 90.0), (dt.date(2026, 11, 18), 100.0)]           # 78 bars a day: far over 20 before 10:45
    hist = [(c, c + 0.2, c - 0.2, c, 1e5, d.isoformat()) for d, c in days for _ in range(78)]
    year = [(100.0, 102.0, 98.0, 100.0, 1e6)] * 250
    got, errs, followed = [], [], []
    for last, falls in ((90.0, (79.90,)), (110.0, (87.00, 79.90))):
        orders = []
        try:
            prices = {"H2": 100.0, "SPY": 600.0, "QQQ": 600.0}
            t, b, sent = trader(prices, {"H2": _Pos(5, 100.0)})
            t.intraday, t.daily = (lambda s_: hist), (lambda s_: year)
            b.last_buy_fill = lambda s_, side="buy", last=last: {"price": last, "time": "2026-11-18T15:45:00Z"}      # 10:45 New York
            t.tick("regular", [])
            orders.append(list(sent))
            for px in falls:
                before = len(sent)
                b.prices.px["H2"] = px
                clock["t"] += 60
                t.tick("regular", [])
                orders.append(sent[before:])
            followed.append({k: (p.get("entry"), p.get("stop"), p.get("rebuild_tried")) for k, p in t.state["positions"].items()})
        except Exception as e:
            errs.append(repr(e)[:200])
        got.append(orders)
    sale = [("H2", "sell", 5)]
    check("(r170) [C4] 5 H2 bought by hand, average cost $100, last buy $90 or $110: sold at $79.90, not at $87.00 (X9)",
          not errs and got == [[[], sale], [[], [], sale]], str((got, errs, followed)))
    for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE):
        f.unlink(missing_ok=True)


def r171_tests(base):
    """(r171) "smaller", run 4: signals, weights, lessons and statistics are gone; selling, records and commands stay."""
    import ast
    import contextlib
    import inspect
    import io
    import re
    from . import engine as LM, __main__ as M, robinhood as RH, selloff as SO, setups as SU
    from .brokers import PaperBroker
    from .common import JOURNAL, ROOT
    print(chr(10) + "Signals, weights, lessons and statistics removed (r171):")

    def typed(words):
        """main() with these words as the command line; what it refused or broke with, and what it printed."""
        old = M._ensure_packages, sys_argv(), dict(os.environ)
        out = io.StringIO()
        try:
            M._ensure_packages = lambda: None
            sys_argv(["trader", *words])
            with contextlib.redirect_stdout(out):
                M.main()
        except SystemExit as e:
            return str(e.code or ""), out.getvalue()
        except Exception as e:
            return "error: " + repr(e), out.getvalue()
        finally:
            M._ensure_packages = old[0]
            sys_argv(old[1])
            os.environ.clear()
            os.environ.update(old[2])
        return "", out.getvalue()

    gone = ("learnshadow", "backtest")
    folder = Path(__file__).resolve().parent
    there = [f"{n}.py" for n in gone if (folder / f"{n}.py").exists()]
    imports = []
    for f in sorted(folder.glob("*.py")):
        if f.stem in gone:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Import):
                named = [a.name.split(".")[1] for a in node.names if a.name.startswith("trader.")]
            elif isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").split(".")[0] == "trader"):
                mod = (node.module or "").split(".")
                mod = mod[1:] if mod[0] == "trader" else mod
                named = [mod[0]] if mod and mod[0] else [a.name for a in node.names]
            else:
                continue
            imports += [f"{f.name}:{node.lineno} {x}" for x in named if x in gone]

    def never(*a, **k):                        # a command that is still there must reach neither Robinhood nor anything else
        raise RuntimeError("the command ran")
    stubs = [(o, n, getattr(o, n)) for o, n in ((RH, "RobinhoodBroker"), (M, "cmd_show"), (M, "cmd_tools")) if hasattr(o, n)]
    known = {}
    try:
        for o, n, _ in stubs:
            setattr(o, n, never)
        if not there and not imports:          # the old commands are only typed once their files are gone
            for word in ("show", "bars", "tools"):
                said, printed = typed([word])
                if "Unknown command" not in said or printed:
                    known[word] = (said[:120], printed[:120])
    finally:
        for o, n, real in stubs:
            setattr(o, n, real)
    check("(r171) [C1] learnshadow and backtest are not in trader/, nothing imports them, and show, bars and tools are "
          "unknown commands", not there and not imports and not known, str((there, imports[:8], known)))

    ny = _ZoneInfo("America/New_York")
    clock = {"t": dt.datetime(2026, 11, 18, 11, 0, tzinfo=ny).timestamp()}           # a Wednesday, regular hours
    bought_at = dt.datetime(2026, 11, 17, 15, 51, tzinfo=ny).timestamp()
    data = LM.TRADES_FILE.parent

    def clean():
        for f in (LM.STATE_FILE, _state_copy(LM.STATE_FILE), LM.GUARD_FILE(), LM.TRADES_FILE, PAPER_FILE,
                  data / "learn_weights.json", data / "lessons.json"):
            f.unlink(missing_ok=True)

    def position(**more):
        """A filled sell-off position of 5 S1 bought at $100 the day before."""
        return {"entry": 100.0, "at": bought_at, "kind": "sell-off", "ekind": SO.EKIND, "policy": SO.POLICY, "qty": 5,
                "filled": True, "cost_confirmed": True, "entry_context": {"features": {}, "levels": {}},
                "id": f"S1-{int(bought_at)}", **more}

    def state(**more):
        LM.STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LM.STATE_FILE.write_text(json.dumps({"positions": {"S1": position(**more.pop("fields", {}))}, **more}))

    def start(px):
        """A trader with the delivered settings on a paper account that holds 5 S1; nothing from outside."""
        cfg = copy.deepcopy(base)
        cfg["sessions"] = ["regular"]
        cfg["management"] = {k: v for k, v in cfg.get("management", {}).items() if k not in ("setups", "entry_mode", "exit_mode")}
        b = PaperBroker(5000.0, Prices({"S1": px, "SPY": 600.0, "QQQ": 600.0}))
        b.acct["positions"] = {"S1": {"qty": 5, "avg_cost": 100.0}}
        b.prev_close = lambda s_: {"S1": 100.0}.get(s_, 600.0)
        b.spread_pct = lambda s_: 0.001
        sent, fills, real = [], [], b.place_order

        def place(s_, side, qty, limit, session="regular"):
            sent.append((s_, side, qty))
            r = real(s_, side, qty, limit, session)
            fills.append(r.fill_price)
            return r
        b.place_order = place
        known_ = inspect.signature(LM.Engine.__init__).parameters       # the bar loaders are gone with r171
        loaders = {k: (lambda s_: []) for k in ("intraday_loader", "daily_loader") if k in known_}
        t = LM.Engine(cfg, b, clock=lambda: clock["t"],
                           et_now=lambda: dt.datetime.fromtimestamp(clock["t"], ny), **loaders)
        t.gd_ranges_loader = t.so_liquid_loader = t.so_beta_loader = lambda syms: {}
        t.overnight_reader, t.gd_pool_fetch, t.login_expiry_reader = (lambda: None), (lambda: []), (lambda: None)
        return t, b, sent, fills

    # [C2] the stop at -20% (X4), the trade record and report
    def rows():
        return [json.loads(x) for x in LM.TRADES_FILE.read_text().splitlines() if x.strip()] if LM.TRADES_FILE.exists() else []
    journal = JOURNAL.read_bytes() if JOURNAL.exists() else None
    sent, fills, got, report, err = [], [], [], ("", ""), ""
    try:
        clean()
        JOURNAL.unlink(missing_ok=True)
        state()
        t, b, sent, fills = start(79.90)
        t.tick("regular", [])
        got = rows()
        report = typed(["report"])
    except Exception as e:
        err = repr(e)[:200]
    finally:
        if journal is None:
            JOURNAL.unlink(missing_ok=True)
        else:
            JOURNAL.write_bytes(journal)
    px = fills[0] if fills and fills[0] else 0.0
    pnl = round(5 * (px - 100.0), 2)
    r = got[0] if len(got) == 1 else {}
    check("(r171) [C2] 5 S1 bought at $100, price $79.90: one sell order for 5 and one closed trade with the sale price, "
          "profit and a stop reason (X4)",
          not err and sent == [("S1", "sell", 5)] and 0 < px <= 80.0
          and (r.get("status"), r.get("ticker"), r.get("entry"), r.get("qty"), r.get("exit"), r.get("pnl"))
          == ("closed", "S1", 100.0, 5, px, pnl) and str(r.get("why")).startswith("stop:"), str((err, sent, fills, got)))
    text = report[1]
    check("(r171) [C2] report then shows 1 completed trade, 0 wins, 1 loss and that amount as realized profit",
          not report[0] and bool(re.search(r"Completed trades:\s+1\s+\(wins 0, losses 1,", text))
          and bool(re.search(r"Realized P&L:\s+" + re.escape(f"${pnl:,.2f}"), text)), str((report[0], text)))

    # [C3] a state file and the other files as r166 left them
    old_weights = json.dumps({"groups": {"regular": {"near_vwap": 0.5}, "extended": {"near_vwap": -0.5}}, "updates": 3})
    old_lessons = json.dumps([{"text": "an old lesson"}])
    held, seen, early, late, after, err = None, [], None, None, None, ""
    try:
        clean()
        data.mkdir(parents=True, exist_ok=True)
        (data / "learn_weights.json").write_text(old_weights)
        (data / "lessons.json").write_text(old_lessons)
        state(fields={"assessments": [], "pstate": "hold", "daytype": "neutral", "stop": 91.0, "high": 101.0},
              picks=[], pick=None, cooldown={}, day="2026-11-17", daytype={"now": "neutral"}, policies={}, macro={}, orb={})
        t, b, sent, fills = start(80.10)
        p = t.state["positions"].get("S1") or {}
        held = (p.get("qty"), p.get("entry"))
        t.tick("regular", [])
        seen.append(list(sent))
        early = (data / "learn_weights.json").read_text()
        b.prices.px["S1"] = 79.90
        clock["t"] += 60
        t.tick("regular", [])
        seen.append(list(sent))
        late = (data / "lessons.json").read_text()
        clock["t"] += 60
        t.tick("regular", [])                               # one more reading after the sale (C5)
        after = (data / "learn_weights.json").read_bytes()
    except Exception as e:
        err = repr(e)[:200]
    check("(r171) [C3] the state file of r166: 5 S1 at $100 are there after the start; no order at $80.10, one sell order "
          "for 5 at $79.90 (O9, X4)",
          not err and held == (5, 100.0) and seen == [[], [("S1", "sell", 5)]], str((err, held, seen)))
    check("(r171) [C3] the old files are left alone: weights up to the sale, lessons also after it",
          not err and early == old_weights and late == old_lessons, str((err, early, late)))
    check("(r171) [C5] after the sale the weights file is byte for byte as before",
          not err and seen == [[], [("S1", "sell", 5)]] and after == old_weights.encode(), str((err, seen, after)))

    # [C4] the commands that stay, on old and new records
    old_trade = {"status": "closed", "ticker": "OLD", "id": "OLD-1", "kind": "pullback in momentum", "ekind": None,
                 "entry": 10.0, "qty": 1, "exit": 10.5, "pnl": 0.5, "return_pct": 5.0, "why": "take profit",
                 "entry_context": {"features": {"near_vwap": True}, "levels": {"vwap": 10.0}}, "assessments": [{"a": 1}],
                 "approx_context": False, "spread_pct": 0.001, "day_pct": 1.0, "vs_spy": 0.5,
                 "closed": "2026-11-05T15:00+00:00"}
    new_trade = {"status": "closed", "ticker": "NEW", "id": "NEW-1", "kind": "sell-off", "ekind": SO.EKIND, "entry": 100.0,
                 "qty": 5, "exit": 101.0, "pnl": 5.0, "return_pct": 1.0, "why": "time: held", "spread_pct": 0.001,
                 "closed": "2026-11-17T20:55+00:00"}
    run_info = ROOT / "run_info.json"
    info = run_info.read_bytes() if run_info.exists() else None
    said, err = {}, ""
    try:
        clean()
        state()
        LM.TRADES_FILE.write_text(json.dumps(old_trade) + "\n" + json.dumps(new_trade) + "\n")
        run_info.write_text(json.dumps({"mode": "paper", "sessions": ["regular"]}))
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        with open(JOURNAL, "a") as f_:
            f_.write(json.dumps({"event": "equity", "value": 5000.0, "ts": "2026-11-18T16:00:00+00:00"}) + "\n")
        for words in (["status"], ["why"], ["report"], []):
            said[" ".join(words) or "(none)"] = typed(words)
    except Exception as e:
        err = repr(e)[:200]
    finally:
        if info is None:
            run_info.unlink(missing_ok=True)
        else:
            run_info.write_bytes(info)
        if journal is None:
            JOURNAL.unlink(missing_ok=True)
        else:
            JOURNAL.write_bytes(journal)
    broke = {k: e for k, (e, out) in said.items() if e or not out.strip()}
    check("(r171) [C4] status, why, report and the call without a command print their text without an error",
          not err and len(said) == 4 and not broke, str((err, broke)))
    status = said.get("status", ("", ""))[1]
    check("(r171) [C4] status names the open position with its number of shares",
          any(re.search(r"\bS1\b.*(?<![\d.])5(?![\d.])", x) for x in status.splitlines()), status[:300])
    clean()

    # [C6] the weekend times on a day with a 13:00 close (Friday 11-27)
    got, err = [], ""
    try:
        got = [_friday(LM, dt.datetime(2026, 11, 27, h, m, tzinfo=ny)) for h, m in ((12, 29), (12, 31), (12, 51))]
    except Exception as e:
        err = repr(e)[:200]
    check("(r171) [C6] Friday 11-27 with a 13:00 close: nothing at 12:29, no buys at 12:31, sell at 12:51 (X8, H3)",
          not err and got == [None, "no_buys", "flatten"], str((err, got)))

    # [C7] the setting that stops all buys
    both = [SU.enabled({"management": {"entry_mode": "playbook", **more}}) for more in ({}, {"setups": ["selloff"]})]
    check("(r171) [C7] entry_mode playbook: no setup is enabled, without a list of setups and with setups: [selloff]",
          both == [[], []], str(both))


def _c1_173(base):
    """A buy without an answer: L1's buy gets no answer and is never listed (the error comes 30 s after it was sent)."""
    w = _Shop166(base)
    w.trouble = {"L1": "lost"}
    w.at(15, 50).go(15, 58)
    buys = w.sent(side="buy")
    first = w.sent("L1", "buy")[0]["sent_at"]
    others = [o for o in buys if o["sym"] != "L1"]
    next_ = min((o["sent_at"] for o in others), default=0)
    read = any(c_[0] == "get_equity_orders" and first + 50 <= t_ <= next_ for t_, c_ in zip(w.times, w.calls))
    ok = (next_ >= first + 50 and read and len(w.sent("L1")) == 1 and not w.pos_("L1")
          and w.held() == _tens([f"L{i_}" for i_ in range(2, 7)]) and all(o["sent_at"] < w.ts(15, 57) for o in buys))
    return ok, ([(o["sym"], o["q"], round(o["sent_at"] - first)) for o in buys], w.held())


def _c2_173(base):
    """A sale without an answer: 10 L1 at $100, $79 on 12-16 at 11:00; the sale gets no answer and is never listed."""
    w = _owns(base)
    w.px.update(SPY=600.0, L1=79.0)
    w.trouble = {"L1": ["lost"]}
    most = []
    w.at(11, 0, day=16).go(11, 5, day=16, each=lambda: most.append(len(w.open_orders("L1"))))
    s = w.sent("L1", "sell")
    first = s[0]["sent_at"]
    second = s[1]["sent_at"] if len(s) > 1 else 0
    read = any(c_[0] == "get_equity_orders" and first + 50 <= t_ <= second for t_, c_ in zip(w.times, w.calls))
    rows = [r[:2] for r in _closed_trades(w)]
    ok = ([o["q"] for o in s] == [10.0, 10.0] and second >= first + 50 and read and rows == [("L1", 10.0)]
          and max(most) <= 1 and not w.held().get("L1"))
    return ok, ([(o["q"], round(o["sent_at"] - first)) for o in s], rows, w.held())


def _c3_173(base):
    """A restart with an open order: L1's buy is listed, nothing filled; killed before the reply, restarted at 15:52."""
    w = _Shop166(base)
    w.trouble = {"L1": ("kill", "rests")}
    w.at(15, 50).go(15, 51)
    n = len(w.calls)
    w.restart(15, 52).go(15, 55)
    after = [c_[0] for c_ in w.calls[n:]]
    order = after.index("place_equity_order") if "place_equity_order" in after else len(after)
    read_first = "get_equity_positions" in after[:order] and "get_equity_orders" in after[:order]
    before = (len(w.sent("L1")), [o["sym"] for o in w.sent(side="buy")])
    w.fill(w.sent("L1", "buy")[0])
    w.go(15, 58)
    p = w.pos_("L1")
    five = [f"L{i_}" for i_ in range(1, 6)]
    ok = (read_first and before == (1, five) and w.held() == _tens(five) and p.get("ekind") == "selloff"
          and p.get("qty") == 10 and p.get("policy") == "so_5d" and len(w.sent(side="buy")) == 5)
    return ok, (read_first, before, w.held(), p.get("ekind"), p.get("qty"), p.get("policy"))


def _split_173(base, qty, cost, new_qty, new_cost, ratio, above, below):
    """A sell-off pick of qty L1 at cost; on 12-16 at 10:01 the account shows new_qty at new_cost."""
    w = _owns(base)
    w.pos["L1"], w.avg["L1"], w.px["L1"], w.px["SPY"] = float(qty), cost, cost, 600.0
    p = w.t.state["positions"]["L1"]
    p.update(qty=qty, entry=cost)
    p.pop("stop", None)
    p.pop("stop_px", None)
    with w.quiet():
        w.t._save()
    w.at(10, 0, day=16).go(10, 1, day=16)
    mark = _mark165()
    w.pos["L1"], w.avg["L1"], w.px["L1"] = float(new_qty), new_cost, new_cost
    w.go(10, 3, day=16)
    p = w.t.state["positions"].get("L1") or {}
    ratios = [e.get("ratio") for e in _events165("stock_split", mark) if e.get("ticker") == "L1"]
    changed = (p.get("qty") == new_qty and abs(float(p.get("entry") or 0) - new_cost) < 1e-9 and ratios == [ratio]
               and not w.sent() and not _closed_trades(w))
    w.px["L1"] = above
    w.go(10, 5, day=16)
    held_ = not w.sent()
    w.px["L1"] = below
    w.go(10, 8, day=16)
    sales = [o["q"] for o in w.sent("L1", "sell")]
    return changed and held_ and sales == [float(new_qty)], (p.get("qty"), p.get("entry"), ratios, held_, sales)


def r173_tests(base):
    """(r173) RULES.md O6 (every order acknowledged) and X10 (Robinhood's number of shares and cost count)."""
    print(chr(10) + "One order rule, one share rule (r173):")
    for cid, text, fn in (
            ("C1", "a buy without an answer, never listed: no other buy until the list was read 20 s after the error; then L1 is "
                   "not bought, L2 to L6 with 10 each before 15:57 (O6, O2, E6)", _c1_173),
            ("C2", "a sale without an answer, never listed: a second sale of 10 only after the list was read 20 s after the error; "
                   "one trade of 10 shares; never two sales open (O6, X4)", _c2_173),
            ("C3", "restart with L1's buy open: account and order list read before any order; one L1 order; L2 to L5 bought; "
                   "filled, L1 is a sell-off pick of 10 (O6)", _c3_173),
            ("C4", "split: 8 at $100 become 10 at $80: ratio 1.25, stop $64, no order, no trade; $64.20 kept, $63.80 all 10 sold "
                   "(X10, X4)", lambda b: _split_173(b, 8, 100.0, 10, 80.0, 1.25, 64.2, 63.8)),
            ("C5", "reverse split: 10 at $10 become 1 at $100: ratio 0.1, stop $80, no order, no trade; $80.20 kept, $79.80 sold "
                   "(X10, X4)", lambda b: _split_173(b, 10, 10.0, 1, 100.0, 0.1, 80.2, 79.8))):
        try:
            ok, detail = fn(base)
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)
        check(f"(r173) [{cid}] {text}", ok, str(detail)[:500])

    class Wire(_Shop):
        """_Shop plus: prices that change at a time, a time an order goes out at, SPY's previous close, account readings
        without a stock."""

        def call(self, name, args):
            for t_, s_, px in self.moves:
                if self.now >= t_:
                    self.px[s_] = px
            if name == "place_equity_order" and args["symbol"] in self.send_at:
                self.now = max(self.now, self.send_at.pop(args["symbol"]))
            out = super().call(name, args)
            if name == "get_equity_quotes" and self.spy_prev:
                for r_ in out["results"]:
                    if r_["symbol"] == "SPY":
                        r_["adjusted_previous_close"] = str(self.spy_prev)
            if name == "get_equity_positions" and self.blank and self.now >= self.blank[1]:
                sym, _from, count = self.blank
                self.looks.append((self.now, sym in self.t.state["positions"]))
                if count is None or len(self.looks) <= count:
                    out["data"]["positions"] = [r_ for r_ in out["data"]["positions"] if r_["symbol"] != sym]
            return out

    def wire(w):
        w.__class__ = Wire
        w.moves, w.send_at, w.spy_prev, w.blank, w.looks = [], {}, None, None, []
        return w

    def reads(w, sym, since):
        """Times of the readings of the order list that cover sym, from `since` on."""
        return [t_ for t_, c_ in zip(w.times, w.calls) if c_[0] == "get_equity_orders" and c_[1] in (None, sym) and t_ >= since]

    def c101():
        w = wire(_owns(base, ("M1",), bought=14, cash=23000.0 - 950.0))
        w.px.update(M1=95.0, SPY=592.8)
        w.trouble = {"L1": "lost"}
        w.send_at = {"L1": w.ts(15, 50, 10)}
        w.moves = [(w.ts(15, 52), "M1", 79.0)]

        def unreadable(o):
            if o["sym"] == "L1":
                w.list_reply = RuntimeError("get_equity_orders: API error 502: <html>502 Bad Gateway</html>")
        w.on_place = unreadable
        w.at(15, 50).go(16, 0)
        buy = [o["q"] for o in w.sent("L1", "buy")]
        sales = [(o["q"], o["sent_at"]) for o in w.sent("M1", "sell")]
        ok = (buy == [10.0] and len(sales) == 1 and sales[0][0] == 10.0 and w.ts(15, 52) <= sales[0][1] < w.ts(16, 0))
        return ok, (buy, [(q, round(t_ - w.ts(15, 50))) for q, t_ in sales])

    def c102():
        w = wire(_owns(base))
        w.px.update(SPY=600.0)
        w.trouble = {"L1": ["lost", "rests ok"]}                      # the second sale stays open: the account keeps 10
        w.moves = [(w.ts(9, 59, 58, day=16), "L1", 79.0)]
        w.send_at = {"L1": w.ts(10, 0, day=16)}
        w.at(9, 59, 58, day=16).go(10, 0, 32, day=16, step=1)
        w.restart(10, 0, 35, day=16)
        due, at_read = w.ts(10, 0, 50, day=16), []

        def look():
            if not at_read and reads(w, "L1", due):
                at_read.append(len(w.sent("L1", "sell")))
        w.go(10, 1, 30, day=16, step=1, each=look)
        s = w.sent("L1", "sell")
        ok = (len(s) == 2 and s[0]["sent_at"] < w.ts(10, 0, 1, day=16) and s[1]["q"] == 10.0 and s[1]["sent_at"] >= due
              and at_read == [2] and s[1]["sent_at"] > reads(w, "L1", due)[0])
        return ok, ([(o["q"], round(o["sent_at"] - w.ts(10, 0, day=16), 1)) for o in s], at_read)

    def c103(last):
        """last: how many of the new readings are without L1 (None: all of them)."""
        w = wire(_owns(base, spy=600.0))
        w.px.update(SPY=606.0, L1=103.0)
        w.spy_prev = 606.0 / 1.002
        w.trouble = {"L1": ["lost", "rests ok"] if last is None else ["lost"]}      # (b) the second sale fills at once
        w.blank = ("L1", w.ts(15, 50, 45, day=22), last)
        after, at_send = [], []                                       # at_send: (L1 held, new readings so far) per order
        w.on_place = lambda o: at_send.append(("L1" in w.t.state["positions"], len(w.looks)))

        def look():
            if not after and len(w.looks) >= 3:
                after.append("L1" in w.t.state["positions"])
        w.at(15, 49, 55, day=22).go(15, 50, 10, day=22, step=1, each=look)
        w.go(15, 55, day=22, each=look)
        s = w.sent("L1", "sell")
        detail = ([(o["q"], round(o["sent_at"] - w.ts(15, 50, day=22), 1)) for o in s], len(w.looks), after,
                  [held for _t, held in w.looks[:4]])
        if len(w.looks) < 3 or not s or s[0]["sent_at"] >= w.ts(15, 50, 2, day=22):
            return False, detail
        third, still = w.looks[2]                                     # still: the position after R2
        if last is None:
            ok = len(s) == 1 and still and after == [False] and "L1" not in w.t.state["positions"]
        else:
            ok = (still and len(s) == 2 and s[1]["q"] == 10.0 and s[1]["sent_at"] > third
                  and s[1]["sent_at"] >= w.ts(15, 50, 50, day=22) and at_send[1][0] and at_send[1][1] >= 3
                  and s[1]["state"] == "filled" and s[1]["got"] == 10.0 and "L1" not in w.t.state["positions"])
            detail += (at_send,)
        return ok, detail

    def c105():
        w = wire(_owns(base, spy=600.0))
        w.px.update(SPY=600.0, L1=99.0)
        mark = _mark165()
        w.at(15, 50, day=16).go(15, 52, day=16)
        w.at(11, 0, day=17)
        w.pos["L1"], w.avg["L1"] = 15.0, 98.0
        w.go(11, 3, day=17)
        p = dict(w.t.state["positions"].get("L1") or {})
        why = [e for e in _events165("position_changed", mark) if e.get("ticker") == "L1"
               and "changed by Robinhood" in json.dumps(e)]
        taken = (p.get("qty") == 15 and abs(float(p.get("entry") or 0) - 98.0) < 1e-9 and bool(why) and not w.sent())
        for day in (17, 18):
            w.at(15, 50, day=day).go(15, 52, day=day)
        w.px["SPY"] = 603.0
        w.at(15, 50, day=21).go(15, 52, day=21)
        w.px["SPY"], w.spy_prev = 606.0, 603.0
        w.at(15, 49, day=22).go(15, 58, day=22)
        s = w.sent()
        ok = (taken and [(o["sym"], o["side"], o["q"]) for o in s] == [("L1", "sell", 15.0)]
              and w.ts(15, 50, day=22) <= s[0]["sent_at"] < w.ts(15, 51, day=22))
        return ok, (p.get("qty"), p.get("entry"), len(why), [(o["sym"], o["side"], o["q"], o["sent_at"]) for o in s])

    for cid, text, fn in (
            ("C101", "L1's buy without an acknowledgement, order list unreadable: M1 at $79 is still sold, one order for 10 "
                     "from 15:52 on (O6, X4)", c101),
            ("C102", "sale without an answer, restart: no second sale before 20 s after the error; one for 10 with the first "
                     "list reading from then on (O6)", c102),
            ("C103", "day-5 sale without an answer, 3 readings without L1: no second sale; there after R2, ended after R3 "
                     "(X12, O6)", lambda: c103(None)),
            ("C107", "2 readings without L1, then 10 again: L1 stays; one second sale of 10 after R3, not before 15:50:50, "
                     "filled, L1 ended (X12, O6)", lambda: c103(2)),
            ("C105", "Robinhood shows 15 L1 at $98: taken over as changed by Robinhood, nothing sent; one sale of 15 on 12-22 "
                     "at 15:50 (X10, X1)", c105)):
        try:
            ok, detail = fn()
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)
        check(f"(r173) [{cid}] {text}", ok, str(detail)[:500])


class _Shop174(_Shop):
    """(r174) _Shop plus: a start time of the case, SPY's closes day by day, the picks of each day, events at a time of the
    virtual clock (shares moved into the account, price changes) and shares without an average cost."""

    def __init__(self, base, start, spy, picks=None, cash=0.0, pos=(), avg=(), prices=(), early=(), broken=False,
                 overnight=False):
        self.begun, self.broken, self.overnight = False, broken, overnight
        self.first_day, hm = start[0], start[1:]
        self.start_hm = hm
        self.closes = dict(spy)                  # {day of December: SPY's close, also its price all that day}
        self.early = dict(early)                 # {day: SPY's price before 15:49}
        self.picks = dict(picks or {})
        self.names = list(self.picks.get(self.first_day, []))
        self.start_px = dict(prices)
        self.due, self.nocost = [], set()
        super().__init__(base, cash=cash, pos=pos, avg=avg)

    def clean(self):
        from . import engine as LM
        super().clean()
        for n_ in ("money.json", "money_answer.json"):
            (LM.STATE_FILE.parent / n_).unlink(missing_ok=True)
        _clear165()

    def start(self):
        if not self.begun:
            self.begun = True
            self.now = self.ts(*self.start_hm, day=self.first_day)
            self.px = {**{f"L{i_}": 100.0 for i_ in range(1, 10)}, **self.start_px, "SPY": self.spy_now(), "QQQ": 500.0}
            self.cfg["management"].update(max_position_pct=1.0, max_total_pct=1.0)          # L4: 100% / 100%
            if self.overnight:                   # the account is also read from Sunday 20:00 on
                self.cfg["sessions"] = self.cfg["sessions"] + ["overnight"]
            if self.broken:                     # neither the state file nor its copy can be read
                for f in (self.LM.STATE_FILE, _state_copy(self.LM.STATE_FILE)):
                    f.write_bytes(b'{"positions": {"L1"')
        super().start()
        self.t.spy_close_loader = self.close_of
        real = self.t.tick

        def tick(_session, news):                # the session is always the one of the virtual clock
            from .common import current_session
            return real(current_session(dt.datetime.fromtimestamp(self.now, self.ny)), news)
        self.t.tick = tick

    def day_(self):
        return dt.datetime.fromtimestamp(self.now, self.ny)

    def spy_now(self):
        m = self.day_()
        if m.day in self.early and (m.hour, m.minute) < (15, 49):
            return self.early[m.day]
        return self.closes[max([d for d in self.closes if d <= m.day] or [min(self.closes)])]

    def spy_prev(self):
        m = self.day_()
        return self.closes[max([d for d in self.closes if d < m.day] or [min(self.closes)])]

    def close_of(self, d):
        m = self.day_()
        if d.month == 12 and (d.day < m.day or (d.day == m.day and m.hour >= 16)):
            return self.closes.get(d.day)
        return None

    def fire(self):
        for e in [e for e in self.due if e[0] <= self.now]:
            self.due.remove(e)
            e[1]()

    def call(self, name, args):
        self.fire()
        if name == "get_equity_quotes":
            self.px["SPY"] = self.spy_now()
        out = super().call(name, args)
        if name == "get_equity_quotes":
            for r_ in out["results"]:
                s_ = r_["symbol"]
                if s_ == "SPY":
                    r_["adjusted_previous_close"] = str(self.spy_prev())
                elif s_ in self.start_px:        # a stock that is no pick: it closed at its first price
                    r_["adjusted_previous_close"] = str(self.start_px[s_])
        if name == "get_equity_positions":
            for r_ in out["data"]["positions"]:
                if r_["symbol"] in self.nocost:
                    r_["average_buy_price"] = None
        return out

    # -- what happens in the account and the market
    def when(self, day, h, m, fn):
        self.due.append((self.ts(h, m, day=day), fn))

    def move(self, day, h, m, sym, qty, cost):
        """Shares moved into the account; cost None: Robinhood gives no average cost."""
        def run():
            self.pos[sym] = self.pos.get(sym, 0) + qty
            if cost is None:
                self.nocost.add(sym)
            else:
                self.avg[sym] = float(cost)
        self.when(day, h, m, run)

    def price(self, day, h, m, sym, px):
        self.when(day, h, m, lambda: self.px.__setitem__(sym, px))

    def cost(self, day, h, m, sym, cost):
        def run():
            self.nocost.discard(sym)
            self.avg[sym] = float(cost)
        self.when(day, h, m, run)

    # -- the days
    def days(self, first, last, more=()):
        """The trader runs from `first` to `last` of December: each trading day at 8:05, 9:30, 11:00 and from 15:49 to after
        the close; `more`: {day: [(from, to)]}."""
        more = dict(more)
        for d in range(first, last + 1):
            weekend = dt.date(2026, 12, d).weekday() >= 5
            windows = [] if weekend else [((8, 5), (8, 6)), ((9, 30), (9, 32)), ((11, 0), (11, 3)), ((15, 49), (16, 3))]
            windows += more.get(d, [])
            if windows:
                self.names = list(self.picks.get(d, []))
            for a, b in sorted(windows):
                if self.ts(*b, day=d) > self.now:
                    self.at(*a, day=d)
                    self.go(*b, day=d, each=self.fire)
        return self

    def facts(self, last):
        """The case's result as the trader produced it: (day, what, stock, shares)."""
        day = lambda t_: dt.datetime.fromtimestamp(t_, self.ny).day
        out = [(day(o["sent_at"]), o["side"], o["sym"], float(o["q"])) for o in self.placed]
        for o in self.placed:
            if o["state"] == "cancelled" and o["got"] < o["q"]:
                asked = self.cancel_asked(o)
                out.append((day(asked[0] if asked else o["sent_at"]), "cancel", o["sym"], float(o["q"] - o["got"])))
        out += [(last, "position", s_, round(float(q), 6)) for s_, q in self.pos.items() if abs(q) > 1e-9]
        out += [(day(t_), "told", "", 0.0) for t_, s_ in self.told if "deposit" not in s_.lower()]
        return sorted(out)


def _cases_174(base):
    """(r174) The cases C1 to C27: {case: (rule, text, run)}; run() gives (shop, last day of the case)."""
    def shop(*a, **k):
        return _Shop174(base, *a, **k)

    def one_day(cash, qty, cost, px):
        """12-10 with `qty` L9 moved in on 12-09 at 11:00; SPY 600 -> 593; L1 is the only pick."""
        w = shop((9, 8, 5), {9: 600.0, 10: 593.0}, {10: ["L1"]}, cash=cash, prices={"L9": px})
        w.move(9, 11, 0, "L9", qty, cost)
        return w

    def c1():
        return one_day(5120.0, 50, 100.0, 100.0).days(9, 10), 10

    def c2():
        w = shop((10, 8, 5), {9: 600.0, 10: 593.0}, {10: ["L1"]}, cash=8120.0, prices={"L9": 100.0})
        w.move(10, 11, 0, "L9", 20, 100.0)
        return w.days(10, 10), 10

    def c3():
        w = shop((9, 8, 5), {9: 600.0, 10: 593.0}, {10: ["L1", "L2"]}, cash=1750.0, prices={"L9": 260.0})
        w.move(9, 11, 0, "L9", 85, 250.0)
        w.price(10, 11, 0, "L9", 250.0)

        def placed(o):                                                # L1 fills at once, as every order here
            if o["sym"] == "L1" and o["side"] == "buy":
                w.cash += 190.0                                       # the deposit, at the same moment
        w.on_place = placed
        w.days(9, 9)
        w.names = ["L1", "L2"]
        w.at(8, 5, day=10).go(8, 6, day=10, each=w.fire)
        w.at(9, 30, day=10)                             # L4: set now, 100% / 100% of 1,750 + 85 x 260 = 23,850
        w.cfg["limits"].update(max_position_usd=23850.0, max_total_usd=23850.0)
        return w.days(10, 10), 10

    def c4():
        spy = {7: 600.0, 8: 600.0, 9: 602.0, 10: 604.0, 11: 606.0, 14: 608.0, 15: 610.0}
        w = shop((8, 10, 0), spy, cash=9720.0, pos={"L1": 4}, avg={"L1": 100.0}, prices={"L1": 100.0}, broken=True)
        return w.days(8, 15, more={8: [((10, 0), (10, 2))]}), 15

    def c5():
        spy = {7: 600.0, 8: 593.0, 9: 596.0, 10: 599.0, 11: 602.0, 14: 605.0, 15: 608.0}
        w = shop((8, 10, 0), spy, {8: ["L1"]}, cash=8120.0, pos={"L9": 20}, avg={"L9": 100.0}, prices={"L9": 100.0})
        return w.days(8, 15, more={8: [((10, 0), (10, 2))]}), 15

    def c6():
        w = shop((9, 8, 5), {8: 600.0, 9: 600.0, 10: 600.0, 11: 600.0}, cash=9120.0, prices={"L9": 100.0})
        w.move(9, 11, 0, "L9", 10, 100.0)
        return w.days(9, 11), 11

    def c7():
        spy = {4: 600.0, 7: 600.0, 8: 601.0, 9: 602.0, 10: 603.0, 11: 604.0, 14: 605.0}
        w = shop((7, 8, 5), spy, cash=10000.0, prices={"L9": 100.0})
        w.move(7, 11, 0, "L9", 1, 100.0)
        return w.days(7, 14), 14

    def c8():
        w = one_day(4000.0, 60, 100.0, 100.0)
        w.price(10, 11, 0, "L9", 88.0)
        return w.days(9, 10), 10

    def c9():
        w = shop((7, 8, 5), {4: 600.0, 7: 600.0, 8: 600.0, 9: 600.0}, cash=9120.0, prices={"L9": 100.0})
        w.move(7, 11, 0, "L9", 10, 100.0)
        w.price(8, 17, 0, "L9", 75.0)
        return w.days(7, 9, more={8: [((17, 0), (17, 3))]}), 9

    def c10():
        spy = {2: 600.0, 3: 593.0, 4: 596.0, 7: 599.0, 8: 602.0, 9: 605.0, 10: 608.0, 11: 600.0}
        w = shop((3, 8, 5), spy, {3: ["L1"], 11: ["L2"]}, cash=10120.0, prices={"L9": 100.0})
        w.move(11, 10, 0, "L9", 23, 100.0)
        return w.days(3, 11, more={11: [((10, 0), (10, 3))]}), 11

    def c11():
        w = shop((9, 8, 5), {9: 600.0, 10: 593.0, 11: 586.0}, {10: ["L1"], 11: ["L2"]}, cash=5120.0, prices={"L9": 100.0})
        w.move(9, 11, 0, "L9", 50, 100.0)
        w.trouble = {"L1": "refused"}
        w.price(11, 9, 30, "L9", 146.0)
        return w.days(9, 11), 11

    def c12():
        from . import setups as SU
        w = shop((9, 8, 5), {9: 600.0, 10: 593.0, 11: 586.0}, {10: ["L1"], 11: ["L2"]}, cash=5120.0, prices={"L9": 100.0})
        w.move(9, 11, 0, "L9", 50, 100.0)
        w.days(9, 9)
        w.names = ["L1"]
        w.at(8, 5, day=10).go(8, 6, day=10, each=w.fire)
        w.at(9, 35, day=10)                              # the gap-down setup's buy of 4 L1 at $100, in account and records
        w.cash, w.pos["L1"], w.avg["L1"] = w.cash - 400.0, 4.0, 100.0
        w.t.state["positions"]["L1"] = {
            "entry": 100.0, "at": w.now, "kind": "gapdown", "ekind": "gapdown", "policy": SU.BY_EKIND["gapdown"].POLICY,
            "qty": 4, "filled": True, "cost_confirmed": True, "pstate": {}, "spy_entry": 600.0, "last_assess": 0,
            "id": "L1-r174", "entry_context": {"features": {}, "levels": {}}}
        with w.quiet():
            w.t._save()
        w.at(15, 49, day=10)
        w.go(16, 3, day=10, each=w.fire)
        w.price(11, 9, 30, "L9", 146.0)
        return w.days(11, 11), 11

    def c13():
        spy = {2: 600.0, 3: 600.0, 4: 605.0, 7: 610.0, 8: 615.0, 9: 620.0, 10: 613.0}
        w = shop((3, 8, 5), spy, {10: ["L2"]}, cash=9120.0, prices={"L9": 100.0})
        w.move(3, 11, 0, "L9", 10, None)
        return w.days(3, 10), 10

    def stop(cost, before, after):
        w = shop((7, 8, 5), {4: 600.0, 7: 600.0, 8: 600.0}, cash=10000.0, prices={"L9": before})
        w.move(7, 11, 0, "L9", 100, cost)
        w.price(8, 11, 0, "L9", after)
        return w.days(7, 8), 8

    def late(before, spy, last):
        """10 L9 at $100 moved in on 12-08 at 11:00, SPY at `before` then; `spy`: closes from 12-07 on."""
        w = shop((8, 8, 5), spy, cash=9000.0, prices={"L9": 100.0}, early={8: before})
        w.move(8, 11, 0, "L9", 10, 100.0)
        return w.days(8, last), last

    def c16():
        spy = {7: 595.0, 8: 590.0, 9: 592.0, 10: 594.0, 11: 596.0, 14: 598.0, 15: 595.0}
        return late(600.0, spy, 15)

    def c17():
        spy = {7: 600.0, 8: 600.0, 9: 598.0, 10: 597.0, 11: 598.0, 14: 599.0, 15: 595.0, 16: 597.0, 17: 598.0, 18: 600.0,
               21: 601.0, 22: 602.0}
        return late(590.0, spy, 22)

    def c18():
        spy = {11: 600.0, 14: 598.0, 15: 596.0, 16: 594.0, 17: 592.0, 18: 590.0}
        w = shop((11, 8, 5), spy, cash=9000.0, prices={"L9": 100.0}, overnight=True)
        w.move(13, 20, 30, "L9", 10, 100.0)
        return w.days(11, 18, more={13: [((20, 30), (20, 32))]}), 18

    def room(cash, cost):
        spy = {3: 600.0, 4: 600.0, 7: 600.0, 8: 600.0, 9: 600.0, 10: 593.0}
        w = shop((4, 8, 5), spy, {10: ["L1"]}, cash=cash, prices={"L9": 100.0})
        w.move(4, 11, 0, "L9", 98, cost)
        return w.days(4, 10), 10

    def c21():
        spy = {4: 600.0, 7: 600.0, 8: 601.0, 9: 602.0, 10: 603.0, 11: 604.0, 14: 605.0}
        w = shop((7, 8, 5), spy, cash=9120.0, prices={"L9": 100.0})
        w.move(7, 11, 0, "L9", 10, None)
        w.price(8, 11, 0, "L9", 50.0)
        return w.days(7, 14), 14

    def c22():
        w = shop((7, 8, 5), {4: 600.0, 7: 600.0, 8: 600.0, 9: 621.0}, cash=9120.0, prices={"L9": 100.0})
        w.move(7, 11, 0, "L9", 10, None)
        return w.days(7, 9), 9

    def c23():
        w = shop((7, 8, 5), {4: 600.0, 7: 600.0, 8: 600.0, 9: 600.0}, cash=9120.0, prices={"L9": 100.0})
        w.move(7, 11, 0, "L9", 10, None)
        w.price(8, 11, 0, "L9", 75.0)
        w.cost(9, 11, 0, "L9", 100.0)
        return w.days(7, 9), 9

    def c24():
        spy = {3: 600.0, 4: 600.0, 7: 600.0, 8: 600.0, 9: 600.0, 10: 593.0}
        w = shop((4, 8, 5), spy, {10: ["L1"]}, cash=320.0, prices={"L9": 200.0, "L8": 200.0})
        w.move(4, 11, 0, "L9", 1, None)
        w.move(8, 11, 0, "L8", 48, 200.0)
        w.cost(9, 11, 0, "L9", 160.0)
        return w.days(4, 10), 10

    def c25():
        spy = {4: 600.0, 7: 600.0, 8: 601.0, 9: 602.0, 10: 603.0, 11: 604.0, 14: 605.0, 15: 606.0, 16: 607.0}
        w = shop((7, 8, 5), spy, cash=9120.0, prices={"L9": 100.0})
        w.move(7, 11, 0, "L9", 10, None)
        w.cost(9, 11, 0, "L9", 100.0)
        return w.days(7, 16), 16

    def c27():
        spy = {2: 600.0, 3: 600.0, 4: 605.0, 7: 610.0, 8: 615.0, 9: 620.0, 10: 613.0}
        w = shop((3, 8, 5), spy, {10: ["L1"]}, cash=10120.0, prices={"L9": 100.0})
        w.move(3, 11, 0, "L9", 0.5, 100.0)
        return w.days(3, 10), 10

    return {"C1": c1, "C2": c2, "C3": c3, "C4": c4, "C5": c5, "C6": c6, "C7": c7, "C8": c8, "C9": c9, "C10": c10,
            "C11": c11, "C12": c12, "C13": c13, "C14": lambda: stop(0.57, 0.50, 0.456),
            "C15": lambda: stop(10.01, 10.00, 8.01), "C16": c16, "C17": c17, "C18": c18, "C19": lambda: room(320.0, None),
            "C20": lambda: room(60.0, None), "C21": c21, "C22": c22, "C23": c23, "C24": c24, "C25": c25,
            "C26": lambda: room(320.0, 0.0), "C27": c27}


def r174_tests(base):
    """(r174) Every share in the account is the trader's: RULES.md S1, S6, O9, X8, X9, B1, H2 and what follows from them
    (S3, S4, L5, X1-X5, X10). Expected results worked out by hand from the rules and the user's decisions (cases.json)."""
    print(chr(10) + "Every share belongs to the trader (r174):")
    buy, sell, pos, told = (lambda d, s_, q: (d, "buy", s_, float(q))), (lambda d, s_, q: (d, "sell", s_, float(q))), \
        (lambda d, s_, q: (d, "position", s_, float(q))), (lambda d: (d, "told", "", 0.0))
    runs = _cases_174(base)
    for cid, text, want in (
            ("C1", "shares moved in the day before count in the slot: 4 L1 (10,120 / 23) (S1)",
             [buy(10, "L1", 4), pos(10, "L1", 4), pos(10, "L9", 50)]),
            ("C2", "shares transferred in that day count in the slot: 4 L1 (S1, X9)",
             [buy(10, "L1", 4), pos(10, "L1", 4), pos(10, "L9", 20)]),
            ("C3", "a deposit at the fill of L1: 10 L1, then the newest reading, 9 L2 with the cash left (S6, S3)",
             [buy(10, "L1", 10), buy(10, "L2", 9), pos(10, "L1", 10), pos(10, "L2", 9), pos(10, "L9", 85)]),
            ("C4", "state file and copy unreadable: told, the shares are a sell-off position, sold on day 5 from today (O9, X9)",
             [told(8), sell(15, "L1", 4)]),
            ("C5", "state file and copy missing: a fresh start, L1 bought, L9 and L1 sold on day 5 (O9, X9)",
             [buy(8, "L1", 4), sell(15, "L1", 4), sell(15, "L9", 20)]),
            ("C6", "Friday: shares no setup bought stay over the weekend (X8, X9)", [pos(11, "L9", 10)]),
            ("C7", "1 share moved in is a sell-off position: sold on day 5 (X9, X1)", [sell(14, "L9", 1)]),
            ("C8", "account -7.2% through shares moved in: no setup buy (B1)", [pos(10, "L9", 60)]),
            ("C9", "-25% after hours: sold the next day in regular hours (H2, X4)", [sell(9, "L9", 10)]),
            ("C10", "shares taken over do not start the limit on the slot: 5 L2 (S4)",
             [buy(3, "L1", 4), sell(10, "L1", 4), buy(11, "L2", 5), pos(11, "L2", 5), pos(11, "L9", 23)]),
            ("C11", "a rejected first buy does not start the limit: 5 L2 the next day (S4)",
             [buy(10, "L1", 4), buy(11, "L2", 5), pos(11, "L2", 5), pos(11, "L9", 50)]),
            ("C12", "a handover starts the limit: 4 L2 the next day, L1 kept (S4, X5)",
             [buy(11, "L2", 4), pos(11, "L1", 4), pos(11, "L2", 4), pos(11, "L9", 50)]),
            ("C13", "no average cost: sold on day 5, then 4 L2 (X1, X9)",
             [sell(10, "L9", 10), buy(10, "L2", 4), pos(10, "L2", 4)]),
            ("C14", "cost $0.57: sold at $0.456, 20% under, no rounding (X4)", [sell(8, "L9", 100)]),
            ("C15", "cost $10.01: kept at $8.01, not 20% under (X4)", [pos(8, "L9", 100)]),
            ("C16", "SPY's level is that day's close (590), not the price at 11:00: day 5 at 595, sold (X2, X9)",
             [sell(15, "L9", 10)]),
            ("C17", "SPY's level is that day's close (600): day 5 at 595, held to day 10 (X2, X9)", [sell(22, "L9", 10)]),
            ("C18", "moved in on a Sunday: no close of that day, sold on day 5 (X2, X9)", [sell(18, "L9", 10)]),
            ("C19", "cash short, no average cost: no sale to make room, 3 L1 with the cash (L5, S3)",
             [buy(10, "L1", 3), pos(10, "L1", 3), pos(10, "L9", 98)]),
            ("C20", "$60 cash, no average cost: the pick is skipped, nothing sold (S3, L5)", [pos(10, "L9", 98)]),
            ("C21", "no average cost: no stop at -50%, sold on day 5 (X4, X1)", [sell(14, "L9", 10)]),
            ("C22", "no average cost: sold on a +3% day (X3)", [sell(9, "L9", 10)]),
            ("C23", "the cost arrives: the stop counts at once, sold at $75 (X10, X4)", [sell(9, "L9", 10)]),
            ("C25", "the cost arrives, price unchanged: the other exits stay, sold on day 5 (X10, X1)", [sell(14, "L9", 10)]),
            ("C26", "an average cost of $0 is no cost: no sale to make room, 3 L1 (L5)",
             [buy(10, "L1", 3), pos(10, "L1", 3), pos(10, "L9", 98)]),
            ("C27", "half a share is no position: not sold, held, 4 L1 bought (X9)",
             [buy(10, "L1", 4), pos(10, "L1", 4), pos(10, "L9", 0.5)])):
        w = None
        try:
            w, last = runs[cid]()
            got = w.facts(last)
            ok = got == sorted(want) and not w.errors
            detail = f"want {sorted(want)}, got {got} {w.errors[:2]}"
            if cid == "C4":
                detail += f" {[s_[:120] for _t, s_ in w.told]}"
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)
        finally:
            if w:
                w.clean()
        check(f"(r174) [{cid}] {text}", ok, detail[:600])

    w = None
    try:
        w, last = runs["C24"]()
        got, want = w.facts(last), [buy(10, "L1", 3), pos(10, "L1", 3), pos(10, "L9", 1), pos(10, "L8", 48)]
        ok = got == sorted(want) and not w.errors
        detail = f"want {sorted(want)}, got {got} {w.errors[:2]}"
    except (Exception, _Killed) as e:
        ok, detail = False, repr(e)
    finally:
        if w:
            w.clean()
    check("(r174) [C2] the cost arrives: in profit on day 4, nothing sold for the pick, 3 L1 with the cash (X10, S3)",
          ok, detail[:600])

    def split(cash, px, held, new_qty, new_px, value):
        """12-03: the trader itself buys L9, the signal's first pick (account `value`, slot value / 23); 12-04: the case
        starts; 12-07 at 8:00, between two loops: the account shows new_qty at new_px, and so does every price.
        Gives (shop, what was wrong at the start of the case)."""
        w = _Shop174(base, (3, 8, 5), {2: 600.0, 3: 593.0, 4: 600.0, 7: 593.0}, {3: ["L9"], 7: ["L1"]}, cash=value)
        try:
            w.px["L9"], w.start_px["L9"] = px, round(px * 1.1, 2)     # a loser on 12-03, as every pick
            w.days(3, 3)
            w.start_px["L9"] = px                                     # its close of 12-03
            w.days(4, 4)
            g = w.LM.read_json(w.LM.GUARD_FILE(), {}) or {}
            p = w.t.state["positions"].get("L9") or {}
            at_start = (w.cash, w.pos.get("L9"), w.avg.get("L9"), p.get("ekind"), g.get("peak"), g.get("start"))
            wrong = [] if at_start == (cash, held, px, "selloff", value, value) else [at_start]
            w.names = ["L1"]
            w.at(7, 58, day=7).go(7, 59, 30, day=7, each=w.fire)      # the old price is the last one read before 8:00
            w.at(8, 0, day=7)
            w.pos["L9"], w.avg["L9"], w.px["L9"], w.start_px["L9"] = new_qty, new_px, new_px, new_px
            w.t._guard_at = 0                         # the 5-minute breaker check is due in the first loop after the split
            w.go(8, 6, day=7, each=w.fire)
            w.days(7, 7)
        except BaseException:
            w.clean()
            raise
        return w, wrong

    for cid, text, args, want, no_question in (
            ("C28", "1-for-10 reverse split before the open: no money question, peak and day's start stay 4,830, 2 L1 (B5, X10)",
             (4630.0, 20.0, 10.0, 1.0, 200.0, 4830.0), [buy(7, "L1", 2), pos(7, "L1", 2), pos(7, "L9", 1)], True),
            ("C29", "3-for-1 split before the open: peak and day's start stay 4,715, no breaker, 2 L1 (B1, B2)",
             (4286.0, 429.0, 1.0, 3.0, 143.0, 4715.0), [buy(7, "L1", 2), pos(7, "L1", 2), pos(7, "L9", 3)], False)):
        w = None
        try:
            w, wrong = split(*args)
            got = [f for f in w.facts(7) if f[0] >= 4]                # the buy of 12-03 is before the case
            g = w.LM.read_json(w.LM.GUARD_FILE(), {}) or {}
            ends = (g.get("peak"), g.get("start"))
            asked = []
            if no_question:                                           # the status, its records and every message
                got = [f for f in got if f[1] != "told"]              # C28: of all messages only this question counts
                from . import money
                with w.quiet():
                    asked = [x for x in money.status_lines() if "neither" in x.lower()]
                    asked += list((money.load() or {}).get("open", []))
                asked += [s_ for t_, s_ in w.told if t_ >= w.ts(9, 30, day=4) and "deposit" in s_.lower()]
            ok = (not wrong and got == sorted(want) and not w.errors and not asked
                  and all(x is not None and abs(x - args[-1]) < 0.005 for x in ends))
            detail = f"want {sorted(want)}, got {got}, peak/start {ends}, start of case {wrong}, asked {asked} {w.errors[:2]}"
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)
        finally:
            if w:
                w.clean()
        check(f"(r174) [{cid}] {text}", ok, detail[:600])


class _Shop176(_Shop174):
    """(r176) _Shop174 plus: a spread of 0.1% on every quote, and each account reading is noted."""

    def __init__(self, *a, **k):
        self.readings = []                              # (time, L9's price, L1 buy orders sent by then)
        super().__init__(*a, **k)

    def call(self, name, args):
        out = super().call(name, args)
        if name == "get_equity_quotes":
            for r_ in out["results"]:
                px = float(r_["last_trade_price"])
                r_["bid_price"], r_["ask_price"] = f"{px * 0.9995:.4f}", f"{px * 1.0005:.4f}"
        elif name == "get_portfolio":
            self.readings.append((self.now, self.px.get("L9"), len(self.sent("L1", "buy"))))
        return out


def _history_176(base, made, first, l9, cash, picks, ceilings=False):
    """(r176, C1 to C3, C6, C8) The trader is started at 7:30 of `first` December with `cash`, all cash, and itself buys
    1 L9 at `l9` at 15:50 (SPY 607 -> 600); it runs on to the close of 12-15. 12-16: SPY 600, from 15:50 592.80; `picks`.
    `ceilings`: the dollar ceilings are what that start sets with 100% / 100%: the account of that moment.
    Gives (shop, what is not as the case says)."""
    closes = {d: 600.0 for d in range(first, 16)}
    closes.update({{14: 11, 10: 9}[first]: 607.0, 16: 592.8})
    w = _Shop176(base, (first, 7, 30), closes, {first: ["L9"], 16: picks}, cash=cash, early={16: 600.0})
    made.append(w)
    w.px["L9"], w.start_px["L9"] = l9, round(l9 * 1.1, 2)          # a loser on the day it is bought
    if ceilings:
        w.cfg["limits"].update(max_position_usd=cash, max_total_usd=cash)
        w.start()
    w.days(first, first)
    w.start_px["L9"] = l9                                           # its close of that day
    w.days(first + 1, 15)
    have = (round(w.cash, 2), w.pos.get("L9"), w.avg.get("L9"), w.setup("L9"), len(w.sent()))
    wrong = [] if have == (cash - l9, 1, l9, "selloff", 1) else [("before 12-16", have)]
    w.names = list(picks)
    return w, wrong


def _flat_176(base, made, picks):
    """(r176, C4, C5, C7) The trader on 12-15 with $2,300, all cash, no signal that day; the caller goes on from there."""
    w = _Shop176(base, (15, 8, 5), {14: 600.0, 15: 600.0, 16: 592.8}, {16: picks}, cash=2300.0, early={16: 600.0})
    made.append(w)
    return w


def _files_176(w):
    """(r176, C4, C5) At the end of 12-15: state file and copy there, no position, no order, peak $2,300."""
    with w.quiet():
        w.t._save()                                                  # both files are there, whatever the day saved
    g = w.LM.read_json(w.LM.GUARD_FILE(), {}) or {}
    have = (w.LM.STATE_FILE.exists(), _state_copy(w.LM.STATE_FILE).exists(), dict(w.t.state["positions"]), len(w.sent()),
            g.get("peak"))
    return [] if have == (True, True, {}, 0, 2300.0) else [("before 12-16", have)]


def r176_tests(base):
    """(r176) No ceiling on a position or on all positions, and no sale to make room for a pick: RULES.md S2, S3, S7, O2,
    B5, B6. Expected results worked out by hand from the rules and the user's decisions (instructions.json)."""
    print(chr(10) + "No limits (r176):")
    buy, pos = (lambda s_, q: (16, "buy", s_, float(q))), (lambda s_, q: (16, "position", s_, float(q)))
    made = []

    def ends(w, value):
        g = w.LM.read_json(w.LM.GUARD_FILE(), {}) or {}
        have = (g.get("peak"), g.get("start"))
        return [] if have == (value, value) else [("peak, day's start", have)]

    def c1():
        w, wrong = _history_176(base, made, 14, 2200.0, 2300.0, ["L1"], ceilings=True)
        w.px["L9"], w.px["L1"] = 2400.0, 48.0
        w.days(16, 16)
        return w, wrong + ends(w, 2500.0)

    def c2(picks=("L1",), prices=(("L1", 30.0),)):
        w, wrong = _history_176(base, made, 10, 2100.0, 2170.0, list(picks))
        w.px.update({"L9": 2230.0, **dict(prices)})
        w.days(16, 16)
        return w, wrong + ends(w, 2300.0)

    def c3():
        return c2(("L1", "L2"), (("L1", 80.0), ("L2", 30.0)))

    def c4():
        w = _flat_176(base, made, ["L1"])
        w.days(15, 15)
        wrong = _files_176(w)
        w.px["L1"] = 30.0
        odd = {"total_value": "2300", "buying_power": {"buying_power": "4600", "unleveraged_buying_power": "4600"},
               "crypto_buying_power": {"buying_power": "0"}}
        until = w.ts(15, 52, day=16)
        w.no_cash = lambda n: odd if w.now < until else None
        w.names = ["L1"]
        w.at(7, 30, day=16).start()
        w.go(7, 31, day=16, each=w.fire)
        w.days(16, 16)
        early = [(o["sym"], dt.datetime.fromtimestamp(o["sent_at"], w.ny).strftime("%d %H:%M:%S"))
                 for o in w.sent() if o["sent_at"] < until]
        if early:
            wrong.append(f"order sent before 15:52:00: {early[:3]}")
        return w, wrong

    def c5():
        w = _flat_176(base, made, ["L1", "L2"])
        w.days(15, 15)
        wrong = _files_176(w)
        for s_, p_ in (("L1", 700.0), ("L2", 600.0)):
            w.px[s_], w.start_px[s_] = p_, round(p_ * 1.1, 2)
        w.cfg["management"].update(max_position_pct=0.25, max_total_pct=0.50)
        w.cfg["limits"].update(max_position_usd=500, max_total_usd=1000)
        w.names = ["L1", "L2"]
        w.at(7, 30, day=16).start()
        w.go(7, 31, day=16, each=w.fire)
        w.days(16, 16)
        return w, wrong

    def c6():
        w, wrong = _history_176(base, made, 10, 2100.0, 2170.0, ["L1", "L2"])
        w.px.update(L9=2230.0, L1=30.0, L2=30.0)
        for a, b in (((8, 5), (8, 6)), ((9, 30), (9, 32)), ((11, 0), (11, 3))):
            w.at(*a, day=16).go(*b, day=16, each=w.fire)
        w.at(15, 49, day=16).go(15, 49, 50, day=16, each=w.fire)
        w.at(15, 50, day=16)
        w.px["L9"], w.t._guard_at = 2030.0, 0                   # the account is read in the first loop, at 15:50:00
        w.due.append((w.ts(15, 50, 40, day=16), lambda: w.px.__setitem__("L9", 2230.0)))
        w.go(16, 3, day=16, each=w.fire)
        low = [t_ for t_, l9, n in w.readings if w.ts(15, 50, day=16) <= t_ < w.ts(15, 50, 40, day=16) and l9 == 2030.0
               and not n]
        if not low:
            wrong.append("no account reading from 15:50:00 until before 15:50:40 with L9 at $2,030 before the first L1 order")
        # B3 (user, 2026-12-31): the first good reading, at 15:50:40, ends the pause
        times = sorted(o["sent_at"] for o in w.sent("L1"))
        if not times or times[0] < w.ts(15, 50, 40, day=16) or times[0] >= w.ts(15, 51, day=16):
            at = [dt.datetime.fromtimestamp(t_, w.ny).strftime("%d %H:%M:%S") for t_ in times[:3]]
            wrong.append(f"first L1 order not from 15:50:40 to before 15:51:00: L1 orders sent at {at}")
        return w, wrong + ends(w, 2300.0)

    def c7():
        from . import money
        n0 = len(_Money.journal_lines())                             # the journal before this case
        w = _flat_176(base, made, ["L1"])
        w.when(15, 11, 0, lambda: setattr(w, "cash", w.cash + 2300.0))
        w.days(15, 15, more={15: [((11, 0), (11, 40))]})
        asked = [round(float(q["amount"]), 2) for q in (money.load() or {}).get("open", [])]
        w.px["L1"] = 30.0
        w.names = ["L1"]
        for a, b in (((8, 5), (8, 6)), ((9, 30), (9, 32))):
            w.at(*a, day=16).go(*b, day=16, each=w.fire)
        w.at(10, 0, day=16)
        g = w.LM.read_json(w.LM.GUARD_FILE(), {}) or {}
        have = (asked, round(w.cash, 2), g.get("peak"), g.get("start"), len(w.sent()))
        wrong = [] if have == ([2300.0], 4600.0, 2300.0, 4600.0, 0) else [("at 10:00", have)]
        import contextlib
        import io
        with w.quiet(), contextlib.redirect_stdout(io.StringIO()):       # the reply to the command is not a message
            money.command(["deposit"])
        w.go(10, 10, day=16, each=w.fire)
        w.days(16, 16)
        booked = [(e.get("kind"), e.get("amount")) for e in
                  (json.loads(x) for x in _Money.journal_lines()[n0:] if '"event": "money_answer"' in x)]
        if booked != [("deposit", 2300.0)]:
            wrong.append(f"journal entries for the answer, not one deposit of $2,300: {booked[:3]}")
        return w, wrong

    def c8():
        w, wrong = _history_176(base, made, 10, 2100.0, 2170.0, ["L1"])
        w.px.update(L9=2230.0, L1=30.0)
        for a, b in (((8, 5), (8, 6)), ((9, 30), (9, 32)), ((11, 0), (11, 3))):
            w.at(*a, day=16).go(*b, day=16, each=w.fire)
        w.at(15, 0, day=16)
        with w.quiet():
            _cmd165("pause")
        w.days(16, 16)
        if not PAUSE_FILE.exists():
            wrong.append("not paused any more")
        return w, wrong + ends(w, 2300.0)

    for cid, text, run, want in (
            ("C1", "the positions are over what the account was at the start: 2 L1 with the slot (S2)", c1,
             [buy("L1", 2), pos("L1", 2), pos("L9", 1)]),
            ("C2", "cash short, a day-4 winner held: nothing sold, 2 L1 with the cash (S3)", c2,
             [buy("L1", 2), pos("L1", 2), pos("L9", 1)]),
            ("C3", "cash covers no share of L1: nothing sold, L1 skipped, 2 L2 (S3)", c3,
             [buy("L2", 2), pos("L2", 2), pos("L9", 1)]),
            ("C4", "no cash figure from the start until 15:52, buying power $4,600: then 3 L1 (S7)", c4,
             [buy("L1", 3), pos("L1", 3)]),
            ("C5", "config.yaml still has the old ceiling settings: they cut nothing, 1 L1 at $700 and 1 L2 at $600 (S2)", c5,
             [buy("L1", 1), buy("L2", 1), pos("L1", 1), pos("L2", 1)]),
            ("C6", "account low for 40 seconds: 2 L1 with the cash, nothing sold for L2 (O2, S3)", c6,
             [buy("L1", 2), pos("L1", 2), pos("L9", 1)]),
            ("C7", "deposit answered at 10:00: 6 L1 at 15:50 (B5)", c7, [buy("L1", 6), pos("L1", 6)]),
            ("C8", "paused from 15:00: no buy and nothing sold (B6)", c8, [pos("L9", 1)])):
        try:
            w, wrong = run()
            got = [f for f in w.facts(16) if f[0] >= 16]                # what happened before is not part of the case
            if cid != "C7":                                             # facts() leaves messages with "deposit" out
                got = sorted(got + [(16, "told", "", 0.0) for t_, s_ in w.told
                                    if t_ >= w.ts(0, 0, day=16) and "deposit" in s_.lower()])
            ok = not wrong and got == sorted(want) and not w.errors
            detail = f"want {sorted(want)}, got {got}, not as the case: {wrong} {w.errors[:2]} {[s_[:80] for _t, s_ in w.told][:3]}"
        except (Exception, _Killed) as e:
            ok, detail = False, repr(e)
        finally:
            if made:
                made[-1].clean()
        check(f"(r176) [{cid}] {text}", ok, detail[:600])


def _try177(fn):
    """(r177) (ok, detail) of one check; an error, such as shadowhold.py not being there, is a failed check."""
    try:
        ok, detail = fn()
    except Exception as e:
        return False, repr(e)[:600]
    return bool(ok), str(detail)[:900]


class _Cmd177:
    """(r177) Commands typed as the user types them, on records in the tests' own temporary folder: no Yahoo, no
    Robinhood, no process started, the case's clock. Everything replaced or written is put back."""

    def __init__(self, closes=None, bars=None):
        self.closes, self.bars = closes or {}, bars or {}          # {day: SPY close}, {stock: {day: (open, low, close)}}
        self.now, self._undo, self._files, self.SH = None, [], {}, None

    def _set(self, obj, name, new):
        self._undo.append((obj, name, hasattr(obj, name), getattr(obj, name, None)))
        setattr(obj, name, new)

    def __enter__(self):
        import builtins
        import subprocess
        from . import __main__ as M, common, engine as LM, robinhood as RH, selloff as SO
        try:
            from . import shadowhold as SH
        except Exception:
            SH = None
        self.M, self.SH, self.LM = M, SH, LM
        self.data = common.ROOT / "data" / "live"
        self.data.mkdir(parents=True, exist_ok=True)
        LM.STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        files = [self.data / n for n in ("shadow_hold.json", "learn_trades.jsonl", "learn_state.json",
                                         "learn_state.copy.json", "journal.jsonl")]
        files += [LM.STATE_FILE, _state_copy(LM.STATE_FILE), common.CLOSE_FILE, common.JOURNAL]
        self._files = {f: (f.read_bytes() if f.exists() else None) for f in files}
        self._argv, self._env = sys_argv(), dict(os.environ)
        try:
            for f in self._files:
                f.unlink(missing_ok=True)

            def never(*a, **k):
                raise RuntimeError("no Robinhood and no process in this test")

            def spy_bars():
                return {d: (c, c, c) for d, c in self.closes.items()}

            def yahoo_bars(syms, start):
                return {s: (spy_bars() if s == "SPY" else dict(self.bars.get(s, {}))) for s in list(syms) + ["SPY"]}

            def spy_close(day):
                return self.closes.get(day)

            self._set(M, "_ensure_packages", lambda: None)
            self._set(builtins, "input", lambda *a: "CLOSE")
            self._set(RH, "RobinhoodBroker", never)
            self._set(subprocess, "Popen", never)
            for name in ("cmd_go", "cmd_run", "cmd_stop"):      # `close` must not start or stop a trader here
                self._set(M, name, never)
            self._set(M, "run_in_progress", lambda: True)       # `close` is typed while a trader is running
            self._set(SO, "yahoo_spy_close", spy_close)
            if SH is not None:
                self._set(SH, "FILE", self.data / "shadow_hold.json")
                self._set(SH, "_yahoo_bars", yahoo_bars)
                self._set(SH, "_yahoo_live", lambda syms: {})
                if hasattr(SH, "yahoo_spy_close"):
                    self._set(SH, "yahoo_spy_close", spy_close)
                for name, arg, value in (("record_close", "today", lambda: self.now.date()),
                                         ("update", "now", lambda: self.now),
                                         ("report", "today", lambda: self.now.date())):
                    if hasattr(SH, name):
                        self._set(SH, name, self._clocked(getattr(SH, name), arg, value))
        except BaseException:
            self.__exit__()
            raise
        return self

    @staticmethod
    def _clocked(real, arg, value):
        """`real` with its day or time argument set to the case's."""
        import inspect
        sig = inspect.signature(real)

        def run(*a, **k):
            b = sig.bind(*a, **k)
            b.arguments[arg] = value()
            return real(*b.args, **b.kwargs)
        return run

    def __exit__(self, *exc):
        for obj, name, had, old in reversed(self._undo):
            if had:
                setattr(obj, name, old)
            else:
                delattr(obj, name)
        self._undo = []
        for f, old in self._files.items():
            if old is None:
                f.unlink(missing_ok=True)
            else:
                f.write_bytes(old)
        sys_argv(self._argv)
        os.environ.clear()
        os.environ.update(self._env)
        return False

    def type(self, *words):
        """`python -m trader <words>`: (what it refused or broke with, "" if nothing; what it printed)."""
        import contextlib
        import io
        out, said = io.StringIO(), ""
        sys_argv(["trader", *words])
        try:
            with contextlib.redirect_stdout(out):
                self.M.main()
        except SystemExit as e:
            said = str(e.code or "")
        except Exception as e:
            said = "error: " + repr(e)
        return said, out.getvalue()

    def state(self, positions):
        text = json.dumps({"positions": positions})
        for f in (self.LM.STATE_FILE, self.data / "learn_state.json"):
            f.write_text(text)

    def records(self, trades, journal=()):
        (self.data / "learn_trades.jsonl").write_text("".join(json.dumps(r) + "\n" for r in trades))
        (self.data / "journal.jsonl").write_text("".join(json.dumps(r) + "\n" for r in journal))

    def close(self):
        """`python -m trader close` with CLOSE typed: what is wrong, [] if the close file was written."""
        from .common import CLOSE_FILE
        said, printed = self.type("close")
        wrong = [] if CLOSE_FILE.exists() else [("close wrote no close file", said[:150], printed[-150:])]
        CLOSE_FILE.unlink(missing_ok=True)
        return wrong

    def facts(self, stocks, printed):
        """The replayed sales of the followed shares, and one "told" for each row of a stock that is only listed (its
        rows in --verbose less its followed records)."""
        followed = self.SH.load(self.SH.FILE)["positions"]
        out = [(str(p["exit_date"]), "sell", p["sym"], float(p["qty"])) for p in followed if p.get("exit_date")]
        for s in stocks:
            rows = sum(1 for x in printed.splitlines() if x.split()[:1] == [s])
            listed = rows - sum(1 for p in followed if p["sym"] == s)
            out += [(self.now.date().isoformat(), "told", s, 0.0)] * max(0, listed)
        return sorted(out)


def r177_tests(base):
    """(r177) The shadow hold is back: sales by `close` and sales outside the trader followed as if kept, adopted shares
    like bought picks. Expected results worked out by hand from the rules and the build's instructions
    (instructions.json); C4 is in r168_tests."""
    print(chr(10) + "Shadow hold is back (r177):")
    ny, D = _ZoneInfo("America/New_York"), dt.date
    CLOSE = "closed by you (python -m trader close)"
    GONE = "changed by Robinhood (all shares gone)"
    PART = "changed by Robinhood (part)"
    LOST = "changed by Robinhood: the shares are gone, the sale without an answer is not in the order list"
    HAND = "closed outside the trader (sold by hand)"
    STOP, DAY5 = "stop: sell-off 20% under the entry", "time: sell-off sold 5 trading days after the buy"

    def at(day, hh=15, mm=50):
        return dt.datetime(2026, 10, day, hh, mm, tzinfo=ny).timestamp()

    def pos(s, day, qty, spy=None, kind="sell-off", hh=15):
        t = at(day, hh, 50)
        p = {"entry": 100.0, "qty": qty, "at": t, "kind": kind, "ekind": "selloff", "filled": True,
             "cost_confirmed": True, "id": f"{s}-{int(t)}"}
        return p if spy is None else dict(p, spy_entry=float(spy))

    def row(s, p, qty, px, why, day, pid=None):
        return {"status": "closed", "ticker": s, "id": pid or p["id"], "kind": p["kind"], "ekind": "selloff",
                "entry": 100.0, "qty": qty, "exit": float(px), "why": why, "closed": f"2026-10-{day:02d}T20:00:00+00:00"}

    def sold(rows):
        return [{"event": "TRADE closed", "ticker": r["ticker"], "ts": r["closed"], "qty": r["qty"], "exit": r["exit"],
                 "why": r["why"]} for r in rows if r["why"] == CLOSE]

    def closes(*values):
        days = [D(2026, 10, 2)] + [D(2026, 10, d) for d in range(5, 24) if D(2026, 10, d).weekday() < 5]
        return {d: float(v) for d, v in zip(days, values)}

    def bars(stocks, last, **odd):                     # odd: L2={13: (open, low, close)}
        days = [D(2026, 10, d) for d in range(5, last + 1) if D(2026, 10, d).weekday() < 5]
        return {s: {d: odd.get(s, {}).get(d.day, (100.0, 97.0, 101.0)) for d in days} for s in stocks}

    def sell(day, s, q):
        return (f"2026-10-{day:02d}", "sell", s, float(q))

    def told(day, s):
        return (f"2026-10-{day:02d}", "told", s, 0.0)

    def finish(h, stocks, day, want, wrong):
        h.now = dt.datetime(2026, 10, day, 17, 0, tzinfo=ny)
        said, printed = h.type("shadowhold", "--verbose")
        if said:
            return False, f"shadowhold --verbose: {said[:300]}; {wrong}"
        got = h.facts(stocks, printed)
        return not wrong and got == sorted(want), f"want {sorted(want)}, got {got}, wrong {wrong}; {printed[:300]}"

    def c1():
        stocks = ["L1", "L2", "L3", "L4"]
        spy = closes(600, 590, 600, 592, 596, 588, 594, 590, 586, 584, 582, 593, 589, 584, 604, 606)
        with _Cmd177(spy, bars(stocks, 23, L2={13: (90.0, 78.0, 82.0)})) as h:
            held = {"L1": pos("L1", 5, 4, 590), "L2": pos("L2", 7, 4, 592), "L3": pos("L3", 7, 4, 592),
                    "L4": pos("L4", 9, 4, 588)}
            h.state(held)
            h.now = dt.datetime(2026, 10, 9, 17, 0, tzinfo=ny)
            wrong = h.close()
            rows = [row(s, p, 4, 99, CLOSE, 9) for s, p in held.items()]
            h.records(rows, sold(rows))
            h.state({})
            return finish(h, stocks, 23, [sell(12, "L1", 4), sell(13, "L2", 4), sell(21, "L3", 4), sell(22, "L4", 4)],
                          wrong)

    def c2():
        stocks = ["L1", "L2", "L3", "L4", "L5"]
        spy = closes(600, 590, 592, 594, 593, 595, 596, 597)
        with _Cmd177(spy, bars(stocks, 13, L4={7: (95.0, 78.0, 83.0)}, L3={8: (92.0, 78.0, 82.0)})) as h:
            p = {s: pos(s, 5, 4, 590) for s in stocks}
            part = f"{p['L2']['id']}-changed{int(at(6, 11, 0))}"
            h.records([row("L1", p["L1"], 4, 98, GONE, 6), row("L2", p["L2"], 1, 97, PART, 6, part),
                       row("L4", p["L4"], 4, 79, STOP, 7), row("L5", p["L5"], 4, 96, HAND, 7),
                       row("L3", p["L3"], 4, 79, LOST, 8), row("L2", p["L2"], 3, 101, DAY5, 12)])
            h.state({})
            return finish(h, stocks, 13, [sell(12, "L1", 4), sell(12, "L2", 1), sell(8, "L3", 4), sell(12, "L5", 4),
                                          told(13, "L2"), told(13, "L4")], [])

    def c3():
        stocks = ["L1", "L2", "L3", "L4"]
        spy = closes(602, 600, 598, 596, 597, 595, 594, 596, 598, 599, 601, 603, 604)
        with _Cmd177(spy, bars(stocks, 20, L3={7: (95.0, 78.0, 83.0)})) as h:
            p = {"L1": pos("L1", 5, 5, None, "adopted", 11), "L3": pos("L3", 5, 2, 600, "adopted", 11),
                 "L2": pos("L2", 7, 3, 596, "adopted", 11), "L4": pos("L4", 14, 4, 598, "adopted", 11)}
            early = [row("L3", p["L3"], 2, 79, STOP, 7), row("L2", p["L2"], 3, 102, GONE, 8)]
            h.records(early)
            h.state({"L1": p["L1"]})
            h.now = dt.datetime(2026, 10, 9, 11, 0, tzinfo=ny)
            wrong = h.close()
            rows = early + [row("L1", p["L1"], 5, 99, CLOSE, 9)]
            h.records(rows, sold(rows))
            h.state({"L4": p["L4"]})
            return finish(h, stocks, 20, [sell(19, "L1", 5), sell(14, "L2", 3), told(20, "L3"), told(20, "L4")], wrong)

    def c5():
        stocks = ["L1", "L2"]
        octo = [D(2026, 10, d) for d in (5, 6, 7, 8, 9, 12, 13, 14, 15, 16, 19, 20)]
        dece = [D(2026, 12, d) for d in (7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22)]
        spy = closes(600, 590, 592, 594, 593, 595, 596, 597, 598, 597, 599, 600, 601)
        spy.update(zip([D(2026, 12, 4)] + dece, (610.0, 600.0, 602.0, 601.0, 603.0, 604.0, 605.0, 606.0, 605.0,
                                                 607.0, 608.0, 609.0, 610.0)))
        daily = {s: {d: (100.0, 97.0, 101.0) for d in days} for s, days in (("L1", octo), ("L2", dece))}
        trades, journal, wrong = [], [], []
        with _Cmd177(spy, daily) as h:
            for s, month, buy, level, day, ts in (("L1", 10, 5, 590.0, 7, "2026-10-08T00:30:00+00:00"),
                                                  ("L2", 12, 7, 600.0, 9, "2026-12-10T00:30:00+00:00")):
                t = dt.datetime(2026, month, buy, 15, 50, tzinfo=ny).timestamp()
                p = {"entry": 100.0, "qty": 4, "at": t, "kind": "sell-off", "ekind": "selloff", "filled": True,
                     "cost_confirmed": True, "id": f"{s}-{int(t)}", "spy_entry": level}
                h.state({s: p})
                h.now = dt.datetime(2026, month, day, 20 if month == 10 else 19, 30, tzinfo=ny)
                wrong += h.close()
                trades.append({"status": "closed", "ticker": s, "id": p["id"], "kind": "sell-off", "ekind": "selloff",
                               "entry": 100.0, "qty": 4, "exit": 99.0, "why": CLOSE, "closed": ts})
                journal.append({"event": "TRADE closed", "ticker": s, "ts": ts, "exit": 99.0, "why": CLOSE})
                h.records(trades, journal)
                h.state({})
            h.now = dt.datetime(2026, 12, 22, 17, 0, tzinfo=ny)
            said, printed = h.type("shadowhold", "--verbose")
            if said:
                return False, f"shadowhold --verbose: {said[:300]}; {wrong}"
            got = h.facts(stocks, printed)
            prices = sorted((p["sym"], p.get("sold_px")) for p in h.SH.load(h.SH.FILE)["positions"])
        want = [("2026-10-12", "sell", "L1", 4.0), ("2026-12-14", "sell", "L2", 4.0)]
        ok = not wrong and got == want and prices == [("L1", 99.0), ("L2", 99.0)]
        return ok, (f"want {want} and sold_px 99 for L1 and L2, got {got}, sold_px {prices}, wrong {wrong}; "
                    f"{printed[:300]}")

    check("(r177) [C1] four picks sold with `close` are followed as if kept: sold L1 10-12, L2 10-13 (stop), L3 10-21, "
          "L4 10-22 (X1-X4)", *_try177(c1))
    check("(r177) [C2] sales outside the trader (all, part, no answer, by hand) are followed; the trader's own sales of "
          "L2's rest and L4 are only listed", *_try177(c2))
    check("(r177) [C3] adopted shares are treated like bought picks: L1 (`close`, SPY's close of the buy day) and L2 "
          "followed, L3 listed as a rule sale, L4 as open (X9)", *_try177(c3))
    check("(r177) [C5] `close` filled in the evening, New York time (already the next day in UTC), in summer and in "
          "winter: L1 sold 10-12, L2 12-14, real sale price 99 saved for both", *_try177(c5))


def shadowhold_tests(base):
    """(r123) Sold sell-off positions followed as if kept: live exit rule on daily bars, sold price from the journal.
    (r177) The checks of r168's shadowhold_tests and x2_tests are back; each in its own try, so that all are reported."""
    import datetime as _d
    import functools
    import tempfile
    from . import selloff as SO_
    try:
        from . import shadowhold as SH
    except Exception:
        SH = None
    print("\n[shadow hold of sold sell-off positions]")
    once = functools.lru_cache(maxsize=None)
    f = Path(tempfile.mkdtemp()) / "shadow_hold.json"
    ts = _d.datetime(2026, 11, 16, 15, 50, tzinfo=SO_.NY).timestamp()
    sp = {"A": {"ekind": SO_.EKIND, "entry": 10.0, "qty": 3, "at": ts, "spy_entry": 100.0},
          "B": {"ekind": SO_.EKIND, "entry": 20.0, "qty": 1, "at": ts, "spy_entry": 100.0},
          "C": {"ekind": SO_.EKIND, "entry": 50.0, "qty": 2, "at": ts, "spy_entry": 100.0},
          "X": {"ekind": "gapdown", "entry": 5.0, "qty": 1, "at": ts}}

    @once
    def copied():
        n = SH.record_close(sp, _d.date(2026, 11, 23), path=f)
        n2 = SH.record_close(sp, _d.date(2026, 11, 23), path=f)
        return n, n2

    def t_close():
        return copied() == (4, 0), copied()

    def t_journal():
        _jl = ['{"event": "TRADE closed", "ticker": "Q", "ts": "2026-11-25T15:04:37+00:00", "exit": 4.89, '
               '"why": "closed by you (python -m trader close)"}', '{"event": "ORDER sent", "ticker": "Q"}',
               'not json closed by you']
        got = SH._sold_prices(SH._journal_closes(_jl))
        return got == {("Q", "2026-11-25"): 4.89}, got

    def t_rule_listed():
        _lt = ['{"status": "closed", "ticker": "R1", "id": "R1-1795530697", "ekind": "gapdown", "entry": 5.32, "qty": 42, '
               '"exit": 5.41, "why": "time: gap-down day trade sold 5 min before the close", "closed": "2026-11-24T21:00+00:00"}',
               '{"status": "closed", "ticker": "R2", "id": "R2-1795617016", "ekind": "gapdown", "entry": 180.0, "qty": 1, '
               '"exit": 179.0, "why": "closed by you (python -m trader close)", "closed": "2026-11-25T15:04+00:00"}',
               '{"status": "closed", "ticker": "R3", "id": "R3-1795530697", "ekind": "momentum", "entry": 1, "qty": 1, '
               '"exit": 2, "why": "x", "closed": "2026-11-24T21:00+00:00"}']
        _rc_ = SH.rule_closed(_lt)
        _rt = "\n".join(SH.report({"positions": _rc_}, {}, today=_d.date(2026, 11, 25)))
        _rl = [x for x in _rt.splitlines() if x.startswith("11-24 GD")]
        return (len(_rc_) == 1 and _rc_[0]["entry_date"] == "2026-11-24" and _rc_[0]["exit_date"] == "2026-11-24"
                and len(_rl) == 1 and " rule " in _rl[0] and "+3.78" in _rl[0] and _rl[0].rstrip().endswith("+0.00"),
                (_rc_, _rt[:500]))

    def t_gapdown():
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
        return (_ng == 2 and _Pg1["G1"].get("kind") == "gapdown" and not _Pg1["G1"].get("exit_date")
                and _Pg["G1"].get("exit_date") == "2026-11-25" and _Pg["G1"]["exit_px"] == 10.6
                and _Pg["G2"]["exit_why"].startswith("stop") and abs(_Pg["G2"]["exit_px"] - 18.0) < 1e-9
                and _Pg["G1"]["sold_px"] == 10.1 and "11-25 GD" in _txg, (_Pg1, _Pg, _txg[:400]))

    days_ = [_d.date(2026, 11, d) for d in (17, 18, 19, 20, 23, 24, 25, 27, 30)] + [_d.date(2026, 12, 1), _d.date(2026, 12, 2)]

    def loader(syms, start):
        spy = {d: (100, 98, 99.0) for d in days_}              # SPY still below 100 on day 5 -> hold to day 10
        a = {d: (10, 9.5, 10 + i * 0.1) for i, d in enumerate(days_)}
        b = {d: (20, 19, 20.0) for d in days_}
        b[days_[2]] = (19, 15.0, 16.0)                         # day 3 low under -20% (16.0): stopped at 16.0
        return {"SPY": spy, "A": a, "B": b, "C": {d: (50, 49, 51.0) for d in days_[:7]}}
    rows = [{"event": "TRADE closed", "ticker": t, "ts": "2026-11-23T14:22:00+00:00", "exit": x,
             "why": "closed by you (python -m trader close)"} for t, x in (("A", 11.0), ("B", 19.0), ("C", 52.0))]

    @once
    def day5():
        copied()
        _f2 = f.with_name("sh2.json"); _f2.write_text(f.read_text())

        def loader_d5(syms, start):                     # data up to day 5 (11-23); SPY back above 100 that day
            b_ = {k_: {dd: v for dd, v in m_.items() if dd <= _d.date(2026, 11, 23)} for k_, m_ in loader(syms, start).items()}
            b_["SPY"][_d.date(2026, 11, 23)] = (100, 99, 101.0)
            return b_
        _e = SH.update(path=_f2, loader=loader_d5, journal_rows=rows, now=_d.datetime(2026, 11, 23, 11, 0, tzinfo=SO_.NY))
        _P = {p["sym"]: dict(p) for p in _e["positions"]}
        _e2 = SH.update(path=_f2, loader=loader_d5, journal_rows=rows, now=_d.datetime(2026, 11, 23, 16, 30, tzinfo=SO_.NY))
        return _P, {p["sym"]: p for p in _e2["positions"]}

    @once
    def full():
        copied()
        return SH.update(path=f, loader=loader, journal_rows=rows, now=_d.datetime(2026, 12, 3, 17, 0, tzinfo=SO_.NY))

    def by_sym():
        return {p["sym"]: p for p in full()["positions"]}

    def t_day5():
        _P, _P2 = day5()
        return (not _P["A"].get("exit_date") and _P["A"]["mark"] == 10.4 and _P["B"].get("exit_date") == "2026-11-19"
                and _P2["A"].get("exit_date") == "2026-11-23", (_P["A"], _P2["A"]))

    def t_day10():
        P = by_sym()
        return P["A"].get("exit_date") == "2026-12-01" and abs(P["A"]["exit_px"] - 10.9) < 1e-6, P["A"]

    def t_stop3():
        P = by_sym()
        return P["B"].get("exit_date") == "2026-11-19" and P["B"]["exit_px"] == 16.0, P["B"]

    def t_open():
        P = by_sym()
        return not P["C"].get("exit_date") and P["C"]["mark"] == 51.0 and P["A"]["sold_px"] == 11.0, P["C"]

    def t_back_above():
        spy_up = lambda syms, start: {**loader(syms, start), "SPY": {d: (100, 99, 101.0) for d in days_}}
        p5 = dict(by_sym()["C"]); p5.pop("mark", None)
        ex = SH.replay(p5, {dd: (50, 49, 51.0) for dd in days_}, spy_up(None, None)["SPY"])
        return ex[0] == _d.date(2026, 11, 23), ex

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

    @once
    def betas():
        _g = [dict(p_) for p_ in full()["positions"]]
        for p_ in _g:
            p_.pop("beta", None)
        SH._add_betas(_g, _bl)
        return {p_["sym"]: p_.get("beta") for p_ in _g}

    def t_rule_betas():
        _rf = f.parent / "rb.json"
        _calls = []
        _rr = [{"sym": "A", "entry_date": "2026-11-16", "kind": "gapdown"}]
        SH.rule_betas(_rr, _rf, lambda sy, st_: _calls.append(1) or _bl(sy, st_))
        _rr2 = [{"sym": "A", "entry_date": "2026-11-16", "kind": "gapdown"}]
        SH.rule_betas(_rr2, _rf, lambda sy, st_: _calls.append(1) or _bl(sy, st_))
        return (_rr[0].get("beta") is not None and abs(_rr[0]["beta"] - 2) < 0.05 and _rr2[0].get("beta") == _rr[0]["beta"]
                and len(_calls) == 1, (_rr, _rr2, _calls))

    def t_beta_marked():
        _B = betas()
        _dv = {"positions": [dict(p_, beta=_B[p_["sym"]]) for p_ in full()["positions"]]}
        _v = "\n".join(SH.report(_dv, {}, today=_d.date(2026, 11, 25), verbose=True)).splitlines()
        _ra = [x for x in _v if x.strip().startswith("A ")]
        _rc = [x for x in _v if x.strip().startswith("C ")]
        return (_B["A"] is not None and abs(_B["A"] - 2) < 0.05 and _B["C"] is not None and _B["C"] < 1.5
                and _B["B"] is None and _ra and _ra[0].split()[1] == SH.BMARK and "2.00" in _ra[0]
                and _rc and _rc[0].split()[1] != SH.BMARK, (_B, _ra, _rc))

    def t_report():
        txt = "\n".join(SH.report(full(), {"C": (55.0, "11-23 18:30")}, today=_d.date(2026, 11, 25)))
        _lines = [x for x in txt.splitlines() if x.startswith("11-16 SO")]
        return (len(_lines) == 1 and "100.00" in _lines[0] and " 7/10   12-01 |" in _lines[0] and "ALL" in txt
                and "(latest 11-23 18:30 ET" in txt and "--verbose" in txt, txt[:700])

    def t_report_verbose():
        txt2 = "\n".join(SH.report(full(), {"C": (55.0, "11-23 18:30")}, today=_d.date(2026, 11, 25), verbose=True))
        return ("Sell-off batch bought Mon 11-16: 3 stocks, SPY at purchase 100.00" in txt2
                and "day 7 of 10: SPY was below 100.00 on day 5, sells at the close on Tue 12-01" in txt2
                and "stopped out Thu 11-19" in txt2 and "sold Tue 12-01" in txt2 and "+10.00" in txt2
                and "ALL BATCHES" in txt2, txt2[:900])

    def t_by_hand():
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
        return ((_n1, _n2) == (3, 0) and len(_hp) == 3 and _hp[0]["sym"] == "MU"
                and [(p_["sym"], p_["entry_date"], p_["sold_px"], p_["spy_entry"]) for p_ in _hp[1:]]
                == [("MX", "2026-12-04", 45.1, 728.35), ("MX", "2026-12-04", 45.5, 728.35)] and _hp[0]["sold_px"] == 725.87
                and _hp[0]["entry_date"] == "2026-12-07" and _hp[0]["sold_date"] == "2026-12-09" and _hp[0]["spy_entry"] == 721.0
                and "exit_date" not in _hp[0] and _asked == [_d.date(2026, 12, 7)]
                and "sold; as if kept until 12-14" in chr(10).join(SH.report({"positions": [dict(_hp[0], beta=None)]}, {},
                                                                 today=_d.date(2026, 12, 9), verbose=True))
                and [r_["sym"] for r_ in _rc_] == ["RL"], (_n1, _n2, _hp, _rc_))

    def t_held():
        _ts7 = _d.datetime(2026, 12, 7, 15, 50, tzinfo=SO_.NY).timestamp()
        _or = SH.open_rows({"BE": {"ekind": SO_.EKIND, "entry": 195.61, "qty": 1, "at": _ts7, "spy_entry": 720.7, "filled": True},
                            "PB": {"ekind": "playbook", "entry": 9.0, "qty": 1, "at": _ts7},
                            "UF": {"ekind": SO_.EKIND, "entry": 9.0, "qty": 1, "at": _ts7, "filled": False}})
        d = full()
        _do = {"positions": [dict(p_) for p_ in d["positions"]] + _or}
        _t0 = [x for x in SH.report(d, {}, today=_d.date(2026, 12, 9)) if x.startswith("ALL")]
        _to = SH.report(_do, {"BE": (200.0, "12-09 10:00")}, today=_d.date(2026, 12, 9))
        _tv = chr(10).join(SH.report(_do, {"BE": (200.0, "12-09 10:00")}, today=_d.date(2026, 12, 9), verbose=True))
        _ol = [x for x in _to if x.startswith("12-07 SO")]
        return ([p_["sym"] for p_ in _or] == ["BE"] and len(_ol) == 1 and " open " in _ol[0] and "+4.39" in _ol[0]
                and [x for x in _to if x.startswith("ALL")][0].split()[2:] == _t0[0].split()[2:]
                and "still held by the trader (not sold yet)" in _tv and "held" in _tv, (_ol, _t0, _to[-12:]))

    def t_status():
        p5_ = {"sym": "Z", "entry": 10.0, "entry_date": "2026-11-16", "spy_entry": 739.95}
        return (SH._status(p5_, _d.date(2026, 11, 23), closed=False) == ("5/5", "today*")
                and SH._status(p5_, _d.date(2026, 11, 23)) == ("5/10", "12-01"),
                SH._status(p5_, _d.date(2026, 11, 23), closed=False))

    # the daily-bar cases of X1-X4 (from r168's x2_tests). Trading days 1..10 after the buy, by hand.
    D = dt.date
    short = D(2026, 11, 27)
    cal_a = (D(2026, 11, 16), [D(2026, 11, 17), D(2026, 11, 18), D(2026, 11, 19), D(2026, 11, 20), D(2026, 11, 23),
                               D(2026, 11, 24), D(2026, 11, 25), short, D(2026, 11, 30), D(2026, 12, 1)])
    LEVEL, UNDER, OVER = 700.0, 690.0, 705.0                   # SPY at the buy; 1.4% under it; 0.7% over it

    def days(default=UNDER, **by_day):                         # days(d6=OVER): SPY on days 1..10
        return [by_day.get(f"d{n}", default) for n in range(1, 11)]

    def shadow(spy, low=None):                                 # replayed every evening as the bars come in
        d0, ds = cal_a
        p = {"sym": "Z1", "qty": 1, "entry": 100.0, "entry_date": d0.isoformat(), "spy_entry": LEVEL}
        bars, sb = {d0: (101.0, 99.0, 100.0)}, {d0: (LEVEL, LEVEL, LEVEL)}
        for n, (day, s) in enumerate(zip(ds, spy), 1):
            bars[day], sb[day] = (95.0, (low or {}).get(n, 94.0), 95.0 + n / 10), (s, s, s)
            ex, x_px, _ = SH.replay(p, bars, sb)
            if ex:
                return n, ex, round(x_px, 2)
        return None

    def t_x1():
        ws = [shadow(days(d5=v)) for v in (OVER, LEVEL)]
        return ws == [(5, D(2026, 11, 23), 95.5)] * 2, ws

    def t_x2():
        w = shadow(days())
        return w == (10, D(2026, 12, 1), 96.0), w

    def t_x2_back(n):
        ws = [shadow(days(**{f"d{k}": OVER for k in range(n, 11)}))] + [shadow(days(**{f"d{n}": v})) for v in (OVER, LEVEL)]
        return ws == [(10, D(2026, 12, 1), 96.0)] * 3, ws

    def t_x4():
        ws = [shadow(days(), low={n: 79.0}) for n in range(6, 10)]
        return ws == [(n, cal_a[1][n - 1], 80.0) for n in range(6, 10)], ws

    def t_x3():
        ws = [shadow(days(**{f"d{n - 1}": 660.0, f"d{n}": 681.0})) for n in range(6, 10)]
        return ws == [(n, cal_a[1][n - 1], round(95.0 + n / 10, 2)) for n in range(6, 10)], ws

    old = {n: getattr(SH, n) for n in ("_yahoo_bars", "_yahoo_live") if hasattr(SH, n)}
    try:
        if SH is not None:                                     # never Yahoo: no bars, no prices
            SH._yahoo_bars = lambda syms, start: {s: {} for s in list(syms) + ["SPY"]}
            SH._yahoo_live = lambda syms: {}
        check("[C1] close: sell-off and gap-down positions copied to the shadow hold once (others not)",
              *_try177(t_close))
        check("[C1] shadow (r135): sale prices read from the real journal text 'closed by you (python -m trader close)'",
              *_try177(t_journal))
        check("[C2] shadow (r136): batches the trader closed by its rule are listed too (By 'rule', Kept = Sold); "
              "your closes and other setups are not taken from this file", *_try177(t_rule_listed))
        check("[C1] shadow (r134): gap-down sold by hand -> open until the close, then the 15:55 sale (day close); "
              "-10% emergency stop; own batch line (GD)", *_try177(t_gapdown))
        check("[C1] shadow: during day 5 the unfinished bar only marks the price; the day-5 exit is taken after the close",
              *_try177(t_day5))
        check("[C1] shadow: SPY below entry on day 5 -> held to day 10 (12-01, Thanksgiving skipped), sold at that close",
              *_try177(t_day10))
        check("[C1] shadow: -20% stop on day 3", *_try177(t_stop3))
        check("[C1] shadow: still open after 7 days of bars, marked at the last close; sold prices from the journal",
              *_try177(t_open))
        check("[C1] shadow: SPY back above entry on day 5 -> sold at the day-5 close (11-23)", *_try177(t_back_above))
        check("[C2] shadowhold (r138): trader-closed (rule) rows get their beta at purchase, fetched once and cached",
              *_try177(t_rule_betas))
        check("[C1] shadowhold (r131): beta at purchase stored once; high-beta stocks marked in --verbose",
              *_try177(t_beta_marked))
        check("[C1] shadow report (default): one line per batch (SPY level, stocks, day 7/10, sell date, "
              "Sold/Kept/Now/Diff) and a total; Now uses the current price", *_try177(t_report))
        check("[C1] shadow report (--verbose): per batch a status sentence and a row per stock (stopped out / sold / open)",
              *_try177(t_report_verbose))
        check("[C2] shadowhold (r146): a setup position sold by hand in the Robinhood app is followed as if kept (once, "
              "real sale price, SPY close of the entry day), not listed as a rule sale; never-filled rows and rule sales "
              "are not; (r148) each partial hand sale (id SYM-entry-hand<ts>, setup read from its kind when ekind is "
              "missing) too, with the trader's own SPY level", *_try177(t_by_hand))
        check("[C3] shadowhold (r146): setup positions the trader still holds are listed as open batches (filled "
              "sell-off / gap-down only), with Now P&L, and left out of the ALL total", *_try177(t_held))
        check("[C1] shadow status on day 5 before the close: sells today if SPY >= entry level, else day 10",
              *_try177(t_status))
        check("[C1] shadowhold (X1): SPY above, or exactly at, its level on day 5: exit at the close of day 5 (11-23)",
              *_try177(t_x1))
        check("[C1] shadowhold (X2): SPY under its level on day 5 and after: exit at the close of day 10 (12-01)",
              *_try177(t_x2))
        for n in range(6, 10):
            check(f"[C1] shadowhold (X2): under on day 5, SPY back at or above its level on day {n}: exit on day 10 (12-01)",
                  *_try177(lambda: t_x2_back(n)))
        check("[C1] shadowhold (X4): the -20% stop on each of days 6-9: exit that day at 80", *_try177(t_x4))
        check("[C1] shadowhold (X3): SPY +3.2% on one of days 6-9: exit at that day's close, as the live exit does",
              *_try177(t_x3))
    finally:
        for n, real in old.items():
            setattr(SH, n, real)


def run_all(price: float, symbol: str, real_home=None) -> int:
    import math
    from .common import ROOT
    if real_home is not None and ROOT.resolve() == real_home.resolve():
        print("Refusing to run: tests would write into your real records.")
        return 1
    from . import selloff as _so_mod
    _so_mod.yahoo_betas = lambda syms: {}              # (r126) never Yahoo in self-tests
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
    tradable_tests(base)
    file_lock_tests()
    engine_tests(base)
    robinhood_list_tests(base)
    login_tests(base)
    learnmode_tests(base)
    playbook_tests(base)
    gapdown_tests(base)
    manual_tests(base)
    guard_tests(base)
    banner_tests(base)
    close_tests(base)
    selloff_tests(base)
    daily_bars_tests(base)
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
    r162_cash_tests()
    r163_tests(base)
    r164_tests(base)
    r165_tests(base)
    r166_tests(base)
    worked_example_tests(base)
    r168_tests(base)
    r169_tests(base)
    r170_tests(base)
    r171_tests(base)
    r173_tests(base)
    r174_tests(base)
    r176_tests(base)
    r177_tests(base)
    shadowhold_tests(base)
    calendar_tests(base)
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
