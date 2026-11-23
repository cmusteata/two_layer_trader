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


def update(path=None, loader=None, journal_rows=None) -> dict:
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
        for p in todo:
            ex, px, why = replay(p, bars.get(p["sym"], {}), bars.get("SPY", {}))
            if ex:
                p.update(exit_date=ex.isoformat(), exit_px=round(px, 4), exit_why=why)
                p.pop("mark", None)
            else:
                p["mark"] = round(px, 4) if px else None
    write_json(path, d)
    return d


def report(d: dict) -> list[str]:
    lines, batches = [], {}
    for p in d["positions"]:
        batches.setdefault(p["entry_date"], []).append(p)
    tot_s = tot_a = 0.0
    for ed in sorted(batches):
        ps = batches[ed]
        shadow = sum((p.get("exit_px") or p.get("mark") or p["entry"]) * p["qty"] - p["entry"] * p["qty"] for p in ps)
        actual = sum(((p.get("sold_px") or p["entry"]) - p["entry"]) * p["qty"] for p in ps)
        done = all(p.get("exit_date") for p in ps)
        tot_s += shadow
        tot_a += actual
        lines.append(f"Batch {ed} ({len(ps)} stocks, sold {ps[0]['sold_date']}): "
                     f"{'FINISHED' if done else 'open'}  shadow ${shadow:+,.2f} vs sold ${actual:+,.2f}  "
                     f"-> holding {'was' if done else 'is'} ${shadow - actual:+,.2f}")
        for p in sorted(ps, key=lambda x: x["sym"]):
            px = p.get("exit_px") or p.get("mark")
            st = f"{p['exit_why']} {p['exit_date']} @ {p['exit_px']:.2f}" if p.get("exit_date") else \
                (f"open, last {px:.2f}" if px else "open, no price yet")
            lines.append(f"    {p['sym']:6s} {p['qty']:>3} @ {p['entry']:.2f}  sold {p.get('sold_px') or 0:.2f}  "
                         f"shadow: {st}  ${((px or p['entry']) - p['entry']) * p['qty']:+.2f}")
    if batches:
        lines.append(f"All batches: shadow ${tot_s:+,.2f} vs sold ${tot_a:+,.2f} -> holding ${tot_s - tot_a:+,.2f}")
    return lines or ["No positions in the shadow hold (filled when `python -m trader close` sells sell-off positions)."]


def cli(argv=None):
    print("Shadow hold: sell-off positions sold by hand, followed as if kept (daily closes; research only)")
    for ln in report(update()):
        print(ln)
