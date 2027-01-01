"""(r123, user 11-23) Shadow hold: sell-off positions sold by hand (`python -m trader close`) are followed as if
they had been kept, under the live sell-off exit (selloff.py: -20% stop, sold at the close of day 5, or day 10 when
SPY on day 5 is still below its entry level, all sold at the close of a SPY +3% day). Research record only: never trades.
(r177) Also followed: sales the trader records as "changed by Robinhood ...". Shares the user bought himself (kind
"adopted", RULES.md X9) count like bought picks; SPY's level at the buy missing: SPY's close on the day of the buy.

data/live/shadow_hold.json = {"positions": [{sym, qty, entry, entry_date, spy_entry, sold_date, sold_px,
                                             (when done) exit_date, exit_px, exit_why}]}
`python -m trader shadowhold` replays every open one on daily bars (closes stand in for the 15:50 price), stores
each finished exit, and prints per batch (entry date) shadow P&L vs what the sale actually got.
"""
import datetime as dt

from . import selloff as SO
from .common import ROOT, read_json, trading_day, write_json

FILE = ROOT / "data" / "live" / "shadow_hold.json"
GD_KIND = "gapdown"        # (r134) gap-down positions sold by hand: followed to the 15:55 sale that day (-10% emergency stop)
GD_EMERG_PCT = 10.0        # = gapdown.EMERG_PCT
import sys as _sys
BMARK = "β" if (getattr(_sys.stdout, "encoding", "") or "").lower().startswith("utf") else "b"
HIGH_BETA = 1.5          # (r131) marked in --verbose; beta >= 1.5 was the research cut (unproven edge, HANDOFF)


def load(path=None) -> dict:
    return read_json(path or FILE) or {"positions": []}


def record_close(state_positions: dict, today: dt.date, path=None, spy_close=None) -> int:
    """Called by `close`: keep a shadow copy of every open sell-off position (sold price filled in later).
    (r177) SPY's level at the buy unknown: saved as None, `update` fills it in. Nothing here may wait for Yahoo."""
    path = path or FILE
    d = load(path)
    have = {(p["sym"], p["entry_date"]) for p in d["positions"]}
    n = 0
    for s, p in (state_positions or {}).items():
        if p.get("ekind") not in (SO.EKIND, GD_KIND) or not p.get("entry") or not p.get("at"):
            continue
        ed = SO.entry_date(p["at"]).isoformat()
        if (s, ed) in have:
            continue
        spy_e = p.get("spy_entry") or (spy_close(SO.entry_date(p["at"])) if spy_close else None)
        d["positions"].append({"sym": s, "qty": p.get("qty"), "entry": p["entry"], "entry_date": ed,
                               "spy_entry": spy_e, "sold_date": today.isoformat(), "sold_px": None,
                               **({"beta": p["beta"]} if p.get("beta") is not None else {}),
                               **({"kind": GD_KIND} if p.get("ekind") == GD_KIND else {})})
        n += 1
    write_json(path, d)
    return n


def replay_gd(p: dict, bars: dict) -> tuple:
    """(r134) Gap-down rule: sold at 15:55 on the entry day (the day's close stands in), -10% emergency stop
    (the day's low; it may come before the entry, so a stop can be counted that the live trade would not hit)."""
    d0 = dt.date.fromisoformat(p["entry_date"])
    if d0 not in bars:
        return None, None, None
    o, lo, c = bars[d0]
    e = p["entry"]
    if lo is not None and lo <= e * (1 - GD_EMERG_PCT / 100):
        return d0, e * (1 - GD_EMERG_PCT / 100), f"stop -{GD_EMERG_PCT:.0f}% (emergency)"
    return d0, c, "15:55 sale (day close)"


