"""Two-layer trader.

Everyday use:
  python -m trader start     trade LIVE on autopilot, 24/5: Claude Code first, Claude API as backup
  python -m trader restart   stop the running trader and start it again (loads new code)
  python -m trader stop      stop trading
  python -m trader           one-screen status: running?, stock, today's results, goal
  python -m trader watch     live feed of what it's doing (Ctrl+C stops watching, not trading)
  python -m trader why       why it did or didn't trade today (blockers, skipped setups, errors)
  python -m trader macro     market risk now: the right indicators for this time of day (--all: every indicator)
  python -m trader money     deposits and withdrawals: open questions; answer with  money deposit | withdrawal | neither
  python -m trader mag7      the 7 largest stocks now: each one's move, the MAG7 score, news shocks today

Everything else below is optional, for inspection or manual control:
  shadowhold (sold sell-off positions followed as if kept) | symbol GRML | scan | setup | analyze | run | status | log | report | lessons | review |
  backtest | tune | evolve | quote | tools | test | pause | resume
  Options: --paper (paper records), --api (API only), --auto, --sessions ..., --rounds N, --apply, --price X
  (--live and --code are the defaults now; still accepted and ignored)
"""
import argparse
import json
import os
import sys
import tempfile
import threading
import time

COMMANDS = ("close", "shadowhold", "rallies", "stats", "start", "restart", "watch", "why", "show", "macro", "mag7", "money", "bars", "symbol", "scan", "tools", "lessons", "review", "backtest", "tune", "evolve", "quote", "stop", "log", "report", "test", "setup", "analyze", "run", "status", "pause", "resume")


def get_broker(cfg, live):
    if live:
        from .robinhood import RobinhoodBroker
        return RobinhoodBroker(cfg)
    from .brokers import PaperBroker
    return PaperBroker(cfg["paper_cash"])


def check_symbols(broker, symbols) -> dict:
    """Stop early with a clear message if any symbol has no price."""
    prices = broker.quotes(symbols)
    missing = [t for t in symbols if t not in prices]
    if missing:
        sys.exit(f"No price found for {', '.join(missing)}. Check the symbol"
                 f"{'s' if len(missing) > 1 else ''} and try again.")
    return prices


def warn_unaffordable(cfg, prices):
    L = cfg["limits"]
    for t, px in prices.items():
        if px * 1.002 > L["max_order_usd"]:
            print(f"WARNING: one share of {t} (${px:,.2f}) is more than the max order "
                  f"(${L['max_order_usd']:,.2f}, {cfg['management'].get('max_order_pct', 0):.0%} of the account). "
                  "It won't be bought unless the account grows. Stops still protect existing shares.")


