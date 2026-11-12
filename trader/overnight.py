"""Overnight direction (r87): a reading built for the hours when the regular macro reading is thin.

After 16:00 the regular macro score rests on 3-4 index ETFs with sparse trades, a frozen VIX and a day
change whose reference switches at 20:00. This score uses what actually trades overnight, all measured
the same way all evening:
- SPY, QQQ, IWM on Robinhood: fresh bid/ask midpoint vs the last regular-hours trade (the 16:00 close).
- Equity index futures ES, NQ, RTY (Yahoo, ~10 min delayed): vs their price at 16:00 ET.
- Asia (Nikkei, Hang Seng) during their session: their own day change.
- USD/JPY (yen weakness = risk appetite), gold (a jump = fear), bitcoin (24/7).
Each votes +1 / -1 / 0; score = average of the non-neutral votes, None with fewer than 5 priced. Stale
or missing inputs are left out (and named), never guessed. Read-only; no orders.
"""
from __future__ import annotations

import datetime as dt
import time

ETFS = ["SPY", "QQQ", "IWM", "VIXY", "GLD", "TLT", "EWJ", "EWY", "FXI"]   # live on Robinhood overnight (r88)
EUROPE = ["VGK"]                  # (r88) from 03:00 ET, once Europe trades
EUROPE_FROM_HM = 3 * 60
SPREAD_CAP = {"VIXY": 1.2}        # VIXY quotes ~1% wide overnight; everything else must be <= MAX_SPREAD_PCT
YAHOO = {"ES": "ES=F", "NQ": "NQ=F", "RTY": "RTY=F", "GOLD": "GC=F", "USDJPY": "USDJPY=X",
         "NIKKEI": "^N225", "HANGSENG": "^HSI"}
VOTE = {"SPY": 0.1, "QQQ": 0.1, "IWM": 0.1, "ES": 0.1, "NQ": 0.1, "RTY": 0.1, "NIKKEI": 0.3, "HANGSENG": 0.3,
        "EWJ": 0.3, "EWY": 0.3, "FXI": 0.3, "VGK": 0.3, "USDJPY": 0.2, "BTC": 1.0}
GOLD_FEAR_PCT = 0.5               # GLD up more than this = fear (gold down says little)
VIXY_PCT = 1.5                    # VIXY up more = fear, down more = calm
TLT_SAFETY_PCT, TLT_SPIKE_PCT = 0.3, 0.5   # TLT up = flight to safety; TLT sharply down = yield spike (both risk-off)
LIVE = set(ETFS) | set(EUROPE)
FUTURES_XCHECK = ["ES", "NQ", "RTY"]
MIN_PRICED = 5
MAX_ETF_AGE = 600                 # Robinhood quote freshness (s)
MAX_BAR_AGE = 40 * 60             # Yahoo bars are ~10 min delayed; older than this = not trading now
MAX_SPREAD_PCT = 0.5
CACHE_SECONDS = 290
_cache: dict = {"t": 0.0, "val": None}


def _ny(ts=None):
    from zoneinfo import ZoneInfo
    return (dt.datetime.now(dt.timezone.utc) if ts is None else ts).astimezone(ZoneInfo("America/New_York"))


def etf_moves(broker, now=None) -> tuple[dict, list]:
    """Live ETFs: fresh bid/ask midpoint vs the last regular-hours trade (the 16:00 close). Quotes older than
    10 min or wider than the spread cap are left out. VGK only from 03:00 ET. Returns (changes %, left out)."""
    out, skipped = {}, []
    t = _ny(now)
    hm = t.hour * 60 + t.minute
    syms = ETFS + (EUROPE if EUROPE_FROM_HM <= hm < 16 * 60 else [])
    try:
        broker.quiet_stale = True                     # (r89) stale inputs are left out here, not warned about
        broker.quotes(syms)
    except Exception as e:
        return {}, [f"ETFs ({str(e)[:40]})"]
    finally:
        try:
            broker.quiet_stale = False
        except Exception:
            pass
    info = getattr(broker, "quote_info", {}) or {}
    for s in syms:
        qi = info.get(s) or {}
        ref, bid, ask, age = qi.get("reg_last"), qi.get("bid"), qi.get("ask"), qi.get("age_seconds")
        px = (bid + ask) / 2 if bid and ask else qi.get("price")
        if not ref or not px:
            skipped.append(f"{s} (no price)")
        elif age is not None and age > MAX_ETF_AGE:
            skipped.append(f"{s} (quote {age / 60:.0f} min old)")
        elif not (bid and ask):
            skipped.append(f"{s} (no bid/ask)")
        elif (ask - bid) / px * 100 > SPREAD_CAP.get(s, MAX_SPREAD_PCT):
            skipped.append(f"{s} (spread {(ask - bid) / px * 100:.1f}%)")
        else:
            out[s] = (px / ref - 1) * 100
    return out, skipped