def replay(p: dict, bars: dict, spy: dict) -> tuple:
    """bars/spy: {date: (open, low, close)} for days after entry. -> (exit_date, exit_px, why) or (None, last_close, None)."""
    if p.get("kind") == GD_KIND:
        return replay_gd(p, bars)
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
        prev = day - dt.timedelta(days=1)
        while not trading_day(prev):
            prev -= dt.timedelta(days=1)
        sc_, sp_ = ((spy.get(x) or (None, None, None))[2] for x in (day, prev))
        if sc_ and sp_ and (sc_ / sp_ - 1) * 100 >= SO.RALLY_SELL_PCT:
            return day, c, f"SPY +{SO.RALLY_SELL_PCT:.0f}% day: day {k} close"      # (r156, rule X3)
        if SO.HOLD_DAYS < k < SO.EXT_DAYS:
            continue                                     # (r156, rule X2) decided once, on day 5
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
        df = yf.download(syms, start=start.isoformat(), end=(dt.datetime.now(SO.NY).date() + dt.timedelta(days=1)).isoformat(),
                         interval="1d", progress=False, auto_adjust=False,
                         group_by="ticker")
    for s in syms:
        try:
            g = df[s] if len(syms) > 1 else df
            out[s] = {i.date(): (float(r["Open"]), float(r["Low"]), float(r["Close"]))
                      for i, r in g.dropna(subset=["Close"]).iterrows()}
        except Exception:
            out[s] = {}
    # Yahoo's daily bars can lag a day or more (11-23: today and SNDK's 11-20 missing in the evening):
    # rebuild the last 5 days from regular-hours 5-minute bars where a daily bar is missing.
    try:
        with quiet():
            m5 = yf.download(syms, period="5d", interval="5m", prepost=False, progress=False, auto_adjust=False,
                             group_by="ticker")
        for s in syms:
            g = (m5[s] if len(syms) > 1 else m5).dropna(subset=["Close"])
            if not len(g):
                continue
            g = g.tz_convert(SO.NY)
            for day, x in g.groupby(g.index.date):
                if day >= start and day not in out.get(s, {}):
                    out.setdefault(s, {})[day] = (float(x["Open"].iloc[0]), float(x["Low"].min()), float(x["Close"].iloc[-1]))
    except Exception:
        pass
    return out


def rule_closed(lines) -> list:
    """(r136, user) Setup positions the trader closed by its own rule (learn_trades.jsonl rows with ekind gapdown /
    selloff, without one of the HAND_WORDS), as finished shadow positions (Kept = Sold), so every batch is listed."""
    import json
    out = []
    for x in lines:
        try:
            r = json.loads(x)
        except ValueError:
            continue
        if r.get("status") != "closed" or r.get("ekind") not in (SO.EKIND, GD_KIND) or r.get("exit") is None:
            continue
        if _by_hand(r.get("why")):
            continue
        try:
            ts = float(str(r.get("id", "")).split("-")[1])
            ed = SO.entry_date(ts).isoformat()
            cd = dt.datetime.fromisoformat(str(r["closed"])).astimezone(SO.NY).date().isoformat()
        except (IndexError, ValueError, KeyError, TypeError):
            continue
        out.append({"sym": r["ticker"], "qty": r.get("qty"), "entry": r["entry"], "entry_date": ed,
                    "spy_entry": None, "sold_date": cd, "sold_px": r["exit"], "exit_date": cd, "exit_px": r["exit"],
                    "exit_why": str(r.get("why", "")), "by": "trader",
                    **({"kind": GD_KIND} if r.get("ekind") == GD_KIND else {})})
    return out


OUTSIDE_WORDS = ("sold by hand", "changed by Robinhood")     # (r177) old records, records since r173
HAND_WORDS = ("closed by you", *OUTSIDE_WORDS)


def _by_hand(why) -> bool:
    """(r146) Sold by the user: `python -m trader close` ("closed by you") or outside the trader (it logs "changed by
    Robinhood ...", before r173 "closed outside the trader (sold by hand)")."""
    return any(w in str(why or "") for w in HAND_WORDS)


def _spy_at_buy(day: dt.date, spy_close) -> float | None:
    """(r177) SPY's close on the day of the buy, for a position without SPY's level at the buy. None: no price, or
    that day is not over yet (16:15 ET; before that Yahoo gives the price of the moment, not the close)."""
    now = dt.datetime.now(SO.NY)
    if not spy_close or (day, 16 * 60 + 15) > (now.date(), now.hour * 60 + now.minute):
        return None
    try:
        return spy_close(day)
    except Exception:
        return None


