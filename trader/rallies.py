"""(r139, user 11-25) Rally tracker: every SPY day of +3% or more (the sell-off rally exit, r137), its driver
(news; macro or not), and what followed: did it fade, and why. Research record only: never trades.

data/live/rallies.json = {"rallies": [{date, prev, close, pct, d1, d5, d10, verdict, erased_day,
                                       headlines, driver, macro, why}]}
- found from Yahoo SPY daily closes since 2008 (history) and, live, once a day after the close by the trader;
- headlines: Yahoo's SPY news, captured on the rally day itself (later they would be other days' news);
- driver / macro / why: written by the user or Claude: `python -m trader rallies note DATE driver=... macro=yes|no why=...`.
Verdict (SPY closes after the rally day): held = day 5 above the rally close; faded = day 5 below it;
erased = a close within 10 days at or under the close before the rally (the whole rally given back).
"""
import datetime as dt

from .common import ROOT, read_json, write_json

FILE = ROOT / "data" / "live" / "rallies.json"
TRACK_PCT = 3.0             # = selloff.RALLY_SELL_PCT
HISTORY_FROM = dt.date(2008, 1, 1)
DAILY_HM = 16 * 60 + 20     # the trader's once-a-day update, after the close
NEWS_DAYS = 3               # a rally this recent is logged as new (event rally_day); headlines only on the day
# drivers known without a news record (Claude, from memory; checked against the date)
SEED = {
    "2020-03-13": ("Trump declares a national emergency; Fed/Treasury support announced", "yes"),
    "2022-05-04": ("FOMC +0.50%; Powell says a 0.75% hike is not being actively considered", "yes"),
    "2022-11-10": ("October CPI below forecasts (7.7%)", "yes"),
    "2022-11-30": ("Powell (Brookings): slower rate hikes could come as soon as December", "yes"),
    "2025-04-09": ("Trump pauses most new tariffs for 90 days", "yes"),
    "2026-11-23": ("Jensen Huang returns as NVIDIA CEO (company news)", "no"),
}
SEED_WHY = {"2026-11-23": "user: no macro support (inflation rising, Fed expected to hike next quarters, "
                          "Iran war not ending), so the rally faded"}


def load(path=None) -> dict:
    return read_json(path or FILE) or {"rallies": []}


def yahoo_spy(start: dt.date) -> dict:
    """{date: close} of SPY (unadjusted, completed and today's)."""
    import yfinance as yf
    from .universe import quiet
    with quiet():
        df = yf.download("SPY", start=start.isoformat(), interval="1d", progress=False, auto_adjust=False)
    c = df["Close"]
    c = c.iloc[:, 0] if hasattr(c, "columns") else c
    return {k.date(): float(v) for k, v in c.dropna().items()}


def yahoo_news() -> list:
    """Today's SPY headlines from Yahoo: ["title: summary", ...] (research only)."""
    import yfinance as yf
    out = []
    for n in (yf.Ticker("SPY").news or [])[:10]:
        c = n.get("content") or n
        t, s = str(c.get("title") or "").strip(), str(c.get("summary") or "").strip()
        if t:
            out.append((t + (": " + s[:200] if s else "")).replace("\n", " "))
    return out


def outcome(closes: list, i: int) -> dict:
    """SPY after the rally on day i of sorted closes [(date, close)]: % vs the rally close on day 1/5/10, verdict."""
    c0, prev = closes[i][1], closes[i - 1][1]
    after = [c for _, c in closes[i + 1:i + 11]]
    r = {f"d{k}": (round((after[k - 1] / c0 - 1) * 100, 2) if len(after) >= k else None) for k in (1, 5, 10)}
    er = next((k + 1 for k, c in enumerate(after) if c <= prev), None)
    r["erased_day"] = er
    if er:
        r["verdict"] = "erased"
    elif r["d5"] is None:
        r["verdict"] = "pending"
    else:
        r["verdict"] = "held" if r["d5"] > 0 else "faded"
    return r


def update(path=None, loader=None, news_loader=None, today: dt.date | None = None) -> tuple:
    """Finds rally days, refreshes what followed, captures headlines of recent ones. Returns (data, new dates)."""
    path = path or FILE
    d = load(path)
    have = {r["date"]: r for r in d["rallies"]}
    bars = (loader or yahoo_spy)(HISTORY_FROM)
    closes = sorted(bars.items())
    today = today or dt.date.today()
    new = []
    for i in range(1, len(closes)):
        day, c = closes[i]
        prev = closes[i - 1][1]
        pct = (c / prev - 1) * 100
        if pct < TRACK_PCT:
            continue
        k = day.isoformat()
        r = have.get(k)
        if r is None:
            r = {"date": k, "headlines": [], "driver": None, "macro": None, "why": None}
            if k in SEED:
                r["driver"], r["macro"] = SEED[k]
                r["why"] = SEED_WHY.get(k)
            d["rallies"].append(r)
            have[k] = r
            if (today - day).days <= NEWS_DAYS:
                new.append(k)
        r.update(prev=round(prev, 2), close=round(c, 2), pct=round(pct, 2), **outcome(closes, i))
        if not r.get("headlines") and day == today:       # Yahoo news is today's: only on the rally day
            try:
                r["headlines"] = (news_loader or yahoo_news)()
            except Exception:
                pass
    d["rallies"].sort(key=lambda r: r["date"])
    write_json(path, d)
    return d, new