def yahoo_moves(now=None, loader=None) -> tuple[dict, list]:
    """Futures vs their 16:00 ET price; Asia, USD/JPY and gold vs their 16:00 ET price too (Asia: own day
    change while it trades). Returns (changes %, left out)."""
    now = _ny(now)
    out, skipped = {}, []
    try:
        if loader is None:
            import yfinance as yf
            from .universe import quiet
            with quiet():
                df = yf.download(list(YAHOO.values()), period="5d", interval="5m", progress=False,
                                 group_by="ticker", auto_adjust=False, threads=True)
            loader = lambda sym: df[sym]["Close"].dropna() if sym in df.columns.get_level_values(0) else None
    except Exception as e:
        return {}, [f"futures/Asia/FX ({str(e)[:40]})"]
    ref_t = now.replace(hour=16, minute=0, second=0, microsecond=0)
    if now < ref_t:
        ref_t -= dt.timedelta(days=1)
    while ref_t.weekday() >= 5:                       # weekend: the last weekday 16:00
        ref_t -= dt.timedelta(days=1)
    for name, sym in YAHOO.items():
        try:
            c = loader(sym)
        except Exception:
            c = None
        if c is None or len(c) == 0:
            skipped.append(f"{name} (no data)")
            continue
        last_t = c.index[-1].to_pydatetime()
        if (now - last_t).total_seconds() > MAX_BAR_AGE:
            skipped.append(f"{name} (not trading now)")
            continue
        last = float(c.iloc[-1])
        if name in ("NIKKEI", "HANGSENG"):
            day = c[[t.date() == last_t.date() for t in c.index]]
            prev = c[[t.date() < last_t.date() for t in c.index]]
            if len(prev) == 0:
                skipped.append(f"{name} (no previous close)")
                continue
            out[name] = (last / float(prev.iloc[-1]) - 1) * 100
            continue
        before = c[[t.to_pydatetime() <= ref_t for t in c.index]]
        if len(before) == 0:
            skipped.append(f"{name} (no 16:00 price)")
            continue
        out[name] = (last / float(before.iloc[-1]) - 1) * 100
    return out, skipped


def score(ch: dict) -> tuple[float | None, dict]:
    votes = {}
    for k, th in VOTE.items():
        if k in ch:
            votes[k] = 1 if ch[k] > th else -1 if ch[k] < -th else 0
    if "GLD" in ch:
        votes["GLD"] = -1 if ch["GLD"] > GOLD_FEAR_PCT else 0
    if "VIXY" in ch:
        votes["VIXY"] = -1 if ch["VIXY"] > VIXY_PCT else 1 if ch["VIXY"] < -VIXY_PCT else 0
    if "TLT" in ch:
        votes["TLT"] = -1 if (ch["TLT"] > TLT_SAFETY_PCT or ch["TLT"] < -TLT_SPIKE_PCT) else 0
    if len(votes) < MIN_PRICED:
        return None, votes
    active = [v for v in votes.values() if v]
    return (round(sum(active) / len(active), 2) if active else 0.0), votes


def _avg(votes: dict, keys) -> float | None:
    v = [votes[k] for k in keys if k in votes]
    if not v:
        return None
    a = [x for x in v if x]
    return round(sum(a) / len(a), 2) if a else 0.0