def _row_dates(r) -> tuple:
    # (r148) the entry time is the 2nd part of the id: partial sales have "SYM-<entry ts>-changed<sale ts>" (old: "-hand")
    ts = float(str(r.get("id", "")).split("-")[1])
    return (SO.entry_date(ts).isoformat(),
            dt.datetime.fromisoformat(str(r["closed"])).astimezone(SO.NY).date().isoformat())


def _ekind(r) -> str | None:
    """(r148) Setup of a learn_trades row; partial hand sales before r148 have no ekind: read it from the kind text."""
    if r.get("ekind"):
        return r["ekind"]
    k = str(r.get("kind", ""))
    return SO.EKIND if "market sell-off day" in k else GD_KIND if "market gap-down day" in k else None


def record_outside(lines, path=None, spy_close=None, known_spy=None) -> int:
    """(r146) Setup positions sold outside the trader (learn_trades rows with one of the OUTSIDE_WORDS) were listed as
    rule sales (Kept = Sold); now they are followed as if kept, like `close` sales. Added once, with the real sale
    price; SPY's close on the entry day stands in for the SPY level at purchase. (r177) For an adopted share the level
    of another position bought that day is not used: it was bought at another time."""
    import json
    path = path or FILE
    d = load(path)
    have_t = {p["tid"] for p in d["positions"] if p.get("tid")}
    have = {(p["sym"], p["entry_date"]) for p in d["positions"] if not p.get("tid")}
    known_spy = known_spy or {}
    n = 0
    for x in lines:
        try:
            r = json.loads(x)
        except ValueError:
            continue
        ek = _ekind(r)
        if (r.get("status") != "closed" or ek not in (SO.EKIND, GD_KIND) or r.get("exit") is None
                or not any(w in str(r.get("why", "")) for w in OUTSIDE_WORDS)):
            continue
        try:
            ed, cd = _row_dates(r)
        except (IndexError, ValueError, KeyError, TypeError):
            continue
        tid = str(r.get("id", ""))
        if tid in have_t or (r["ticker"], ed) in have:     # (r148) one row per sale: partial sales each get one
            continue
        spy_e = known_spy.get((r["ticker"], ed))
        if not spy_e and r.get("kind") != "adopted":
            spy_e = next((v for (s_, e_), v in known_spy.items() if e_ == ed and v), None)
        if not spy_e and ek == SO.EKIND:
            spy_e = _spy_at_buy(dt.date.fromisoformat(ed), spy_close)
        d["positions"].append({"sym": r["ticker"], "qty": r.get("qty"), "entry": r["entry"], "entry_date": ed,
                               "spy_entry": spy_e, "sold_date": cd, "sold_px": r["exit"], "tid": tid,
                               **({"kind": GD_KIND} if ek == GD_KIND else {})})
        have_t.add(tid)
        n += 1
    if n:
        write_json(path, d)
    return n


def open_rows(state_positions: dict, spy_close=None) -> list:
    """(r146) Setup positions the trader still holds, listed as open batches (they were missing from the report).
    (r177) SPY's level at the buy missing (an adopted share): SPY's close on the day of the buy."""
    out = []
    for s_, p in (state_positions or {}).items():
        if p.get("ekind") not in (SO.EKIND, GD_KIND) or not p.get("entry") or not p.get("at") or not p.get("filled", True):
            continue
        spy_e = p.get("spy_entry")
        if not spy_e and p["ekind"] == SO.EKIND:
            spy_e = _spy_at_buy(SO.entry_date(p["at"]), spy_close)
        out.append({"sym": s_, "qty": p.get("qty"), "entry": p["entry"], "entry_date": SO.entry_date(p["at"]).isoformat(),
                    "spy_entry": spy_e, "sold_date": None, "sold_px": None, "by": "open",
                    **({"beta": p["beta"]} if p.get("beta") is not None else {}),
                    **({"kind": GD_KIND} if p.get("ekind") == GD_KIND else {})})
    return out


def _journal_closes(lines) -> list:
    """(r135) Journal rows of manual closes. Was a match on '"closed by you"' (with quotes), which missed the
    real text 'closed by you (python -m trader close)', so new sale prices stayed empty."""
    import json
    out = []
    for x in lines:
        if "closed by you" in x:
            try:
                out.append(json.loads(x))
            except ValueError:
                continue
    return out


