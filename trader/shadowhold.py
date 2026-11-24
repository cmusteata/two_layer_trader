"""(r123, user 11-23) Shadow hold: sell-off positions sold by hand (`python -m trader close`) are followed as if
they had been kept, under the live sell-off exit (selloff.py: -20% stop, sold at the close of day 5, or day 10 when
SPY on day 5 is still below its entry level). Research record only: never trades.

data/live/shadow_hold.json = {"positions": [{sym, qty, entry, entry_date, spy_entry, sold_date, sold_px,
                                             (when done) exit_date, exit_px, exit_why}]}
`python -m trader shadowhold` replays every open one on daily bars (closes stand in for the 15:50 price), stores
each finished exit, and prints per batch (entry date) shadow P&L vs what the sale actually got.
"""
import datetime as dt

from . import selloff as SO
from .common import ROOT, read_json, trading_day, write_json

FILE = ROOT / "data" / "live" / "shadow_hold.json"


def load(path=None) -> dict:
    return read_json(path or FILE) or {"positions": []}


def record_close(state_positions: dict, today: dt.date, path=None, spy_close=None) -> int:
    """Called by `close`: keep a shadow copy of every open sell-off position (sold price filled in later)."""
    path = path or FILE
    d = load(path)
    have = {(p["sym"], p["entry_date"]) for p in d["positions"]}
    n = 0
    for s, p in (state_positions or {}).items():
        if p.get("ekind") != SO.EKIND or not p.get("entry") or not p.get("at"):
            continue
        ed = SO.entry_date(p["at"]).isoformat()
        if (s, ed) in have:
            continue
        spy_e = p.get("spy_entry") or (spy_close(SO.entry_date(p["at"])) if spy_close else None)
        d["positions"].append({"sym": s, "qty": p.get("qty"), "entry": p["entry"], "entry_date": ed,
                               "spy_entry": spy_e, "sold_date": today.isoformat(), "sold_px": None})
        n += 1
    write_json(path, d)
    return n


def replay(p: dict, bars: dict, spy: dict) -> tuple:
    """bars/spy: {date: (open, low, close)} for days after entry. -> (exit_date, exit_px, why) or (None, last_close, None)."""
    e, k, last = p["entry"], 0, None
    d0 = dt.date.fromisoformat(p["entry_date"])
    for day in sorted(x for x in bars if x > d0):
        if not trading_day(day):
            continue
        k += 1
        o, lo, c = bars[day]
        last = (day, c)
        if lo is not None and lo <= e * (1 - SO.STOP_PCT / 100):
            px = min(e * (1 - SO.STOP_PCT / 100), o) if o else e * (1 - SO.STOP_PCT / 100)
            return day, px, f"stop -{SO.STOP_PCT:.0f}% on day {k}"
        if k >= SO.HOLD_DAYS:
            sc = (spy.get(day) or (None, None, None))[2]
            if k < SO.EXT_DAYS and (sc is None or SO.extend(sc, p.get("spy_entry"))):
                if sc is None:
                    return None, c, None                  # no SPY close yet for this day: decide on the next run
                continue
            return day, c, f"day {k} close" + (" (SPY back above entry)" if k == SO.HOLD_DAYS else "")
    return None, (last[1] if last else None), None


def _yahoo_bars(syms: list, start: dt.date) -> dict:
    import yfinance as yf
    from .universe import quiet
    out = {}
    with quiet():
        df = yf.download(syms, start=start.isoformat(), interval="1d", progress=False, auto_adjust=False,
                         group_by="ticker")
    for s in syms:
        try:
            g = df[s] if len(syms) > 1 else df
            out[s] = {i.date(): (float(r["Open"]), float(r["Low"]), float(r["Close"]))
                      for i, r in g.dropna(subset=["Close"]).iterrows()}
        except Exception:
            out[s] = {}
    return out


