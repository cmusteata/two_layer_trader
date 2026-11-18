"""(r117) Level statistics, research only (never trades).

How often price holds or breaks VWAP, the 20/50/150/200-day SMAs, the volume-profile POC / HVN / LVN,
swing support/resistance and the prior day's high/low, and how far it overshoots before turning.

Touch rules (all distances in the stock's 14-day ATR, so volatile and calm stocks compare):
- A level is computed from data BEFORE the tested day/bar (no look-ahead). Price must approach from at least
  0.25 ATR away (VWAP: 0.1 ATR); the side it comes from decides support (from above) or resistance (from below).
- Touch: the bar trades within 0.1 ATR of the level (VWAP 0.05). The same level is not counted again for 3 days
  (VWAP: 1 hour).
- Outcome over the next 5 days (VWAP: the next 2 hours, same day):
  held  = no close more than 0.25 ATR past the level (VWAP 0.15);
  broke = such a close happened;  flip = broke, then came back to the level from the other side and was rejected.
- overshoot = deepest move past the level in the window; bounce = best move away from it on the right side.
Daily-scale levels use daily bars; POC/HVN/LVN use hourly bars of the prior 20 sessions; VWAP uses 5-min bars.
History (data/research/*.pkl) is the baseline (src "hist"); the trader adds new days after each close (src "live").
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import math
import random
import statistics as st

from .common import ROOT, log, read_json, write_json

DIR = ROOT / "data" / "levels"
TOUCHES = DIR / "touches.jsonl"
STOCKS = DIR / "stocks.json"
CURSOR = DIR / "cursor.json"
SNAPS = DIR / "snapshots.jsonl"

LEVELS = ("vwap", "sma20", "sma50", "sma150", "sma200", "poc", "hvn", "lvn", "swing", "pdhl", "random", "random_i")
NAMES = {"vwap": "VWAP", "sma20": "20-day SMA", "sma50": "50-day SMA", "sma150": "150-day SMA",
         "sma200": "200-day SMA", "poc": "POC (20 days)", "hvn": "HVN (nearest)", "lvn": "LVN (nearest)",
         "swing": "swing support/resist.", "pdhl": "prior day high/low",
         "random": "RANDOM price (control)",
         "random_i": "RANDOM intraday (ctrl)"}
APPROACH, BAND, BREAK, WINDOW, COOLDOWN = 0.25, 0.10, 0.25, 5, 3
V_APPROACH, V_BAND, V_BREAK, V_WINDOW, V_COOLDOWN, V_START = 0.10, 0.05, 0.15, 24, 12, 6
N_STOCKS = 150


def vol_group(atr_pct: float) -> str:
    return "low" if atr_pct < 2.0 else ("mid" if atr_pct < 4.0 else "high")


def _atr(H, L, i, n=14):
    """Mean daily range of the n days before day i (simple, robust to gaps)."""
    if i < n:
        return None
    return sum(H[k] - L[k] for k in range(i - n, i)) / n


def _pivots(H, L, i, w=5, look=120):
    """Swing highs/lows (w-day fractals) confirmed before day i, within `look` days."""
    hi, lo = [], []
    for k in range(max(w, i - look), i - w):
        if H[k] == max(H[k - w:k + w + 1]):
            hi.append(H[k])
        if L[k] == min(L[k - w:k + w + 1]):
            lo.append(L[k])
    return hi, lo


def _profile(bars, bins=40):
    from .learnmode import profile
    return profile([(b[0], b[1], b[2], b[3], b[4]) for b in bars], bins) if bars else {}


def _nearest(c0, vals):
    """The nearest level below and above c0."""
    below = [v for v in vals if v < c0]
    above = [v for v in vals if v > c0]
    return ([max(below)] if below else []) + ([min(above)] if above else [])


def _outcome(side, lv, atr, highs, lows, closes, brk=BREAK, band=BAND):
    """side +1 support / -1 resistance. Returns (outcome, overshoot_atr, bounce_atr, bars_to_extreme)."""
    pen = [(lv - lo) if side > 0 else (hi - lv) for hi, lo in zip(highs, lows)]
    fav = [(hi - lv) if side > 0 else (lv - lo) for hi, lo in zip(highs, lows)]
    b = next((k for k, c in enumerate(closes) if side * (lv - c) > brk * atr), None)
    out = "held"
    if b is not None:
        out = "broke"
        for k in range(b + 1, len(closes)):    # retest from the other side, rejected
            if (side > 0 and highs[k] >= lv - band * atr and closes[k] < lv) or \
               (side < 0 and lows[k] <= lv + band * atr and closes[k] > lv):
                out = "flip"
                break
    ov = max(0.0, max(pen))
    return out, ov / atr, max(0.0, max(fav)) / atr, pen.index(max(pen))


def daily_touches(sym, daily, hourly=None, start=None):
    """daily: [(date, o, h, l, c, v)] ascending; hourly: [(date, o, h, l, c, v)] (regular hours).
    Touches on days > `start` whose 5-day window is complete."""
    D = [b[0] for b in daily]
    H = [b[2] for b in daily]
    L = [b[3] for b in daily]
    C = [b[4] for b in daily]
    by_day = collections.defaultdict(list)
    for b in hourly or []:
        by_day[b[0]].append(b)
    hdays = sorted(by_day)
    hidx = {d: k for k, d in enumerate(hdays)}
    out, last = [], {}
    for i in range(21, len(daily) - WINDOW):
        if start and D[i] <= start:
            continue
        atr = _atr(H, L, i)
        if not atr or atr <= 0:
            continue
        c0 = C[i - 1]
        lv_set = []
        for n in (20, 50, 150, 200):
            if i >= n:
                lv_set.append((f"sma{n}", sum(C[i - n:i]) / n))
        lv_set += [("pdhl", H[i - 1]), ("pdhl", L[i - 1])]
        # control: a random price 0.25-3 ATR from the prior close (same rules), to see if a level beats chance
        rnd = random.Random(f"{sym}{D[i]}")
        lv_set.append(("random", c0 + rnd.choice((-1, 1)) * rnd.uniform(APPROACH, 3) * atr))
        hi, lo = _pivots(H, L, i)
        lv_set += [("swing", v) for v in _nearest(c0, hi + lo)]
        k = hidx.get(D[i])
        if k is not None and k >= 20:
            prof = _profile([b[1:] for d in hdays[k - 20:k] for b in by_day[d]])
            if prof.get("poc"):
                lv_set.append(("poc", prof["poc"]))
                lv_set += [("hvn", v) for v in _nearest(c0, [x for x in prof["hvn"] if abs(x - prof["poc"]) > 1e-9])]
                lv_set += [("lvn", v) for v in _nearest(c0, prof["lvn"])]
        for name, lv in lv_set:
            dist = (c0 - lv) / atr
            if abs(dist) < APPROACH or abs(dist) > 3:
                continue
            side = 1 if dist > 0 else -1
            hit = L[i] <= lv + BAND * atr if side > 0 else H[i] >= lv - BAND * atr
            if not hit or i - last.get((name, round(lv, 4)), -99) <= COOLDOWN or i - last.get(name, -99) <= 0:
                continue
            last[(name, round(lv, 4))] = i
            res, ov, bo, kx = _outcome(side, lv, atr, H[i:i + WINDOW], L[i:i + WINDOW], C[i:i + WINDOW])
            out.append({"sym": sym, "lvl": name, "d": D[i], "side": "support" if side > 0 else "resistance",
                        "vol": vol_group(atr / c0 * 100), "atrp": round(atr / c0 * 100, 2), "out": res,
                        "ov_atr": round(ov, 3), "ov_pct": round(ov * atr / lv * 100, 3), "bo_atr": round(bo, 3),
                        "k": kx})
    return out


def vwap_touches(sym, m5, daily, start=None):
    """m5: [(date, o, h, l, c, v)] regular-hours 5-min bars; daily as in daily_touches (for the ATR)."""
    D = [b[0] for b in daily]
    H = [b[2] for b in daily]
    L = [b[3] for b in daily]
    didx = {d: i for i, d in enumerate(D)}
    by_day = collections.defaultdict(list)
    for b in m5:
        by_day[b[0]].append(b)
    out = []
    for day in sorted(by_day):
        if start and day <= start:
            continue
        i = didx.get(day)
        atr = _atr(H, L, i) if i is not None else None
        bars = by_day[day]
        if not atr or len(bars) < V_START + V_WINDOW // 2:
            continue
        pv = vv = 0.0
        vw = []
        for b in bars:
            pv += (b[2] + b[3] + b[4]) / 3 * b[5]
            vv += b[5]
            vw.append(pv / vv if vv else b[4])
        rnd = random.Random(f"{sym}{day}v")
        ref = bars[V_START - 1][4] + rnd.choice((-1, 1)) * rnd.uniform(V_APPROACH, 1.0) * atr   # control level
        for name, line in (("vwap", vw), ("random_i", [ref] * len(vw))):
            out += _vwap_like(sym, day, name, bars, line, atr)
    return out


def _vwap_like(sym, day, name, bars, vw, atr):
    out, last = [], -99
    for t in range(V_START, len(bars) - 1):
        if t - last <= V_COOLDOWN:
            continue
        lv = vw[t - 1]
        c0 = bars[t - 1][4]
        dist = (c0 - lv) / atr
        if abs(dist) < V_APPROACH or abs(dist) > 2:
            continue
        side = 1 if dist > 0 else -1
        hit = bars[t][3] <= lv + V_BAND * atr if side > 0 else bars[t][2] >= lv - V_BAND * atr
        if not hit:
            continue
        last = t
        w = bars[t:t + V_WINDOW]
        res, ov, bo, kx = _outcome(side, lv, atr, [b[2] for b in w], [b[3] for b in w], [b[4] for b in w],
                                   brk=V_BREAK, band=V_BAND)
        out.append({"sym": sym, "lvl": name, "d": day, "side": "support" if side > 0 else "resistance",
                    "vol": vol_group(atr / c0 * 100), "atrp": round(atr / c0 * 100, 2), "out": res,
                    "ov_atr": round(ov, 3), "ov_pct": round(ov * atr / lv * 100, 3), "bo_atr": round(bo, 3),
                    "k": kx})
    return out


# ---------------------------------------------------------------- storage and stats

def _append(rows):
    DIR.mkdir(parents=True, exist_ok=True)
    with open(TOUCHES, "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def load(src=None):
    if not TOUCHES.exists():
        return []
    rows = []
    for line in TOUCHES.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if src is None or r.get("src") == src:
            rows.append(r)
    return rows


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


def summarize(rows):
    """{(lvl, vol): {...}} with vol in low/mid/high/all."""
    g = collections.defaultdict(list)
    for r in rows:
        g[(r["lvl"], r["vol"])].append(r)
        g[(r["lvl"], "all")].append(r)
    out = {}
    for key, rs in g.items():
        n = len(rs)
        held = [r for r in rs if r["out"] == "held"]
        out[key] = {"n": n, "held": len(held) / n * 100,
                    "broke": sum(r["out"] == "broke" for r in rs) / n * 100,
                    "flip": sum(r["out"] == "flip" for r in rs) / n * 100,
                    "ov50": _pct([r["ov_atr"] for r in held], 0.5), "ov90": _pct([r["ov_atr"] for r in held], 0.9),
                    "ov50p": _pct([r["ov_pct"] for r in held], 0.5), "ov90p": _pct([r["ov_pct"] for r in held], 0.9),
                    "bo50": _pct([r["bo_atr"] for r in held], 0.5)}
    return out


def snapshot(day: str):
    """One line per update so `stats` can show how the numbers move over time."""
    s = summarize(load())
    rec = {"d": day, "n": len(load()), "live": len(load("live")),
           "lv": {k[0]: {"n": v["n"], "held": round(v["held"], 1), "ov50": v["ov50"]}
                  for k, v in s.items() if k[1] == "all"}}
    DIR.mkdir(parents=True, exist_ok=True)
    with open(SNAPS, "a") as f:
        f.write(json.dumps(rec) + "\n")


# ---------------------------------------------------------------- stock list, baseline, live updates

def pick_stocks(daily_by_sym: dict, first_days: int = 60, seed: int = 7) -> list:
    """Hindsight-free: volatility and liquidity measured on the FIRST `first_days` days of data only;
    50 low / 50 mid / 50 high-volatility stocks with >= $20M a day traded then."""
    groups = collections.defaultdict(list)
    for s, rows in daily_by_sym.items():
        if len(rows) < first_days + 200:
            continue
        r = rows[:first_days]
        dv = st.mean(b[4] * b[5] for b in r[-20:])
        if dv < 20e6 or r[-1][4] < 5:
            continue
        atrp = st.mean((b[2] - b[3]) / b[4] for b in r[-20:]) * 100
        groups[vol_group(atrp)].append(s)
    rnd = random.Random(seed)
    out = []
    for g in ("low", "mid", "high"):
        xs = sorted(groups[g])
        rnd.shuffle(xs)
        out += sorted(xs[:N_STOCKS // 3])
    return out


def build_baseline(research_dir=None, progress=print) -> int:
    """Baseline from data/research/hourly_2y.pkl (daily 3y + hourly 2y) and m5_60d.pkl (5-min, 60 days)."""
    import pickle
    from zoneinfo import ZoneInfo
    ny = ZoneInfo("America/New_York")
    R = research_dir or ROOT / "data" / "research"
    D = pickle.loads((R / "hourly_2y.pkl").read_bytes())
    pool = set(json.loads((ROOT / "trader" / "sp1500.json").read_text()))
    daily = {}
    for s, v in D.items():
        if s not in pool:
            continue
        ds, o, h, l, c, vol = v["d"]
        daily[s] = [(str(ds[k]), float(o[k]), float(h[k]), float(l[k]), float(c[k]), float(vol[k]))
                    for k in range(len(ds)) if not any(map(math.isnan, (o[k], h[k], l[k], c[k])))]
    syms = pick_stocks(daily)
    write_json(STOCKS, {"stocks": syms, "picked": "first 60 days of data, $20M/day, 50 per volatility group"})
    M5 = {}
    try:
        M5 = pickle.loads((R / "m5_60d.pkl").read_bytes())
    except (OSError, ValueError):
        pass
    TOUCHES.unlink(missing_ok=True)
    SNAPS.unlink(missing_ok=True)
    cursor, total = {}, 0
    for n_, s in enumerate(syms):
        ts, o, h, l, c, vol = D[s]["h"]
        hourly = []
        for k in range(len(ts)):
            t = dt.datetime.fromtimestamp(float(ts[k]), ny)
            if (t.hour, t.minute) >= (9, 30) and t.hour < 16 and not math.isnan(c[k]):
                hourly.append((t.date().isoformat(), float(o[k]), float(h[k]), float(l[k]), float(c[k]), float(vol[k])))
        rows = daily_touches(s, daily[s], hourly)
        m5 = _m5_rows(M5.get(s), ny)
        rows += vwap_touches(s, m5, daily[s])
        for r in rows:
            r["src"] = "hist"
        _append(rows)
        total += len(rows)
        last_d = daily[s][-WINDOW - 1][0] if len(daily[s]) > WINDOW else None
        cursor[s] = {"daily": last_d, "vwap": max((r["d"] for r in rows if r["lvl"] in ("vwap", "random_i")), default=None)
                     or (m5[-1][0] if m5 else None)}
        if progress and n_ % 25 == 24:
            progress(f"  {n_ + 1}/{len(syms)} stocks, {total} touches")
    write_json(CURSOR, cursor)
    snapshot(dt.date.today().isoformat())
    return total


def _m5_rows(t5, ny):
    if not t5:
        return []
    ts, o, h, l, c, v = t5
    out = []
    for k in range(len(ts)):
        x = ts[k]
        t = dt.datetime.fromtimestamp(float(x), ny) if not hasattr(x, "astimezone") else x.astimezone(ny)
        if (t.hour, t.minute) >= (9, 30) and t.hour < 16 and not math.isnan(c[k]):
            out.append((t.date().isoformat(), float(o[k]), float(h[k]), float(l[k]), float(c[k]), float(v[k])))
    return out


def _yahoo(syms):
    """Daily 2y, hourly 60d, 5-min 5d for each stock (Yahoo, regular hours). {sym: (daily, hourly, m5)}"""
    import yfinance as yf
    from zoneinfo import ZoneInfo
    from .universe import quiet
    ny = ZoneInfo("America/New_York")
    out = {s: ([], [], []) for s in syms}
    for period, interval, slot in (("2y", "1d", 0), ("60d", "60m", 1), ("5d", "5m", 2)):
        for k in range(0, len(syms), 50):
            ch = syms[k:k + 50]
            with quiet():
                df = yf.download(ch, period=period, interval=interval, progress=False, group_by="ticker",
                                 auto_adjust=False, threads=True)
            for s in ch:
                try:
                    sub = df[s] if len(ch) > 1 else df
                except KeyError:
                    continue
                rows = []
                for t, r in sub.iterrows():
                    o, h, l, c, v = (float(r[x]) for x in ("Open", "High", "Low", "Close", "Volume"))
                    if any(map(math.isnan, (o, h, l, c))):
                        continue
                    if slot == 0:
                        rows.append((t.date().isoformat(), o, h, l, c, v))
                    else:
                        tt = t.tz_convert(ny) if t.tzinfo else t
                        if (tt.hour, tt.minute) >= (9, 30) and tt.hour < 16:
                            rows.append((tt.date().isoformat(), o, h, l, c, v))
                out[s][slot][:] = rows
    return out


def update_live(loader=None, today: str | None = None) -> int:
    """After the close: add new, fully resolved touches since the cursor (src 'live'). Returns the count."""
    stocks = (read_json(STOCKS) or {}).get("stocks") or []
    if not stocks:
        return 0
    data = (loader or _yahoo)(stocks)
    cursor = read_json(CURSOR) or {}
    new = []
    for s in stocks:
        daily, hourly, m5 = data.get(s) or ([], [], [])
        if len(daily) < 60:
            continue
        c = cursor.get(s) or {}
        rows = daily_touches(s, daily, hourly, start=c.get("daily"))
        if m5:
            rows += vwap_touches(s, m5, daily, start=c.get("vwap"))
        for r in rows:
            r["src"] = "live"
        new += rows
        if len(daily) > WINDOW:
            c["daily"] = max(c.get("daily") or "", daily[-WINDOW - 1][0])
        days5 = sorted({b[0] for b in m5})
        if days5:
            c["vwap"] = max(c.get("vwap") or "", days5[-1])
        cursor[s] = c
    _append(new)
    write_json(CURSOR, cursor)
    snapshot(today or dt.date.today().isoformat())
    log("levels_update", touches=len(new), total=len(load()))
    return len(new)


# ---------------------------------------------------------------- `python -m trader stats`

def report(level: str | None = None, by: str = "vol") -> str:
    rows = load()
    if not rows:
        return "No level statistics yet. Build the baseline from history with:  python -m trader stats rebuild"
    hist = [r for r in rows if r["src"] == "hist"]
    live = [r for r in rows if r["src"] == "live"]
    days = sorted({r["d"] for r in rows})
    lines = [f"LEVEL STATISTICS (research only, never trades): {len(rows):,} touches, {days[0]}..{days[-1]}; "
             f"{len(hist):,} from history, {len(live):,} recorded live",
             "RANDOM is a control: a made-up price at the same distances, tested with the same rules. A level only "
             "matters if it holds more often than RANDOM (last column).",
             "held = no close > 0.25 ATR past the level within 5 days (VWAP: 0.15 ATR within 2 h); flip = broke, then "
             "rejected from the other side. Overshoot = deepest move past the level on touches that HELD "
             "(median / 90th percentile, in ATR and %): a stop beyond the 90th percentile survives 9 of 10 holds.", ""]
    S = summarize(rows)
    lines.append(f"{'level':24}{'group':6}{'touches':>8}{'held':>7}{'broke':>7}{'flip':>6}"
                 f"{'overshoot ATR':>16}{'overshoot %':>15}{'bounce ATR':>12}{'held vs random':>16}")
    for lv in LEVELS:
        if level and lv != level:
            continue
        for g in ("all", "low", "mid", "high"):
            s = S.get((lv, g))
            if not s:
                continue
            f = lambda x, d=2: "-" if x is None else f"{x:.{d}f}"
            lines.append(f"{NAMES[lv] if g == 'all' else '':24}{g:6}{s['n']:>8,}{s['held']:>6.0f}%{s['broke']:>6.0f}%"
                         f"{s['flip']:>5.0f}%{f(s['ov50']):>9} / {f(s['ov90']):<5}{f(s['ov50p']):>8} / {f(s['ov90p']):<5}"
                         f"{f(s['bo50']):>10}" + _edge(S, lv, g, s))
    if live:
        lines += ["", "Live only vs history (all volatility groups):"]
        SH, SL = summarize(hist), summarize(live)
        for lv in LEVELS:
            h, l = SH.get((lv, "all")), SL.get((lv, "all"))
            if h and l:
                lines.append(f"  {NAMES[lv]:24} held {h['held']:.0f}% (hist, {h['n']:,}) -> {l['held']:.0f}% (live, {l['n']:,})"
                             f"   overshoot median {h['ov50'] or 0:.2f} -> {l['ov50'] or 0:.2f} ATR")
    snaps = []
    if SNAPS.exists():
        for line in SNAPS.read_text().splitlines():
            try:
                snaps.append(json.loads(line))
            except ValueError:
                pass
    if len(snaps) > 1:
        lines += ["", "How the held % moved (all touches, last 10 updates):",
                  "  date        touches " + " ".join(f"{lv[:6]:>7}" for lv in LEVELS)]
        for sp in snaps[-10:]:
            lines.append(f"  {sp['d']}  {sp['n']:>7,} " + " ".join(
                f"{sp['lv'].get(lv, {}).get('held', float('nan')):>6.0f}%" for lv in LEVELS))
    cur = read_json(CURSOR) or {}
    lines += ["", f"{len((read_json(STOCKS) or {}).get('stocks') or [])} stocks (50 low / 50 mid / 50 high volatility; "
              f"list in data/levels/stocks.json). The trader adds new touches after each close (5-day outcomes "
              f"are recorded once complete; latest daily day {max((c.get('daily') or '' for c in cur.values()), default='-')})."]
    return "\n".join(lines)


def _edge(S, lv, g, s):
    ref = S.get(("random", g))
    if lv == "vwap":
        ref = S.get(("random_i", g))
    if lv in ("random", "random_i") or not ref:
        return ""
    return f"{s['held'] - ref['held']:>+13.1f} pt"


def cli(argv):
    if argv and argv[0] == "rebuild":
        print("Building the baseline from history (data/research, ~150 stocks)...")
        n = build_baseline()
        print(f"Done: {n:,} touches.\n")
    lv = next((a for a in argv if a in LEVELS), None)
    print(report(lv))