def _try_lock():
    """Returns an open, locked file, or None if another `run` holds the lock."""
    from .common import RUN_LOCK
    RUN_LOCK.parent.mkdir(parents=True, exist_ok=True)
    f = open(RUN_LOCK, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def lock_run():
    """Only one `run` at a time."""
    f = _try_lock()
    if f is None:
        sys.exit("A `run` is already going. Stop it with Ctrl+C first.")
    return f                                   # keep open for the life of the process


def health() -> str:
    """'running', 'stalled' (holds the lock but stopped reporting), or 'stopped'."""
    if not run_in_progress():
        return "stopped"
    age, hb = heartbeat_age()
    if age is not None and age < 120:
        return "running" if hb.get("stage", "running") == "running" else "stalled"
    return "stalled"


def last_crash() -> str | None:
    import json as _json
    from pathlib import Path as _P
    home = _P(os.environ.get("TRADER_HOME", _P.cwd()))
    feeds = [home / "data" / m / "run_output.log" for m in ("live", "paper")]
    feeds = [f for f in feeds if f.exists()]
    if not feeds:
        return None
    out = max(feeds, key=lambda f: f.stat().st_mtime)            # the most recently written feed
    try:
        lines = out.read_text(errors="replace").splitlines()[-200:]
    except OSError:
        return None
    for line in reversed(lines):
        if "CRASHED" in line:
            return line.strip()[:300]
        if " started " in line or line.strip().split("  ")[-1:] == ["started"]:
            return None
    return None


def run_in_progress() -> bool:
    f = _try_lock()
    if f is None:
        return True
    f.close()                                  # closing releases the lock
    return False


def set_symbol(sym: str):
    from .brokers import YahooPrices
    from .common import PAPER_FILE, SYMBOL_FILE, read_json, write_json
    old = (read_json(SYMBOL_FILE) or {}).get("symbol")
    if run_in_progress():
        sys.exit(f"A `run` is going for {old}. Stop it with Ctrl+C before switching stocks.")
    px = YahooPrices().quotes([sym]).get(sym)
    if px is None:
        sys.exit(f"No price found for {sym}. Check the symbol and try again.")
    write_json(SYMBOL_FILE, {"symbol": sym})
    print(f"Active stock: {sym} (${px:,.2f}). Commands now apply to {sym}.")
    held = {t: v["qty"] for t, v in ((read_json(PAPER_FILE) or {}).get("positions") or {}).items()
            if v["qty"] and t != sym}
    if held:
        print(f"Note: your paper account still holds {held}. Runs for {sym} won't manage those "
              "(no stop-loss). Switch back to close them if needed.")


def active_symbol() -> str:
    from .common import SYMBOL_FILE, read_json
    sym = (read_json(SYMBOL_FILE) or {}).get("symbol")
    if not sym:
        sys.exit("Choose a stock first, e.g.:  python -m trader symbol GRML")
    return sym


def cmd_setup(cfg):
    from .robinhood import RobinhoodBroker, mask
    print("Connecting to Robinhood (a browser window opens the first time)...")
    b = RobinhoodBroker(cfg)
    print("\n  OK  logged in")
    for role, name in b.tool.items():
        print(f"  OK  {role:<9} tool: {name}")
    print(f"  OK  account: {mask(b.account) if b.account else 'not required'}")
    problems = 0

    def step(label, fn):
        nonlocal problems
        try:
            return fn()
        except Exception as e:
            problems += 1
            print(f"  !!  {label}: {str(e)[:300]}")
            return None

    q = step("prices", lambda: b.quotes(cfg["tickers"])) or {}
    for t in cfg["tickers"]:
        if t in q:
            print(f"  OK  {t} price: {q[t]}")
        else:
            problems += 1
            print(f"  !!  {t} price: not found (wrong symbol, or not tradable on Robinhood)")
    cash = step("cash", b.cash)
    if cash is not None:
        print(f"  OK  cash: ${cash:,.2f}")
    pos = step("positions", b.positions)
    if pos is not None:
        print(f"  OK  positions: {({t: p.qty for t, p in pos.items()}) or 'none'}")
    t0 = cfg["tickers"][0]
    for s in cfg["sessions"]:
        preview = step(f"{s} order format", lambda: b.order_args_preview(t0, q.get(t0, 1.0), s))
        if preview is not None:
            preview = {k: (mask(v) if v == b.account else v) for k, v in preview.items()}
            print(f"  OK  {s} order (example, NOT sent): {preview}")
    print("\nSetup complete. Nothing was bought or sold." if not problems else
          f"\n{problems} problem(s). Nothing was bought or sold. Paste this output to get help.")


def cmd_tools(cfg):
    """Every tool Robinhood's MCP server offers, with its arguments. Calls nothing."""
    from .robinhood import Connection
    adv = cfg["advanced"]
    conn = Connection(adv["mcp_url"], adv["login_port"])
    tools = conn.list_tools()
    print(f"Robinhood offers {len(tools)} tools:\n")
    for t in tools:
        schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {}
        args = ", ".join(schema.get("properties", {}).keys()) or "none"
        desc = " ".join((getattr(t, "description", "") or "").split())[:220]
        print(f"- {t.name}({args})\n    {desc}")


def cmd_quote(cfg, live):
    import json
    from .common import current_session
    sym = cfg["tickers"][0]
    if not live:
        from .brokers import YahooPrices
        print(f"Yahoo (paper) price: {YahooPrices().quotes([sym]).get(sym)}")
        return
    b = get_broker(cfg, True)
    raw = b.raw_quote([sym])
    px = b.quotes([sym]).get(sym)
    info = b.quote_info.get(sym, {})
    age = info.get("age_seconds")
    print(f"Session now:   {current_session() or 'closed'}")
    print(f"Price used:    {px if px is not None else 'NONE (missing or stale: no orders)'}")
    print(f"From field:    {info.get('field')}")
    print(f"Quote age:     {'no timestamp in reply' if age is None else f'{age / 60:.1f} min'}")
    print("\nRobinhood's raw reply (this is market data; nothing private):")
    print(json.dumps(raw, indent=1, default=str)[:4000])


def cmd_start(live, code=True, auto=False, learn=True):
    """Launch `run` as a background process with no window; output goes to a log file."""
    import subprocess
    from .common import RUN_OUTPUT, ROOT, SYMBOL_FILE, read_json
    if run_in_progress():
        sys.exit("A trader is already running. Check it with `python -m trader log`, "
                 "or stop it with `python -m trader stop`.")
    from . import analyst
    from .common import load_config
    cfg = load_config()
    cfg["analyst"]["engine"] = "claude_code" if code else "api"
    ok, msg = analyst.ready(cfg)
    if not ok:
        print(f"Note: {msg} - trading without Claude's checks.")
        msg = "no Claude"
    sym = (read_json(SYMBOL_FILE) or {}).get("symbol")
    run_output = ROOT / "data" / ("live" if live else "paper") / "run_output.log"
    run_output.parent.mkdir(parents=True, exist_ok=True)
    out = open(run_output, "a")
    args = ([sys.executable, "-u", "-m", "trader", "run"] + (["--live"] if live else [])
            + (["--code"] if code else ["--api"]) + (["--auto"] if auto else [])
            + (["--learn"] if learn and auto else []))
    kw = {"cwd": str(ROOT), "stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
          "env": {**os.environ, "PYTHONUNBUFFERED": "1", "TRADER_ASKED": "1"}}     # feed appears live, not only at exit
    if os.name == "nt":
        kw["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                               | subprocess.CREATE_NO_WINDOW)
    else:
        kw["start_new_session"] = True
    launched = time.time()
    p = subprocess.Popen(args, **kw)
    print("Starting", end="", flush=True)
    healthy = False
    for _ in range(int(os.environ.get("TRADER_START_WAIT", "180"))):   # up to ~3 min: connect, load stocks
        time.sleep(1)
        if p.poll() is not None:
            break
        age, hb = heartbeat_age()
        if hb.get("stage") == "running" and float(hb.get("started", 0)) >= launched - 1:
            healthy = True
            break
        print(".", end="", flush=True)
    print()
    if p.poll() is not None:
        tail = run_output.read_text(errors="replace").splitlines()[-10:]
        sys.exit("The trader stopped during startup. Last lines of its feed:\n  " + "\n  ".join(tail)
                 + "\nPaste these lines to get help.")
    if not healthy:
        age, hb = heartbeat_age()
        stage = hb.get("stage", "launching") if float(hb.get("started", 0)) >= launched - 1 else "launching (no report yet)"
        tail = run_output.read_text(errors="replace").splitlines()[-6:] if run_output.exists() else []
        print(f"The trader is alive but not ready yet. Current step: {stage}.")
        if tail:
            print("Last lines of its feed:\n  " + "\n  ".join(tail))
        print("Check again in a minute with:  python -m trader   (paste the output if it stays on the same step)")
    print(f"{'Running' if healthy else 'Launched'} in the background: " + ("" if learn and auto else f"{sym}, ") +
          f"{'LIVE (real money)' if live else 'paper'}, planner: {msg}. "
          f"Process id {heartbeat_age()[1].get('pid') or p.pid}.")
    print("  python -m trader log   latest plans and orders")
    print(f"  python -m trader stop{' ' * (7 if live else 0)}   stop it")
    print("It keeps running if you close this window, until you stop it or the PC sleeps/shuts down.")


def cmd_stop():
    from .common import STOP_FILE
    if not run_in_progress():
        STOP_FILE.unlink(missing_ok=True)
        print("No trader is running.")
        return
    STOP_FILE.touch()
    for _ in range(60):                       # the loop checks every few seconds
        time.sleep(0.5)
        if not run_in_progress():
            print("Trader stopped. Positions stay in your account; stops are no longer watched.")
            return
    print("Stop requested; it will exit within a few seconds. Check with `python -m trader log`.")


def cmd_close(yes: bool = False):
    """(r118) Ask the running trader to sell every position now (at the bid); the setups carry on as usual."""
    from .common import CLOSE_FILE, ROOT, read_json, write_json
    if not run_in_progress():
        sys.exit("The trader is not running, so nothing was sold. Start it (python -m trader start) and run close again.")
    st_ = read_json(ROOT / "data" / "live" / "learn_state.json") or {}
    pos = st_.get("positions") or {}
    print("Positions the trader holds: " + (", ".join(f"{s} x{p.get('qty', '?')}" for s, p in sorted(pos.items())) or "none")
          + "\n(anything else in the account is sold too)")
    if not yes:
        try:
            ans = input("Sell ALL positions now at the bid, real money? Type CLOSE to confirm: ")
        except EOFError:
            ans = ""
        if ans.strip() != "CLOSE":
            print("Cancelled; nothing sold.")
            return
    try:                                                # (r123) follow sold sell-off positions as if kept
        import datetime as _dt
        from . import shadowhold
        n_ = shadowhold.record_close(pos, _dt.datetime.now(shadowhold.SO.NY).date())
        if n_:
            print(f"{n_} sell-off/gap-down position(s) go to the shadow hold (python -m trader shadowhold).")
    except Exception as e:
        print(f"(shadow hold not recorded: {e})")
    write_json(CLOSE_FILE, {"requested": time.time()})
    print("Sent. The trader sells every position within a few seconds (at the bid, also outside regular hours); "
          "the strategies carry on as usual. Follow it with:  python -m trader log")


def cmd_log(n: int = 25):
    import json
    from .common import JOURNAL, MODE, RUN_OUTPUT
    print(f"{MODE.upper()} log ({'running' if run_in_progress() else 'not running'}):")
    if not JOURNAL.exists():
        print("  nothing logged yet")
    else:
        for line in JOURNAL.read_text(errors="replace").splitlines()[-n:]:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            import datetime as _dt
            raw_ts, ev = r.pop("ts", ""), r.pop("event", "")
            try:
                ts = _dt.datetime.fromisoformat(raw_ts).astimezone().strftime("%m-%d %H:%M:%S")
            except ValueError:
                ts = raw_ts
            if "reason" in r:
                r["reason"] = str(r["reason"])[:90]
            print(f"  {ts}  {ev:<16} " + "  ".join(f"{k}={v}" for k, v in r.items()))
    if RUN_OUTPUT.exists():
        errs = [l for l in RUN_OUTPUT.read_text(errors="replace").splitlines()[-200:]
                if "Traceback" in l or "Error" in l]
        if errs:
            print(f"\nRecent errors in {RUN_OUTPUT.name}: {errs[-1][:200]}")


def cmd_report():
    """Results from the order log: per trade (partial + final sale combined)."""
    import json
    from .common import JOURNAL, MODE, PEAK_FILE, read_json
    trades, equity, api_cost, closes, since = {}, [], 0.0, [], ""
    if JOURNAL.exists():
        for line in JOURNAL.read_text(errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("event", "").startswith("TRADE"):
                t = trades.setdefault(r["trade"], {"pnl": 0.0, "closed": False, "ticker": r["ticker"],
                                                   "risk": None})
                t["pnl"] += r.get("pnl") or 0
                if r.get("r") not in (None, 0) and r.get("exit") is not None and r.get("entry") is not None:
                    t["risk"] = abs((r["exit"] - r["entry"]) / r["r"]) * 1
                t["closed"] |= r["event"] == "TRADE closed"
                closes.append(r.get("pnl") or 0)
            elif r.get("event") == "api_cost":
                api_cost += float(r.get("usd") or 0)
            elif r.get("event") in ("equity", "new_day") and (r.get("value") or r.get("start_equity")):
                since = since if equity else str(r.get("ts") or "")[:10]
                equity.append(float(r.get("value") or r.get("start_equity")))
    done = [t for t in trades.values() if t["closed"]]
    print(f"{MODE.upper()} results")
    if not done:
        print("  No completed trades yet.")
    else:
        eps = 0.01
        wins = [t["pnl"] for t in done if t["pnl"] > eps]
        losses = [t["pnl"] for t in done if t["pnl"] < -eps]
        flat = len(done) - len(wins) - len(losses)
        total = sum(t["pnl"] for t in done)
        print(f"  Completed trades:  {len(done)}   (wins {len(wins)}, losses {len(losses)}, breakeven {flat})")
        print(f"  Win rate:          {len(wins) / len(done):.0%}   (not losing: {(len(done) - len(losses)) / len(done):.0%})")
        print(f"  Average win:       ${(sum(wins) / len(wins)) if wins else 0:,.2f}")
        print(f"  Average loss:      ${(sum(losses) / len(losses)) if losses else 0:,.2f}")
        print(f"  Expectancy:        ${total / len(done):,.2f} per trade")
        if losses and wins:
            print(f"  Win/loss ratio:    {(sum(wins) / len(wins)) / abs(sum(losses) / len(losses) or 1):.2f}")
        print(f"  Realized P&L:      ${total:,.2f}")
    if equity:
        # (r84) equity snapshots stopped when learning mode replaced the strategy mode (last one 11-06), so the
        # curve is the first snapshot + every closed trade's P&L in order (open positions not included)
        from . import money
        moved = money.moved_since(since)              # (r163, RULES.md B5) deposits are not profit: part of the start
        start = equity[0] + moved
        curve = [start]
        for x in closes:
            curve.append(curve[-1] + x)
        peak, mdd, mdd_usd = curve[0], 0.0, 0.0
        for e in curve:
            peak = max(peak, e)
            mdd = max(mdd, 1 - e / peak if peak else 0)
            mdd_usd = max(mdd_usd, peak - e)
        print(f"  Equity (realized): ${start:,.2f} -> ${curve[-1]:,.2f} "
              f"({(curve[-1] / start - 1) if start else 0:+.2%}; start + closed trades, open positions not included)")
        if moved:
            print(f"  Deposits less withdrawals since the first saved account value: ${moved:+,.2f} (in the start above)")
        print(f"  Max drawdown:      {mdd:.2%} (${mdd_usd:,.2f}, realized)")
    from . import usage
    from .common import load_config as _lc
    ex_ = usage.expenses(_lc())
    print(f"\n  Expenses since {ex_['since']} ({ex_['days']} day{'s' if ex_['days'] != 1 else ''}):")
    print(f"    Claude API tokens:   ${ex_['api']:,.2f}")
    print(f"    Claude Pro (yearly): ${ex_['subscription']:,.2f}  (spread per day)")
    print(f"    Total:               ${ex_['total']:,.2f}   -> break-even ${ex_['breakeven_per_day']:.2f}/day")
    print(f"  Live realized profit:  ${ex_['profit']:,.2f}")
    print(f"  Net after expenses:    ${ex_['net']:,.2f}   "
          f"{'GOAL MET: profits cover expenses' if ex_['covered'] else 'goal not met yet'}")
    pk = read_json(PEAK_FILE) or {}
    if pk.get("halted"):
        print("  NOTE: new buys are halted by the drawdown limit. `python -m trader resume` to clear.")
    open_trades = [t for t in trades.values() if not t["closed"]]
    if open_trades:
        print(f"  Open trades with partial profits: {len(open_trades)}")
    if len(done) < 20:
        print("  Judge after 20+ completed trades; a handful of trades says little.")


def cmd_lessons(cfg):
    from . import learning
    from .common import MODE, read_json
    d = read_json(learning.LESSONS_FILE) or {}
    print(f"{MODE.upper()} lessons" + (f" (updated {d.get('updated')}, from {d.get('reviewed_trades')} trades)"
                                       if d else ""))
    for x in learning.lessons() or ["none yet: lessons appear after the first completed trades"]:
        print(f"  - {x}")
    mult, why = learning.risk_multiplier(cfg["management"])
    base = cfg["management"]["risk_per_trade_pct"]
    print(f"Risk level: {mult:.2f}x normal = {base * mult:.2%} per trade ({why})")
    cd = learning.cooldown_until(cfg["tickers"][0], cfg["management"])
    if cd:
        print(f"Cooldown: no new {cfg['tickers'][0]} buys until {cd[:16]} UTC (repeated losses)")


def _show_bt(name, m):
    print(f"  {name:<22} trades {m['trades']:>4}   expectancy {m['expectancy_r']:+.3f}R   "
          f"win {m['win_rate']:.0%}   not losing {m['not_losing']:.0%}   "
          f"profit factor {m['profit_factor']}   max drawdown {m['max_dd_r']}R")


def cmd_backtest(cfg):
    from . import backtest
    from .common import read_json
    syms = list(dict.fromkeys(cfg["tickers"] + backtest.basket()))
    print(f"Downloading ~2 years of hourly prices for {', '.join(syms)}...")
    data = {s: b for s in syms if len(b := backtest.load_bars(s)) > 300}
    if not data:
        sys.exit("No price history could be downloaded. Check your internet connection and try again.")
    cur = backtest.current_settings(cfg["management"])
    print(f"Current trade management: {cur}")
    _show_bt("all data", backtest._run(data, cur, "all"))
    _show_bt("newest 30% only", backtest._run(data, cur, "valid"))
    for s_ in cfg["tickers"]:
        if s_ in data:
            _show_bt(f"{s_} only", backtest.metrics(backtest.simulate(data[s_], cur)))
    t = read_json(backtest.TUNED_FILE)
    if t:
        print(f"\nLast self-tuning {t['date']}: {'ADOPTED' if t['adopted'] else 'kept current settings'}")
        _show_bt("current (newest 30%)", t["valid_current"])
        _show_bt("candidate (newest 30%)", t["valid_candidate"])
    print("\nResults are in R (1R = amount risked). Entries here use a fixed pullback rule standing in "
          "for Claude, so this measures the trade management, not Claude's stock picking.")


def _tradable(b, sym: str, cfg, prefetched: dict | None = None, max_price: float | None = None) -> tuple[bool, str]:
    """Live check of one stock on Robinhood: recent price, actively trading, spread (every session:
    0.5% in regular hours, 2% outside), affordability, order format."""
    from .common import current_session
    M = cfg["management"]
    try:
        if prefetched and sym in prefetched:                # quote already fetched in the batch request
            info = prefetched[sym]
            fresh = info.get("age_seconds") is None or info.get("age_seconds") <= getattr(b, "max_quote_age", 300)
            q = {sym: info["price"]} if info.get("price") and fresh else {}
        else:
            wait = getattr(b, "throttled_until", 0) - time.time()
            if wait > 0:
                time.sleep(min(wait + 0.5, 30))           # rate limited: wait, don't reject the stock
            q = b.quotes([sym])
            info = (getattr(b, "quote_info", {}) or {}).get(sym, {})
        regular = current_session() == "regular"
        px = q.get(sym)
        if not px and not regular:
            age = info.get("age_seconds")
            if info.get("price") and (age is None or age <= 30 * 60):
                px = info["price"]                     # outside regular hours: last trade < 30 min old
        if not px:
            age = info.get("age_seconds")
            return False, ("no recent trades" + (f" (last {age / 60:.0f} min ago)" if age else "")
                           if info.get("price") else f"no live price ({info.get('field') or 'not returned'})")
        cap = max_price if max_price is not None else cfg["limits"]["max_order_usd"]
        if px * 1.003 > cap:
            return False, f"one share ${px:,.2f} doesn't fit {'the buying power' if max_price is not None else 'the max order'} ${cap:,.2f}"
        sp = b.spread_pct(sym)
        limit = M.get("max_spread_pct", 0.005) if regular else M.get("max_spread_pct_extended", 0.02)
        if sp is not None and sp > limit:
            return False, f"spread {sp:.2%} too wide (limit {limit:.1%} {'now' if regular else 'outside regular hours'})"
        b.order_args_preview(sym, px, "regular")
        return True, f"${px:,.2f}" + (f", spread {sp:.2%}" if sp is not None else "")
    except Exception as e:
        return False, str(e)[:120]


def _first_cash(b, tries: int = 4, wait: float = 3.0) -> float:
    """(r162, RULES.md S7) The cash at the start; a reply without the figure is read again, not a failed connection."""
    from .brokers import AccountUnknown
    for k in range(tries):
        try:
            return b.cash()
        except AccountUnknown:
            if k == tries - 1:
                raise
            time.sleep(wait)


def cmd_go(code: bool = True, restart: bool = True):
    """`start` / `restart` (r76; was `go`). Always LIVE, all sessions (24/5): self-test, verify the account,
    start autopilot. Claude Code (Claude Pro subscription) first; the Claude API is the backup whenever
    Claude Code is unavailable or at its limit. `start` refuses if a trader is already running; `restart`
    stops it first."""
    import subprocess
    if not restart and run_in_progress():
        rv = _running_version()
        sys.exit("The trader is already running" + (f" (version {rv}, older than this code)" if rv else "")
                 + ".\n  python -m trader restart   stop it and start again (loads new code)\n"
                 "  python -m trader stop      stop it")
    from . import analyst, scanner
    from .common import SYMBOL_FILE, load_config, read_json
    say = lambda n, msg: print(f"[{n}/4] {msg}")
    from .common import write_json  # noqa: F401
    from . import __version__
    print(f"Trader version {__version__}")
    from . import whoasked
    print(whoasked.code_text(whoasked.code_state()))        # (r162) shown and warned about, never a reason not to start
    t0 = time.time()
    import hashlib
    from pathlib import Path as _P
    code_dir = _P(__file__).resolve().parent
    fp = hashlib.sha256(b"".join(f.read_bytes() for f in sorted(code_dir.glob("*.py")))).hexdigest()[:16]
    ok_file = _P(os.environ.get("TRADER_HOME", _P.cwd())) / "data" / "selftest_ok.json"
    try:
        passed_before = __import__("json").loads(ok_file.read_text()).get("fingerprint") == fp
    except (FileNotFoundError, ValueError):
        passed_before = False
    if passed_before:
        say(1, "Self-test: already passed for this exact code (skipped)")
    else:
        say(1, "Self-test (first run of this version)...")
        r = subprocess.run([sys.executable, "-m", "trader", "test", "--price", "25"], capture_output=True, text=True)
        last = (r.stdout.strip().splitlines() or ["no output"])[-1]
        if r.returncode != 0:
            fails = [l for l in r.stdout.splitlines() if "FAIL" in l][:5]
            sys.exit(f"      Self-test failed ({last}); not starting.\n      " + "\n      ".join(fails or [r.stderr[-300:]]))
        ok_file.parent.mkdir(parents=True, exist_ok=True)
        ok_file.write_text(__import__("json").dumps({"fingerprint": fp, "result": last}))
        print(f"      {last}  ({time.time() - t0:.0f} s)")
    if run_in_progress():
        print("      A trader was running; stopping it first...")
        cmd_stop()
        for _ in range(60):                                   # up to 60 s more
            if not run_in_progress():
                break
            __import__("time").sleep(1)
        if run_in_progress():
            sys.exit("      The previous trader didn't stop, so nothing new was started (it would run with "
                     "its OLD settings).\n      Run  python -m trader stop  and then  start  again.")
        print("      stopped.")
    cfg = load_config()
    cfg["analyst"]["engine"] = "claude_code"
    cfg["sessions"] = ["premarket", "regular", "afterhours", "overnight"]
    ok_engine, engine_msg = analyst.ready(cfg)
    if not ok_engine:
        # Claude Code missing: start anyway; the API backup (if a key is set) or no Claude at all - trading
        # itself never depends on Claude (it only explains trades and reviews lessons)
        api_cfg = {**cfg, "analyst": {**cfg["analyst"], "engine": "api"}}
        ok_api, api_msg = analyst.ready(api_cfg)
        engine_msg = (f"Claude Code unavailable ({engine_msg}); using the Claude API backup" if ok_api
                      else f"no Claude ({engine_msg}); trading continues without explanations")
        ok_engine = True
    say(2, f"LIVE. Watches 24/5 (stops, overnight checks); buys in regular hours only. "
           f"Claude: {engine_msg if ok_engine else 'none (' + engine_msg + ')'}")
    if not ok_engine:
        print("      Trading continues without Claude's checks; strategy, stops and limits still work.")
    say(3, "Connecting to your live account (read-only)...")
    from .common import scale_limits
    from .robinhood import RobinhoodBroker, mask
    try:
        b = RobinhoodBroker(cfg)
        cash = _first_cash(b)
    except (SystemExit, Exception) as e:
        sys.exit(f"      Robinhood connection failed: {str(e)[:200]}\n      Nothing can trade without it; "
                 "run  python -m trader start  again once the connection works.")
    try:
        eq = b.equity({})
    except Exception:
        eq = cash
    scale_limits(cfg, eq)
    print(f"      account {mask(b.account) if b.account else ''}, buying power ${cash:,.2f}")
    try:
        held = b.positions()
        print(f"      holdings: {len(held)} position(s)" + (": " + ", ".join(
            f"{t} x{p_.qty:g} @ ${p_.avg_cost:,.2f}" for t, p_ in sorted(held.items())) if held else "")
              + ("  -> all will be tracked and managed" if held else ""))
    except Exception as e:
        print(f"      holdings: could not read ({str(e)[:100]})")
    from . import universe as _uni
    _uni.BROKER = b
    appr = b.approvals_required() if hasattr(b, "approvals_required") else None
    if appr:
        print("      !! Robinhood requires YOUR MANUAL APPROVAL for every order the agent places on this account.")
        print("      !! Orders will wait in your Robinhood app and never execute on their own. To let the")
        print("      !! autopilot trade, turn off trade approvals for the agentic account in the Robinhood app.")
    elif appr is False:
        print("      trade approvals: not required (orders execute directly)")
    # (r115, user) no momentum stock list any more: the setups find their own stocks at signal time
    cfg["tickers"] = []
    say(4, "Starting live autopilot in the background...")
    os.environ["TRADER_MODE"] = "live"
    cmd_start(True, code=code, auto=True, learn=True)
    print("\nLive setups:\n" + setup_lines())
    print("  python -m trader        status")
    print("  python -m trader stop   stop")
    print("  python -m trader restart  restart (after a new build)")


def cmd_watch():
    """Follow the running trader's feed, wherever it's written."""
    import json as _json
    import time as _t
    from pathlib import Path as _P
    home = _P(os.environ.get("TRADER_HOME", _P.cwd()))
    try:
        info = _json.loads((home / "run_info.json").read_text())
    except (FileNotFoundError, ValueError):
        info = {}
    path = _P(info.get("output") or home / "data" / "live" / "run_output.log")
    running = health() == "running"
    if running:
        print(f"Trader RUNNING  version {info.get('version', '?')}  "
              f"{info.get('mode', '?').upper()}  planner {info.get('engine', '?')}  "
              f"stocks {', '.join(info.get('stocks', []))}")
    else:
        print("!! The trader is NOT running" + (" (not responding)" if health() == "stalled" else "")
              + ". Below is the LAST feed it wrote (old).")
        if last_crash():
            print(f"!! It crashed: {last_crash()}")
        print("!! Start it with:  python -m trader start\n")
    if not path.exists():
        sys.exit("No feed yet. Start trading with:  python -m trader start")
    print(f"Following {path}  (Ctrl+C stops watching; trading continues)\n")
    with open(path, errors="replace") as f:
        lines = f.readlines()
        print("".join(lines[-30:]), end="")
        try:
            while True:
                line = f.readline()
                if line:
                    print(line, end="")
                else:
                    _t.sleep(1)
        except KeyboardInterrupt:
            print("\nStopped watching. The trader is still running.")


def cmd_why():
    """Summarize today's live feed: signals, setups, skips by reason, pauses, errors, orders."""
    import collections
    import json as _json
    import re
    from pathlib import Path as _P
    home = _P(os.environ.get("TRADER_HOME", _P.cwd()))
    try:
        info = _json.loads((home / "run_info.json").read_text())
    except (FileNotFoundError, ValueError):
        info = {}
    jpath = home / "data" / info.get("mode", "live") / "journal.jsonl"
    if not jpath.exists():
        sys.exit("No records yet. Start trading with:  python -m trader start")
    if info.get("learn", True):
        return _why_learning(jpath, info)
    from zoneinfo import ZoneInfo
    import datetime as _dt
    today = _dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    ev, reasons, errors, tickers = collections.Counter(), collections.Counter(), collections.Counter(), set()
    by_session = collections.defaultdict(collections.Counter)
    from .common import current_session as _cs
    first = last = None
    for line in jpath.read_text(errors="replace").splitlines():
        try:
            r = _json.loads(line)
        except ValueError:
            continue
        ts = r.get("ts", "")
        try:
            day = _dt.datetime.fromisoformat(ts).astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        except ValueError:
            continue
        if day != today:
            continue
        first, last = first or ts, ts
        e = r.get("event", "")
        ev[e] += 1
        try:
            sess = _cs(_dt.datetime.fromisoformat(ts).astimezone(ZoneInfo("America/New_York"))) or "closed"
        except ValueError:
            sess = "?"
        by_session[sess][e] += 1
        if r.get("ticker"):
            tickers.add(r["ticker"])
        if e in ("buy_skipped", "buy_paused", "setup_skipped", "plan_paused", "evolve_paused"):
            reasons[re.sub(r"[\d.]+%?", "#", str(r.get("why") or r.get("reason") or ""))[:80]] += 1
        if e in ("error", "signal_error", "CRASHED", "ORDER FAILED", "ORDER_REJECTED", "throttled",
                 "stale_quote", "no_price", "analyst_error", "usage_limit"):
            errors[f"{e}: " + str(r.get("detail") or r.get("error") or r.get("note") or r.get("msg") or "")[:90]] += 1
    print(f"Today ({today}, {info.get('mode', 'live')} records): {sum(ev.values())} events"
          + (f", {first[11:16]}-{last[11:16]} UTC" if first else ""))
    print(f"Trader now: {health().upper()}   stocks: {', '.join(info.get('stocks', [])) or '?'}")
    et_now = _dt.datetime.now(ZoneInfo("America/New_York"))
    print("\nBy session (New York time):")
    for sess in ("overnight", "premarket", "regular", "afterhours"):
        c = by_session.get(sess)
        if not c:
            continue
        print(f"  {sess:<11} setups {c.get('setup', 0):>3}   buys {c.get('ORDER sent', 0):>3}   "
              f"stale quotes {c.get('stale_quote', 0):>5}   skipped/paused {c.get('buy_skipped', 0) + c.get('buy_paused', 0):>4}")
    if et_now.weekday() < 5 and (et_now.hour, et_now.minute) < (9, 30):
        print("  NOTE: the regular session (9:30-16:00 ET) hasn't started yet today. Overnight and early "
              "premarket rarely produce setups (little trading, no overnight 5-minute data).")
    print("\nPipeline (signal -> setup -> entry -> order):")
    for label, key in (("strategy setups found", "setup"), ("setups expired (no failed stop run)", "setup_expired"),
                       ("setups skipped (no safe level)", "setup_skipped"), ("buy orders sent", "ORDER sent"),
                       ("orders failed/rejected", "ORDER FAILED"), ("trades closed", "TRADE closed")):
        print(f"  {label:<40} {ev.get(key, 0)}")
    if reasons:
        print("\nWhy buys were skipped or paused (most common first):")
        for k, n in reasons.most_common(8):
            print(f"  {n:>5} x  {k}")
    if errors:
        print("\nProblems:")
        for k, n in errors.most_common(8):
            print(f"  {n:>5} x  {k}")
    if not ev.get("setup") and not ev.get("ORDER sent"):
        print("\nNo strategy setups today. Common causes: market risk-off (see above), no fresh prices,"
              " or the strategy found no qualifying pattern on these stocks.")
    print("\nPaste this output to get help.")


def _why_learning(jpath, info):
    """Learning-mode day summary: picks, entries, exits by reason, results, pending sells, problems."""
    import collections
    import json as _json
    import datetime as _dt
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    today = _dt.datetime.now(et).strftime("%Y-%m-%d")
    c, exits, problems, pnl, wins, losses, last_fail = (collections.Counter(), collections.Counter(),
                                                       collections.Counter(), 0.0, 0, 0, [])
    buys_kind, cash_c = collections.Counter(), collections.Counter()
    for line in jpath.read_text(errors="replace").splitlines():
        try:
            r = _json.loads(line)
            if _dt.datetime.fromisoformat(r.get("ts", "")).astimezone(et).strftime("%Y-%m-%d") != today:
                continue
        except ValueError:
            continue
        e = r.get("event", "")
        c[e] += 1
        if e == "ORDER sent" and r.get("side") == "buy":
            why_ = str(r.get("why", ""))
            buys_kind["pullback in momentum" if "pullback in momentum" in why_ else
                      "exploration" if "exploration" in why_ else "other"] += 1
        elif e == "TRADE closed":
            why_ = str(r.get("why", ""))
            key = ("momentum stalled" if "stalled" in why_ else "momentum gone" if "momentum gone" in why_ else
                   "no follow-through" if "follow-through" in why_ else "Friday close" if "Friday" in why_ else
                   "trailing stop" if "trailing" in why_ else "break-even stop" if "break-even" in why_ else
                   "loose stop" if "loose stop" in why_ else
                   "bad entry location" if "bad entry" in why_ else "closed outside" if "outside" in why_ else "other")
            exits[key] += 1
            p_ = float(r.get("pnl") or 0)
            pnl += p_
            wins += p_ > 0.005
            losses += p_ < -0.005
        elif e in ("buy_skipped_cash", "size_cut_cash", "pick_skipped_cash"):
            cash_c[e] += int(r.get("count") or 1) if e == "pick_skipped_cash" else 1
        elif e == "ORDER FAILED":
            if r.get("side") == "buy" and "can only purchase" in str(r.get("note") or ""):
                cash_c["rejected"] += 1
            last_fail.append(f"{r.get('ticker')} {r.get('side')}: {str(r.get('note') or 'no reason logged')[:110]}")
        elif e in ("usage_limit", "error", "CRASHED", "throttled", "exit_price_estimated", "sell_cancelled"):
            problems[f"{e}: " + str(r.get("note") or r.get("error") or r.get("detail") or r.get("why") or "")[:100]] += 1
    print(f"Today ({today}) - learning mode   trader: {health().upper()}")
    print(f"\nPicks: {c.get('learn_pick', 0)}   re-picks (no momentum): {c.get('learn_repick', 0)}")
    print(f"Buys: {sum(buys_kind.values())}  (" + ", ".join(f"{k} {v}" for k, v in buys_kind.items()) + ")")
    print(f"Closed: {sum(exits.values())}  net ${pnl:+.2f}  ({wins} in profit, {losses} at a loss)")
    for k, v in exits.most_common():
        print(f"   {v:>3} x  {k}")
    print(f"Buying power: {cash_c['buy_skipped_cash']} buys skipped, {cash_c['size_cut_cash']} size cuts, "
          f"{cash_c['pick_skipped_cash']} candidates unaffordable, {cash_c['rejected']} rejected by Robinhood")
    print(f"Sells waiting for a fill: {c.get('sell_pending', 0)} sent, {c.get('sell_cancelled', 0)} cancelled and resent")
    if last_fail:
        print(f"\nFailed orders ({len(last_fail)}), latest:")
        for f_ in last_fail[-5:]:
            print(f"   {f_}")
    if problems:
        print("\nOther issues:")
        for k, v in problems.most_common(6):
            print(f"   {v:>3} x  {k}")
    if c.get("stale_quote"):
        print(f"\n(Stale quotes ignored: {c['stale_quote']}; normal outside regular hours.)")


def _learning_active() -> bool:
    """The running (or last started) trader is in learning mode."""
    import json as _json
    from pathlib import Path as _P
    try:
        return bool(_json.loads((_P(os.environ.get("TRADER_HOME", _P.cwd())) / "run_info.json").read_text()).get("learn"))
    except (FileNotFoundError, ValueError):
        return False


def cmd_show(cycle: str | None = None):
    """What the trader learned in one cycle (trading day) compared with the previous one."""
    import datetime as _dt
    import json as _json
    from zoneinfo import ZoneInfo
    from . import learnmode as LM
    from .common import JOURNAL, load_config, read_json
    events = []
    if JOURNAL.exists():
        for line in JOURNAL.read_text(errors="replace").splitlines():
            if any(k in line for k in ('"lesson"', '"ORDER FAILED"', '"learn_equity"', '_cash"')):
                try:
                    events.append(_json.loads(line))
                except ValueError:
                    pass
    r = LM.compare(cycle, events, LM.allowed_stocks(load_config()))
    if not r:
        sys.exit("No closed trades yet: nothing learned so far.")
    if r.get("error"):
        sys.exit(r["error"])
    et = ZoneInfo("America/New_York")
    hm = lambda ts: _dt.datetime.fromtimestamp(ts, et).strftime("%H:%M") if ts else "-"
    day = lambda d: _dt.date.fromisoformat(d).strftime("%a %b %d") if d else "none"
    a, b = r["this"], r["prev"]
    print(f"What I learned: cycle {day(r['cycle'])} vs previous {day(r['previous'])}")
    print("(a cycle = one trading day; the evening/overnight session before it counts toward it)")
    print(f"\nResults{'':<22}{'previous':>12}{'this cycle':>14}")
    rows = [("closed trades", b["n"], a["n"], "{}"), ("net $", b["net"], a["net"], "{:+.2f}"),
            ("in profit", b["wins"], a["wins"], "{}"), ("at a loss", b["losses"], a["losses"], "{}"),
            ("average win $", b["avg_win"], a["avg_win"], "{:+.2f}"),
            ("average loss $", b["avg_loss"], a["avg_loss"], "{:+.2f}"),
            ("best running total $", b["peak"], a["peak"], "{:+.2f}"),
            ("given back from best $", b["gave_back"], a["gave_back"], "{:.2f}")]
    for label, pv, tv, f in rows:
        print(f"  {label:<27}{(f.format(pv) if r['previous'] else '-'):>12}{f.format(tv):>14}")
    if a["peak_at"]:
        print(f"  best running total this cycle reached at {hm(a['peak_at'])} New York time (realized trades only)")
    eq = r.get("equity")
    if eq:
        bt = _dt.datetime.fromisoformat(eq["best_ts"]).astimezone(et).strftime("%H:%M")
        print(f"  incl. open positions: best ${eq['best']:+.2f} at {bt}, latest ${eq['last']:+.2f} "
              f"(gave back ${eq['best'] - eq['last']:.2f})")
    else:
        print("  incl. open positions: not recorded for this cycle (recorded from r60 on)")
    if a["best"] and a["worst"]:
        print(f"  best trade {a['best']['ticker']} {a['best']['pnl']:+.2f}, worst {a['worst']['ticker']} "
              f"{a['worst']['pnl']:+.2f}")
    print("  exits this cycle: " + "; ".join(f"{k} {v[0]} ({v[1]:+.2f})" for k, v in
                                             sorted(a["exits"].items(), key=lambda kv: -kv[1][0])))
    cs, cp = r.get("cash") or {}, r.get("cash_prev")
    if cs:
        f_ = lambda c: (f"{c['skipped']} buys skipped, {c['size_cut']} size cuts, {c['unaffordable']} candidates "
                        f"unaffordable, {c['rejected']} rejected by Robinhood") if c else "-"
        print(f"\nBuying power (each counted once per stock per 30 min; recorded from r63 on)")
        print(f"  this cycle: {f_(cs)}" + (f"  [{', '.join(cs['skipped_stocks'][:8])}]" if cs["skipped_stocks"] else ""))
        print(f"  previous:   {f_(cp)}")
    top = lambda w: ", ".join(k for k, _ in sorted(w.items(), key=lambda kv: -kv[1])[:3])
    for g, label in (("regular", "regular hours, 9:30-16:00"), ("extended", "extended hours: pre, after, overnight")):
        w0, w1 = r["w_before"][g], r["w_after"][g]
        n_g = (r.get("groups_n") or {}).get(g, 0)
        print(f"\nSignal weights, {label} - {n_g} trade(s) this cycle (used only to rank picks in those hours)")
        if not n_g:
            print(f"  unchanged; most trusted: {top(w1)}")
            continue
        print(f"  {'signal':<22}{'before':>8}{'after':>8}{'change':>9}")
        for k in sorted(w1, key=lambda k: -abs(w1[k] - w0.get(k, 0))):
            d = w1[k] - w0.get(k, 0)
            mark = ("  now trusted" if w0.get(k, 0) <= 0 < w1[k] else "  now distrusted" if w1[k] < 0 <= w0.get(k, 0)
                    else "")
            print(f"  {k:<22}{w0.get(k, 0):>+8.2f}{w1[k]:>+8.2f}{d:>+9.2f}{mark}")
        print(f"  most trusted before: {top(w0)}\n  most trusted now:    {top(w1)}")
    if not r["replay_matches"]:
        print("  (note: the saved weights differ from this replay; they were reset or edited at some point)")
    if r["signals"]:
        print("\nThis cycle, by signal at entry (avg % per trade when present vs absent)")
        for s in r["signals"][:6]:
            print(f"  {s['feature']:<22} present {s['n_on']:>2}: {s['avg_on']:+.2f}% ({s['win_on']:.0%} won)   "
                  f"absent {s['n_off']:>2}: {s['avg_off']:+.2f}% ({s['win_off']:.0%} won)")
    from . import learning
    d = read_json(learning.LESSONS_FILE) or {}
    upd = d.get("updated")
    print(f"\nLessons: {len(r['lessons'])} new lesson lines this cycle (per closed trade and from reviews; "
          "informational, not used in decisions)")
    if d.get("lessons") and upd and LM.cycle_of(upd) == r["cycle"]:
        print("  latest review:")
        for x in d["lessons"][:5]:
            print(f"  - {x}")
    else:
        for x in r["lessons"][-5:]:
            print(f"  - {x}")
    wa, wc = r.get("windows_all") or {}, r.get("windows") or {}
    if wa:
        print("\nBy time of entry (New York time)        this cycle        all cycles")
        for name, a_, b_ in LM.WINDOWS:
            if name == "overnight" and a_ == 0:
                continue
            x, y = wc.get(name), wa.get(name)
            lim = (y and y["n"] >= LM.WINDOW_MIN_TRADES and y["net"] < 0)
            f = lambda z: f"{z['n']:>3} trades {z['net']:+7.2f}" if z else f"{'-':>18}"
            print(f"  {name:<11} {a_ // 60:02d}:{a_ % 60:02d}-{b_ // 60 % 24:02d}:{b_ % 60:02d}       {f(x)}    {f(y)}"
                  + (f"   limited to {LM.WINDOW_LOSING_MAX} positions" if lim else ""))
    from . import learnshadow as LS
    sh_c = LS.summarize(LS.done(r["cycle"], LM.cycle_of))
    sh_a = LS.summarize(LS.done())
    print(f"\nShadow trades (virtual, every momentum stock, spread charged; from r67): "
          f"{sh_c['n']} closed this cycle, {sh_a['n']} in all")
    if sh_a["n"]:
        f_ = lambda d: f"{d['n']:>4} {d['avg']:+.3f}% {d['won']:>4.0%}" if d else f"{'-':>17}"
        print(f"  {'exit rule':<30}{'this cycle (n, avg, won)':>26}{'all (n, avg, won)':>22}")
        names = [LS.LIVE_RULE] + sorted((n for n in sh_a["all"] if n != LS.LIVE_RULE),
                                        key=lambda n: -sh_a["all"][n]["avg"])[:6]
        for n in names:
            print(f"  {n:<30}{f_(sh_c['all'].get(n)):>26}{f_(sh_a['all'].get(n)):>22}")
        if sh_a.get("context"):
            print("  by context (entry kind | hours | day type): live policy and the best policy so far")
            for key, agg in sorted(sh_a["context"].items()):
                live = agg.get(LS.LIVE_RULE)
                pols = {n: agg[n] for n in LS.POLICY_RULES if n in agg}
                best = max(pols.items(), key=lambda kv: kv[1]["avg"]) if pols else None
                if best:
                    print(f"    {key:<30} n={best[1]['n']:>4}  live {live['avg'] if live else 0:+.3f}%   best {best[0]} {best[1]['avg']:+.3f}%")
        for key, label in (("regime", "market"), ("macro_side", "macro"), ("leader", "leader"), ("group", "hours")):
            parts = []
            for k, agg in sh_a[key].items():
                live = agg.get(LS.LIVE_RULE)
                best = max(agg.items(), key=lambda kv: kv[1]["avg"]) if agg else None
                if live and best:
                    parts.append(f"{label} {k}: live {live['avg']:+.3f}% (n={live['n']}), best {best[0]} {best[1]['avg']:+.3f}%")
            if parts:
                print("  " + " | ".join(parts))
        print(f"  size: {LM.shares_per_position()[1]}")
    print("\nPlan check (did the trader follow its own rules?)")
    for ok, text in r["plan"]:
        print(f"  {'ok' if ok else '!!'}  {text}")
    print(f"\nOther cycles: python -m trader show YYYY-MM-DD   ({', '.join(r['cycles'][-6:])})")


# (r165, RULES.md B6) on both status screens
PAUSED_TEXT = ("PAUSED: no new buys, and a buy that is still open is cancelled. Exits and stops go on. "
               "To buy again: python -m trader resume")


def cmd_status_learning():
    """Status for learning mode (no strategy-mode plans, challenger, shadow or activity levels)."""
    from . import learnmode as LM, usage, __version__
    from .common import MODE, PAUSE_FILE, ROOT, current_session, load_config, read_json
    info = read_json(ROOT / "run_info.json") or {}
    cfg = load_config()
    cfg["analyst"]["engine"] = info.get("engine", "api")
    h = health()
    now_s = current_session() or "closed"
    sess = info.get("sessions", [])
    running_ver = _running_version()
    print(f"Version:     {__version__}   ({MODE.upper()} records, learning mode)"
          + (f"   (RUNNING {running_ver}: restart to use the new code)" if running_ver else ""))
    print(f"Trader:      {'RUNNING' if h == 'running' else 'NOT RESPONDING' if h == 'stalled' else 'not running'}")
    print(f"Sessions:    {', '.join(sess) or '?'}   (now: {now_s}, {'ACTIVE' if now_s in sess else 'inactive'})")
    print(f"Orders:      {PAUSED_TEXT if PAUSE_FILE.exists() else 'allowed'}")
    try:
        from .universe import UNIVERSE_FILE
        u = read_json(UNIVERSE_FILE) or {}
        print(f"Universe:    {len(u.get('symbols', []))} stocks pass the filters ({u.get('source', '?')})")
    except Exception:
        pass
    k, why_k = LM.shares_per_position()
    print(f"Size:        {why_k}")
    st = read_json(LM.STATE_FILE) or {}
    pos = st.get("positions", {})
    print(f"Positions:   {len(pos)} of up to {LM.allowed_stocks(cfg)}")
    for sym, p in pos.items():
        held = (time.time() - p.get("at", time.time())) / 60
        print(f"  {sym:<6} {p.get('qty', 1)} @ {p.get('entry')}  held {held:.0f} min  stop {p.get('stop', '-')}"
              + ("  (selling)" if p.get("selling") else ""))
    from . import money
    for line in money.status_lines():                  # (r163, RULES.md B5)
        print(line)
    picks = dict(st.get("picks") or {})
    if st.get("pick"):
        picks.setdefault(st["pick"].get("symbol"), st["pick"])
    if picks:
        print(f"Watching:    {len(picks)} candidate(s) for a pullback: " + ", ".join(
            f"{s_} ({(time.time() - p_.get('at', time.time())) / 60:.0f} min)" for s_, p_ in picks.items()))
    cool = [s for s, t in (st.get("cooldown") or {}).items() if time.time() - t < LM.REENTRY_COOLDOWN_MIN * 60]
    print(f"Cooldown:    {len(cool)} stock(s) left alone after an exit" + (f": {', '.join(cool)}" if cool else ""))
    today = LM.cycle_of(time.time())
    ts = [t for t in LM.trades() if t.get("exit") and t.get("closed") and LM.cycle_of(t["closed"]) == today]
    print(f"Today:       {len(ts)} closed, net ${sum(t.get('pnl') or 0 for t in ts):+.2f}"
          f"   (details: python -m trader why / show)")
    d = st.get("day") or {}
    if d.get("cycle") == today:
        print(f"Day total:   ${d.get('total', 0):+.2f} incl. open positions (best ${d.get('best', 0):+.2f})"
              + (f"   NEW BUYS STOPPED: {d['stopped']}" if d.get("stopped") else ""))
    win = LM.window_of(time.time())
    rec = LM.window_record().get(win)
    if rec:
        lim = rec["n"] >= LM.WINDOW_MIN_TRADES and rec["net"] < 0
        print(f"Time window: {win}: {rec['n']} trades so far, net ${rec['net']:+.2f}"
              + (f" -> at most {LM.WINDOW_LOSING_MAX} positions while in it" if lim else ""))
    from . import playbook as PB
    dt_ = (st.get("daytype") or {}).get("type") or "neutral"
    print(f"Day type:    {dt_}   -> regular hours: {PB.mode('regular', dt_)} mode "
          f"(up to {PB.MAX_POSITIONS[PB.mode('regular', dt_)]} positions); extended hours: defensive (up to 3)")
    for key, v in sorted((st.get("policies") or {}).items()):
        print(f"  exits {key:<28} {v.get('policy'):<11} {v.get('why', '')[:70]}")
    mc = st.get("macro") or {}
    if mc:
        from . import macro as MC
        print(f"Macro:       {mc.get('side')} ({mc.get('score')}): {MC.describe(mc.get('ch') or {})[:150]}")
    o = st.get("orb") or {}
    if o.get("cycle"):
        print(f"Opening:     {len(o.get('range', {}))} gappers ranged, {len(o.get('done', []))} setups taken or shadowed today")
    from . import learnshadow as LS
    sa = LS.summarize(LS.done())["all"].get(LS.LIVE_RULE)
    print(f"Shadow:      {len(LS.load_open())} open, " + (f"{sa['n']} closed, live rule {sa['avg']:+.3f}% avg" if sa else "none closed yet"))
    print(f"Learning:    {LM.summary()}")
    print(f"Claude use:  ${usage.spent_today(cfg):.2f} of ${usage.budget(cfg):.2f} today")


def cmd_dashboard():
    """One screen: is it running, which stock, today's live results, goal, learning."""
    import json
    from . import evolve as ev, usage
    from .common import JOURNAL, PEAK_FILE, STATE_FILE, SYMBOL_FILE, load_config, read_json, current_session
    from .common import ROOT
    info = read_json(ROOT / "run_info.json") or {}
    cfg = load_config()
    cfg["analyst"]["engine"] = info.get("engine", "api")
    from .scanner import active_symbols
    sym = ", ".join(active_symbols()) or "none"
    st = read_json(STATE_FILE) or {}
    from . import __version__
    running_ver = _running_version()
    print(f"Version:  {__version__}" + (f"   (RUNNING {running_ver}: restart to use the new code)" if running_ver else ""))
    running = health() == "running"
    how = ("Claude Code + API backup, " + ", ".join(info.get("sessions", []))
           if info.get("engine") == "claude_code" else "Claude API, regular hours")
    h = health()
    try:
        from .robinhood import login_expiry as _lx
        import datetime as _dt
        from zoneinfo import ZoneInfo as _Z
        _e, _how = _lx()
        if _e:
            _left = (_e - _dt.datetime.now().timestamp()) / 3600
            print(f"Robinhood login expires {_dt.datetime.fromtimestamp(_e, _Z('America/New_York')):%a %m-%d %H:%M} ET "
                  f"({'EXPIRED' if _left <= 0 else f'in {_left:.0f} h'}; {_how})")
    except Exception:
        pass
    _rd = research_data_note(ROOT)
    if _rd:
        print(_rd)
    if h == "running":
        print(f"Trader:   RUNNING {info.get('mode', 'live').upper()} - {how}")
    elif h == "stalled" and heartbeat_age()[1].get("stage", "running") != "running":
        print(f"Trader:   STARTING - current step: {heartbeat_age()[1].get('stage')}")
    elif h == "stalled":
        age, _ = heartbeat_age()
        print(f"Trader:   NOT RESPONDING (last sign of life {age / 60 if age else 0:.0f} min ago)  ->  "
              "python -m trader restart")
    else:
        print("Trader:   STOPPED  ->  python -m trader start")
        crash = last_crash()
        if crash:
            print(f"Last crash: {crash}")
    learn = bool(info.get("learn"))
    from .common import PAUSE_FILE
    if PAUSE_FILE.exists():
        print(PAUSED_TEXT)
    if learn:
        from . import learnmode as _lm
        _pos = (read_json(_lm.STATE_FILE) or {}).get("positions", {})
        from . import setups as _su
        _en = _su.enabled(cfg)
        print(f"Mode:     {'setups: ' + ', '.join(_en) + ' (buys in regular hours only; each pick 1/' + str(_su.slots(cfg)) + ' of the account)' if _en else 'learning (momentum)'}; "
              f"{len(_pos)} position(s) open"
              f"      market session now: {current_session() or 'closed'}")
        _tr = []
        try:
            _tr = [json.loads(x) for x in open(_lm.TRADES_FILE) if x.strip()]
        except OSError:
            pass
        for _n in _en + sorted(_su.ON_HOLD):
            if _n in _su.ON_HOLD:
                print(f"  {_n:8} {_su.on_hold_text(_n)}")
            _k = _su.SETUPS[_n].EKIND
            _t = [x for x in _tr if x.get("ekind") == _k]
            _o = [s_ for s_, p_ in _pos.items() if p_.get("ekind") == _k]
            _w = sum(1 for x in _t if (x.get("pnl") or 0) > 0)
            _fc = [x["fill"]["total_vs_backtest_pct"] for x in _t if (x.get("fill") or {}).get("total_vs_backtest_pct") is not None]
            print(f"  {_n:8} {_su.LABEL[_n]}: {len(_t)} closed, {_w} won, P&L ${sum(x.get('pnl') or 0 for x in _t):+.2f}"
                  f"; open {', '.join(_o) or 'none'}"
                  + (f"; fill cost vs backtest {sum(_fc) / len(_fc):+.2f}%/trade ({len(_fc)})" if _fc else ""))
        for _s, _p in _pos.items():
            if _p.get("unsure"):                      # (r162, RULES.md O6)
                print(f"  !! ORDER NOT CONFIRMED: buy {_s} x{_p.get('qty')}, no answer from Robinhood; still looking. "
                      "Check it in the Robinhood app.")
            if (_p.get("selling") or {}).get("unsure"):       # (r164, RULES.md O7)
                print(f"  !! ORDER NOT CONFIRMED: sale of {_s}, {_p['selling'].get('qty')} shares, no answer from Robinhood; "
                      "still looking. Check it in the Robinhood app.")
        try:
            _g = json.loads((_lm.STATE_FILE.parent / "guard.json").read_text())
            if _g.get("halted") or _g.get("day_halted"):
                print("  ACCOUNT GUARD ON: " + ("15% under the peak - setup buys stopped until `python -m trader resume`"
                                               if _g.get("halted") else "7% down today - no setup buys until tomorrow"))
        except (OSError, ValueError):
            pass
        from . import money
        for line in money.status_lines():              # (r163, RULES.md B5)
            print("  " + line)
    else:
        print(f"Stocks:   {sym}      market session now: {current_session() or 'closed'}")
        from . import activity as _act
        print(f"Activity: level {_act.level()} ({_act.settings()['name']})")
    trades_today, pnl_today, last_events = 0, 0.0, []
    if JOURNAL.exists():
        lines = JOURNAL.read_text(errors="replace").splitlines()
        for l in lines:
            try:
                r = json.loads(l)
            except ValueError:
                continue
            if r.get("event") == "TRADE closed" and r.get("ts", "").startswith(st.get("day", "x")):
                trades_today += 1
            if r.get("event", "").startswith("TRADE") and r.get("ts", "").startswith(st.get("day", "x")):
                pnl_today += r.get("pnl") or 0
            if r.get("event", "") in ("ORDER sent", "ORDER FAILED", "ORDER UNANSWERED", "order_unconfirmed", "sale_missed",
                                      "state_unreadable", "state_not_saved", "TRADE closed", "ORDER_REJECTED",
                                      "DRAWDOWN_LIMIT", "loss_limit_hit", "SESSION_DROPPED", "usage_limit"):
                last_events.append(r)
    if learn:
        _today = _lm.cycle_of(time.time())
        _ts = [t for t in _lm.trades() if t.get("exit") and t.get("closed") and _lm.cycle_of(t["closed"]) == _today]
        trades_today, pnl_today = len(_ts), sum(t.get("pnl") or 0 for t in _ts)
    print(f"Today:    {trades_today} completed trades, realized ${pnl_today:+.2f}"
          + ("   (new buys halted for today)" if st.get("buys_halted") else ""))
    if (read_json(PEAK_FILE) or {}).get("halted"):
        print("ATTENTION: drawdown limit reached; new buys halted until  python -m trader resume")
    ex_ = usage.expenses(cfg)
    print(f"Goal:     profit ${ex_['profit']:.2f} vs expenses ${ex_['total']:.2f} -> "
          + ("COVERED" if ex_["covered"] else f"not yet (break-even ${ex_['breakeven_per_day']:.2f}/day)"))
    try:
        from . import learnmode as _lm
        print(f"Learning mode: {_lm.summary()}")
    except Exception:
        pass
    if learn:
        print(f"Claude use today ${usage.spent_today(cfg):.2f} of ${usage.budget(cfg):.2f}   "
              "(what changed: python -m trader show)")
    else:
        print(f"Learning: {'challenger in forward test' if ev.CHALLENGER_FILE.exists() else 'no challenger'}; "
              f"Claude use today ${usage.spent_today(cfg):.2f} of ${usage.budget(cfg):.2f}")
    for r in last_events[-5:]:
        ts = r.get("ts", "")[11:16]
        print(f"  {ts} UTC  {r.get('event')}  " + "  ".join(f"{k}={v}" for k, v in r.items()
                                                      if k in ("ticker", "side", "qty", "pnl", "why", "note"))[:150])


def cmd_status(cfg):
    from . import plan
    from .common import MODE, PAPER_FILE, PAUSE_FILE, STATE_FILE, current_session, read_json
    plans, ages = plan.load(cfg["tickers"] or None)
    now = current_session() or "closed"
    print(f"Stocks:      {', '.join(cfg['tickers'])}")
    from . import activity as _act
    _a = _act.settings()
    print(f"Activity:    level {_act.level()} ({_a['name']}): entries {_a['mode']}, up to {_a['max_symbols']} stocks"
          "  - steps up after a day without trades, down when trades lose")
    print(f"Mode:        {MODE.upper()} records" + ("" if MODE == "live" else "   (paper records: drop --paper for live)"))
    h = health()
    print(f"Trader:      {'RUNNING' if h == 'running' else 'NOT RESPONDING' if h == 'stalled' else 'not running'}")
    if h == "stopped" and last_crash():
        print(f"Last crash:  {last_crash()}")
    from . import analyst, usage
    ok, msg = analyst.ready(cfg)
    print(f"Planner:     {msg}")
    from . import evolve as _ev
    if _ev.CHALLENGER_FILE.exists():
        meta = _ev._challenger_meta()
        print(f"Challenger:  forward-testing since {meta.get('created_day')} ({meta.get('idea', '')[:80]})")
    else:
        print("Challenger:  none (the live strategy is the champion)")
    pool = usage.profit_pool(cfg)
    print(f"Claude use:  ${usage.spent_today(cfg):.2f} of ${usage.budget(cfg):.2f} today "
          f"({usage.route('plan', cfg)[1]})")
    print(f"Token pool:  live profit ${pool['profit']:.2f} - API spent ${pool['api_spent_total']:.2f} = net "
          f"${pool['net']:.2f}; ${pool['available']:.2f} available for extra learning")
    print(f"Sessions:    {', '.join(cfg['sessions'])}   (now: {now}, "
          f"{'ACTIVE' if now in cfg['sessions'] else 'inactive'})")
    print(f"Orders:      {'PAUSED' if PAUSE_FILE.exists() else 'allowed'}")
    print(f"Today:       {read_json(STATE_FILE) or 'no activity yet'}")
    if not plans:
        print("Plans:       none yet")
    auto_mode = bool((read_json(__import__("pathlib").Path(os.environ.get("TRADER_HOME", ".")) / "run_info.json") or {}).get("auto"))
    if auto_mode and plans:
        print("Claude's news check (autopilot: only 'exit' or an earnings flag blocks buys; 'hold' does not):")
    for t, p in plans.items():
        if auto_mode:
            veto = "VETO: exit" if p.stance == "exit" else "VETO: earnings/news" if getattr(p, "event_risk", False) else "no veto"
            print(f"  {t} ({ages[t]:.0f} min old): {veto}\n      {p.reason}")
        else:
            print(f"  {t} ({ages[t]:.0f} min old): {p.stance}  entry<={p.entry_below}  stop={p.stop_loss}  "
                  f"take-profit={p.take_profit}  size=${p.target_usd:.0f}\n      {p.reason}")
    try:
        from . import shadow as _sh
        print(f"Shadow:      {_sh.summary_text()}")
    except Exception:
        pass
    paper = read_json(PAPER_FILE) if MODE == "paper" else None
    if paper:
        print(f"Paper acct:  cash ${paper['cash']:,.2f}, positions "
              f"{ {t: v['qty'] for t, v in paper['positions'].items() if v['qty']} }")


_PROC_START = time.time()


def _heartbeat(**extra):
    from . import __version__
    from .common import ROOT, write_json
    try:                                      # a status signal only: never let it stop the trader
        write_json(ROOT / "heartbeat.json", {"ts": time.time(), "pid": os.getpid(), "started": _PROC_START,
                                             "version": __version__, **extra})
    except OSError:
        pass


def research_data_note(root, now: float | None = None) -> str | None:
    """(r152, user) Research data collector (data/research/collect.py): a line only when something needs attention -
    low disk, a failed collection, or no collection for more than 10 days (bars older than Yahoo's window are lost)."""
    import json, time as _t
    f = root / "data" / "research" / "collect_status.json"
    try:
        stt = json.loads(f.read_text())
    except (FileNotFoundError, ValueError):
        return None
    msgs = list(stt.get("warnings") or [])
    try:
        age = ((now or _t.time()) - _t.mktime(_t.strptime(stt["last_run"], "%Y-%m-%d %H:%M"))) / 86400
        if age > 10:
            msgs.append(f"no collection for {age:.0f} days (run: python data/research/collect.py)")
    except (KeyError, ValueError):
        pass
    if not msgs:
        return None
    return (f"Research data: WARNING - " + "; ".join(msgs) + f"  ({stt.get('free_gb', '?')} GB free, "
            f"research data {stt.get('research_gb', '?')} GB)")


def _running_version() -> str | None:
    """(r75) The running trader's version when it differs from the code on disk (not restarted yet)."""
    from . import __version__
    try:
        hb = heartbeat_age()[1]
        if health() == "running" and hb.get("version") and hb["version"] != __version__:
            return hb["version"]
    except Exception:
        pass
    return None


def heartbeat_age() -> tuple[float | None, dict]:
    import json as _json
    from pathlib import Path as _P
    try:
        d = _json.loads((_P(os.environ.get("TRADER_HOME", _P.cwd())) / "heartbeat.json").read_text())
        return time.time() - float(d["ts"]), d
    except (OSError, ValueError, KeyError):
        # (r113) OSError: on Windows the file is briefly locked while the trader replaces it (PermissionError)
        return None, {}


def startup_prices_text(tickers, prices) -> str:
    """(r153) The startup 'Prices:' line. No fixed list (setups pick their own stocks) is not 'none fresh yet'."""
    if not tickers:
        return "no fixed stocks (setups pick their own)"
    return ", ".join(f"{t} ${p}" for t, p in prices.items()) or "none fresh yet"


def entries_text(cfg, learn, auto) -> str:
    """How entries are made, for the `started` record (learning mode: the CURRENT size and limit)."""
    if learn:
        m = (cfg or {}).get("management") or {}
        from . import setups as SU
        if m.get("exit_mode", "policy") == "policy" and m.get("entry_mode", "gapdown") != "playbook" and (SU.enabled(cfg) or SU.ON_HOLD):
            # (r153) the tested setups trade (learnmode tick -> _run_setups): their size rule, not the momentum one
            return (f"setups {', '.join(SU.enabled(cfg)) or 'none'}: 1/{SU.slots(cfg)} of the account per pick, "
                    f"whole shares rounded down, at least 1"
                    + "".join(f"; {n} {SU.on_hold_text(n)}" for n in sorted(SU.ON_HOLD)))
        from .learnmode import allowed_stocks, shares_per_position
        k = shares_per_position()[0]
        return f"learning mode ({k} share{'s' if k > 1 else ''} per new position, up to {allowed_stocks(cfg)} stocks)"
    return "strategy (auto)" if auto else "Claude plans"


def cmd_run(cfg, live, auto=False, learn=False):
    """Run the trader; any crash is written to the feed with its reason (never a silent death)."""
    from .common import log
    try:
        _run(cfg, live, auto, learn)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as e:
        import traceback
        tb = traceback.format_exc().strip().splitlines()
        log("CRASHED", error=repr(e)[:300], where=" | ".join(tb[-4:])[:400])
        raise


def _connect(cfg, live, attempts=3):
    """Broker connection with retries (Robinhood can be briefly unavailable or rate-limited)."""
    from .common import log
    for k in range(1, attempts + 1):
        try:
            return get_broker(cfg, live)
        except (Exception, SystemExit) as e:
            if k == attempts:
                log("CRASHED", error=f"could not connect to the broker after {attempts} tries: {str(e)[:200]}")
                raise SystemExit(1)
            wait = int(os.environ.get("TRADER_CONNECT_WAIT", "20")) * k
            log("connect_retry", attempt=k, wait_seconds=wait, error=str(e)[:160])
            time.sleep(wait)


def setup_lines() -> str:
    """The setups that trade, then the ones on hold (r154)."""
    from . import setups as SU
    live = [f"  - {SU.LABEL[n]}" for n in SU.LABEL if n not in SU.ON_HOLD]
    return "\n".join(live + [f"  - {SU.on_hold_text(n)} - {SU.LABEL[n]}" for n in SU.LABEL if n in SU.ON_HOLD])


def _playbook_banner(cfg, eq):
    """(r115) Feed header in playbook mode: only the rules that trade now."""
    from . import setups as SU, learnmode as LM
    print(f"Account ${eq:,.2f}" if eq else "Account value: not read yet")
    print(f"Live buys (regular hours only), each 1/{SU.slots(cfg)} of the trading account, whole shares rounded down, "
          f"at least 1:")
    print(setup_lines())
    print("Stops: gap-down -10% (sold at 15:55 anyway); sell-off and manual/transferred positions -20% of the average cost.")
    print(f"Crash breakers: no setup buys after -{LM.GUARD_DAY_PCT:.0f}% in a day, or {LM.GUARD_PEAK_PCT:.0f}% under the "
          "peak (until `python -m trader resume`). Stops and exits always run.")


def _strategy_banner(cfg, eq, M, L):
    """Feed header of the paused strategy mode."""
    print(f"Stock {cfg['tickers'][0]}, sessions {', '.join(cfg['sessions'])}"
          + (f", account ${eq:,.2f}" if eq else ""))
    print(f"Risk per trade:  {M['risk_per_trade_pct']:.1%} of account"
          + (f" (${eq * M['risk_per_trade_pct']:,.2f} now)" if eq else "")
          + f"; buys need reward >= {M['min_reward_risk']}x risk")
    print(f"Managing trades: breakeven stop at +{M['breakeven_at_r']}R, sell {M['partial_fraction']:.0%} "
          f"at +{M['partial_at_r']}R, then trail {M['trail_r']}R below the high")
    pct = lambda k: f" ({M[k]:.0%})" if M.get(k) is not None else ""
    print(f"Account guards:  no new buys after ${L['daily_loss_usd']:,.2f}{pct('daily_loss_pct')} daily loss or "
          f"{M['max_drawdown_pct']:.0%} drawdown from peak; no buys if spread > {M['max_spread_pct']:.1%}")
    print(f"Hard ceilings:   max order ${L['max_order_usd']:,.2f}{pct('max_order_pct')}, "
          f"max position ${L['max_position_usd']:,.2f}{pct('max_position_pct')}, "
          f"max total ${L['max_total_usd']:,.2f}{pct('max_total_pct')}, {L['max_trades_per_day']} trades/day")


def _strategy_footer(cfg, free):
    from . import usage
    print(f"Active during: {', '.join(cfg['sessions'])}. Claude every {cfg['analyst']['every_minutes']} min "
          "within those sessions. Ctrl+C to stop.")
    print("Learning: " + ("continuous (evolution twice a day, max 10 rounds per day of new data; review after "
                          "new trades; daily tuning; also on weekends)" if free else
                          "outside trading hours (daily evolution and review, weekly tuning)"))
    pool = usage.profit_pool(cfg)
    print(f"Claude budget: ${usage.budget(cfg):.2f}/day "
          + ("(subscription-equivalent; Pro-safe default)" if free else "(real API dollars, grows with profit)")
          + f", ${usage.spent_today(cfg):.2f} used today. Under pressure: evolution pauses first, then "
            "reviews, then live checks. Stops/exits never pause.")
    print(f"Profit-funded tokens: live realized profit ${pool['profit']:.2f}, API spent ${pool['api_spent_total']:.2f}, "
          f"available ${pool['available']:.2f} (up to ${pool['daily_cap']:.2f}/day)"
          + ("; used when the subscription budget runs out" if free else ""))


def _run(cfg, live, auto=False, learn=False):
    from . import analyst, backtest, evolve, learning, usage
    from .common import current_session, log
    from .executor import Executor
    from .robinhood import mask
    lock = lock_run()                                   # noqa: F841 (held until exit)
    if learn and (cfg.get("management") or {}).get("entry_mode", "gapdown") != "playbook":
        cfg["tickers"] = []                             # (r115) setups pick their own stocks; no momentum list
    from .common import STOP_FILE
    STOP_FILE.unlink(missing_ok=True)                   # ignore a leftover stop request
    from .common import CLOSE_FILE
    CLOSE_FILE.unlink(missing_ok=True)                  # (r118) a close request is never carried over a restart
    _heartbeat(stage="connecting to the broker")
    log("startup", step="connecting to the broker")
    broker = _connect(cfg, live)
    if live:
        from . import universe as _uni
        _uni.BROKER = broker                       # daily universe from your Robinhood lists
    _heartbeat(stage="loading prices")
    log("startup", step="connected; loading prices")
    try:
        prices = broker.quotes(cfg["tickers"]) if cfg["tickers"] else {}
    except Exception as e:
        prices = {}
        log("price_check_error", error=str(e)[:160])
    missing = [t for t in cfg["tickers"] if t not in prices]
    if missing:      # outside regular hours some quotes are stale: keep going, they're re-checked every loop
        log("price_missing_at_start", tickers=missing, effect="kept; trading starts when fresh prices arrive")
    print("Prices: " + startup_prices_text(cfg["tickers"], prices))
    from .common import scale_limits
    eq, others = None, {}
    for attempt in range(3):                       # Robinhood may throttle right after `go`'s checks
        try:
            eq = broker.equity(prices)
            others = {t: p.qty for t, p in broker.positions().items() if t not in cfg["tickers"]}
            break
        except Exception as e:
            log("startup", step=f"account read failed ({str(e)[:80]}); retrying in 20 s")
            _heartbeat(stage="waiting for the broker (rate limit)")
            time.sleep(20)
    scale_limits(cfg, eq)
    if live and eq is None:
        cfg["limits_unknown"] = True                    # (r162, RULES.md S7) set at the first good reading, before any setup buy
    warn_unaffordable(cfg, prices)
    _heartbeat(stage="ready")
    log("startup", step="ready; entering the trading loop")
    if others and not learn:
        print(f"WARNING: you also hold {others}. This run only manages {cfg['tickers'][0]}; "
              "those positions have no stop-loss while it runs.")
    L = cfg["limits"]
    if live:
        print(f"\nLIVE TRADING with REAL MONEY in account {mask(broker.account)}")
    M = cfg["management"]
    if learn:
        _playbook_banner(cfg, eq)
    else:
        _strategy_banner(cfg, eq, M, L)
    ok, msg = analyst.ready(cfg)
    if not learn:
        print(f"Planner: {msg}" if ok else f"Note: Claude can't update the plan. {msg}")
    ex, adv = Executor(cfg, broker, auto=auto), cfg["advanced"]
    lt = None
    if learn:
        from .learnmode import LearnTrader
        lt = LearnTrader(cfg, broker, explain=lambda t: analyst.explain_trade(cfg, t))
    if auto and not learn:
        from .strategy import ACTIVE_FILE
        print(f"Day-trading mode: entries from the {'evolved' if ACTIVE_FILE.exists() else 'default'} "
              "strategy on 5-minute bars; everything is sold before 4 pm ET.")
    busy = threading.Lock()

    def analyze():
        with busy:
            analyst.run(cfg, broker)

    from .common import ROOT, write_json as _wj
    from . import __version__ as _ver
    _wj(ROOT / "run_info.json", {"version": _ver, "stocks": list(cfg["tickers"]), "learn": bool(learn),
                                 "mode": "live" if live else "paper", "engine": cfg["analyst"]["engine"],
                                 "output": str(ROOT / "data" / ("live" if live else "paper") / "run_output.log"),
                                 "sessions": cfg["sessions"], "auto": auto, "started": __import__("time").time()})
    from . import __version__
    from . import whoasked
    cs = whoasked.code_state()
    print(whoasked.code_text(cs))
    log("started", version=__version__, branch=cs["branch"], commit=cs["commit"], not_committed=cs["changed"],
        mode="LIVE" if live else "paper",
        stocks=[] if learn else cfg["tickers"], sessions=cfg["sessions"],
        planner=cfg["analyst"]["engine"], entries=entries_text(cfg, learn, auto))
    free = cfg["analyst"]["engine"] == "claude_code"
    if not learn:
        _strategy_footer(cfg, free)
    next_analysis, last_session, last_pause_log = 0.0, "start", 0.0
    last_scan_day, last_fc_day, last_activity_day = None, None, None
    last_levels_day = None
    last_list_refresh = time.time()                  # `go` just built the universe
    try:
        while True:
            _heartbeat(stage="running", stocks=list(cfg["tickers"]))
            if STOP_FILE.exists():
                STOP_FILE.unlink(missing_ok=True)
                log("stopped", by="python -m trader stop")
                return
            session = current_session()
            active = session in cfg["sessions"]
            if session != last_session:
                log("session", now=session or "closed", status="active" if active else "waiting")
                last_session = session
            free = cfg["analyst"]["engine"] == "claude_code"     # no per-call cost: learn continuously
            idle = free or not active                           # API: learn only outside trading hours
            et_now = __import__("datetime").datetime.now(__import__("zoneinfo").ZoneInfo("America/New_York"))
            today_et = et_now.strftime("%Y-%m-%d")
            if lt is not None and live and time.time() - last_list_refresh > 1800 and not busy.locked():
                last_list_refresh = time.time()
                def do_refresh():                          # your Robinhood lists, every 30 minutes
                    with busy:
                        try:
                            from . import universe as _u
                            _u.refresh(cfg, broker)
                        except Exception as e:
                            log("universe_refresh_error", error=repr(e)[:160])
                threading.Thread(target=do_refresh, daemon=True).start()
            if live and et_now.weekday() < 5 and et_now.hour >= 17 and last_levels_day != today_et:
                last_levels_day = today_et              # (r117) level statistics: add the new days (research only)
                def do_levels():
                    try:
                        from . import levels as _lv
                        _lv.update_live(today=today_et)
                    except Exception as e:
                        log("levels_error", error=repr(e)[:160])
                threading.Thread(target=do_levels, daemon=True).start()
                def do_m1():
                    try:
                        from . import m1collect as _m1
                        _m1.collect(broker, today=today_et)       # (r120) 1-minute bars of a gap-down signal day
                    except Exception as e:
                        log("m1_error", error=repr(e)[:160])
                threading.Thread(target=do_m1, daemon=True).start()
            if (lt is None and auto and et_now.weekday() < 5 and et_now.hour >= 16 and last_activity_day != today_et):
                last_activity_day = today_et
                def do_shadow():
                    with busy:
                        try:
                            from . import activity, shadow
                            from .universe import cached
                            sh = shadow.run_day(cfg, today_et, list(dict.fromkeys(cached() + cfg["tickers"]))[:40])
                            losing = learning.risk_multiplier(cfg["management"])[0] < 1.0
                            # shadow trades that lost money also count as "losing" for the activity level
                            if sh.get("trades", 0) >= 10 and sh.get("expectancy_r", 0) < 0:
                                losing = True
                            activity.evaluate(today_et, losing)
                        except Exception as e:
                            log("shadow_error", error=repr(e)[:160])
                threading.Thread(target=do_shadow, daemon=True).start()
            if (lt is None and auto and et_now.weekday() < 5 and 8 <= et_now.hour < 9 and last_scan_day != today_et
                    and not busy.locked()):
                last_scan_day = today_et
                def do_scan():
                    with busy:
                        try:
                            from . import scanner
                            keep = [t for t in cfg["tickers"] if t in ex.managed]   # never drop open positions
                            from . import activity
                            want = 15                                             # candidates for the learning-mode picker
                            chosen = list(keep)
                            for s_ in scanner.candidates(cfg, extra=list(cfg["tickers"])):
                                if len(chosen) >= want:
                                    break
                                if s_ in chosen:
                                    continue
                                if live:
                                    ok_t, why_t = _tradable(broker, s_, cfg)
                                    if not ok_t:
                                        log("scan_skip", ticker=s_, why=why_t)
                                        continue
                                chosen.append(s_)
                            if chosen and chosen != cfg["tickers"]:
                                cfg["tickers"][:] = chosen
                                scanner.save_symbols(chosen)
                                log("scan", trading=chosen)
                        except Exception as e:
                            log("scan_error", error=repr(e)[:200])
                threading.Thread(target=do_scan, daemon=True).start()
            if lt is None and auto and idle and not busy.locked() and last_fc_day != today_et and evolve.CHALLENGER_FILE.exists():
                last_fc_day = today_et
                def do_fc():
                    with busy:
                        try:
                            evolve.forward_check(cfg, cfg["tickers"])
                        except Exception as e:
                            log("forward_check_error", error=repr(e)[:200])
                threading.Thread(target=do_fc, daemon=True).start()
            if (lt is None and auto and idle and ok and not busy.locked() and evolve.evolve_due(hours=10 if free else 24)
                    and usage.route("evolve", cfg)[0]):
                def do_evolve():
                    with busy:
                        try:
                            evolve.evolve(cfg, cfg["tickers"], rounds=cfg["management"].get("evolve_rounds", 5))
                        except Exception as e:
                            log("evolve_error", error=repr(e)[:200])
                threading.Thread(target=do_evolve, daemon=True).start()
            if lt is None and idle and not busy.locked() and backtest.tune_due(days=1 if free else 7):
                def do_tune():
                    with busy:
                        try:
                            backtest.tune(cfg["management"], cfg["tickers"])
                            backtest.tune_placement(cfg["management"], cfg["tickers"])
                            backtest.apply_tuned(cfg["management"])
                        except Exception as e:
                            log("tune_error", error=repr(e)[:200])
                threading.Thread(target=do_tune, daemon=True).start()
            if (idle and ok and not busy.locked() and learning.review_due(daily=not free)
                    and usage.route("review", cfg)[0]):
                def do_review():
                    with busy:
                        analyst.review(cfg)
                threading.Thread(target=do_review, daemon=True).start()
            if lt is None and active and time.time() >= next_analysis and not busy.locked() and ok:
                eng_u, why_u = usage.route("plan", cfg)
                if eng_u:
                    threading.Thread(target=analyze, daemon=True).start()   # never delays stop-losses
                elif time.time() - last_pause_log > 1800:
                    log("plan_paused", reason=why_u, effect="last plan stays; stops and exits continue")
                    last_pause_log = time.time()
                next_analysis = time.time() + usage.plan_interval_minutes(cfg, session) * 60
            try:
                if lt is not None:
                    from .universe import cached as _cached
                    lt.tick(session, list(dict.fromkeys(cfg["tickers"] + _cached())))
                else:
                    ex.tick(session)
            except Exception as e:
                # (r142) while a Robinhood login is pending every loop fails at once: log that every 5 min only
                if type(e).__name__ != "LoggedOut" or time.time() - globals().get("_lo_logged", 0) > 300:
                    globals()["_lo_logged"] = time.time()
                    log("error", detail=repr(e)[:200])
            time.sleep(adv["poll_seconds"])
    except KeyboardInterrupt:
        log("stopped")


def _test_isolated(argv) -> None:
    """`test` must never touch real files: read what it needs, then switch to a temp folder
    BEFORE any module that knows file locations is imported."""
    import json
    from pathlib import Path
    home = Path(os.environ.get("TRADER_HOME", Path.cwd()))
    try:
        sym = json.loads((home / "symbol.json").read_text()).get("symbol")
    except (FileNotFoundError, ValueError):
        sym = None
    sym = sym or "SPY"                         # self-test logic doesn't depend on the stock
    price = None
    if "--price" in argv:
        try:
            price = float(argv[argv.index("--price") + 1])
        except (IndexError, ValueError):
            sys.exit("Use --price like:  python -m trader test --price 10")
    os.environ["TRADER_HOME"] = tempfile.mkdtemp(prefix="trader_test_")
    os.environ["TRADER_MODE"] = "paper"
    os.environ["TRADER_QUIET"] = "1"
    print(f"[{sym}]")
    if price is None:
        from .brokers import YahooPrices
        price = YahooPrices().quotes([sym]).get(sym)
        if price is None:
            sys.exit(f"No price found for {sym} right now. Try again, or test with --price 10")
    from .selftest import run_all
    sys.exit(run_all(round(price, 4), sym, real_home=home))


def _ensure_packages():
    """Works without activating .venv: if the packages are missing in this Python, rerun the same
    command with the project's .venv Python."""
    try:
        import yaml  # noqa: F401
        return
    except ImportError:
        pass
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    if not os.environ.get("TRADER_REEXEC"):                   # only once, never a loop
        for cand in (root / ".venv" / "Scripts" / "python.exe", root / ".venv" / "bin" / "python"):
            if cand.exists():
                env = {**os.environ, "TRADER_REEXEC": "1"}
                r = subprocess.run([str(cand), "-m", "trader", *sys.argv[1:]], cwd=os.getcwd(), env=env)
                sys.exit(r.returncode)
    sys.exit("The trader's packages aren't installed. In the two_layer_trader folder run:\n"
             "  python -m venv .venv\n  .venv\\Scripts\\Activate.ps1\n  pip install -r requirements.txt")


def cmd_macro(full: bool = False):
    """(r73) Fresh macro reading on demand (read-only: Robinhood quotes, no orders): each indicator's vote,
    the score, the day type it points to (with fresh breadth from the watched list), and the trader's
    own day type and today's logged readings."""
    import datetime as _dt
    import json as _json
    from zoneinfo import ZoneInfo
    from .common import DATA, ROOT, current_session, load_config, read_json
    from . import macro as MC
    cfg = load_config()
    print("Reading macro indicators from Robinhood (quotes only, no orders)...")
    from .robinhood import RobinhoodBroker
    import time as _time
    b, err = None, None
    for attempt in range(3):                       # (r74) Robinhood's server can be unreachable for a while
        try:
            b = RobinhoodBroker(cfg)
            break
        except (SystemExit, Exception) as e:
            err = e
            if attempt < 2:
                print(f"  Robinhood not reachable ({str(e)[:80]}); retrying in 10 s...")
                _time.sleep(10)
    st = read_json(DATA / "learn_state.json") or {}
    if b is None:
        mc = st.get("macro") or {}
        print(f"\nRobinhood is not reachable right now ({str(err)[:100]}). Try again in a few minutes.")
        if mc.get("ch"):
            age = (_time.time() - mc["at"]) / 60 if mc.get("at") else None
            print("Last reading saved by the trader" + (f" ({age:.0f} min ago):" if age is not None else ":"))
            print()
            for line in MC.report(mc["ch"], daytype=(st.get("daytype") or {}).get("type"),
                                  session=current_session()):
                print(line)
        return
    ch = MC.changes(b)
    breadth = spy = None
    from . import riskview as RV
    _now = _dt.datetime.now(ZoneInfo("America/New_York"))
    _hm = _now.hour * 60 + _now.minute
    _ph = RV.phase_of(_hm)
    syms = [s for s in ((read_json(ROOT / "data" / "universe.json") or {}).get("symbols") or [])][:160]
    if not full and _ph not in ("opening", "regular"):
        syms = []                                    # (r89) breadth only matters in regular hours
    if syms:
        up = n = 0
        for k in range(0, len(syms), 50):
            q = b.quotes(syms[k:k + 50]) or {}
            for s_, px in q.items():
                pc = b.prev_close(s_)
                if pc and px:
                    n += 1
                    up += px > pc
        breadth = up / n if n >= 10 else None
    if "SPY" in ch:
        spy = ch["SPY"]
    daytype = (st.get("daytype") or {}).get("type") if health() == "running" else None
    today = _dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    hist = []
    jp = DATA / "journal.jsonl"
    if jp.exists():
        for line in jp.read_text(errors="replace").splitlines()[-20000:]:
            if '"macro"' not in line:
                continue
            try:
                r = _json.loads(line)
                t = _dt.datetime.fromisoformat(r["ts"]).astimezone(ZoneInfo("America/New_York"))
            except (ValueError, KeyError):
                continue
            if r.get("event") == "macro" and t.strftime("%Y-%m-%d") == today:
                hist.append((t.strftime("%H:%M"), r.get("score"), r.get("side")))
    if not full:
        # (r89) session-aware: only what matters at this time of day
        on = None
        if _ph in RV.ROWS:
            from . import overnight as ON
            try:
                on = ON.reading(b, btc=ch.get("BTC"), use_cache=False)
            except Exception as e:
                print(f"Overnight reading unavailable: {str(e)[:100]}")
        print()
        for line in RV.render(_hm, macro_ch=ch, on=on, state=st, breadth=breadth, running=health() == "running"):
            print(line)
        return
    print()
    for line in MC.report(ch, breadth=breadth, spy_pct=spy, daytype=daytype, history=hist,
                          session=current_session()):
        print(line)
    if not (9 * 60 + 30 <= _hm < 16 * 60):
        from . import overnight as ON
        print()
        try:
            for line in ON.report(ON.reading(b, btc=ch.get("BTC"), use_cache=False)):
                print(line)
            print("Outside regular hours the trader's day type uses this overnight score (r87).")
        except Exception as e:
            print(f"Overnight reading unavailable: {str(e)[:100]}")


def cmd_mag7():
    """(r83) MAG7 only, on demand (read-only quotes): each name's price and day change, the MAG7 score next to
    the macro score, today's news shocks and logged readings. Falls back to the trader's last reading."""
    import datetime as _dt
    import json as _json
    import time as _time
    from zoneinfo import ZoneInfo
    from .common import DATA, current_session, load_config, read_json
    from . import macro as MC
    from .robinhood import RobinhoodBroker
    cfg = load_config()
    print("Reading the MAG7 from Robinhood (quotes only, no orders)...")
    b, err = None, None
    for attempt in range(3):
        try:
            b = RobinhoodBroker(cfg)
            break
        except (SystemExit, Exception) as e:
            err = e
            if attempt < 2:
                print(f"  Robinhood not reachable ({str(e)[:80]}); retrying in 10 s...")
                _time.sleep(10)
    st = read_json(DATA / "learn_state.json") or {}
    today = _dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    shocks, hist = [], []
    jp = DATA / "journal.jsonl"
    if jp.exists():
        for line in jp.read_text(errors="replace").splitlines()[-20000:]:
            if '"mag7' not in line:
                continue
            try:
                r = _json.loads(line)
                t = _dt.datetime.fromisoformat(r["ts"]).astimezone(ZoneInfo("America/New_York"))
            except (ValueError, KeyError):
                continue
            if t.strftime("%Y-%m-%d") != today:
                continue
            if r.get("event") == "mag7_shock":
                shocks.append((t.strftime("%H:%M"), r.get("ticker"), r.get("move_pct", 0), r.get("day_pct", 0)))
            elif r.get("event") == "macro":
                hist.append((t.strftime("%H:%M"), r.get("mag7")))
    macro_now = (st.get("macro") or {}).get("score")
    if b is None:
        m7 = st.get("mag7") or {}
        print(f"\nRobinhood is not reachable right now ({str(err)[:100]}). Try again in a few minutes.")
        if m7.get("ch"):
            age = (_time.time() - m7["at"]) / 60 if m7.get("at") else None
            print("Last reading saved by the trader" + (f" ({age:.0f} min ago):" if age is not None else ":"))
            print()
            for line in MC.mag7_report(m7["ch"], macro=macro_now, shocks=shocks, history=hist,
                                       session=current_session()):
                print(line)
        return
    q = b.quotes(MC.MAG7) or {}
    ch = {}
    for s, px in q.items():
        pc = b.prev_close(s)
        if px and pc:
            ch[s] = (px / pc - 1) * 100
    print()
    for line in MC.mag7_report(ch, prices=q, macro=macro_now, shocks=shocks, history=hist,
                               session=current_session()):
        print(line)


def main():
    _ensure_packages()
    argv = sys.argv[1:]
    if not argv:
        os.environ["TRADER_MODE"] = "live"
        cmd_dashboard()
        return
    # Read-only views follow the RUNNING trader (live/paper, planner, sessions, stocks) unless
    # flags say otherwise, so `status` matches what `go` started.
    run_info = {}
    if argv[0] in ("status", "log", "report", "lessons"):
        import json as _json
        from pathlib import Path as _P
        try:
            run_info = _json.loads((_P(os.environ.get("TRADER_HOME", _P.cwd())) / "run_info.json").read_text())
        except (FileNotFoundError, ValueError):
            run_info = {}
        if run_info.get("mode") == "paper" and "--paper" not in argv:
            argv = argv + ["--paper"]
            sys.argv = [sys.argv[0]] + argv
        if run_info.get("engine") == "claude_code" and "--code" not in argv:
            argv = argv + ["--code"]
            sys.argv = [sys.argv[0]] + argv
        if run_info.get("auto") and "--auto" not in argv:
            argv = argv + ["--auto"]
            sys.argv = [sys.argv[0]] + argv
    if argv[0] == "close":
        cmd_close("--yes" in argv)
        return
    if argv[0] == "shadowhold":                         # (r123) sold sell-off positions followed as if kept
        from . import shadowhold
        shadowhold.cli(argv[1:])
        return
    if argv[0] == "rallies":                            # (r139) SPY +3% days: driver and what followed
        from . import rallies
        rallies.cli(argv[1:])
        return
    if argv[0] == "stats":                              # (r117) level statistics (research only)
        from . import levels
        levels.cli(argv[1:])
        return
    if argv[0] == "watch":
        cmd_watch()
        return
    if argv[0] == "why":
        cmd_why()
        return
    if argv[0] == "money":                              # (r163, RULES.md B5) deposits and withdrawals
        os.environ["TRADER_MODE"] = "live"
        from . import money
        print(money.command(argv[1:]))
        return
    if argv[0] == "mag7":
        os.environ["TRADER_MODE"] = "live"
        cmd_mag7()
        return
    if argv[0] == "macro":
        os.environ["TRADER_MODE"] = "live"
        cmd_macro(full="--all" in argv[1:])
        return
    if argv[0] == "show":
        os.environ["TRADER_MODE"] = "live"            # learning records are live records
        rest = [x for x in argv[1:] if not x.startswith("-")]
        cmd_show(rest[0] if rest else None)
        return
    if argv[0] == "go":                                   # r76: renamed
        sys.exit("`go` is now:  python -m trader start   (or  restart  to stop and start again)")
    if argv[0] in ("start", "restart"):
        unknown = [x for x in argv[1:] if x not in ("--code", "--live")]       # old flags: accepted, ignored
        if unknown:
            sys.exit(f"{argv[0]} takes no options (live, Claude Code first, API backup). "
                     f"Unknown: {' '.join(unknown)}")
        os.environ["TRADER_MODE"] = "live"            # before any module computes file paths
        from . import whoasked
        whoasked.record(argv)                         # (r162) who asked: also when it is then refused
        cmd_go(restart=argv[0] == "restart")
        return
    if argv and argv[0] == "test":
        _test_isolated(argv)
    os.environ["TRADER_MODE"] = "paper" if "--paper" in argv else "live"   # live by default (r70)
    from .common import parse_symbols
    if argv[0].lower() == "symbol":
        rest = [x for x in argv[1:] if not x.startswith("-")]
        if not rest:
            from .common import SYMBOL_FILE, read_json
            sym = (read_json(SYMBOL_FILE) or {}).get("symbol")
            print(f"Active stock: {sym}" if sym else "No stock chosen yet, e.g.:  python -m trader symbol GRML")
            return
        if len(rest) > 1:
            sys.exit("One stock at a time, e.g.:  python -m trader symbol GRML")
        set_symbol(parse_symbols(rest)[0])
        return
    if argv[0] not in COMMANDS and not argv[0].startswith("-"):
        sys.exit(f"Unknown command '{argv[0]}'. To choose a stock:  python -m trader symbol {argv[0].upper()}")

    ap = argparse.ArgumentParser(prog="python -m trader", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=COMMANDS)
    ap.add_argument("--live", action="store_true", help="(default; kept for compatibility)")
    ap.add_argument("--paper", action="store_true", help="use the paper records/account instead of live")
    ap.add_argument("--learn", action="store_true",
                    help="run/start: learning mode (1 share, no stop, learn from each position)")
    ap.add_argument("--auto", action="store_true",
                    help="run/start: day trade the evolved strategy's signals (closes positions before 4 pm)")
    ap.add_argument("--rounds", type=int, default=5, help="evolve: number of improvement rounds")
    ap.add_argument("--apply", action="store_true", help="scan: switch to the best-ranked stock")
    ap.add_argument("--api", action="store_true",
                    help="plan with the Claude API only (never Claude Code), whatever config.yaml says")
    ap.add_argument("--code", action="store_true",
                    help="plan with Claude Code on your Claude subscription instead of the API")
    ap.add_argument("--sessions", help="comma list: premarket,regular,afterhours,overnight")
    ap.add_argument("--price", type=float, help="test: use this price instead of the current one")
    a = ap.parse_args(argv)

    if a.command == "stop":
        from . import whoasked
        whoasked.record(argv)
        cmd_stop()
        return
    if a.command == "log":
        cmd_log()
        return
    if a.command == "report":
        cmd_report()
        return
    if a.command == "status" and _learning_active():
        cmd_status_learning()
        return
    if a.command in ("pause", "resume"):
        from .common import PAUSE_FILE, ROOT, log, read_json, write_json
        if a.command == "pause":
            PAUSE_FILE.touch()
        else:
            was_paused = PAUSE_FILE.exists()
            PAUSE_FILE.unlink(missing_ok=True)
            for mode in ("paper", "live"):              # clear a drawdown halt; peak restarts now
                pf = ROOT / "data" / mode / "peak.json"
                pk = read_json(pf)
                if was_paused:                          # (r165, RULES.md B2, B6) ends only the pause
                    if any((read_json(f_) or {}).get("halted") for f_ in (pf, ROOT / "data" / mode / "guard.json")):
                        print(f"{mode}: the pause is over. The stop after a big loss is STILL ON: no buys. To end it too, run a "
                              "second time:  python -m trader resume")
                    continue
                if pk and pk.get("halted"):
                    write_json(pf, {})
                    print(f"{mode}: drawdown halt cleared; the peak restarts from current equity.")
                gf = ROOT / "data" / mode / "guard.json"       # (r114) setup crash breaker
                g = read_json(gf)
                if g and g.get("halted"):
                    write_json(gf, {k: v for k, v in g.items() if k not in ("halted", "peak")})
                    print(f"{mode}: account guard cleared (setup buys resume); the peak restarts from current equity.")
        log(a.command + "d", by="you")
        return

    sym = active_symbol()
    from .scanner import active_symbols
    syms = active_symbols() if a.auto else [sym]
    if not (a.command == "run" and a.learn):
        print(f"[{', '.join(syms) if a.auto else sym}]")

    from .common import SESSIONS, load_config
    cfg = load_config()
    cfg["tickers"] = list(syms) if a.auto and syms else [sym]
    a.live = not a.paper                              # live by default (r70)
    cfg["analyst"]["engine"] = "api" if a.api else "claude_code"   # Claude Code first, API backup
    if not a.sessions:
        # --code: Claude costs nothing per call, so trade and learn in every session (24/5 trading,
        # learning also on weekends). API: regular hours only, to keep token costs down.
        cfg["sessions"] = (["premarket", "regular", "afterhours", "overnight"]
                           if cfg["analyst"]["engine"] == "claude_code" else ["regular"])
    if a.sessions:
        chosen = [x.strip().lower() for x in a.sessions.split(",") if x.strip()]
        bad = [x for x in chosen if x not in SESSIONS]
        if bad:
            sys.exit(f"Unknown session(s) {bad}. Use any of: {', '.join(SESSIONS)}")
        cfg["sessions"] = chosen
    if a.command == "setup":
        cmd_setup(cfg)
    elif a.command == "analyze":
        from . import analyst
        ok, msg = analyst.ready(cfg)
        if not ok:
            sys.exit(msg)
        print(f"Planner: {msg}")
        broker = get_broker(cfg, a.live)
        _px = check_symbols(broker, [sym])
        from .common import scale_limits
        try:
            scale_limits(cfg, broker.equity(_px))
        except Exception:
            pass
        warn_unaffordable(cfg, _px)
        analyst.run(cfg, broker)
        cmd_status(cfg)
    elif a.command == "run":
        if not os.environ.get("TRADER_ASKED"):        # (r162) by hand; `start` has recorded its own
            from . import whoasked
            whoasked.record(argv)
        cmd_run(cfg, a.live, a.auto, a.learn)
    elif a.command == "status":
        cmd_status(cfg)
    elif a.command == "quote":
        cmd_quote(cfg, a.live)
    elif a.command == "tools":
        cmd_tools(cfg)
    elif a.command == "bars":
        from .robinhood import RobinhoodBroker
        b = RobinhoodBroker(cfg)
        sch = b.schemas.get("get_equity_historicals", {})
        print("get_equity_historicals arguments:", json.dumps(sch.get("properties", {}), indent=1)[:1500])
        bars = b.historicals([sym]).get(sym, [])
        sessions = {}
        for x in bars:
            k = str(x[5]).split(" ")[-1] if " " in str(x[5]) else "regular"
            sessions[k] = sessions.get(k, 0) + 1
        print(f"\n{sym}: {len(bars)} bars from Robinhood; by session: {sessions}")
        for x in bars[-6:]:
            print("  ", x)
    elif a.command == "lessons":
        cmd_lessons(cfg)
    elif a.command == "backtest":
        cmd_backtest(cfg)
    elif a.command == "scan":
        from . import scanner
        print("Ranking liquid stocks by how the live strategy has done on each (~60 days, 5-minute bars)...")
        rows = scanner.rank(cfg, extra=[sym])
        for r in rows[:12]:
            print(f"  {r['symbol']:<6} ${r['price']:>8}  score {r['score']:>7}  "
                  + (f"{r.get('trades')} trades, {r.get('expectancy_r'):+.3f}R" if r["why"] == "ok" else r["why"]))
        if a.apply:
            from .common import read_json, MANAGED_FILE
            res = scanner.pick(cfg, holding=bool(read_json(MANAGED_FILE)))
            print(f"\n{'Switched to ' + res['symbol'] if res['changed'] else 'Kept ' + str(res['symbol'])}: {res['why']}")
    elif a.command == "evolve":
        from . import analyst, evolve
        ok, msg = analyst.ready(cfg)
        if not ok:
            sys.exit(msg)
        print(f"Evolving the day-trading strategy: {a.rounds} rounds with {msg}.")
        print("Downloading ~60 days of 5-minute bars for 9 stocks, then each round takes a minute or two...")
        r = evolve.evolve(cfg, cfg["tickers"], rounds=a.rounds)
        if r.get("reason"):
            sys.exit(f"Skipped: {r['reason']}")
        print(f"\nDone: {r['adopted']} of {r['rounds']} new versions adopted.")
        _show_bt("strategy, older 70%", r["train"])
        _show_bt("strategy, newest 30%", r["valid"])
    elif a.command == "tune":
        from . import backtest
        print("Self-tuning on ~2 years of hourly prices (a few minutes)...")
        r = backtest.tune(cfg["management"], cfg["tickers"])
        if r.get("reason"):
            sys.exit(f"Tuning skipped: {r['reason']}")
        print(f"{'ADOPTED' if r['adopted'] else 'Kept current settings'}: candidate {r['candidate']}")
        _show_bt("current (newest 30%)", r["valid_current"])
        _show_bt("candidate (newest 30%)", r["valid_candidate"])
    elif a.command == "review":
        from . import analyst
        ok, msg = analyst.ready(cfg)
        if not ok:
            sys.exit(msg)
        analyst.review(cfg)
        cmd_lessons(cfg)


if __name__ == "__main__":
    main()