def _sold_prices(journal_rows) -> dict:
    """{(sym, date): exit price} of manual closes."""
    out = {}
    for r in journal_rows:
        if r.get("event") == "TRADE closed" and "closed by you" in str(r.get("why", "")):
            out[(r.get("ticker"), str(r.get("ts", ""))[:10])] = r.get("exit")
    return out


def update(path=None, loader=None, journal_rows=None, now=None) -> dict:
    path = path or FILE
    d = load(path)
    if journal_rows is None:
        import json
        from .common import ROOT as R
        jf = R / "data" / "live" / "journal.jsonl"
        journal_rows = [json.loads(x) for x in jf.read_text(errors="replace").splitlines() if '"closed by you"' in x] \
            if jf.exists() else []
    sold = _sold_prices(journal_rows)
    for p in d["positions"]:
        if p.get("sold_px") is None:
            p["sold_px"] = sold.get((p["sym"], p["sold_date"]))
    todo = [p for p in d["positions"] if not p.get("exit_date")]
    if todo:
        start = min(dt.date.fromisoformat(p["entry_date"]) for p in todo)
        bars = (loader or _yahoo_bars)(sorted({p["sym"] for p in todo} | {"SPY"}), start)
        now = now or dt.datetime.now(SO.NY)
        # exits only on completed days: today's bar counts once the close is in (16:15 ET); before that it is a mark
        done_until = now.date() if now.hour * 60 + now.minute >= 16 * 60 + 15 else now.date() - dt.timedelta(days=1)
        for p in todo:
            pb = bars.get(p["sym"], {})
            ex, px, why = replay(p, {k: v for k, v in pb.items() if k <= done_until},
                                 {k: v for k, v in bars.get("SPY", {}).items() if k <= done_until})
            if not ex and pb:
                px = pb[max(pb)][2]                       # latest price, incl. today's unfinished day
            if ex:
                p.update(exit_date=ex.isoformat(), exit_px=round(px, 4), exit_why=why)
                p.pop("mark", None)
            else:
                p["mark"] = round(px, 4) if px else None
    write_json(path, d)
    return d


def _yahoo_live(syms: list) -> dict:
    """{sym: (price, time ET 'HH:MM')}: last 5-minute price incl. premarket/after hours (reference only)."""
    import yfinance as yf
    from .universe import quiet
    out = {}
    with quiet():
        df = yf.download(syms, period="2d", interval="5m", prepost=True, progress=False, auto_adjust=False,
                         group_by="ticker")
    for s_ in syms:
        try:
            c = (df[s_] if len(syms) > 1 else df)["Close"].dropna()
            if len(c):
                out[s_] = (float(c.iloc[-1]), c.index[-1].tz_convert(SO.NY).strftime("%m-%d %H:%M"))
        except Exception:
            pass
    return out


def _nth_day(d0: dt.date, n: int) -> dt.date:
    d, k = d0, 0
    while k < n:
        d += dt.timedelta(days=1)
        if trading_day(d):
            k += 1
    return d


def _status(p: dict, today: dt.date, closed: bool = True) -> str:
    """'day 3 of 5, sells 11-25' / 'day 6 of 10, sells 12-01' / 'SOLD 11-30 day 5' / 'STOP 11-24'."""
    if p.get("exit_date"):
        w = p.get("exit_why", "")
        return ("STOP " if w.startswith("stop") else "SOLD ") + p["exit_date"][5:] +             ("" if w.startswith("stop") else f" ({w.split(' close')[0]})")
    d0 = dt.date.fromisoformat(p["entry_date"])
    k, d = 0, d0
    while d < today:
        d += dt.timedelta(days=1)
        if trading_day(d):
            k += 1
    if k == SO.HOLD_DAYS and not closed:
        return f"day {k}: sells today if SPY >= {p.get('spy_entry') or 0:.2f}, else day {SO.EXT_DAYS}"
    last = SO.EXT_DAYS if k >= SO.HOLD_DAYS else SO.HOLD_DAYS
    return f"day {k} of {last}, sells {_nth_day(d0, last).strftime('%m-%d')}"