def _sold_prices(journal_rows) -> dict:
    """{(sym, date): exit price} of manual closes. (r177) The date in New York time, like sold_date; the journal is in UTC."""
    out = {}
    for r in journal_rows:
        if r.get("event") == "TRADE closed" and "closed by you" in str(r.get("why", "")):
            try:
                day = dt.datetime.fromisoformat(str(r.get("ts", ""))).astimezone(SO.NY).date().isoformat()
            except ValueError:
                continue
            out[(r.get("ticker"), day)] = r.get("exit")
    return out


def _add_betas(positions: list, loader) -> None:
    """(r131) Beta vs SPY at purchase (60 daily returns before the entry date), stored once per position."""
    need = [p for p in positions if "beta" not in p]
    if not need:
        return
    try:
        start = min(dt.date.fromisoformat(p["entry_date"]) for p in need) - dt.timedelta(days=130)
        bars = loader(sorted({p["sym"] for p in need} | {"SPY"}), start)
        for p in need:
            b = SO.betas_from_daily(bars, [p["sym"]], dt.date.fromisoformat(p["entry_date"])).get(p["sym"])
            p["beta"] = round(b, 2) if b is not None else None
    except Exception:
        pass                                              # retried next run


def rule_betas(rows: list, path=None, loader=None) -> list:
    """(r138) Beta at purchase for the trader-closed rows (rebuilt from learn_trades each run): computed once
    and cached in shadow_hold.json under "rule_betas" {"SYM|entry_date": beta}."""
    path = path or FILE
    d = load(path)
    cache = d.setdefault("rule_betas", {})
    for p in rows:
        k = f"{p['sym']}|{p['entry_date']}"
        if k in cache:
            p["beta"] = cache[k]
    need = [p for p in rows if "beta" not in p]
    if need:
        _add_betas(need, loader or _yahoo_bars)
        new = {f"{p['sym']}|{p['entry_date']}": p["beta"] for p in need if "beta" in p}
        if new:
            cache.update(new)
            write_json(path, d)
    return rows


def update(path=None, loader=None, journal_rows=None, now=None, beta_loader=None) -> dict:
    path = path or FILE
    d = load(path)
    if journal_rows is None:
        from .common import ROOT as R
        jf = R / "data" / "live" / "journal.jsonl"
        journal_rows = _journal_closes(jf.read_text(errors="replace").splitlines()) if jf.exists() else []
    sold = _sold_prices(journal_rows)
    for p in d["positions"]:
        if p.get("sold_px") is None:
            p["sold_px"] = sold.get((p["sym"], p["sold_date"]))
    _add_betas(d["positions"], beta_loader or loader or _yahoo_bars)
    todo = [p for p in d["positions"] if not p.get("exit_date")]
    if todo:
        start = min(dt.date.fromisoformat(p["entry_date"]) for p in todo)
        bars = (loader or _yahoo_bars)(sorted({p["sym"] for p in todo} | {"SPY"}), start)
        now = now or dt.datetime.now(SO.NY)
        # exits only on completed days: today's bar counts once the close is in (16:15 ET); before that it is a mark
        done_until = now.date() if now.hour * 60 + now.minute >= 16 * 60 + 15 else now.date() - dt.timedelta(days=1)
        spy = {k: v for k, v in bars.get("SPY", {}).items() if k <= done_until}
        for p in todo:
            if p.get("kind") != GD_KIND and not p.get("spy_entry"):     # (r177) level at the buy unknown: that day's close
                p["spy_entry"] = (spy.get(dt.date.fromisoformat(p["entry_date"])) or (None, None, None))[2]
            pb = bars.get(p["sym"], {})
            ex, px, why = replay(p, {k: v for k, v in pb.items() if k <= done_until}, spy)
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


