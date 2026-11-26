"""(r120) Save Robinhood 1-minute bars of each gap-down signal day for research (entry-rule tests).
Robinhood keeps 1-minute bars for only about a month, so after the close on a signal day the trader stores
9:30-16:00 bars of the day's top candidates in data/research/review/rh1m_gd.json and the day in rh_days.json
(the files first_1m_deep.py / drop_or_time.py read). Research only: never trades."""
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from .common import ROOT, log

NY = ZoneInfo("America/New_York")
N_STOCKS = 10


def _et(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(NY)


def collect(broker=None, today: str | None = None, loader=None, state: dict | None = None, folder: Path | None = None) -> dict:
    """Store today's 1-minute bars if today was a gap-down signal day. Returns a summary dict."""
    folder = folder or ROOT / "data" / "research" / "review"
    today = today or dt.datetime.now(NY).date().isoformat()
    if state is None:
        p = ROOT / "data" / "live" / "learn_state.json"
        state = json.loads(p.read_text()) if p.exists() else {}
    gd = (state or {}).get("gd") or {}
    order = gd.get("order") or []
    if gd.get("cycle") != today or not order:
        return {"saved": False, "why": "not a gap-down signal day"}
    syms = list(order[:N_STOCKS])
    if loader is None:
        hours = (dt.datetime.now(NY) - dt.datetime.fromisoformat(today).replace(hour=9, minute=25, tzinfo=NY)).total_seconds() / 3600
        loader = lambda s_: broker.historicals(s_, interval="minute", lookback_hours=max(1.0, hours),
                                                with_ts=True)        # (r140) rows carry their time
    raw = loader(syms) or {}
    f1, fd = folder / "rh1m_gd.json", folder / "rh_days.json"
    have = json.loads(f1.read_text()) if f1.exists() else {}
    n = 0
    for s_, rows in raw.items():
        keep = {}
        for ts, ohlcv in rows:
            t = _et(ts)
            if t.date().isoformat() != today or not (570 <= t.hour * 60 + t.minute < 960):
                continue
            o, h, l, c, v = ohlcv
            if not v:
                continue                                  # gap-fill bars carry no trades
            keep[str(ts)] = [str(ts), float(o), float(h), float(l), float(c), v]
        if keep:
            old = {r[0]: r for r in have.get(s_, [])}
            old.update(keep)
            have[s_] = sorted(old.values())
            n += len(keep)
    if not n:
        log("m1_error", day=today, error="no 1-minute bars returned", symbols=syms)
        return {"saved": False, "why": "no bars"}
    folder.mkdir(parents=True, exist_ok=True)
    f1.write_text(json.dumps(have))
    days = json.loads(fd.read_text()) if fd.exists() else {}
    days[today] = {"spy_gap": gd.get("spy_gap"), "stocks": [{"s": s_, "gap": (gd.get("gaps") or {}).get(s_),
                                                              "rng": (gd.get("ranges") or {}).get(s_)} for s_ in syms]}
    fd.write_text(json.dumps(days))
    log("m1_saved", day=today, stocks=len([s_ for s_ in syms if s_ in raw]), bars=n,
        note="1-minute bars kept for entry research (Robinhood drops them after ~1 month)")
    return {"saved": True, "bars": n, "stocks": syms}