def reading(broker, btc: float | None = None, now=None, loader=None, use_cache: bool = True) -> dict:
    """The overnight reading: {score, votes, ch, left_out, at}. Cached ~5 min (one Yahoo download)."""
    if use_cache and _cache["val"] and time.time() - _cache["t"] < CACHE_SECONDS:
        return _cache["val"]
    ch, skipped = etf_moves(broker, now)
    y, s2 = yahoo_moves(now, loader)
    ch.update(y)
    skipped += s2
    if btc is not None:
        ch["BTC"] = btc
    sc, votes = score(ch)
    live_sc = _avg(votes, [k for k in votes if k in LIVE or k == "BTC"])
    fut_sc = _avg(votes, FUTURES_XCHECK)
    val = {"score": sc, "votes": votes, "ch": {k: round(v, 3) for k, v in ch.items()}, "left_out": skipped,
           "live_score": live_sc, "futures_score": fut_sc,
           "n_live": sum(1 for k in votes if k in LIVE), "n_total": len(votes),
           "agree": (None if live_sc is None or fut_sc is None or live_sc == 0 or fut_sc == 0
                     else (live_sc > 0) == (fut_sc > 0)),
           "at": time.time()}
    _cache.update({"t": time.time(), "val": val})
    return val


def describe(r: dict) -> str:
    ch = r.get("ch") or {}
    order = ["SPY", "QQQ", "IWM", "VIXY", "GLD", "TLT", "EWJ", "EWY", "FXI", "VGK", "ES", "NQ", "RTY", "NIKKEI",
             "HANGSENG", "USDJPY", "GOLD", "BTC"]
    return ", ".join(f"{k} {ch[k]:+.2f}%" for k in order if k in ch)


def report(r: dict) -> list[str]:
    sc, votes, ch = r.get("score"), r.get("votes") or {}, r.get("ch") or {}
    mark = {1: "risk-on ", -1: "risk-off", 0: "neutral "}
    lines = ["Overnight direction (r88): moves since the 16:00 close", "",
             f"{'Input':<10} {'Move':>8}  Vote"]
    for k in ["SPY", "QQQ", "IWM", "VIXY", "GLD", "TLT", "EWJ", "EWY", "FXI", "VGK", "ES", "NQ", "RTY", "NIKKEI",
              "HANGSENG", "USDJPY", "GOLD", "BTC"]:
        if k in ch:
            src = "live" if k in LIVE else "24/7" if k == "BTC" else "Yahoo"
            vote = mark[votes[k]] if k in votes else "recorded"
            lines.append(f"{k:<10} {ch[k]:>+7.2f}%  {vote}  ({src})")
    if r.get("left_out"):
        lines.append(f"Left out: {', '.join(r['left_out'])}")
    on = sum(v > 0 for v in votes.values())
    off = sum(v < 0 for v in votes.values())
    lines.append("")
    lines.append(f"Overnight score: {sc:+.2f}  ({on} risk-on, {off} risk-off, {len(votes) - on - off} neutral)"
                 if sc is not None else f"Overnight score: unknown (only {len(votes)} inputs priced; {MIN_PRICED} needed)")
    ls_, fs_ = r.get("live_score"), r.get("futures_score")
    if ls_ is not None or fs_ is not None:
        ag = {True: "AGREE", False: "DISAGREE", None: "no clear call from one side"}[r.get("agree")]
        lines.append(f"Cross-check: live ETFs {ls_ if ls_ is None else format(ls_, '+.2f')} "
                     f"({r.get('n_live', 0)} live of {r.get('n_total', 0)} inputs) vs Yahoo futures "
                     f"{fs_ if fs_ is None else format(fs_, '+.2f')} -> {ag}")
    lines.append("Live = Robinhood bid/ask midpoints (<= 10 min old, spread <= 0.5%, VIXY <= 1.2%); Yahoo ~10 min delayed;"
                 " GOLD (Yahoo) is recorded only (GLD votes).")
    return lines