def daily(t, path=None) -> None:
    """Called every loop by the trader: once a day after the close (research record; errors only logged)."""
    from .common import log
    day_ = t.et_now().date()
    if t._et_hm() < DAILY_HM or t.state.get("rally_day") == day_.isoformat():
        return
    t.state["rally_day"] = day_.isoformat()
    try:
        d, new = update(path, getattr(t, "rally_loader", None), getattr(t, "rally_news_loader", None), day_)
        for k in new:
            r = next(x for x in d["rallies"] if x["date"] == k)
            log("rally_day", date=k, spy_pct=r["pct"], headlines=r.get("headlines", [])[:5],
                note="driver/macro/why: python -m trader rallies note")
    except Exception as e:
        log("rally_error", error=repr(e)[:160])
    t._save()


def note(date: str, fields: dict, path=None) -> dict:
    path = path or FILE
    d = load(path)
    r = next((x for x in d["rallies"] if x["date"] == date), None)
    if r is None:
        raise ValueError(f"no rally on {date} (run `python -m trader rallies` first)")
    for k in ("driver", "macro", "why"):
        if k in fields:
            v = fields[k].strip()
            if k == "macro":
                v = {"y": "yes", "n": "no"}.get(v.lower()[:1], v)
            r[k] = v or None
    write_json(path, d)
    return r


def _f(v):
    return f"{v:+6.2f}" if v is not None else "     -"


def report(d: dict, n: int = 15, detail: bool = False) -> list:
    rs = d["rallies"]
    out = [f"SPY rallies of +{TRACK_PCT:.0f}% or more since {HISTORY_FROM.year}: {len(rs)} days "
           f"(SPY % vs the rally close after 1/5/10 days)"]
    done = [r for r in rs if r.get("verdict") != "pending"]
    for lab, grp in (("all", done), ("macro driver", [r for r in done if r.get("macro") == "yes"]),
                     ("not macro", [r for r in done if r.get("macro") == "no"]),
                     ("driver not noted", [r for r in done if r.get("macro") not in ("yes", "no")])):
        if grp:
            d5 = [r["d5"] for r in grp if r.get("d5") is not None]
            cnt = {v: sum(1 for r in grp if r["verdict"] == v) for v in ("held", "faded", "erased")}
            out.append(f"  {lab:17s} {len(grp):3d}: day 5 avg {sum(d5) / len(d5):+.2f}%, held {cnt['held']}, "
                       f"faded {cnt['faded']}, erased {cnt['erased']}")
    out.append("")
    out.append(f"  {'Date':10s} {'SPY':>6s} {'Day1':>6s} {'Day5':>6s} {'Day10':>6s}  {'Result':16s} Macro  Driver")
    for r in rs[-n:]:
        res = r.get("verdict", "?") + (f" (day {r['erased_day']})" if r.get("erased_day") else "")
        out.append(f"  {r['date']:10s} {r['pct']:+6.2f} {_f(r.get('d1'))} {_f(r.get('d5'))} {_f(r.get('d10'))}  "
                   f"{res:16s} {(r.get('macro') or '?'):5s}  {r.get('driver') or '(not noted)'}")
        if detail:
            if r.get("why"):
                out.append(f"  {'':10s} why: {r['why']}")
            for h in (r.get("headlines") or [])[:5]:
                out.append(f"  {'':10s} - {h[:150]}")
    out.append("")
    out.append("held = day 5 above the rally close; faded = below it; erased = SPY back at/under the close before "
               "the rally within 10 days.")
    out.append("Note a driver: python -m trader rallies note YYYY-MM-DD driver=\"...\" macro=yes|no why=\"...\"  "
               "(--all: every rally; --verbose: why + headlines)")
    return out


def cli(argv=None):
    import shlex
    argv = argv or []
    if argv and argv[0] == "note":
        if len(argv) < 3:
            print('usage: python -m trader rallies note YYYY-MM-DD driver="..." macro=yes|no why="..."')
            return
        kv = {}
        for a in shlex.split(" ".join(shlex.quote(x) for x in argv[2:])):
            if "=" in a:
                k, v = a.split("=", 1)
                kv[k.strip().lower()] = v
        r = note(argv[1], kv)
        print(f"{r['date']}: driver={r.get('driver')!r}, macro={r.get('macro')}, why={r.get('why')!r}")
        return
    try:
        d, _ = update()
    except Exception as e:
        print(f"(Yahoo update failed, showing the stored record: {e})")
        d = load()
    allr = "--all" in argv
    for ln in report(d, n=len(d["rallies"]) if allr else 15,
                     detail=any(a in ("--verbose", "-v") for a in argv)):
        print(ln)