def _status(p: dict, today: dt.date, closed: bool = True) -> tuple:
    """(day, sells): ('4/5', '11-24') / ('5/10', '12-01') / ('5/5', 'today*') / ('SOLD', '11-30') / ('STOP', '11-24')."""
    if p.get("exit_date"):
        return ("STOP" if p.get("exit_why", "").startswith("stop") else "SOLD"), p["exit_date"][5:]
    d0 = dt.date.fromisoformat(p["entry_date"])
    if p.get("kind") == GD_KIND:
        return "1/1", ("today*" if d0 == today else d0.strftime("%m-%d"))
    k, d = 0, d0
    while d < today:
        d += dt.timedelta(days=1)
        if trading_day(d):
            k += 1
    if k == SO.HOLD_DAYS and not closed:
        return f"{k}/{SO.HOLD_DAYS}", "today*"
    last = SO.EXT_DAYS if k >= SO.HOLD_DAYS else SO.HOLD_DAYS
    return f"{k}/{last}", _nth_day(d0, last).strftime("%m-%d")


def _dow(d) -> str:
    d = dt.date.fromisoformat(d) if isinstance(d, str) else d
    return d.strftime("%a %m-%d")


def _batch_text(ps: list, today: dt.date, closed: bool) -> str:
    """Readable status of a batch (positions bought the same day)."""
    open_ = [p for p in ps if not p.get("exit_date")]
    if not open_:
        return f"finished: last position sold {_dow(max(p['exit_date'] for p in ps))}"
    p = open_[0]
    d0 = dt.date.fromisoformat(p["entry_date"])
    if p.get("kind") == GD_KIND:
        return (f"gap-down day trade: sells at 15:55 on {_dow(d0)} (the day's close is used), "
                f"emergency stop -{GD_EMERG_PCT:.0f}%")
    day, _ = _status(p, today, closed)
    k = int(day.split("/")[0])
    lvl = f"{p['spy_entry']:.2f}" if p.get("spy_entry") else "its level at purchase"
    d5, d10 = _nth_day(d0, SO.HOLD_DAYS), _nth_day(d0, SO.EXT_DAYS)
    if k < SO.HOLD_DAYS:
        return (f"day {k} of {SO.HOLD_DAYS}: sells at the close on {_dow(d5)} if SPY closes >= {lvl}, "
                f"otherwise holds to day {SO.EXT_DAYS} ({_dow(d10)})")
    if k == SO.HOLD_DAYS and not closed:
        return (f"day {k}: sells at today's close if SPY closes >= {lvl}, "
                f"otherwise holds to day {SO.EXT_DAYS} ({_dow(d10)})")
    return f"day {k} of {SO.EXT_DAYS}: SPY was below {lvl} on day {SO.HOLD_DAYS}, sells at the close on {_dow(d10)}"


def _pnl(p: dict, live: dict) -> tuple:
    """(sold $, kept $, now $, kept price, now price)."""
    e, q = p["entry"], p["qty"]
    sp = p.get("sold_px") or e
    kp = p.get("exit_px") or p.get("mark") or e
    npx = kp if p.get("exit_date") else ((live.get(p["sym"]) or (None,))[0] or kp)
    return (sp - e) * q, (kp - e) * q, (npx - e) * q, kp, npx