def report(d: dict, live: dict | None = None, today: dt.date | None = None, closed: bool | None = None) -> list[str]:
    """Table per position, subtotal per batch (entry date), total. 'Kept' = last regular-hours close (what the exit
    rule uses) or the shadow exit; 'Now' = latest price incl. pre/after hours (reference only)."""
    live = live or {}
    if today is None:
        now_ = dt.datetime.now(SO.NY)
        today = now_.date()
        if closed is None:
            closed = now_.hour * 60 + now_.minute >= 16 * 60 + 15
    closed = True if closed is None else closed
    if not d["positions"]:
        return ["No positions in the shadow hold (filled when `python -m trader close` sells sell-off positions)."]
    batches = {}
    for p in d["positions"]:
        batches.setdefault(p["entry_date"], []).append(p)
    hdr = (f"{'Batch':6} {'Stock':6} {'Qty':>4} {'Entry':>8} {'Sold at':>8} {'Kept':>8} {'Now':>8}  "
           f"{'Kept: status':42} {'Sold P&L':>9} {'Kept P&L':>9} {'Now P&L':>9} {'Kept-Sold':>10}")
    rule = "-" * len(hdr)
    out = [hdr, rule]
    T = [0.0, 0.0, 0.0]

    def row(b, s_, q, e, sp, kp, np_, st, a, k, n):
        f = lambda v: f"{v:8.2f}" if v else f"{'-':>8}"
        return (f"{b:6} {s_:6} {q:>4} {f(e)} {f(sp)} {f(kp)} {f(np_)}  {st:42} "
                f"{a:+9.2f} {k:+9.2f} {n:+9.2f} {k - a:+10.2f}")
    for ed in sorted(batches):
        B = [0.0, 0.0, 0.0]
        ps = sorted(batches[ed], key=lambda x: x["sym"])
        for p in ps:
            e, q = p["entry"], p["qty"]
            sp = p.get("sold_px") or e
            kp = p.get("exit_px") or p.get("mark") or e
            npx = kp if p.get("exit_date") else ((live.get(p["sym"]) or (None,))[0] or kp)
            a, k, n = (sp - e) * q, (kp - e) * q, (npx - e) * q
            for X in (B, T):
                X[0] += a; X[1] += k; X[2] += n
            out.append(row(ed[5:], p["sym"], q, e, p.get("sold_px"), kp, npx, _status(p, today, closed), a, k, n))
        done = all(p.get("exit_date") for p in ps)
        out.append(f"{'':6} {'batch':6} {'':>4} {'':>8} {'':>8} {'':>8} {'':>8}  "
                   f"{('FINISHED' if done else 'open'):42} {B[0]:+9.2f} {B[1]:+9.2f} {B[2]:+9.2f} {B[1] - B[0]:+10.2f}")
        out.append(rule)
    out.append(f"{'ALL':6} {'':6} {'':>4} {'':>8} {'':>8} {'':>8} {'':>8}  {'':42} "
               f"{T[0]:+9.2f} {T[1]:+9.2f} {T[2]:+9.2f} {T[1] - T[0]:+10.2f}")
    when = max((v[1] for v in live.values()), default=None)
    out.append("")
    out.append("Kept = last regular-hours close (what the exit rule uses), or the shadow exit price once sold.")
    out.append("Now  = latest price incl. pre/after hours" + (f" (Yahoo, latest {when} ET, ~15 min late)" if when else "")
               + "; reference only.")
    out.append("Kept-Sold > 0: keeping would have been better than selling; < 0: selling was better.")
    return out


def cli(argv=None, live_loader=None):
    print("Shadow hold: sell-off positions sold by hand, followed as if kept (research only)")
    d = update()
    syms = sorted({p["sym"] for p in d["positions"] if not p.get("exit_date")})
    live = {}
    if syms:
        try:
            live = (live_loader or _yahoo_live)(syms)
        except Exception as e:
            print(f"(latest prices unavailable: {str(e)[:80]})")
    for ln in report(d, live):
        print(ln)