def report(d: dict, live: dict | None = None, today: dt.date | None = None, closed: bool | None = None,
           verbose: bool = False) -> list[str]:
    """Default: one line per batch (entry date) and the total. verbose: per batch a status sentence and a
    readable table per stock. Kept = last regular-hours close (exit rule) or the shadow exit; Now = current price."""
    live = live or {}
    if today is None:
        now_ = dt.datetime.now(SO.NY)
        today = now_.date()
        if closed is None:
            closed = now_.hour * 60 + now_.minute >= 16 * 60 + 15
    closed = True if closed is None else closed
    if not d["positions"]:
        return ["No positions in the shadow hold (filled when `python -m trader close` sells sell-off or gap-down positions)."]
    batches = {}
    for p in d["positions"]:
        batches.setdefault((p["entry_date"], p.get("kind", "selloff"), p.get("by", "you")), []).append(p)
    out, T, star = [], [0.0, 0.0, 0.0], False
    hdr = (f"{'Batch':8} {'By':4} {'SPY lvl':>8} {'Stocks':>6} {'Day':>5} {'Sells':>7} |"
           f"{'Sold $':>9} {'Kept $':>9} {'Now $':>9} {'Diff':>9}")
    if not verbose:
        out += [hdr, "-" * len(hdr)]
    for ed, kind, by in sorted(batches):
        ps = sorted(batches[(ed, kind, by)], key=lambda x: x["sym"])
        gd = kind == GD_KIND
        rule = by == "trader"
        B = [0.0, 0.0, 0.0]
        rows = []
        held = by == "open"
        for p in ps:
            a, k, n, kp, npx = _pnl(p, live)
            for X in ((B,) if held else (B, T)):          # (r146) open positions: not in the sold/kept totals
                X[0] += a; X[1] += k; X[2] += n
            rows.append((p, a, k, n, kp, npx))
        spy_e = ps[0].get("spy_entry")
        open_ = [p for p in ps if not p.get("exit_date")]
        if not verbose:
            day, sells = _status(open_[0], today, closed) if open_ else ("done", max(p["exit_date"] for p in ps)[5:])
            star = star or sells.endswith("*")
            lvl = f"{spy_e:.2f}" if spy_e else "-"
            if held:
                out.append(f"{ed[5:] + (' GD' if gd else ' SO'):8} {'open':4} {lvl:>8} {len(ps):>6} {day:>5} {sells:>7} |"
                           f"{'-':>9} {'-':>9} {B[2]:+9.2f} {'-':>9}")
                continue
            out.append(f"{ed[5:] + (' GD' if gd else ' SO'):8} {('rule' if rule else 'you'):4} {lvl:>8} {len(ps):>6} {day:>5} {sells:>7} |"
                       f"{B[0]:+9.2f} {B[1]:+9.2f} {B[2]:+9.2f} {B[1] - B[0]:+9.2f}")
            continue
        out.append("")
        out.append(f"{'Gap-down' if gd else 'Sell-off'} batch bought {_dow(ed)}: {len(ps)} stocks, SPY at purchase "
                   + (f"{spy_e:.2f}" if spy_e else "unknown")
                   + (", still held by the trader (not sold yet)" if held
                      else f", sold by the trader's rule {_dow(max(p['sold_date'] for p in ps))} (Kept = Sold)" if rule
                      else f", sold by you {_dow(max(p['sold_date'] for p in ps))}"))
        out.append(f"  Status: {_batch_text(ps, today, closed)}")
        h = (f"  {'Stock':<7} {'Beta':>5} {'Shares':>6}  {'Bought at':>10} {'Sold at':>10} {'Kept':>10} {'Now':>10}   "
             f"{'Sold P&L':>9} {'Kept P&L':>9} {'Now P&L':>9} {'Kept - Sold':>11}  Kept position")
        out += [h, "  " + "-" * (len(h) - 2)]
        if held:
            for p, a, k, n, kp, npx in rows:
                bt = p.get("beta")
                nm = p["sym"] + (" " + BMARK if bt is not None and bt >= HIGH_BETA else "")
                out.append(f"  {nm:<7} {(f'{bt:.2f}' if bt is not None else '-'):>5} {p['qty']:>6}  {p['entry']:>10.2f} {'-':>10} "
                           f"{'-':>10} {npx:>10.2f}   {'-':>9} {'-':>9} {n:>+9.2f} {'-':>11}  held")
            out.append(f"  {'Batch total (open, not in ALL BATCHES)':<67}   {'-':>9} {'-':>9} {B[2]:>+9.2f} {'-':>11}")
            continue
        for p, a, k, n, kp, npx in rows:
            # (r147, user) you sold it; only the as-if-kept copy is still running: say so, not "open"
            st = f"sold; as if kept until {_status(p, today, closed)[1]}"
            if p.get("exit_date"):
                st = ("stopped out " if p.get("exit_why", "").startswith("stop") else "sold ") + _dow(p["exit_date"])
            sold_at = p.get("sold_px") or p["entry"]
            bt = p.get("beta")
            nm = p["sym"] + (" " + BMARK if bt is not None and bt >= HIGH_BETA else "")
            out.append(f"  {nm:<7} {(f'{bt:.2f}' if bt is not None else '-'):>5} {p['qty']:>6}  {p['entry']:>10.2f} {sold_at:>10.2f} "
                       f"{kp:>10.2f} {npx:>10.2f}   {a:>+9.2f} {k:>+9.2f} {n:>+9.2f} {k - a:>+11.2f}  {st}")
        out.append(f"  {'Batch total':<67}   {B[0]:>+9.2f} {B[1]:>+9.2f} {B[2]:>+9.2f} {B[1] - B[0]:>+11.2f}")
    if not verbose:
        out.append("-" * len(hdr))
        n_all = sum(len(v) for v in batches.values())
        out.append(f"{'ALL':8} {'':4} {'':>8} {n_all:>6} {'':>5} {'':>7} |"
                   f"{T[0]:+9.2f} {T[1]:+9.2f} {T[2]:+9.2f} {T[1] - T[0]:+9.2f}")
    else:
        out.append("")
        out.append(f"  {'ALL BATCHES':<67}   {T[0]:>+9.2f} {T[1]:>+9.2f} {T[2]:>+9.2f} {T[1] - T[0]:>+11.2f}")
    when = max((v[1] for v in live.values()), default=None)
    out.append("")
    out.append("Sold = what your sale got. Kept = if held: last regular-hours close (what the exit rule uses), "
               "or the shadow exit once sold.")
    out.append("Now = current price" + (f" (latest {when} ET, incl. pre/after hours)" if when else "")
               + ". Diff (Kept - Sold) < 0: selling was better.")
    if star:
        out.append("* today: sell-off (SO) sells at the close if SPY closes >= the batch's SPY level, else on day 10; "
                   "gap-down (GD) sells at 15:55.")
    if not verbose:
        out.append("SO = sell-off batch (5 days, 10 if SPY is still below its level), GD = gap-down (sold 15:55 the same day).")
        out.append("By: you = sold by you (close command or Robinhood app) or recorded as changed by Robinhood, "
                   "followed as if kept; rule = sold by the "
                   "trader's own rule (Kept = Sold); open = still held by the trader (not in ALL).")
    if verbose:
        out.append(f"{BMARK} = high beta (>= {HIGH_BETA} vs SPY, 60 days before purchase). Research: high-beta picks "
                   "did a bit better, not proven (t 1.5).")
    else:
        out.append("Per stock: python -m trader shadowhold --verbose")
    return out


def cli(argv=None, live_loader=None, spy_close_loader=None, state_reader=None):
    """(r130, user) Yahoo only: closes and current prices. No Robinhood session here, so the live trader's
    shared login is never refreshed or prompted by this command."""
    argv = argv or []
    verbose = any(a in ("--verbose", "-v") for a in argv)
    print("Shadow hold: every setup batch; the ones you sold are followed as if kept (research only)")
    from .common import ROOT as R
    tf = R / "data" / "live" / "learn_trades.jsonl"
    lines = tf.read_text(errors="replace").splitlines() if tf.exists() else []
    try:
        st_ = state_reader() if state_reader else (read_json(R / "data" / "live" / "learn_state.json") or {})
    except Exception:
        st_ = {}
    known = {(s_, SO.entry_date(p_["at"]).isoformat()): p_.get("spy_entry")
             for s_, p_ in (st_.get("positions") or {}).items() if p_.get("at") and p_.get("spy_entry")}
    spy_close = spy_close_loader or SO.yahoo_spy_close
    try:                                                  # (r146) sales outside the trader; (r148) the trader's SPY level
        record_outside(lines, spy_close=spy_close, known_spy=known)
    except Exception as e:
        print(f"(sales outside the trader not added: {e})")
    d = update()                                          # closes: Yahoo (static prices)
    try:
        d = {"positions": d["positions"] + rule_betas(rule_closed(lines))}
    except Exception as e:
        print(f"(trader-closed batches not shown: {e})")
    try:                                                  # (r146) positions the trader still holds
        d = {"positions": d["positions"] + open_rows(st_.get("positions"), spy_close)}
    except Exception as e:
        print(f"(open positions not shown: {e})")
    syms = sorted({p["sym"] for p in d["positions"] if not p.get("exit_date")})
    live = {}
    if syms:
        try:
            live = (live_loader or _yahoo_live)(syms)     # current price: Yahoo 5-min bars incl. pre/after hours
        except Exception:
            live = {}
    for ln in report(d, live, verbose=verbose):
        print(ln)
