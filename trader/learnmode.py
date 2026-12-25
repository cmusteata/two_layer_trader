"""Learning mode: trade like a beginner and learn from every position.

- One stock per run: from your Robinhood lists, one share must fit the buying power; the stock with
  the best context score is picked.
- Buy ONE share when price sits at a support (VWAP, POC, HVN, yesterday's value) in a bullish
  context, or after 60 minutes anyway (an "exploration" entry: no trade = nothing to learn).
- No stop, no adding. Every 30 minutes the context is recorded (no action).
- Momentum trading: buy a pullback in a stock with momentum (9-EMA over a rising 20-EMA, above a
  rising VWAP); hold while momentum lasts; sell when it's gone (2 closes below the 20-EMA with the
  trend lost), when it stalls in profit (no new high for 60 min), or when there's no follow-through
  within 90 min. After an exit, that stock is left alone for 6 hours: look for momentum elsewhere.
- Learning: each closed trade nudges the weight of every context feature up or down depending on
  whether it helped (simple online learning); picks and entries use these weights.
- Growth: 5+ closed trades with net profit -> 2 stocks; every further 5 profitable trades -> +1 (max 5).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import tempfile
import time
import uuid

from .brokers import AccountUnknown, Position
from .common import DATA, close_clock, close_hm, current_session, log, now, read_json, record, round_px, scale_limits, write_json
from . import money as MN
from . import playbook as PB
from . import gapdown as GD
from . import selloff as SO
from . import setups as SU
from .robinhood import names_ref, refused_for_ref

STATE_FILE = DATA / "learn_state.json"
NAMED_REF = "Robinhood's error named it"      # (r164, RULES.md O8) why an order goes out without the ref_id
TRADES_FILE = DATA / "learn_trades.jsonl"
WEIGHTS_FILE = DATA / "learn_weights.json"
FEATURES = ["above_y_poc", "above_vwap", "vwap_above_y_vwap", "pre_poc_above_y_poc", "above_sma20",
            "sma20_above_sma50", "sma50_above_sma150", "above_sma200", "near_support", "room_to_hvn_above",
            "inside_lvn", "momentum_on", "pullback_to_trend", "volume_rising", "near_vwap", "upper_range"]
# near_vwap / upper_range (r62) start at 0: the trader learns their weight from its own results
DEFAULT_WEIGHTS = {f: 1.0 for f in FEATURES} | {"inside_lvn": -0.5, "momentum_on": 2.0, "pullback_to_trend": 1.5,
                                                "near_vwap": 0.0, "upper_range": 0.0}
EXPLORE_AFTER_MIN = 60
ASSESS_EVERY_MIN = 30
REENTRY_COOLDOWN_MIN = 360        # momentum gone in that stock: look elsewhere for the rest of the day
STALL_MIN = 60                    # in profit but no new high for 60 min: momentum stalled -> take profit
NO_FOLLOW_THROUGH_MIN = 90        # no follow-through within 90 min of entry: free the slot
BREAKEVEN_MIN_PCT = 0.5           # up >= max(0.5%, 1/4 daily range): stop moves to entry +0.1% (r60)
BATCH_LOOKBACK_HOURS = 30         # scan bars: enough for momentum (150 bars) and the liquidity hour
PROTECT_MIN_BEST_USD = 2.0        # day's best total (realized + open) at least this ...
PROTECT_GIVEBACK = 0.5            # ... and half of it given back: no new buys for the rest of the day
WINDOW_MIN_TRADES = 20            # a time window with >= 20 trades and a net loss ...
WINDOW_LOSING_MAX = 3             # ... allows new buys only while fewer than 3 positions are open
FAILED_BUY_BACKOFF_MIN = 60       # a rejected buy: leave that stock alone for an hour
UNSURE_HOLD_S = 90                # (r162, O6) an order without an answer: no other setup buy for at most this long ...
UNSURE_ABSENT_S = 20              # ... or until it was not listed at two readings this far apart
WATCH_FIRST_S, WATCH_AGAIN_S = 10, 20       # (r166, O2) an answered buy without shares: when the order list is asked
LATE_FRESH_S = 30                 # (r166, O3) shares of an order still arriving are taken over this long after the sale of the first part
LATE_LOOK_S = 15 * 60             # after that an order given up is looked for this much longer, to cancel it
CANCEL_AGAIN_S = 15               # (r164, O5, O7) a cancel not confirmed yet is asked again this often
ORDERS_KEPT_S = 7 * 86400         # (r164, O8) the trader's own orders are remembered this long
UNSURE_GIVE_UP_S = 120           # given up (and replaced) only if still not listed this long after the error: it may arrive late
VWAP_MAX_ATR = 2.0                # (a) a pullback counts only within 2 five-minute ATRs of VWAP (r62)
REENTRY_VWAP_ATR = 1.0            # (d) inside the 6 h after an exit: re-entry only within 1 ATR of VWAP
UPPER_RANGE = 0.9                 # top 10% of the session's range
SPREAD_MAX = {"regular": 0.0025, "extended": 0.005}        # (e) quoted spread cap for buys
SPREAD_EXIT_MAX = {"regular": 0.005, "extended": 0.01}     # discretionary sells wait while wider ...
SPREAD_EXIT_WAIT_MIN = 30                                  # ... at most 30 min; stops never wait
SELL_BUFFER_REG = 0.003    # (r132) regular-hours sell limit 0.3% under min(bid, price): still fills at the best bid,
                           # but a stale cached bid can no longer leave it above the market (MARA 11-24 15:55)
SELL_WAIT_NEAR_CLOSE = 60  # (r132) 15:54-16:00 ET: an unfilled regular sell is re-priced after 60 s, not 5 min
# (r67) exits follow the market's direction (SPY). Starting values from the 11-06..11-10 exit search:
# rally days paid for holding 45-120 min with a trail, the down day for getting out within minutes.
REGIME_EXITS = {"up": {"stop_pct": 1.0, "trail_after_pct": 1.0, "trail_pct": 1.0, "max_min": 120},
                "weak": {"take_pct": 0.3, "stop_pct": 0.25, "max_min": 15}}
SHADOW_SCAN_SECONDS = 300         # shadow entries: every 5 min, every momentum stock (real buys or not)
SHADOW_STEP_SECONDS = 60          # shadow exits scored every minute on live quotes
ON_MAX_SPREAD_PCT = 0.15          # (r92) overnight entries: spread under 0.15% (shadow: >= 0.15% lost -0.15%/trade)
ON_MAX_REL_VOLUME = 1.5           # (r92) ... no volume spike (>= 1.5x: -0.25%/trade, 7% won)
ON_MAX_VWAP_ATR = 1.5             # (r92) ... within 1.5 ATR of VWAP (stretched: -0.12%/trade)
PM_MAX_SPREAD_PCT = 0.3           # (r93) premarket entries: same filter, spread cap 0.3% (premarket spreads wider)
ON_RISKOFF_SCORE = -0.3           # (r92) overnight score at or below this: risk-off night ...
ON_RISKOFF_MAX_POS = 1            # ... at most 1 position opened overnight at a time (entries lost -0.30%/trade)
LEADER_MIN_DAY_PCT = 1.0          # (A, r66) watch only stocks up >= 1% on the day ...
LEADER_MIN_VS_SPY = 1.0           # ... and >= 1 point more than SPY, with momentum on and volume rising
PACE_MAX_BUYS = 2                 # (B) at most 2 new buys ...
PACE_WINDOW_MIN = 15              # ... per 15 minutes (buys on one market swing are one bet)
BREADTH_MIN = 0.25                # (C) fewer than 25% of active stocks up on the day: a weak market ...
BREADTH_MAX_POSITIONS = 3         # ... allows at most 3 open positions
BREADTH_EVERY_SECONDS = 300
LOCK_START_PCT = 1.0              # (E) up >= 1%: the stop follows at half the gain
LOCK_SHARE = 0.5
SPREAD_ATR_MAX = 0.5              # (r64) buy only if the spread is <= half the 5-minute ATR (normal move)
GROUPS = ("regular", "extended")  # (r64) separate signal weights for regular and extended hours
CASH_LOG_MIN = 30                 # a cash shortfall is logged once per stock per 30 min (r63)
MAX_PICKS = 5                     # candidates watched at once for their pullback (management.learn_max_picks)
PICK_RESCAN_SECONDS = 60          # when no new candidate qualifies, scan again after a minute (not every loop)
WINDOWS = [("overnight", 0, 4 * 60), ("premarket", 4 * 60, 9 * 60 + 30), ("open", 9 * 60 + 30, 10 * 60),
           ("morning", 10 * 60, 11 * 60 + 30), ("midday", 11 * 60 + 30, 13 * 60 + 30),
           ("afternoon", 13 * 60 + 30, 16 * 60), ("afterhours", 16 * 60, 20 * 60), ("overnight", 20 * 60, 24 * 60)]


# ---------------------------------------------------------------- context
def profile(bars, bins: int = 40) -> dict:
    """Volume profile of bars: POC, value range, HVNs and LVNs (local peaks / valleys)."""
    if not bars:
        return {}
    lo, hi = min(b[2] for b in bars), max(b[1] for b in bars)
    if hi <= lo:
        return {"poc": bars[-1][3], "low": lo, "high": hi, "hvn": [], "lvn": []}
    step = (hi - lo) / bins
    vol = [0.0] * bins
    for b in bars:
        price = (b[1] + b[2] + b[3]) / 3
        vol[min(bins - 1, int((price - lo) / step))] += b[4]
    mid = lambda k: lo + (k + 0.5) * step
    poc = mid(max(range(bins), key=lambda k: vol[k]))
    avg = sum(vol) / bins or 1
    hvn = [mid(k) for k in range(1, bins - 1) if vol[k] > vol[k - 1] and vol[k] >= vol[k + 1] and vol[k] > 1.2 * avg]
    lvn = [mid(k) for k in range(1, bins - 1) if vol[k] < vol[k - 1] and vol[k] <= vol[k + 1] and vol[k] < 0.5 * avg]
    return {"poc": poc, "low": lo, "high": hi, "hvn": hvn, "lvn": lvn, "step": step}


def vwap(bars) -> float | None:
    v = sum(b[4] for b in bars)
    return sum((b[1] + b[2] + b[3]) / 3 * b[4] for b in bars) / v if v else None


def sma(closes, n) -> float | None:
    return sum(closes[-n:]) / n if len(closes) >= n else None


def context(intraday: list, daily: list, px: float | None = None) -> dict:
    """Where price stands. intraday: 5-min bars (with 'YYYY-MM-DD pre'/'post' session keys);
    daily: daily (o, h, l, c, v) bars, ~1 year."""
    if not intraday:
        return {}
    px = px or intraday[-1][3]
    reg_days = sorted({b[5] for b in intraday if " " not in str(b[5])})
    today = str(intraday[-1][5]).split(" ")[0]
    y_day = next((d for d in reversed(reg_days) if d < today), None)
    y_bars = [b for b in intraday if b[5] == y_day]
    on_bars = [b for b in intraday if b[5] == f"{y_day} post"] if y_day else []
    pre_bars = [b for b in intraday if b[5] == f"{today} pre"]
    on_bars = on_bars + pre_bars                                    # evening + early-morning trading
    t_bars = [b for b in intraday if b[5] == today]
    yp, onp, prp = profile(y_bars), profile(on_bars), profile(pre_bars)
    multi = profile([b for b in intraday if " " not in str(b[5])][-78 * 5:])
    vw_t, vw_y = vwap(t_bars) or vwap(pre_bars), vwap(y_bars)
    closes = [d[3] for d in daily]
    s20, s50, s150, s200 = (sma(closes, n) for n in (20, 50, 150, 200))
    rng_d = sum((d[1] - d[2]) / d[3] for d in daily[-10:] if d[3]) / max(1, len(daily[-10:])) if daily else 0.03
    supports = [x for x in (yp.get("poc"), vw_t, prp.get("poc"), onp.get("poc"), yp.get("high")) if x and x <= px]
    supports += [h for h in multi.get("hvn", []) if h <= px]
    near = max(supports) if supports else None
    dist = (px - near) / px if near else None
    hvn_above = [h for h in multi.get("hvn", []) if h > px * 1.002]
    overhead = [x for x in (yp.get("high"), onp.get("high"), prp.get("high"), s20, s50, s150, s200) if x and x > px * 1.002]
    resistance = min(overhead + hvn_above) if (overhead or hvn_above) else None
    in_lvn = any(abs(px - l) <= (multi.get("step") or 0) for l in multi.get("lvn", []))
    f = {
        "above_y_poc": px > yp["poc"] if yp else None,
        "above_vwap": px > vw_t if vw_t else None,
        "vwap_above_y_vwap": vw_t > vw_y if vw_t and vw_y else None,
        "pre_poc_above_y_poc": prp["poc"] > yp["poc"] if prp and yp else None,
        "above_sma20": px > s20 if s20 else None,
        "sma20_above_sma50": s20 > s50 if s20 and s50 else None,
        "sma50_above_sma150": s50 > s150 if s50 and s150 else None,
        "above_sma200": px > s200 if s200 else None,
        "near_support": dist is not None and dist <= 0.25 * rng_d,
        "room_to_hvn_above": (not hvn_above) or (min(hvn_above) - px) / px >= 0.3 * rng_d,
        "inside_lvn": in_lvn,
    }
    r = lambda x: round(x, 4) if isinstance(x, float) else x
    levels = {"price": r(px), "y_high": r(yp.get("high")), "y_low": r(yp.get("low")), "y_poc": r(yp.get("poc")),
              "y_vwap": r(vw_y), "on_high": r(onp.get("high")), "on_low": r(onp.get("low")),
              "on_poc": r(onp.get("poc")), "pre_high": r(prp.get("high")), "pre_low": r(prp.get("low")),
              "pre_poc": r(prp.get("poc")), "vwap": r(vw_t), "sma20": r(s20), "sma50": r(s50),
              "sma150": r(s150), "sma200": r(s200), "support": r(near), "resistance": r(resistance),
              "daily_range": r(rng_d),
              "hvn": [r(x) for x in multi.get("hvn", [])][:6], "lvn": [r(x) for x in multi.get("lvn", [])][:6]}
    m = momentum(intraday)
    f.update({"momentum_on": m.get("on"), "pullback_to_trend": m.get("pullback"),
              "volume_rising": (m["rel_volume"] >= 1.0) if m.get("rel_volume") is not None else None,
              "near_vwap": (m["vwap_atr"] <= VWAP_MAX_ATR) if m.get("vwap_atr") is not None else None,
              "upper_range": (m["range_pos"] >= UPPER_RANGE) if m.get("range_pos") is not None else None})
    return {"features": f, "levels": levels, "momentum": {k: (round(v, 4) if isinstance(v, float) else v)
                                                         for k, v in m.items()}}


def _bar_times(bars):
    """Approximate New York start time of each 5-min bar from its session key and position."""
    import datetime as dt
    out, count = [], {}
    for b in bars:
        key = str(b[5])
        day, _, sess = key.partition(" ")
        k = count.get(key, 0)
        count[key] = k + 1
        start = {"pre": (4, 0), "post": (16, 0)}.get(sess, (9, 30))
        try:
            base = dt.datetime.fromisoformat(day).replace(hour=start[0], minute=start[1])
        except ValueError:
            base = None
        out.append(base + dt.timedelta(minutes=5 * k) if base else None)
    return out


def context_at(intraday: list, daily: list, when, px: float) -> dict:
    """The context as it was at time `when` (New York time): bars after it are left out."""
    import datetime as dt
    times = _bar_times(intraday)
    cut = [b for b, t in zip(intraday, times) if t is not None and t + dt.timedelta(minutes=5) <= when]
    if len(cut) < 20:
        return {}
    later_days = {str(b[5]) for b, t in zip(intraday, times) if t is not None and " " not in str(b[5])
                  and t.date() >= when.date()}
    d_cut = daily[:-len(later_days)] if later_days and len(daily) > len(later_days) else daily
    return context(cut, d_cut, px)


def _ema(vals, n):
    if not vals:
        return None
    k, e = 2 / (n + 1), vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e


def momentum(bars) -> dict:
    """Momentum on 5-minute bars: 9/20 EMA trend, VWAP and its slope, volatility (ATR), and how many
    of the latest closes are below the 20-EMA."""
    b = [x for x in bars if x[4] is not None][-150:]
    if len(b) < 30:
        return {}
    closes = [x[3] for x in b]
    e9, e20 = _ema(closes, 9), _ema(closes, 20)
    e20_prev = _ema(closes[:-6], 20)
    key = b[-1][5]
    sess = [x for x in b if x[5] == key] or b[-30:]
    vw_now = vwap(sess)
    vw_prev = vwap(sess[:-6]) if len(sess) > 8 else vw_now
    trs = [max(b[k][1] - b[k][2], abs(b[k][1] - b[k - 1][3]), abs(b[k][2] - b[k - 1][3])) for k in range(len(b) - 14, len(b))]
    atr = sum(trs) / len(trs)
    below = 0
    for c_ in reversed(closes):
        e20_c = e20                                      # approximate: current 20-EMA as the trend line
        if c_ < e20_c:
            below += 1
        else:
            break
    px = closes[-1]
    recent_high = max(x[1] for x in b[-12:])
    vol_now = sum(x[4] for x in b[-12:]) / 12
    vol_base = sum(x[4] for x in b[-60:-12]) / max(1, len(b[-60:-12]))
    on = bool(e9 > e20 and e20 > (e20_prev or e20) and vw_now and px > vw_now and (vw_prev is None or vw_now >= vw_prev))
    vwap_atr = (px - vw_now) / atr if vw_now and atr else None
    s_hi, s_lo = max(x[1] for x in sess), min(x[2] for x in sess)
    range_pos = (px - s_lo) / (s_hi - s_lo) if s_hi > s_lo else None
    # a real pullback (r62): off the recent high, near the 20-EMA, AND back within 2 ATR of VWAP; entries
    # further above VWAP lost money on 11-06/11-09 (35 trades, -$9.33) while 0-2 ATR made +$9.35 (29)
    pullback = bool(on and px <= recent_high - 0.5 * atr and px >= e20 - 0.5 * atr
                    and vwap_atr is not None and vwap_atr <= VWAP_MAX_ATR)
    return {"on": on, "pullback": pullback, "ema9": e9, "ema20": e20, "vwap": vw_now, "atr": atr,
            "closes_below_ema20": below, "recent_high": recent_high, "close": px,
            "vwap_atr": vwap_atr, "range_pos": range_pos,
            "rel_volume": (vol_now / vol_base) if vol_base else None}


# (e) r62: orders are $5-$400, so volume is never the limit; a sanity floor of $2k per 5 min (10x an
# order) in every session. What protects the fills is the quoted-spread cap (SPREAD_MAX) and trades in
# 9 of the last 12 bars.
MIN_5M_DOLLAR_VOLUME = {"regular": 2_000, "premarket": 2_000, "afterhours": 2_000, "overnight": 2_000}


def liquidity_ok(bars, session: str | None, cfg: dict | None = None) -> tuple[bool, str]:
    """Enough trading right now? Over the last hour of the CURRENT session's 5-minute bars: average
    dollars traded per bar above the session's minimum, and trades in at least 9 of 12 bars."""
    mins = {**MIN_5M_DOLLAR_VOLUME, **((cfg or {}).get("management") or {}).get("min_5m_dollar_volume", {})}
    need = mins.get(session or "regular", mins["regular"])
    if not bars:
        return False, "no bars"
    key = bars[-1][5]
    recent = [b for b in bars if b[5] == key][-12:]
    # the open: 2 bars are enough in the regular session (huge volume; waiting for 6 bars meant no
    # entries before 10:00); other sessions need half an hour of bars
    if len(recent) < (2 if (session or "regular") == "regular" else 6):
        return False, f"only {len(recent)} bars in this session so far"
    active = sum(1 for b in recent if b[4] > 0)
    dollars = sum(b[3] * b[4] for b in recent) / len(recent)
    if active < min(9, len(recent) - 1):
        return False, f"trades in only {active} of the last {len(recent)} bars"
    if dollars < need:
        return False, f"${dollars:,.0f} per 5 min (needs ${need:,.0f} in {session or 'regular'})"
    return True, f"${dollars:,.0f} per 5 min"


def score(features: dict, weights: dict) -> float:
    s = 0.0
    for k, v in features.items():
        if v is None:
            continue
        s += weights.get(k, 0.0) * (1 if v else -1)
    return s


def bullish(features: dict) -> int:
    keys = ["above_y_poc", "above_vwap", "vwap_above_y_vwap", "pre_poc_above_y_poc", "sma20_above_sma50"]
    return sum(1 if features.get(k) else -1 for k in keys if features.get(k) is not None)


# ---------------------------------------------------------------- learning
def group_of_time(when) -> str:
    """'regular' for 9:30-16:00 New York time, else 'extended' (premarket, after hours, overnight)."""
    return "regular" if window_of(when) in ("open", "morning", "midday", "afternoon") else "extended"


def trade_group(t: dict) -> str:
    o = opened_at(t)
    return group_of_time(o) if o else "regular"


def _weights_data(persist: bool = False) -> dict:
    """The weights file, split into regular/extended groups. A file from before r64 (one set for all
    hours) is rebuilt from the trade history by entry time, so thin-hours trades stop teaching the
    regular-hours weights."""
    d = read_json(WEIGHTS_FILE) or {}
    if d and "groups" not in d:
        d = {"groups": {g: replay_weights(trades(), g) for g in GROUPS}, "updates": d.get("updates", 0),
             "updated": now().isoformat(), "migrated": "r64: one set split into regular/extended by entry time"}
        if persist:                    # only the trading process saves it; status/show/why never write
            write_json(WEIGHTS_FILE, d)
            log("weights_split", note="signal weights rebuilt from the trade history: regular and extended hours "
                                      "now learn separately")
    return d


def weights(group: str = "regular") -> dict:
    return {**DEFAULT_WEIGHTS, **((_weights_data().get("groups") or {}).get(group) or {})}


def all_weights() -> dict:
    return {g: weights(g) for g in GROUPS}


def _update(w: dict, trade: dict) -> dict:
    """One learning step (pure): used live and to replay the weights' history for `show`."""
    w = dict(w)
    ret = trade.get("return_pct", 0.0)
    lr = 0.25 if trade.get("approx_context") else 0.5
    for k, v in (trade.get("entry_context", {}).get("features") or {}).items():
        if v is None or k not in w:
            continue
        w[k] = max(-3.0, min(3.0, w[k] + lr * (1 if v else -1) * math.tanh(ret / 2.0)))
    return w


def learn_from(trade: dict) -> dict:
    """After a closed trade: features present at entry gain weight if the trade made money, lose
    weight if it lost (scaled by the % result). Small steps, never more than +-3."""
    g = trade_group(trade)
    raw = read_json(WEIGHTS_FILE) or {}
    if raw and "groups" not in raw:               # first close after the upgrade: the rebuild includes it
        return weights(g)
    w = _update(weights(g), trade)
    d = _weights_data(persist=True)
    d.setdefault("groups", {})[g] = w
    d["updates"], d["updated"] = d.get("updates", 0) + 1, now().isoformat()
    write_json(WEIGHTS_FILE, d)
    return w


def trades() -> list:
    if not TRADES_FILE.exists():
        return []
    out = []
    for line in TRADES_FILE.read_text(errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


ROOM_WAIT_SECONDS = 20       # (r108) after selling to make room: wait for the cash before the next setup buy
# (r114) crash breakers for setup buys (data/research/review/pf_guard.out: never hit in 2 years of both setups, so they
# cost nothing on history; every guard tight enough to fire there only blocked profitable buys). Stops keep working.
GUARD_DAY_PCT = 7.0          # no new setup buys for the rest of the day once the account is 7% under the day's start
GUARD_CONFIRM_S = 60         # (r149) a breach counts only if a reading >= 60 s later still shows it
ADOPT_AFTER_SELL_S = 600     # (r149) a stock the trader sold is not adopted from the account list for 10 min
GUARD_PEAK_PCT = 15.0        # no new setup buys once 15% under the peak, until `python -m trader resume`
ROOM_NO_REBUY_MIN = 30        # a stock sold to make room is not bought back in the same signal


def shares_per_position() -> tuple[int, str]:
    """1 share until a track record exists. Then: 20+ closed trades with net profit and at least
    half of them closed in profit -> 2 shares; 40+ -> 3; 60+ -> 4; 80+ -> 5 (max)."""
    closed = [t for t in trades() if t.get("status") == "closed" and t.get("exit")]
    n = len(closed)
    net = sum(t.get("pnl", 0) for t in closed)
    wins = sum(1 for t in closed if t.get("pnl", 0) > 0)
    from . import learnshadow as _LS
    ok_sh, why_sh = _LS.live_rule_ok()
    if not ok_sh:                                  # (r67) real trades stay at 1 share until shadow proves it
        return 1, f"{n} closed, net ${net:+.2f}: 1 share until shadow trades show a positive average ({why_sh})"
    if n < 20 or net <= 0 or wins < n / 2:
        return 1, f"{n} closed, net ${net:+.2f}, {wins} in profit: 1 share (needs 20+ closed, net profit, half in profit)"
    k = min(5, 1 + n // 20)
    return k, f"{n} closed, net ${net:+.2f}, {wins} in profit: {k} shares per new position"


def allowed_stocks(cfg: dict | None = None) -> int:
    """How many stocks at once: management.learn_max_stocks (default 15; buying power is the
    natural limit at one share each)."""
    if cfg is not None:
        return int((cfg.get("management") or {}).get("learn_max_stocks", 15))
    closed = [t for t in trades() if t.get("status") == "closed"]
    net = sum(t.get("pnl", 0) for t in closed)
    if len(closed) < 5 or net <= 0:
        return 1
    wins = sum(1 for t in closed if t.get("pnl", 0) > 0)
    return min(5, 1 + wins // 5 + 1)


def regime_exit(entry: float, px: float, high: float, held_min: float, regime: str,
                params: dict | None = None) -> str | None:
    """(r67) The exit for the current market direction. Market up: stop -1%; once up 1%, the stop trails 1%
    under the high; at most 120 min. Market weak: +0.3% take profit, -0.25% stop, at most 15 min.
    Returns the reason to sell, or None. Shared by real trades and shadow trades."""
    P = (params or REGIME_EXITS).get(regime) or (params or REGIME_EXITS)["weak"]
    ret, hi = (px / entry - 1) * 100, (high / entry - 1) * 100
    if regime == "up":
        stop = -P["stop_pct"]
        if hi >= P["trail_after_pct"]:
            stop = max(stop, ((high * (1 - P["trail_pct"] / 100)) / entry - 1) * 100)
        if ret <= stop:
            return (f"trailing stop {stop:+.2f}% hit (market up; high was {hi:+.2f}%)" if stop > 0 else
                    f"stop {stop:+.2f}% hit (market up)")
        if held_min >= P["max_min"]:
            return f"time limit {P['max_min']} min (market up), {ret:+.2f}%"
        return None
    if ret >= P["take_pct"]:
        return f"take profit {ret:+.2f}% (market weak: quick gains)"
    if ret <= -P["stop_pct"]:
        return f"stop {ret:+.2f}% (market weak: cut fast)"
    if held_min >= P["max_min"]:
        return f"time limit {P['max_min']} min (market weak), {ret:+.2f}%"
    return None


def overnight_entry_block(spread_frac, m: dict, max_spread: float = ON_MAX_SPREAD_PCT) -> str | None:
    """(r92) Why an overnight entry is skipped, or None: calm, cheap and near VWAP only (shadow 11-10/11-11:
    the three together held 60 min made +0.18%/+0.30% per trade, all overnight entries -0.05%)."""
    if spread_frac is not None and spread_frac * 100 >= max_spread:
        return f"spread {spread_frac * 100:.2f}%"
    rv = m.get("rel_volume")
    if rv is not None and rv >= ON_MAX_REL_VOLUME:
        return f"volume spike {rv:.1f}x"
    va = m.get("vwap_atr")
    if va is not None and va >= ON_MAX_VWAP_ATR:
        return f"{va:.1f} ATR above VWAP"
    return None


def window_of(when) -> str:
    """Time-of-day window (New York time) of an epoch time."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    t = dt.datetime.fromtimestamp(when, ZoneInfo("America/New_York"))
    hm = t.hour * 60 + t.minute
    return next(n for n, a, b in WINDOWS if a <= hm < b)


def window_record(ts: list | None = None) -> dict:
    """Closed trades by the time window of their ENTRY: {window: {"n", "net", "wins"}}."""
    out: dict = {}
    for t in (ts if ts is not None else trades()):
        o = opened_at(t)
        if not t.get("exit") or not o or t.get("kind") == "adopted":
            continue
        r = out.setdefault(window_of(o), {"n": 0, "net": 0.0, "wins": 0})
        r["n"] += 1
        r["net"] = round(r["net"] + float(t.get("pnl") or 0), 2)
        r["wins"] += (t.get("pnl") or 0) > 0.005
    return out


# ---------------------------------------------------------------- the trader
def _et_now():
    import datetime as dt
    from zoneinfo import ZoneInfo
    return dt.datetime.now(ZoneInfo("America/New_York"))


def friday_rule(at=None, playbook: bool = False) -> str | None:
    """Fridays: nothing is held over the weekend. Classic: 'no_buys' from 2:30 pm, 'flatten' from 3:50 pm.
    Playbook (r68, keeps trading): no buys 3:30-3:50 pm, flatten 3:50-4:00 pm; after hours trade again, no buys
    from 7:30 pm, flatten from 7:45 pm (no overnight session on Friday night).
    (r102) Applies to the last trading day before any break (weekend or exchange holiday, e.g. the Wednesday
    before Thanksgiving); times follow the close (3 hours earlier on a 13:00 early-close day)."""
    import datetime as dt
    from .common import close_clock, trading_day
    t = at or _et_now()
    if not trading_day(t.date()) or trading_day(t.date() + dt.timedelta(days=1)):
        return None
    hm = close_clock(t)
    if not playbook:
        if hm >= 15 * 60 + 50:
            return "flatten"
        if hm >= 14 * 60 + 30:
            return "no_buys"
        return None
    if 15 * 60 + 50 <= hm < 16 * 60 or hm >= 19 * 60 + 45:
        return "flatten"
    if 15 * 60 + 30 <= hm < 15 * 60 + 50 or hm >= 19 * 60 + 30:
        return "no_buys"
    return None


def GUARD_FILE():
    return STATE_FILE.parent / "guard.json"


# ---- (r164, RULES.md O9) the state file and its copy
def STATE_COPY():
    return STATE_FILE.with_name(STATE_FILE.stem + ".copy.json")


def _read_state(f) -> dict | bool | None:
    """The saved state; None = no such file; False = there, but not readable."""
    for attempt in range(5):
        try:
            d = json.loads(f.read_bytes())
            return d if isinstance(d, dict) and isinstance(d.get("positions"), dict) else False
        except FileNotFoundError:
            return None
        except ValueError:
            return False
        except OSError:                                # another program holds it for a moment
            time.sleep(0.1 * (attempt + 1))
    return False


def _write_whole(f, text: str, tries: int = 10) -> None:
    """Written next to it, then swapped in: `f` always holds a complete state, the old one or the new one."""
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix="learn_state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        for attempt in range(tries):                   # Windows refuses the swap while another process reads the file
            try:
                os.replace(tmp, f)
                return
            except PermissionError:
                if attempt == tries - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _tell(text: str) -> None:
    """Something the user has to know or do: on the screen, besides the journal event."""
    print(f"\n*** {text} ***\n", flush=True)


def _shares(n) -> str:
    return f"{float(n):g} shares"


def _sale_kind(why) -> str | None:
    """(r164, RULES.md X11) Which exit of a sell-off position a sale belongs to."""
    return {"stop": "stop", "time": "day", "rally": "rally"}.get(str(why).split(":")[0])


def _wait_text(seconds) -> str:
    return "60 s" if seconds == SELL_WAIT_NEAR_CLOSE else f"{seconds // 60} min"


def fill_cost(p: dict, exit_px) -> dict | None:
    """(r114) Real fills vs the quotes decided on and the prices the backtest assumed, in % (positive = cost)."""
    e, ref, bt, xr = p.get("entry"), p.get("ref_px"), p.get("bt_px"), p.get("exit_ref")
    if not e or not ref:
        return None
    out = {"entry_vs_quote_pct": round((e / ref - 1) * 100, 3),
           "entry_vs_backtest_pct": round((e / (bt or ref) - 1) * 100, 3)}
    if exit_px and xr:
        out["exit_vs_quote_pct"] = round((1 - exit_px / xr) * 100, 3)
        out["total_vs_backtest_pct"] = round(out["entry_vs_backtest_pct"] + out["exit_vs_quote_pct"], 3)
    return out


class LearnTrader:
    def __init__(self, cfg, broker, intraday_loader=None, daily_loader=None, clock=time.time, explain=None,
                 et_now=None):
        self.cfg, self.broker, self.clock, self.explain = cfg, broker, clock, explain
        self.et_now = et_now or _et_now
        self.intraday = intraday_loader or _default_intraday
        self._custom_intraday = intraday_loader is not None
        self._batch_cache = None
        self.daily = daily_loader or _default_daily
        self._save_failed, self._aside_later, self._stale = False, set(), False
        self.state = {"positions": {}, "pick": None, "picks": {}}
        self._load_state()
        self._after_restart()
        _weights_data(persist=True)                       # split old weights (pre-r64) before any trade closes
        self._bars_cache: dict = {}

    # ---- (r164, RULES.md O9) the state file
    def _load_state(self) -> None:
        """The state file; unreadable or missing: its copy, and no setup buys for the rest of the day."""
        for f in STATE_FILE.parent.glob("learn_state.*.tmp"):          # left by a trader killed while writing
            try:
                f.unlink()
            except OSError:
                pass
        main, copy_ = _read_state(STATE_FILE), _read_state(STATE_COPY())
        if main:
            # both good: the newer one (the swap of the state file can fail while the copy is written)
            newer = bool(copy_) and main.get("saved") is not None and (copy_.get("saved") or 0) > main["saved"]
            self.state = copy_ if newer else main
            if newer or copy_ is False:
                log("state_copy", effect="the copy was newer than the state file: used" if newer
                    else "the copy was not readable: a normal start, it is written again")
            return
        aside = [f.name for f in STATE_FILE.parent.glob("learn_state*.unreadable-*")]
        if main is None and copy_ is None and not aside:
            return                                     # a fresh start
        today = self.et_now().date().isoformat()
        if main is None and copy_ is None and not any(f".unreadable-{today}" in n_ for n_ in aside):
            return                                     # a fresh start too; set aside today: killed right after that
        if copy_:
            self.state = copy_
        what = "missing" if main is None else "unreadable"
        self.state["no_buys_day"] = today
        self.state.setdefault("tell", []).append(
            f"THE RECORD OF THE POSITIONS (learn_state.json) WAS {what.upper()}: " + (
                "its copy is used, all exits and stops go on" if copy_ else
                "its copy cannot be used either. The exits by day (day 5, rally) of the shares in the account are LOST: they are kept as "
                "manual shares with the 20% stop. Decide yourself when to sell them") + ". No setup buys for the rest of today")
        log("state_unreadable", state=what, copy="good" if copy_ else "missing" if copy_ is None else "unreadable",
            positions=sorted(self.state["positions"]), effect="no setup buys for the rest of the day; exits and stops go on")
        if copy_ is False:
            self._set_aside(STATE_COPY())
        try:                                           # the copy first: killed in between, the day without buys is known
            if STATE_COPY() not in self._aside_later:
                _write_whole(STATE_COPY(), json.dumps(self.state, indent=2, default=str))
        except Exception:
            pass                                       # `_save` below tells the user
        if main is False:
            self._set_aside(STATE_FILE)
        self._save()

    def _set_aside(self, f) -> None:
        """Renamed, never overwritten. Not possible now: `_save` tries again before it writes there."""
        base = f"{f.stem}.unreadable-{self.et_now().strftime('%Y-%m-%d-%H%M%S')}"
        to, n = f.with_name(base + ".json"), 1
        while to.exists():
            n += 1
            to = f.with_name(f"{base}-{n}.json")
        try:
            os.replace(f, to)
            self._aside_later.discard(f)
        except FileNotFoundError:
            self._aside_later.discard(f)
        except OSError:
            self._aside_later.add(f)

    def _save(self) -> bool:
        """State file, then its copy, each written as a whole. True: both are saved. Never raises: exits go on without it."""
        error = None
        try:
            self.state["saved"] = int(self.state.get("saved") or 0) + 1
            text = json.dumps(self.state, indent=2, default=str)
        except Exception as e:
            error = e
        else:
            for f in (STATE_FILE, STATE_COPY()):
                try:
                    if f in self._aside_later:
                        self._set_aside(f)
                        if f in self._aside_later:
                            raise PermissionError(f"{f.name}: unreadable and cannot be set aside")
                    _write_whole(f, text, tries=2 if self._save_failed else 10)
                except Exception as e:
                    error = error or e
        if error is not None and not self._save_failed:
            log("state_not_saved", error=repr(error)[:160], effect="no setup buys until saving works again; sales go on")
            _tell("THE TRADER CANNOT SAVE ITS RECORDS (disk full or file locked?): nothing is bought until it works again, sales go on")
        elif error is None and self._save_failed:
            log("state_saved", effect="saving works again")
        self._save_failed = error is not None
        return error is None

    def _after_restart(self) -> None:
        """(r164, RULES.md O6 to O8) Orders without an answer: looked up again at once; the times count from sending, and both
        readings must be new ones. Also reads the shapes of r162 and r163."""
        def fresh(u, sent):
            for k_ in ("absent", "clear", "looked", "error"):
                u.pop(k_, None)
            u.update({"sent": sent, "since": sent, "from": None, "restart": True})
        for sym, p in self.state["positions"].items():
            try:
                for u in (p.get("unsure"), p.get("seek")):
                    if u:
                        fresh(u, u["sent"])
                pend = p.get("selling")
                if pend:
                    pend.setdefault("sent", pend.get("since") or self.clock())
                    if pend.get("unsure") or not pend.get("order_id"):
                        fresh(pend.setdefault("unsure", {}), pend["sent"])
            except Exception as e:
                self._trouble(sym, e)
        for e_ in self.state.get("late_sales") or []:
            for k_ in ("looked", "absent"):
                e_.pop(k_, None)

    def _trouble(self, sym, e) -> None:
        """One position's trouble stays with that position."""
        at = self.__dict__.setdefault("_trouble_at", {})
        if self.clock() - at.get(sym, -1e18) >= 60:
            at[sym] = self.clock()
            log("order_check_error", ticker=sym, error=repr(e)[:160], effect="tried again; the other positions go on")

    # ---- (r164, RULES.md O8) the trader's own orders
    def _new_order(self, sym, side, qty, limit, noref=False) -> dict:
        """Remembered before it goes out, with its own new number. noref: it is sent without that number, which is then only the
        name of this record."""
        rec = {"ref": str(uuid.uuid4()), "sym": sym, "side": side, "qty": qty, "limit": limit, "sent": self.clock(), "id": None}
        if noref:
            rec["noref"] = True
        self.state["orders"] = [o for o in self.state.get("orders") or [] if rec["sent"] - o["sent"] < ORDERS_KEPT_S] + [rec]
        return rec

    def _forget_order(self, rec) -> None:
        self.state["orders"] = [o for o in self.state.get("orders") or [] if o["ref"] != rec["ref"]]

    def _send(self, rec, session):
        b = self.broker
        if getattr(b, "takes_ref", False):
            r = b.place_order(rec["sym"], rec["side"], rec["qty"], rec["limit"], session,
                              ref_id="" if rec.get("noref") else rec["ref"])
        else:
            r = b.place_order(rec["sym"], rec["side"], rec["qty"], rec["limit"], session)
        if r.ok or r.unknown:
            rec["id"] = r.order_id
        else:
            self._forget_order(rec)                    # refused or not sent
        return r                                       # (its ref_id proves nothing: only the order list does, see _check_ref)

    # orders without the ref_id. p["no_ref"] = why the next sales of this position go without it: a sale never fails because of it
    def _without_ref(self, why) -> str | None:
        b = self.broker
        if not getattr(b, "takes_ref", False) or not b.ref_optional():
            return None
        return why or (None if b.sends_ref() else "the order tool has no field for it")

    def _buy_without_ref(self, ekind) -> str | None:
        """Robinhood refused a buy of today's signal because of the ref_id: the other picks go without it."""
        return self._without_ref(NAMED_REF if (self.state.get("so" if ekind == SO.EKIND else "gd") or {}).get("no_ref")
                                 == self.et_now().date().isoformat() else None)

    def _sale_refused(self, p, at, session) -> None:
        p["sell_refused"] = {"at": at, "session": session or "regular"}
        p.setdefault("no_ref", "a sale was refused")

    def _tell_no_ref(self, sym, side, why) -> None:
        """Before the order is saved and sent: the message is saved with it and shown at the next loop, also after a kill."""
        if not self.state.get("no_ref_told"):          # once in all, however many orders and days
            self.state["no_ref_told"] = self.et_now().date().isoformat()
            self.state.setdefault("tell", []).append(
                f"{side.upper()} ORDER {sym} GOES OUT WITHOUT THE TRADER'S ORDER NUMBER (ref_id): {why}. Such orders are recognized by "
                "stock, side, quantity, limit and time. Place no identical orders within the same minute")

    def _ref_seen(self, kept: bool | None) -> None:
        """What Robinhood's order list shows: does it keep the trader's ref_id? None = this reading does not show it. "Kept" is saved
        once shown; "not kept" wins over it, for good."""
        known = self.state.get("ref_kept")
        if kept and known is None:
            self.state["ref_kept"] = True
            log("ref_id_kept", effect="an order is the trader's only by its number or ref_id")
            self._save()
        elif kept is False and known is not False:
            self.state["ref_kept"] = False
            log("ref_id_not_kept", effect="an order without an answer is also recognized by side, quantity, limit and time")
            _tell("ROBINHOOD DOES NOT KEEP THE TRADER'S ORDER NUMBER (ref_id): an order without an answer is recognized by stock, side, "
                  "quantity, limit and time. Place no identical orders within the same minute")
            self._save()

    def _tell_states(self) -> None:
        """(r164, RULES.md O5) Order states the trader does not know: they count as open, the user is told each name once."""
        told = self.state.get("states_told") or []
        new = [s_ for s_ in getattr(self.broker, "odd_states", None) or [] if s_ not in told]
        if new:
            self.state["states_told"] = told + new
            for s_ in new:
                log("order_state_unknown", state=s_[:60], effect="an order in this state counts as open")
                _tell(f"ROBINHOOD LISTS AN ORDER IN A STATE THE TRADER DOES NOT KNOW: {s_[:60]}. It counts as open: nothing is sent "
                      "again until the order has ended")
            self._save()

    def _status(self, oid, wait_seconds=0.0) -> dict | None:
        """One order by its number, as Robinhood lists it (robinhood.order_status). What the list shows about the ref_id is noted."""
        st = self.broker.order_status(oid, wait_seconds=wait_seconds)
        self._tell_states()
        rec = next((o for o in self.state.get("orders") or [] if oid and o.get("id") == oid), None)
        if st and st.get("listed_ref") and rec and not rec.get("noref") and not rec.get("guess"):
            self._ref_seen(st["listed_ref"] == rec["ref"])
        return st

    def _check_ref(self, session) -> None:
        """(r164, RULES.md O8) Not known yet whether Robinhood keeps the ref_id: the order list is read for the number of an answered
        order. At the end of a loop, and never while buys or sales are under way: a reading can take 30 seconds. Not readable or not
        listed yet: again after 1, 2, 4 ... minutes, at most an hour."""
        if self.state.get("ref_kept") is not None or not getattr(self.broker, "takes_ref", False) or session not in self.cfg["sessions"]:
            return
        rec = next((o for o in reversed(self.state.get("orders") or []) if o.get("id") and not o.get("noref") and not o.get("guess")), None)
        at, wait = getattr(self, "_ref_asked", None) or (-1e18, 30)
        if not rec or self.clock() - at < wait or self.state.get("late_sales") \
                or any(p.get(k_) for p in self.state["positions"].values() for k_ in ("unsure", "seek", "selling", "sale_try")):
            return
        for st in (self.state.get("so") or {}, self.state.get("gd") or {}):
            if st.get("order") and not st.get("done") and st.get("cycle") == cycle_of(self.clock()):
                return                                 # a signal is still being bought
        self._ref_asked = (self.clock(), min(2 * wait, 3600))
        try:
            self._status(rec["id"])
        except Exception as e:
            self._trouble(rec["sym"], e)

    def _find(self, sym, side, qty, limit, sent, ref, number=None) -> dict:
        """Robinhood's order list about one order of the trader (robinhood.find_order). Once its number is known, that finds it, also
        if the number was only recognized the second way (`guess`). number: known to the caller, for an order without a record."""
        known, orders, guess = {}, self.state.get("orders") or [], True
        noref = any(o.get("noref") and o["ref"] == ref for o in orders)      # it carried none: only stock, side, numbers and time show it
        for o in orders:
            if ref and o["ref"] == ref and o.get("id"):
                number, guess = o["id"], bool(o.get("guess"))
        for p_ in self.state["positions"].values():    # orders from before r164 have no record of their own
            for i_ in (p_.get("buy_order"), (p_.get("selling") or {}).get("order_id")):
                if i_ and i_ != number:
                    known[i_] = None
        for o in orders:
            if ref and o["ref"] == ref:
                continue
            if o.get("guess"):                       # recognized by its numbers only: that shows nothing about the ref_id
                known.update({o["id"]: None, "ref " + o["ref"]: None if o.get("noref") else o["ref"]})
            else:
                known[o.get("id") or "ref " + o["ref"]] = None if o.get("noref") else o["ref"]
        if number in known:                            # the number of another order after all
            number = None
        res = self.broker.find_order(sym, side, qty, limit, sent, ref=None if noref else ref, known=known,
                                     kept=self.state.get("ref_kept"), number=number, guess=guess)
        self._tell_states()
        if res.get("id"):
            for o in self.state.get("orders") or []:
                if ref and o["ref"] == ref:
                    o["id"], o["guess"] = res["id"], not res.get("surely")
        self._ref_seen(res.get("ref_kept"))
        return res

    def _orders_open(self) -> bool:
        """(RULES.md O6, O8) No setup buy yet: Robinhood was not asked long enough about an order without an answer."""
        for p in self.state["positions"].values():
            sale = (p.get("selling") or {}).get("unsure") or {}
            for u in (p.get("unsure"), p.get("seek"), sale if sale.get("restart") else None):
                if u and not u.get("clear") and self.clock() - (u.get("from") or self.clock()) < UNSURE_HOLD_S:
                    return True
        return False

    def _ctx(self, sym, px=None):
        """Market context for one stock; bars are re-downloaded at most once a minute per stock."""
        c = self._bars_cache.get(sym)
        try:
            if not c or self.clock() - c[0] > 60:
                bc = self._batch_cache
                fresh = bc and self.clock() - bc[0] < 60 and sym in bc[1]
                if fresh:
                    bars_ = bc[1][sym]
                elif not self._custom_intraday and hasattr(self.broker, "historicals"):
                    bars_ = (self.broker.historicals([sym]).get(sym) or [])
                    if len(bars_) < 30:
                        bars_ = self.intraday(sym)            # fallback: Yahoo
                else:
                    bars_ = self.intraday(sym)
                c = (self.clock(), bars_, self.daily(sym))
                self._bars_cache[sym] = c
            return context(c[1], c[2], px)
        except Exception as e:
            log("context_error", ticker=sym, error=repr(e)[:120])
            return {}

    def _batch_bars(self, syms: list) -> dict:
        """5-minute bars for many stocks: one batch download, reused for 5 minutes."""
        c = self._batch_cache
        if c and self.clock() - c[0] < 300 and set(syms) <= set(c[1]):
            return c[1]
        if self._custom_intraday:
            data = {s_: self.intraday(s_) for s_ in syms}
        else:
            data = {}
            if hasattr(self.broker, "historicals"):          # Robinhood: includes overnight trading
                try:
                    try:
                        data = self.broker.historicals(syms, lookback_hours=BATCH_LOOKBACK_HOURS)
                    except TypeError:                         # a broker without the lookback option
                        data = self.broker.historicals(syms)
                except Exception as e:
                    log("bars_error", source="Robinhood", error=repr(e)[:120])
            missing = [s_ for s_ in syms if len(data.get(s_) or []) < 30]
            if missing:                                       # fallback: Yahoo (no overnight data)
                from .backtest import load_intraday_many
                for k in range(0, len(missing), 100):
                    data.update(load_intraday_many(missing[k:k + 100], period="5d", prepost=True))
            self._bars_source = "Robinhood" if len(missing) < len(syms) else "Yahoo"
            if missing and self.clock() - getattr(self, "_fallback_logged", 0) > 1800:
                log("bars_fallback", source="Yahoo", symbols=len(missing), of=len(syms),
                    note="Yahoo has no premarket/overnight volume: these stocks look too thin outside 9:30-4")
                self._fallback_logged = self.clock()
        self._batch_cache = (self.clock(), data)
        return data

    # ---------------------------------------------------------------- r68 playbook
    def _playbook(self) -> bool:
        return (self.cfg.get("management") or {}).get("exit_mode", "policy") == "policy"

    def _et_hm(self) -> int:
        t = self.et_now()
        return t.hour * 60 + t.minute

    def _daytype(self) -> str:
        return (self.state.get("daytype") or {}).get("type") or "neutral"

    def _market(self, candidates: list) -> str:
        """(r68) Trend awareness every 5 min: breadth (share of watched stocks above yesterday's close; in
        premarket the share gapping up) + SPY's day change -> up / neutral / down, two agreeing readings to
        change. Keeps each stock's day change for the opening (gappers)."""
        if self.clock() - getattr(self, "_market_at", -1e9) < BREADTH_EVERY_SECONDS or not candidates:
            return self._daytype()
        self._market_at = self.clock()
        up = n = 0
        daymap = {}
        syms = list(dict.fromkeys(list(candidates) + ["SPY"]))[:160]
        for k in range(0, len(syms), 50):
            q = self.broker.quotes(syms[k:k + 50]) or {}
            for s_, px in q.items():
                f = getattr(self.broker, "prev_close", None)
                pc = f(s_) if f else None
                if pc and px:
                    daymap[s_] = (px / pc - 1) * 100
                    if s_ != "SPY":
                        n += 1
                        up += px > pc
        self._daymap = daymap
        breadth = up / n if n >= 10 else None
        self._breadth = (breadth, up, n) if breadth is not None else None
        mscore = self._macro_read()
        reading = PB.classify(breadth, daymap.get("SPY"), mscore)
        st = self.state.setdefault("daytype", {})
        before = st.get("type")
        typ, changed = PB.update_daytype(st, reading, cycle_of(self.clock()))
        if changed:
            log("day_type", type=typ, was=before, breadth=round(breadth, 2) if breadth is not None else None,
                stocks=n, spy_day_pct=round(daymap["SPY"], 2) if "SPY" in daymap else None, macro=mscore,
                mag7=(self.state.get("mag7") or {}).get("score"),
                mode_regular=PB.mode("regular", typ))
            if before and typ != before:
                for sym, p in self.state["positions"].items():          # the day turned: adapt open trades
                    new = PB.on_daytype_change(p.get("policy") or "", typ)
                    if p.get("policy") and new != p["policy"]:
                        log("policy_changed", ticker=sym, was=p["policy"], now=new, why=f"day turned {typ}")
                        p["policy"], p["pstate"], p["policy_at"] = new, {"judged": True}, self.clock()
            self._save()
        return typ

    def _rollover(self, session) -> bool:
        """(r79) Market rollover (QQQ off its day high after a rally): winners trail tight, new momentum
        entries use fast exits. Logged when it starts and ends."""
        on, changed = PB.rollover(self.state.setdefault("roll", {}), (getattr(self, "_px", {}) or {}).get("QQQ"),
                                  session == "regular", cycle_of(self.clock()))
        self._roll_on = on
        self._stable_ok = PB.stabilized(self.state.setdefault("stable", {}), (self._px or {}).get("QQQ"),
                                        self.clock(), session == "regular", cycle_of(self.clock()))
        if changed:
            st = self.state["roll"]
            if self._entry_mode() == "playbook":              # (r160) the setups do not use it: not reported
                log("rollover" if on else "rollover_over", qqq=(self._px or {}).get("QQQ"), qqq_high=st.get("hi"),
                    qqq_open=st.get("open"),
                    effect=(f"winners up >= {PB.ROLL_MIN_GAIN_PCT}% trail {PB.ROLL_TRAIL_PCT}% under the price; new "
                            "momentum entries use fast exits") if on else "QQQ made a new high: normal exits")
            self._save()
        return on

    def _open_tier(self) -> str:
        """(r80) The opening by the strength of the macro signal: strong (premarket >= +0.6, now >= +0.3: buy
        the dip), riskoff (<= -0.5: no opening setups, wait for QQQ to stabilize), normal (breakouts)."""
        om = self.state.get("open_macro") or {}
        pm = om.get("pm") if om.get("cycle") == cycle_of(self.clock()) else None
        tier = PB.open_tier(pm, (self.state.get("macro") or {}).get("score"), self._daytype())
        st = self.state.setdefault("open_tier", {})
        if st.get("cycle") != cycle_of(self.clock()) or st.get("tier") != tier:
            st.update({"cycle": cycle_of(self.clock()), "tier": tier})
            log("open_tier", tier=tier, premarket_macro=pm, macro_now=(self.state.get("macro") or {}).get("score"),
                mag7=(self.state.get("mag7") or {}).get("score"),
                effect={"strong": "buy the opening dip on the reclaim",
                        "riskoff": "no opening setups; new regular-hours buys wait until QQQ holds above its low 30 min",
                        "normal": "15-min opening-range breakouts"}[tier])
        return tier

    def _risk_on(self) -> bool:
        """(r79/r80) Strong risk-on: the opening dip is bought, not sold."""
        return self._open_tier() == "strong"

    def _reopen_wait(self, session) -> bool:
        """(r81) 18:00 ET futures reopen: new buys wait until QQQ shows the dip was fake (reclaims its 17:55
        price), or holds 30 min above its low, or 15 min pass without a dip. Open positions keep their exits."""
        return session in ("afterhours", "overnight") and bool(getattr(self, "_reopen_waiting", False))

    def _reopen_track(self, session) -> bool:
        """(r81) Every loop: the 17:50-18:00 QQQ reference and the reopen state (see `_reopen_wait`)."""
        if session not in ("afterhours", "overnight"):
            self._reopen_waiting = False
            return False
        now_ = self.et_now()
        wait, ev = PB.reopen(self.state.setdefault("reopen", {}), (getattr(self, "_px", {}) or {}).get("QQQ"),
                             self._et_hm(), self.clock(), now_.strftime("%Y-%m-%d"))
        if ev:
            st = self.state["reopen"]
            log(ev, qqq=(self._px or {}).get("QQQ"), qqq_1755=st.get("ref"), qqq_low=st.get("lo"),
                macro=(self.state.get("macro") or {}).get("score"), mag7=(self.state.get("mag7") or {}).get("score"),
                effect={"reopen_dip": "futures reopen dip: new buys wait for QQQ to reclaim its 17:55 price",
                        "reopen_reclaimed": "fake dip: QQQ back above its 17:55 price, buys resume",
                        "reopen_stabilized": "QQQ held above its low 30 min: buys resume",
                        "reopen_calm": "no dip in 15 min after the reopen: buys resume"}[ev])
            self._save()
        self._reopen_waiting = wait
        return wait

    def _waiting_to_stabilize(self, session) -> bool:
        """(r80) After a risk-off open, regular-hours buys wait for the drift to stop: QQQ holds above its
        session low for 30 min. Shadow trades keep recording meanwhile; extended hours are not affected."""
        if session != "regular":
            return False
        cyc = cycle_of(self.clock())
        st = self.state.setdefault("stable", {})
        ok = bool(getattr(self, "_stable_ok", False))
        if st.get("released") == cyc:
            return False
        if self._open_tier() != "riskoff":
            return False
        if ok:
            st["released"] = cyc
            log("stabilized", qqq=(self._px or {}).get("QQQ"), qqq_low=st.get("lo"),
                effect="QQQ held above its low for 30 min: regular-hours buys resume")
            return False
        if st.get("logged") != cyc:
            st["logged"] = cyc
            log("buy_waiting", why="risk-off open: waiting for QQQ to stop drifting (30 min above its low)")
        return True

    def _macro_read(self) -> float | None:
        """(r69) Macro risk appetite (SPY, QQQ, IWM, RSP, HYG, XLY/XLP, IEF/SHY/TLT, VIX, BTC, USO), every 5 min
        with the market check; logged every 30 min and on a change of side."""
        from . import macro as MC
        try:
            ch = MC.changes(self.broker)
        except Exception as e:
            log("macro_error", error=repr(e)[:120])
            return (self.state.get("macro") or {}).get("score")
        sc, votes = MC.score(ch)
        m7, _ = MC.mag7_score(ch)                         # (r82) MAG7: own score, tracked next to macro
        self.state["mag7"] = {"score": m7, "ch": {s: round(ch[s], 2) for s in MC.MAG7 if s in ch}, "at": self.clock()}
        cyc = cycle_of(self.clock())
        if self.state.get("mag7_hist_cycle") != cyc:
            # (r85) at 20:00 Robinhood's day change restarts from today's close: compare only within a cycle
            self.state["mag7_hist"], self.state["mag7_hist_cycle"] = [], cyc
        hist = self.state.setdefault("mag7_hist", [])
        for s_, move, day_ in MC.mag7_shocks(hist, self.clock(), ch):
            log("mag7_shock", ticker=s_, move_pct=move, day_pct=day_, minutes=MC.MAG7_SHOCK_MIN, mag7=m7, macro=sc,
                effect="recorded (r82: MAG7 news moves are tracked and compared by context; no rule yet)")
        if sc is not None and 9 * 60 <= self._et_hm() < 9 * 60 + 30:     # (r80) the premarket reading anchors the opening
            self.state["open_macro"] = {"cycle": cycle_of(self.clock()), "pm": sc}
        prev = self.state.get("macro") or {}
        self.state["macro"] = {"score": sc, "side": MC.side(sc), "ch": {k: round(v, 3) for k, v in ch.items()},
                               "votes": votes, "at": self.clock()}
        # (r85) every reading is logged (every 5 min; was every 30 min or on a change of side)
        log("macro", score=sc, side=MC.side(sc), mag7=m7, detail=MC.describe(ch)[:300],
            left_out=", ".join(MC.SKIPPED)[:200] or None)
        self.state["macro"]["logged"] = self.clock()
        hm_ = self._et_hm()
        if current_session(self.et_now()) != "regular":
            # (r87) outside regular hours the day type uses the overnight direction score (futures, ETFs vs the
            # 16:00 close, Asia, USD/JPY, gold, bitcoin) when it has >= 5 inputs; the regular macro score
            # (thin overnight) stays recorded and still anchors the opening tier at 9:00-9:29
            from . import overnight as ON
            reader = getattr(self, "overnight_reader", None)
            if reader is None and type(self.broker).__name__ == "RobinhoodBroker":
                reader = lambda: ON.reading(self.broker, btc=ch.get("BTC"))
            try:
                on = reader() if reader else None
            except Exception as e:
                log("overnight_error", error=repr(e)[:120])
                on = None
            if on:
                self.state["overnight"] = on
                log("overnight", score=on["score"], side=MC.side(on["score"]), detail=ON.describe(on)[:300],
                    left_out=", ".join(on["left_out"])[:200] or None, macro=sc, mag7=m7)
                if on["score"] is not None:
                    return on["score"]
        return sc

    def _cautious(self) -> bool:
        """(r95, user) A cautious day for longs: risk-off open, down or neutral day type, or macro risk-off."""
        return (self._daytype() in ("down", "neutral") or (self.state.get("open_tier") or {}).get("tier") == "riskoff"
                or (self.state.get("macro") or {}).get("side") == "risk-off")

    def _policy_for(self, kind: str, group: str) -> str:
        """(r68) The exit policy for a context, chosen from shadow results (default until enough data).
        (r95, user) Regular hours on a cautious day: always `tight`."""
        from . import learnshadow as LS
        if group == "regular" and kind in ("momentum", "defensive") and self._cautious():
            chosen = self.state.setdefault("policies", {})
            key = PB.context_key(kind, group, self._daytype()) + "|cautious"
            if chosen.get(key, {}).get("policy") != "tight":
                log("policy_choice", context=key, policy="tight", why="cautious day (user rule r95): instant direction, "
                    "stop -0.3%, break-even at +0.2%, trail 0.25% from +0.4%, 30 min max")
                chosen[key] = {"policy": "tight", "why": "cautious day (r95)", "at": self.clock()}
            return "tight"
        win = window_of(self.clock())
        key = PB.context_key(kind, group, self._daytype()) + (f"|{win}" if group != "regular" and win in PB.OWN_CONTEXT_WINDOWS else "")
        cache = getattr(self, "_pol_cache", {})
        hit = cache.get(key)
        if hit and self.clock() - hit[1] < 600:
            return hit[0]
        pol, why = PB.choose(kind, group, self._daytype(), LS.done(), window=win)
        cache[key] = (pol, self.clock())
        self._pol_cache = cache
        chosen = self.state.setdefault("policies", {})
        if chosen.get(key, {}).get("policy") != pol:
            log("policy_choice", context=key, policy=pol, why=why)
            chosen[key] = {"policy": pol, "why": why, "at": self.clock()}
            self._save()
        return pol

    def _opening(self, candidates: list, session, max_pos: int) -> bool:
        """(r68/r79) The opening on up/neutral days. 9:20-9:29 premarket: buy the 3 strongest gappers (>= 1%,
        trading actively, spread <= 0.5%), stop -3%. Risk-on up day (r79): 9:30-10:30 buy a gapper's opening dip
        (>= 0.5% under its 9:30 price) once it bounces 0.3% off the low, stop 0.5% under the low. 9:30-9:45: record
        each gapper's opening range; 9:45-11:00: buy a breakout above the range high at the ask, stop at the range
        low (max -3%). Exits by signals only (profit lock, rollover trail). Every setup is also a shadow trade.
        Returns True when an order was sent this loop."""
        if not self._playbook() or self._daytype() == "down":
            return False
        if session == "regular" and self._open_tier() == "riskoff":
            return False                                 # (r80) risk-off open: no opening setups
        hm_ = self._et_hm()
        daymap = getattr(self, "_daymap", {}) or {}
        o = self.state.setdefault("orb", {})
        if o.get("cycle") != cycle_of(self.clock()):
            o.clear()
            o.update({"cycle": cycle_of(self.clock()), "range": {}, "done": []})
        gappers = sorted((s_ for s_, d in daymap.items() if s_ != "SPY" and d >= PB.GAP_MIN_PCT),
                         key=lambda s_: -daymap[s_])[:40]
        if not gappers:
            return False
        if session == "premarket" and PB.starter_from(self._pm_anchor()) <= hm_ < PB.PREMARKET_WINDOW[1]:
            if self._premarket_full():
                return False
            bars = self._batch_bars(gappers)
            top = [s_ for s_ in gappers if liquidity_ok(bars.get(s_) or [], "premarket", self.cfg)[0]][:PB.PREMARKET_STARTERS]
            q = self.broker.quotes(top) if top else {}
            for s_ in top:
                if s_ in o["done"] or not q.get(s_):
                    continue
                o["done"].append(s_)
                self._shadow_add(s_, q[s_], "premarket", "extended", stop_px=q[s_] * (1 - PB.ORB_MAX_RISK_PCT / 100))
                if len(self.state["positions"]) < max_pos and self._buy_now(s_, q[s_], session, "premarket",
                                                                          "premarket starter (gap {:+.1f}%)".format(daymap[s_]),
                                                                          q[s_] * (1 - PB.ORB_MAX_RISK_PCT / 100), 0.005):
                    self._save()
                    return True
            self._save()
            return False
        if session != "regular" or hm_ >= PB.ORB_UNTIL_HM:
            return False
        q = self.broker.quotes(gappers) or {}
        building = hm_ < 9 * 60 + 30 + PB.ORB_RANGE_MIN
        for s_, px in q.items():
            if building:                                              # the opening range (9:30-9:45)
                r = o["range"].setdefault(s_, [px, px])
                r[0], r[1] = max(r[0], px), min(r[1], px)
            d = o.setdefault("dip", {}).setdefault(s_, {"open": px, "low": px})
            d["low"] = min(d["low"], px)
        if self._risk_on() and hm_ < PB.DIP_UNTIL_HM:
            # (r79) risk-on up day: the opening dip is most likely fake (11-11): buy the reclaim after it
            for s_ in gappers:
                px, d = q.get(s_), o["dip"].get(s_)
                if not px or not d or s_ in o["done"]:
                    continue
                dipped = d["low"] <= d["open"] * (1 - PB.DIP_MIN_PCT / 100)
                reclaimed = px >= d["low"] * (1 + PB.DIP_RECLAIM_PCT / 100)
                if not (dipped and reclaimed and px <= d["open"] * (1 + PB.DIP_MAX_ABOVE_OPEN_PCT / 100)):
                    continue
                o["done"].append(s_)
                stop = max(d["low"] * (1 - PB.DIP_STOP_BUFFER_PCT / 100), px * (1 - PB.ORB_MAX_RISK_PCT / 100))
                self._shadow_add(s_, px, "dip", "regular", stop_px=stop)
                if len(self.state["positions"]) < max_pos and self._buy_now(
                        s_, px, session, "dip",
                        f"opening dip bought on a risk-on day (9:30 {d['open']:.2f}, low {d['low']:.2f}, "
                        f"gap {daymap.get(s_, 0):+.1f}%)", stop, None):
                    self._save()
                    return True
        if building:
            self._save()
            return False
        for s_ in gappers:
            px, rng = q.get(s_), o["range"].get(s_)
            if not px or not rng or s_ in o["done"] or px <= rng[0]:
                continue
            o["done"].append(s_)
            stop = max(rng[1], px * (1 - PB.ORB_MAX_RISK_PCT / 100))
            self._shadow_add(s_, px, "orb", "regular", stop_px=stop)
            if len(self.state["positions"]) < max_pos and self._buy_now(
                    s_, px, session, "orb", f"opening-range breakout (range {rng[1]:.2f}-{rng[0]:.2f}, gap {daymap.get(s_, 0):+.1f}%)",
                    stop, None):
                self._save()
                return True
        self._save()
        return False

    def _buy_now(self, sym, px, session, ekind, why, stop_px, spread_cap) -> bool:
        """The buy; held back (same pick on the next loop) while the account's cash is unknown (r162, RULES.md S7)."""
        try:
            return self._buy_checked(sym, px, session, ekind, why, stop_px, spread_cap)
        except AccountUnknown:
            self._buys_held = True
            return False

    def _buy_checked(self, sym, px, session, ekind, why, stop_px, spread_cap) -> bool:
        """(r68) Buy 1 unit for the opening at the ask (breakouts run away from bid orders)."""
        if self._buy_paused(sym) or self._buy_too_late(sym, ekind):
            return False
        if sym in self.state["positions"]:
            return False
        if self.clock() < (self.state.get("backoff") or {}).get(sym, 0):
            return False
        sp = self._spread(sym)
        cap = spread_cap if spread_cap is not None else SPREAD_MAX["regular"]
        if sp is not None and sp > cap:
            log("buy_waiting", ticker=sym, why=f"{why}: spread {sp:.2%} over {cap:.2%}")
            return False
        if ekind in SU.BY_EKIND:
            if self.state.get("no_buys_day") == self.et_now().date().isoformat():
                if self.clock() - getattr(self, "_no_buys_logged", -1e18) > 1800:
                    self._no_buys_logged = self.clock()
                    log("buy_blocked", ticker=sym, why="state file unreadable or missing at the start (r164, O9)", setup=ekind)
                self._buys_held = True
                return False
            if self._orders_open():
                self._buys_held = True                 # (r162, RULES.md O6) first find out what became of the last order
                return False
            if not self._account_ready():
                self._buys_held = True                 # (r157) the last order is not in the account yet: next loop
                return False
            if self._trading_equity() is None:
                raise AccountUnknown("account value not readable")
            if self.cfg.get("limits_unknown"):         # (r162, S7) the account could not be read at the start: ceilings now
                scale_limits(self.cfg, self.broker.equity(getattr(self, "_px", {}) or {}))
                self.cfg.pop("limits_unknown")
            if not self._guard_ok():
                if self.clock() - getattr(self, "_guard_logged", 0) > 1800:
                    log("buy_blocked", ticker=sym, why="account guard (r114): see ACCOUNT_GUARD", setup=ekind)
                    self._guard_logged = self.clock()
                self._buys_held = True                 # (r155) no other pick can be bought now either
                return False
            if self.clock() < getattr(self, "_room_wait", 0):
                self._buys_held = True
                return False                           # (r108) sells that make room are filling: buy on the next loop
            if sp is None and getattr(self.broker, "gives_spread", False):
                # (r159, RULES.md O1) spread unknown: the quote is read once more; still unknown = the next pick. A rate limit
                # is not an unknown spread: same pick on the next loop (O2).
                try:
                    again = (self.broker.quotes([sym]) or {}).get(sym)
                except Exception:
                    again = None
                if not again and SO._rate_limited(self):
                    self._buy_throttled = True
                    return False
                sp = self._spread(sym) if again else None
                if sp is None:
                    log("buy_waiting", ticker=sym, why=f"{why}: spread unknown after a second reading")
                    return False
                if sp > cap:
                    log("buy_waiting", ticker=sym, why=f"{why}: spread {sp:.2%} over {cap:.2%}")
                    return False
                px = again
                self._px = {**(getattr(self, "_px", {}) or {}), sym: px}
            need_ = self._setup_want(px)[0] * px * 1.003
            short_ = need_ - self.broker.cash()
            if short_ > 0 and self._make_room(short_, session, sym):
                if hasattr(self.broker, "_pf_time"):
                    self.broker._pf_time = 0.0
                if not self._account_ready() or need_ > self.broker.cash():
                    self._room_wait = self.clock() + ROOM_WAIT_SECONDS
                    return False
        cash_now = self.broker.cash()
        if px * 1.003 > cash_now:
            self._cash_short("buy_skipped_cash", sym, price=px, cash=round(cash_now, 2), why=why)
            return False
        room_ = None
        if ekind in SU.BY_EKIND:
            cap_why, room_ = self._setup_cap(sym, px)
            if cap_why:
                self._cash_short("buy_skipped_cap", sym, price=px, limit=cap_why, why=why)
                return False                           # the setup takes its next pick
        if hasattr(self.broker, "_pf_time") and getattr(self.broker, "account_age", lambda: 1e9)() > 5:
            self.broker._pf_time = 0.0                 # (r157: read moments ago by the check above, not twice)
        if sym in self.broker.positions():
            return False
        bid, ask = self._bid_ask(sym)
        limit = round_px(min(ask, px * (1 + cap)) if ask and sp is not None else px * 1.002)
        want, why_q = shares_per_position()
        if ekind in SU.BY_EKIND:
            # (r106) setups have their own fixed size: the momentum-era rule above (shadow average, all closed
            # trades) could have raised setup buys to 5 shares on results that have nothing to do with them
            # (r107) equal dollars per pick: account / slots, whole shares, at least 1
            want, why_q = self._setup_want(px)
            if room_ is not None and want * px > room_:        # (r107) the ceilings shrink the order, not skip it
                want = max(1, int(room_ // px))
                why_q += f", cut to {want} by the account ceilings"
        qty = max(1, min(want, int(cash_now // (px * 1.003))))
        setup_ = ekind in SU.BY_EKIND
        if self._buy_paused(sym):                      # again: the readings above can take a while
            return False
        noref = self._buy_without_ref(ekind) if setup_ else None
        rec = self._new_order(sym, "buy", qty, limit, noref=bool(noref))
        group = self._kind(session)
        pol = SU.POLICY.get(ekind) or self._policy_for(ekind, group)
        p = {"entry": px, "at": rec["sent"], "kind": why, "ekind": ekind,
             "policy": pol, "pstate": {}, "stop_px": stop_px, "qty": qty, "filled": False, "buy_order": None,
             "entry_context": {"features": {}, "levels": {}}, "last_assess": self.clock(),
             "id": f"{sym}-{int(self.clock())}", "daytype": self._daytype(),
             "spread_pct": round(sp * 100, 3) if sp is not None else None,
             "day_pct": round((getattr(self, "_daymap", {}) or {}).get(sym, 0), 2),
             # (r114) fill cost: the quote the buy was decided on, and the price the backtest assumed
             # (gap-down: the 9:30 print; sell-off: the quote at 15:50)
             "ref_px": px, "bt_px": (getattr(self, "_bt_ref", {}) or {}).get(sym, px)}
        lock_was, bought_ = self.state.get("slot_lock"), None
        if ekind == SO.EKIND:
            if getattr(self, "_spy_at_buy", None):
                p["spy_entry"] = self._spy_at_buy      # (r121) for the extended hold
            if not lock_was and getattr(self, "_slot", None):
                self.state["slot_lock"] = self._slot   # (r159, RULES.md S4) locked at the first pick of a signal, not the second
            bought_ = self.state.setdefault("so", {}).setdefault("bought", [])
            bought_ = bought_ if sym not in bought_ else None
        self.state["positions"][sym] = p
        if bought_ is not None:
            bought_.append(sym)

        def undo():
            self.state["positions"].pop(sym, None)
            self._forget_order(rec)
            if bought_ is not None and sym in bought_:
                bought_.remove(sym)
            if not lock_was:
                self.state.pop("slot_lock", None)
        while True:                                    # a second time only after a clear refusal of the ref_id, and then without it
            if setup_:
                # (r162, r164, RULES.md O6, O8) saved before it goes out, as an order without an answer: killed now, or no answer, it
                # keeps its place among the picks until Robinhood's order list says no
                p["unsure"] = {"ref": rec["ref"], "sent": rec["sent"], "since": rec["sent"], "from": rec["sent"], "qty": qty,
                               "limit": limit}
            told_ = self.state.get("no_ref_told")
            if noref:
                self._tell_no_ref(sym, "buy", noref)
            if not self._save() and setup_:
                undo()                                 # (r164, RULES.md O9) not saved: not sent; same pick on the next loop
                self._buys_held = True
                return False
            if self._buy_too_late(sym, ekind):         # (r166, RULES.md E6) right before each order, the repeat without the ref_id too
                undo()
                if noref and not told_:                # that order does not go out
                    self.state.pop("no_ref_told", None)
                    self.state["tell"].pop()
                self._save()
                return False
            r = self._send(rec, session or "regular")
            unsure = not r.ok and r.unknown and setup_
            log("ORDER " + ("sent" if r.ok else "UNANSWERED" if unsure else "FAILED"), ticker=sym, side="buy", qty=qty, limit=limit,
                size=why_q, cash=round(cash_now, 2), session=session, ref=None if noref else rec["ref"],
                **({"no_ref": noref} if noref else {}), why=f"playbook: {why}", note=(r.message or "")[:100])
            if noref or not setup_ or not refused_for_ref(r) or not self._without_ref(NAMED_REF):
                break
            self.state.setdefault("so" if ekind == SO.EKIND else "gd", {})["no_ref"] = self.et_now().date().isoformat()
            noref = NAMED_REF
            rec = self._new_order(sym, "buy", qty, limit, noref=True)
            p["at"] = rec["sent"]
        if not r.ok and not unsure:
            undo()
            if "throttl" in (r.message or "").lower() or "rate limit" in (r.message or "").lower():
                self._buy_throttled = True             # (r149) not rejected, only rate-limited: no 1-hour backoff
            else:
                self.state.setdefault("backoff", {})[sym] = self.clock() + FAILED_BUY_BACKOFF_MIN * 60
            self._save()
            return False
        if unsure:
            p["unsure"].update({"since": self.clock(), "from": self.clock()})
        else:
            p.pop("unsure", None)
            p.update(entry=r.fill_price or px, filled=bool(r.fill_price), buy_order=r.order_id)
        self.state["buy_times"] = [t_ for t_ in self.state.get("buy_times", [])
                                   if self.clock() - t_ < PACE_WINDOW_MIN * 60] + [self.clock()]
        self._save()
        return True

    # ---- (r165, RULES.md B6, O10) `pause` and `close`: no new buy, and a buy still open is cancelled
    def _paused(self) -> bool:
        from .common import PAUSE_FILE
        return PAUSE_FILE.exists()

    def _buy_paused(self, sym) -> bool:
        """Every buy asks this. Paused: same pick once it is over (`resume`)."""
        if not self._paused():
            return False
        self._buys_held = True
        if self.clock() - getattr(self, "_pause_logged", -1e18) > 1800:
            self._pause_logged = self.clock()
            log("buy_blocked", ticker=sym, why="paused by you: no buys until `python -m trader resume`")
        return True

    def _buy_too_late(self, sym, ekind) -> bool:
        """(r166, RULES.md E6) No sell-off buy order from 15:57:00 on (12:57:00 on a 13:00 close). No rest: it was not refused."""
        if ekind != SO.EKIND or close_clock(self.et_now()) < SO.BUY_UNTIL:
            return False
        self._buys_held = True
        log("buy_blocked", ticker=sym, why="the time for sell-off buys is over (r166, E6): no order from 15:57:00 on", setup=ekind)
        return True

    def _buy_open(self, p) -> bool:
        """An answered buy that is not known to have ended. Its order ends with its day."""
        return bool(p.get("buy_order")) and not p.get("buy_over") and hasattr(self.broker, "order_status") \
            and not self._day_over({"sent": p.get("at") or 1.0, "session": p.get("session")})

    def _late_open(self, g) -> bool:
        """An order given up that turned up after all and is not listed as ended yet: `_late_buy` cancels it."""
        return bool(g.get("id")) and not g.get("done") and not self._day_over(g)

    def _buy_rec(self, p) -> dict:
        return next((o for o in self.state.get("orders") or [] if o.get("id") and o["id"] == p.get("buy_order")), {})

    def _cancel_buys(self, positions: dict, closing: bool) -> None:
        """Every loop. Paused or closing: looks once at each buy that is not known to have ended, and cancels it. Once asked, the
        cancel is asked again until the order list shows the order as ended, also after `resume` or a restart. (r166, RULES.md O3,
        O4) The same for the rest of a buy filled in part and for a buy not filled in time (`_start_cancel`)."""
        stop = closing or self._paused()
        for sym, p in list(self.state["positions"].items()):
            if p.get("buy_cancel") or (stop and self._buy_open(p)):
                try:
                    self._cancel_buy(sym, p, positions, closing)
                except Exception as e:
                    self._trouble(sym, e)
        for sym, x in (self.state.get("gave_up") or {}).items():
            g = x.get("given_up") or {}
            if self._late_open(g) and (stop or g.get("cancel_since")) and not g.get("cancel_told") \
                    and self.clock() - g.setdefault("cancel_since", self.clock()) >= UNSURE_HOLD_S:
                g["cancel_told"] = True
                self._buy_cancel_unconfirmed(sym, g.get("qty"), g["id"])
                self._save()

    @staticmethod
    def _start_cancel(p, why) -> None:
        """(r166) `_cancel_buy` takes it from here. A cancel already under way goes on: one series for one order."""
        p["buy_cancel"] = p.get("buy_cancel") or {"why": why}

    def _order_over(self, p, st) -> None:
        """(r166) The buy is listed as ended. `more`: it filled more than the account shows so far."""
        p["buy_over"] = True
        have = float(p.get("qty") or 0) if p.get("cost_confirmed") or p.get("selling") else 0.0
        if st["filled"] > have + 1e-6:
            p["more"] = st["filled"]
        f = getattr(self.broker, "order_ended", None)
        if f:
            f(p.get("buy_order"), st["filled"])

    def _watch_buys(self, positions) -> None:
        """(r166, RULES.md O2) An answered buy whose shares are not there yet: the order list is asked 10 seconds after sending, then
        every 20 seconds. Listed as rejected with nothing filled: not bought, its place is free."""
        for sym, p in list(self.state["positions"].items()):
            if p.get("filled") or sym in positions or p.get("buy_cancel") or p.get("ekind") not in SU.BY_EKIND or not self._buy_open(p) \
                    or self.clock() - p.get("watched", p.get("at", 0) + WATCH_FIRST_S - WATCH_AGAIN_S) < WATCH_AGAIN_S:
                continue
            try:
                p["watched"] = self.clock()
                st = self._status(p["buy_order"])
                if st and not st["open"]:
                    if st.get("rejected") and not st["filled"]:
                        self._buy_ended(sym, p, positions, False, st)
                    else:
                        self._order_over(p, st)
                        self._save()
            except Exception as e:
                self._trouble(sym, e)

    def _cancel_buy(self, sym, p, positions, closing) -> None:
        c, oid, whole = p.get("buy_cancel") or {}, p.get("buy_order"), self._buy_rec(p).get("qty")
        if not self._buy_open(p) or (whole and p.get("cost_confirmed") and sym in positions
                                     and min(float(p.get("qty") or 0), float(positions[sym].qty)) >= whole - 1e-6):
            p.pop("buy_cancel", None)                  # its day is over, or all its shares are there: so is the order
            p["buy_over"] = True
            self._save()
            return
        if self.clock() - c.get("last", -1e18) < CANCEL_AGAIN_S:
            return
        st = self._status(oid)                         # (r166) before each cancel: never for an order that is known to have ended
        if st is None or st["open"]:
            ok, first = self.broker.cancel_order(oid), not c.get("asked")
            if first:
                log("buy_cancel", ticker=sym, order=oid, taken=ok, why=c.get("why") or ("close" if closing else "paused"),
                    effect="asked again until Robinhood lists the order as ended")
            c = p["buy_cancel"] = {"asked": self.clock(), **c, "last": self.clock()}
            if ok or first:                            # else at the next try: no more requests than before
                st = self._status(oid)
        if st and not st["open"]:
            self._buy_ended(sym, p, positions, closing, st)
            return
        if self.clock() - c["asked"] >= UNSURE_HOLD_S and not c.get("told"):
            c["told"] = True
            self._buy_cancel_unconfirmed(sym, self._buy_rec(p).get("qty") or p.get("qty"), oid)
        self._save()

    def _buy_cancel_unconfirmed(self, sym, qty, oid) -> None:
        log("order_unconfirmed", ticker=sym, side="buy", qty=qty, order=oid,
            effect="Robinhood does not confirm that this buy is cancelled; the cancel is tried again")
        _tell(f"CHECK IN THE ROBINHOOD APP: the buy of {sym}, {_shares(qty or 1)}, cannot be cancelled; the trader keeps trying")

    def _buy_ended(self, sym, p, positions, closing, st) -> None:
        """The buy is listed as ended. What arrived stays a pick (`close` sells it next); nothing arrived: no trade. Its place is
        free again without a rest, but not during `close`: that must not cause a new buy; and not after the 10 minutes of O4, unless
        Robinhood rejected it (O2). `again`: a gap-down dip order cancelled at 9:35 is free too, `_gapdown` buys it now (O4, G5)."""
        asked = p.pop("buy_cancel", None)
        late, again = (asked or {}).get("late"), bool((asked or {}).get("again") and not st.get("rejected"))
        keeps = closing or bool(late and not again and not st.get("rejected"))
        self._order_over(p, st)
        if st["filled"] or p.get("filled") or sym in positions:
            if st["filled"] and not (p.get("cost_confirmed") or p.get("selling") or p.get("part_sold")):
                # what will be in the account; it can take some seconds
                p["qty"] = int(st["filled"]) if float(st["filled"]).is_integer() else st["filled"]
                p["missing"] = 0
            if asked:
                log("buy_cancelled", ticker=sym, order=p.get("buy_order"), filled=st["filled"], effect="what arrived stays a pick")
        else:
            self.state["positions"].pop(sym, None)
            for k_ in () if keeps else ("gd",) if again else ("so", "gd"):
                b_ = (self.state.get(k_) or {}).get("bought") or []
                if sym in b_:
                    b_.remove(sym)
                    if k_ == "so":
                        SO.reopen(self.state["so"])
            if st.get("rejected"):                    # Robinhood's refusal, not the pause: it rests (O2)
                self.state.setdefault("backoff", {})[sym] = self.clock() + FAILED_BUY_BACKOFF_MIN * 60
            if late and not st.get("rejected"):
                log("buy_unfilled", ticker=sym, cancelled=True, setup=p.get("ekind"), limit=p.get("entry"), why=late)
            else:
                log("buy_cancelled" if asked else "buy_rejected", ticker=sym, order=p.get("buy_order"), filled=0,
                    effect=("" if asked else "accepted, then listed as rejected: it rests 1 hour; ") + "not bought, no trade"
                    + ("" if closing else "; its place is free again"))
        self._stale = True                             # read the account again before anything else
        if hasattr(self.broker, "_pf_time"):
            self.broker._pf_time = 0.0
        self._save()

    def _look_up_orders(self, positions: dict) -> None:
        """(r162, r164, RULES.md O6) Every loop: what became of the buy orders without an answer? `unsure`: nothing is known yet;
        `seek`: the shares are there, the order was not listed yet (a pick with its exits, the search goes on)."""
        for sym, p in list(self.state["positions"].items()):
            if p.get("unsure") or p.get("seek"):
                try:
                    self._look_up_buy(sym, p, sym in positions)
                except Exception as e:
                    self._trouble(sym, e)

    @staticmethod
    def _arrived(p) -> None:
        """The shares are in the account, the order is not listed: a pick with its exits; the search goes on."""
        if p.get("unsure"):
            p["seek"] = p.pop("unsure")
        p["filled"] = True

    def _look_up_buy(self, sym, p, there: bool) -> None:
        """Listed: a pick like any other. Rejected, or still not listed UNSURE_GIVE_UP_S after the error, and no shares or all of them
        explained by other orders: not bought, the next pick may be bought. The other picks go on once it was not listed at two
        readings, or after UNSURE_HOLD_S: then its place stays taken, the user is told, and the search goes on."""
        if there:
            self._arrived(p)
        u = p.get("unsure") or p["seek"]
        now_, later = self.clock(), self.et_now().date() != SO.entry_date(u["sent"])
        if p.get("seek") and later:                    # the order is over, the shares are the pick's
            p.pop("seek")
            self._save()
            return
        # the other buys go on: they need the requests too
        if now_ - u.get("looked", -1e18) < (60 if u.get("told") else 15 if p.get("seek") and u.get("clear") else 0):
            return
        u["from"] = u.get("from") or now_
        u["looked"], age = now_, now_ - u["since"]
        try:                                           # also with the shares there: the number is needed to cancel an unfilled rest
            res = self._find(sym, "buy", u.get("qty") or p.get("qty") or 1, u.get("limit"), u["sent"], u.get("ref"))
        except Exception as e:
            res, u["error"] = {"state": "unknown"}, repr(e)[:120]
        seen = res["state"]
        if seen == "yes":
            p.pop("unsure", None)
            p.pop("seek", None)
            p["buy_order"] = res["id"]
            self._order_known(sym, res["id"], True)
            if p.get("filled") and res["open"]:        # (r166, RULES.md O3) also while its shares are being sold already
                self._start_cancel(p, "filled in part")
            elif p.get("filled"):
                self._order_over(p, res)
            log("order_found", ticker=sym, side="buy", order=res["id"], after_s=round(age), effect="it did go through: one of the picks")
            self._save()
            return
        listed = seen in ("absent", "no")              # the list was read and says: not bought by this order
        if listed:
            u["clear"] = seen == "no" or self.clock() - u.setdefault("absent", self.clock()) >= UNSURE_ABSENT_S
            if not later and not (u["clear"] and (seen == "no" or age >= UNSURE_GIVE_UP_S)):
                self._save()
                return
        pos = self._shares_now(sym) if listed or later else None
        if pos is not None:                            # None: no new account reading, not given up yet
            n_ = res.get("others") or {"buy": [0], "sell": [0]}
            if not pos.qty and p.get("seek") and seen != "no":
                self._save()                           # they were there, so they are sold: the sale, or the missing shares, end the pick
            elif not pos.qty:
                self._not_bought(sym, p, u, res, age)
            elif listed and n_["buy"][0] - n_["sell"][0] >= pos.qty - 1e-6:
                self._not_bought(sym, p, u, res, age, pos)      # all of them come from orders that are not the trader's
            else:
                self._arrived(p)
                self._save()
            return
        if self.clock() - u["from"] >= UNSURE_HOLD_S and not u.get("told"):
            u["told"] = True
            log("order_unconfirmed", ticker=sym, side="buy", qty=p.get("qty"), error=u.get("error"), seen=seen,
                effect="not known whether this buy reached Robinhood: no other stock is bought in its place; still looking")
            _tell(f"CHECK IN THE ROBINHOOD APP: buy order {sym}, {_shares(u.get('qty') or p.get('qty') or 1)}, "
                  + ("another order could be it too: none is cancelled" if seen == "unclear" else "no answer from Robinhood"))
        self._save()

    def _not_bought(self, sym, p, u, res, age, pos=None) -> None:
        """The place is free again, but not during `close` (O10): that must not cause a new buy. pos: shares in the account that
        other orders explain: manual (RULES.md X9)."""
        from .common import CLOSE_FILE
        closing = CLOSE_FILE.exists()
        self.state["positions"].pop(sym, None)
        for k_ in () if closing else ("so", "gd"):
            b_ = (self.state.get(k_) or {}).get("bought") or []
            if sym in b_:
                b_.remove(sym)
        self.state.setdefault("backoff", {})[sym] = self.clock() + FAILED_BUY_BACKOFF_MIN * 60
        self._give_up_buy(sym, p, u, over=res["state"] == "no")
        self._order_known(sym, res.get("id"), False)
        log("order_not_placed", ticker=sym, side="buy", order=res.get("id"), after_s=round(age),
            why="listed as rejected or cancelled" if res["state"] == "no" else "not in Robinhood's order list, "
                + ("its shares come from another order" if pos else "no shares"),
            effect="not bought; " + ("its place stays used, because of `close`" if closing else "the next pick may take its place")
                + ("; the shares are manual" if pos else ""))
        if pos:
            self._adopt(sym, pos)
        self._save()

    def _give_up_buy(self, sym, p, u, over=False) -> None:
        p.pop("unsure", None)
        p.pop("seek", None)
        p["given_up"] = {"sent": u["sent"], "limit": u.get("limit"), "ref": u.get("ref"), "qty": u.get("qty") or p.get("qty") or 1,
                         "at": self.clock(), "done": over}
        self.state["gave_up"] = {**{s_: x for s_, x in (self.state.get("gave_up") or {}).items()
                                    if self.clock() - (x.get("at") or 0) < 86400}, sym: p}

    def _follow_rest(self, sym, p) -> None:
        """(r165, RULES.md B6; r166, O3, O4) The position is over, but the cancel of its buy is not confirmed, or shares of it are not in
        the account yet: the order goes on in `gave_up`, with the same series of cancels."""
        rec, c, late = self._buy_rec(p), p.get("buy_cancel") or {}, {k_: v for k_, v in p.items() if k_ not in ("buy_cancel", "more")}
        self._give_up_buy(sym, late, {"sent": rec.get("sent") or p["at"], "limit": rec.get("limit"), "ref": rec.get("ref"),
                                      "qty": rec.get("qty")}, over=not c)
        more = {"id": p.get("buy_order"), "cancel_since": c.get("asked"), "cancel_told": c.get("told"), "looked": c.get("last"),
                "filled": p.get("more")}
        late["given_up"].update({k_: v for k_, v in more.items() if v})

    def _late_arrived(self, sym, late, pos) -> bool:
        """(r166, RULES.md O3) Shares of an order whose first part was just sold: not the sold ones in an old account reading, if they are
        exactly what the order filled after them."""
        g = late.get("given_up") or {}
        return bool(g.get("filled")) and self.clock() - self.state["cooldown"][sym] >= LATE_FRESH_S \
            and abs(self._late_left(late, g["filled"]) - pos.qty) < 1e-6

    def _find_given_up(self, sym, p) -> dict:
        g = p.get("given_up") or {}
        return self._find(sym, "buy", g.get("qty") or p.get("qty") or 1, g.get("limit"), g["sent"], g.get("ref"), g.get("id"))

    def _late_orders(self, positions) -> None:
        """(r162, r164, RULES.md O6, L1) An order given up and replaced is looked for a while longer, whoever its stock's shares belong
        to meanwhile: unfilled, or its rest, it is cancelled. After a day it is over."""
        for sym, p in list((self.state.get("gave_up") or {}).items()):
            if self.clock() - (p.get("at") or 0) >= 86400:
                self.state["gave_up"].pop(sym)
                continue
            try:
                self._late_buy(sym, p, positions.get(sym))
            except Exception as e:
                self._trouble(sym, e)

    @staticmethod
    def _late_left(late, filled) -> float:
        """Shares of a late order that the pick has not sold yet: filled, less the pick's trades (whole or in parts, same id)."""
        id_ = str(late.get("id"))
        return filled - sum(float(t.get("qty") or 0) for t in trades() if str(t.get("id")) == id_ or str(t.get("id")).startswith(id_ + "-"))

    def _take_late(self, sym, late, pos, oid=None) -> None:
        """The shares of an order given up are the pick's after all: all shares there, under its setup's exits (O6, X10). The entry in
        `gave_up` stays: an open rest of the order is still cancelled."""
        old = ("given_up", "selling", "sale_try", "sale_due", "sell_refused", "retry_sell_at", "sales_lost", "exit_ref", "part_sold",
               "missing", "buy_cancel", "more")
        p = json.loads(json.dumps({k_: v for k_, v in late.items() if k_ not in old}, default=str))      # its own copy, no sale of before
        p.update(entry=pos.avg_cost or late["entry"], qty=pos.qty, filled=True, cost_confirmed=True, pstate={},
                 buy_order=oid or p.get("buy_order"))
        was = self.state["positions"].get(sym) or {}
        if was.get("part_sold"):
            p["part_sold"] = was["part_sold"]
        g = late.get("given_up") or {}
        if self._late_open(g) and g["id"] == p["buy_order"]:         # (r166) one series of cancels: from here on the pick's
            c = {"why": "filled in part", "asked": g.get("cancel_since"), "told": g.get("cancel_told"), "last": g.get("looked")}
            p["buy_cancel"], g["done"] = {k_: v for k_, v in c.items() if v}, True
        elif g.get("id") and g.get("done"):
            p["buy_over"] = True
        self.state["positions"][sym] = p
        so_ = self.state.get("so") or {}
        if p.get("ekind") == SO.EKIND and so_.get("order") and sym not in so_.setdefault("bought", []):
            so_["bought"].append(sym)                  # the signal is still being bought: it counts (L1)
        log("order_late", ticker=sym, qty=pos.qty, avg_cost=pos.avg_cost, setup=p.get("ekind"),
            effect="the shares of an order given up arrived after all: kept under the setup's exits")
        self._save()

    def _late_buy(self, sym, p, pos) -> None:
        """pos: the shares in the account."""
        g, held = p.get("given_up") or {}, self.state["positions"].get(sym)
        if not g.get("sent") or g.get("done") \
                or (self.clock() - g["at"] > LATE_LOOK_S and not g.get("id")) or self.clock() - g.get("looked", g["at"]) < 15:
            return
        g["looked"] = self.clock()
        try:
            res = self._find_given_up(sym, p)
        except Exception:
            return
        if res["state"] == "yes":
            g["id"] = g.get("id") or res["id"] or "?"
            if not g.get("seen"):
                g["seen"] = True
                log("order_late", ticker=sym, side="buy", order=res["id"], filled=res["filled"],
                    effect="an order given up is at Robinhood after all: cancelled; shares already bought are kept as a pick")
            g["filled"] = res["filled"]
            if res["open"] and not self._day_over(g):
                self.broker.cancel_order(res["id"])    # asked again until it is listed as cancelled or filled
                g.setdefault("cancel_since", self.clock())
            # manual meanwhile: the pick's after all (X10)
            take = bool(held) and held.get("ekind") == SU.MANUAL.EKIND and self._late_left(p, res["filled"]) > 1e-6
            if not res["open"] and not (take and held.get("selling")):
                g["done"] = True
            if take and not held.get("selling"):       # a sale under way ends first: it must not be forgotten
                self._take_late(sym, p, pos or Position(held["qty"], held["entry"]), res["id"])
                return
        elif res["state"] == "no":
            g["done"] = True
        elif res["state"] == "unclear" and not g.get("told"):
            g["told"] = True
            log("order_unconfirmed", ticker=sym, side="buy", qty=g.get("qty"), seen="unclear", effect="an order given up may be at "
                "Robinhood after all, but it is not proven to be the trader's: not cancelled")
            _tell(f"CHECK IN THE ROBINHOOD APP: an open buy order {sym}, {_shares(g.get('qty') or p.get('qty') or 1)}, may be the "
                  "trader's; not cancelled")
        self._save()

    def _shares_now(self, sym):
        """The position by a new account reading (0 shares: none). None: not readable now."""
        if hasattr(self.broker, "_pf_time"):
            self.broker._pf_time = 0.0
        try:
            got = self.broker.positions()
        except Exception:
            return None
        if hasattr(self.broker, "_pf_time") and not self.broker._pf_time:
            return None                                # rate limited: those are the old positions
        return got.get(sym) or Position(0.0, 0.0)

    def _order_known(self, sym, oid, arrived, side="buy") -> None:
        f = getattr(self.broker, "order_known", None)
        if f:
            f(sym, oid, arrived, side)

    # ---- (r164, RULES.md O5, O7) sales: until Robinhood says what became of them
    def _day_over(self, x) -> bool:
        """An order for regular hours ends with its day; others within a day."""
        sent = x.get("sent") or x["since"]
        if (x.get("session") or "regular") == "regular":
            return self.et_now().date() > SO.entry_date(sent)
        return self.clock() - sent > 86400

    def _pending_sale(self, sym, p, pend, positions) -> None:
        """positions None: the account is not readable now."""
        st, later, now_ = None, self._day_over(pend), self.clock()
        held = float(p.get("qty") or 1) if positions is None else float(positions[sym].qty) if sym in positions else 0.0
        if pend.get("unsure"):
            st = self._look_up_sale(sym, p, pend, held, later)
            if st is None:
                return
        wait = self._sell_wait(pend)
        over = later or pend.get("cancel") or now_ - (pend.get("sent") or pend["since"]) > wait
        after = (pend.get("session") or "regular") == "regular" and close_clock(self.et_now()) >= 16 * 60
        if st is None:
            if not (over or after or held < float(pend.get("held") or p.get("qty") or 1) - 1e-6):
                return                                 # resting, nothing moved
            st = self._status(pend["order_id"])
        if over and (st is None or st["open"]):
            st = self._cancel_sale(sym, pend, wait) or st
        if st is None:
            if held <= 0:
                if now_ - pend.setdefault("gone", now_) >= UNSURE_HOLD_S:
                    self._sold_at_quote(sym, p, pend)
            elif later:
                pos = self._shares_now(sym)
                if pos is not None and pos.qty:        # an order of an earlier day is over: these were not sold
                    p.pop("selling")
                    log("sell_cancelled", ticker=sym, order=pend["order_id"], cancelled=None, why="the order ended with its day")
            self._save()
        elif not st["open"]:
            self._sale_over(sym, p, pend, st)

    def _cancel_sale(self, sym, pend, wait) -> dict | None:
        """Asked again until the order is listed as cancelled or filled; the user is told once. Returns what is listed now."""
        c, st = pend.get("cancel"), None
        if c is None or self.clock() - c["last"] >= CANCEL_AGAIN_S:
            self.broker.cancel_order(pend["order_id"])
            c = pend["cancel"] = {"wait": wait, "asked": self.clock(), **(c or {}), "last": self.clock()}
            st = self._status(pend["order_id"])
        if not (st and not st["open"]) and self.clock() - c["asked"] >= UNSURE_HOLD_S and not c.get("told"):
            c["told"] = True
            self._cancel_unconfirmed(sym, pend.get("qty"), pend["order_id"])
        self._save()
        return st

    def _cancel_unconfirmed(self, sym, qty, oid) -> None:
        log("order_unconfirmed", ticker=sym, side="sell", qty=qty, order=oid,
            effect="Robinhood does not confirm that this sale is cancelled: no further sale; the cancel is tried again")
        _tell(f"CHECK IN THE ROBINHOOD APP: the sale of {sym}, {_shares(qty or 1)}, cannot be cancelled; no new sale until it is")

    def _sale_over(self, sym, p, pend, st) -> None:
        """The order is filled or ended: its shares are the trader's sale; the rest is sold again."""
        p.pop("selling", None)
        full = st["filled"] >= float(pend.get("qty") or 1) - 1e-6
        if not full:
            c = pend.get("cancel")
            if st.get("rejected"):
                self._sale_refused(p, pend.get("sent") or pend["since"], pend.get("session"))
            p["retry_sell_at"] = 0
            log("sell_cancelled", ticker=sym, order=pend.get("order_id"), cancelled=True, filled=st["filled"], of=pend.get("qty"),
                why=(f"not filled within {_wait_text(c['wait'])}" if c else "ended at Robinhood without a complete fill")
                    + "; will resend at the current price")
        if st["filled"]:
            self._book_sale(sym, p, st["filled"], st.get("avg"), pend, whole=full and pend.get("all"))
        self._stale = True                             # the account changed: read it again before anything else
        if hasattr(self.broker, "_pf_time"):
            self.broker._pf_time = 0.0
        self._save()

    def _book_sale(self, sym, p, n, px, pend, whole=False) -> None:
        """n shares sold by the trader: the whole position, or a part of it (its own trade record)."""
        if not px:
            log("exit_price_estimated", ticker=sym, used=pend["px"], why="sold, but the fill price was not returned")
            px = pend["px"]
        left = float(p.get("qty") or 1) - n
        if whole or left < 1e-6:
            self._closed(sym, px, pend["why"], int(n) if float(n).is_integer() else n)
            return
        self._part_trade(sym, p, n, px, pend["why"], "part")
        p["qty"] = int(left) if left.is_integer() else left
        p["part_sold"] = {"at": self.clock(), "qty": n}

    def _sold_at_quote(self, sym, p, pend) -> None:
        log("exit_price_estimated", ticker=sym, used=pend["px"], why="sold, but the fill price was not returned")
        self._closed(sym, pend["px"], pend["why"], pend.get("qty"))

    def _sale_not_placed(self, sym, p, pend, why, late=True) -> None:
        p.pop("selling", None)
        if late:
            self._late_add(p, pend, sym, kill=False)
        self._order_known(sym, pend.get("order_id"), False, "sell")
        self._stale = True
        log("order_not_placed", ticker=sym, side="sell", order=pend.get("order_id"), why=why, effect="these shares are sold again")
        self._save()

    def _look_up_sale(self, sym, p, pend, held, later) -> dict | None:
        """(r164, RULES.md O7) A sale without an answer. Returns the listed order, or None: not known yet, or settled here."""
        u, now_, qty = pend["unsure"], self.clock(), float(p.get("qty") or 1)
        if u.get("told") and now_ - u.get("looked", -1e18) < 60 and held >= qty - 1e-6 and not later:
            return None
        u["from"] = u.get("from") or now_
        u["looked"], age = now_, now_ - u["since"]
        try:
            res = self._find(sym, "sell", pend.get("qty") or 1, pend.get("limit"), u["sent"], pend.get("ref"))
        except Exception as e:
            res, u["error"] = {"state": "unknown"}, repr(e)[:120]
        seen = res["state"]
        if seen in ("yes", "no"):
            pend["order_id"] = res["id"]
            pend.pop("unsure")
            p.pop("sales_lost", None)
        if seen == "yes":
            self._order_known(sym, res["id"], True, "sell")
            log("order_found", ticker=sym, side="sell", order=res["id"], after_s=round(age), filled=res["filled"],
                effect="the trader's sale like any other")
            self._save()
            return res
        if seen == "no":
            if res.get("rejected"):
                self._sale_refused(p, pend.get("sent") or pend["since"], pend.get("session"))
            self._sale_not_placed(sym, p, pend, "listed as rejected or cancelled", late=False)
            return None
        by_hand, price = (res.get("others") or {}).get("sell") or (0.0, None)
        ready = later
        if seen == "absent":
            u["clear"] = self.clock() - u.setdefault("absent", self.clock()) >= UNSURE_ABSENT_S
            ready = later or (u["clear"] and age >= UNSURE_GIVE_UP_S)
        by_hand = seen == "absent" and by_hand >= qty - 1e-6           # the user's own sales explain all of them
        pos = self._shares_now(sym) if ready or by_hand or (seen == "unclear" and held <= 0) else None
        if pos is not None and pos.qty >= 1 and ready:
            if seen == "absent":
                p["sales_lost"] = p.get("sales_lost", 0) + 1
                if p["sales_lost"] >= 2:
                    p.setdefault("no_ref", "two sales did not arrive")
            self._sale_not_placed(sym, p, pend, "not in Robinhood's order list, the shares are still there" if seen == "absent" else
                                  "an order for regular hours of an earlier day is over, the shares are still there", late=not later)
            return None
        if pos is not None and not pos.qty:
            if seen == "absent":
                self._late_add(p, pend, sym, kill=False)
                self._order_known(sym, None, False, "sell")
            if by_hand:
                self._closed(sym, price or None, "closed outside the trader (sold by hand)")
            else:
                pend["px"] = self._outside_sale(sym, p) or pend["px"]
                self._sold_at_quote(sym, p, pend)
            self._save()
            return None
        if (seen != "absent" or ready) and self.clock() - u["from"] >= UNSURE_HOLD_S and not u.get("told"):
            u["told"] = True
            log("order_unconfirmed", ticker=sym, side="sell", qty=pend.get("qty"), error=u.get("error"), seen=seen,
                effect="not known whether this sale reached Robinhood: it is not sent again; still looking")
            _tell(f"CHECK IN THE ROBINHOOD APP: sell order {sym}, {_shares(pend.get('qty') or 1)}, "
                  + ("another order could be it too: none is cancelled" if seen == "unclear" else "no answer from Robinhood"))
        self._save()
        return None

    # a sale given up may show up after all; and orders that must be cancelled because of it (kill)
    def _late_add(self, p, pend, sym, kill) -> None:
        self.state.setdefault("late_sales", []).append(
            {"sym": sym, "pid": p.get("id"), "ref": pend.get("ref"), "id": pend.get("order_id"), "at": self.clock(), "kill": kill,
             "sent": pend.get("sent") or pend["since"], **{k_: pend.get(k_) for k_ in ("qty", "limit", "px", "why", "session")}})

    def _sale_blocked(self, sym) -> bool:
        """Another sale of this stock may still be open at Robinhood: no new one."""
        return any(e_["sym"] == sym and (e_.get("kill") or e_.get("unclear")) for e_ in self.state.get("late_sales") or [])

    def _late_sales(self, positions) -> None:
        late = self.state.get("late_sales")
        if not late:
            return
        i_ = 0
        while i_ < len(late):                          # grows: the second sale is added here when the first shows up
            try:
                self._late_sale(late[i_], positions)
            except Exception as e:
                self._trouble(late[i_]["sym"], e)
            i_ += 1
        if any(e_.get("done") for e_ in late):
            self.state["late_sales"] = [e_ for e_ in late if not e_.get("done")]
            self._save()

    def _late_sale(self, e_, positions) -> None:
        """(r164, RULES.md O7) The first sale shows up after it was given up: not filled = cancelled; filled = the second is
        cancelled; filled in part = it stays the only sale, the second is cancelled."""
        sym, now_ = e_["sym"], self.clock()
        if self._day_over(e_):
            e_["done"] = True
            return
        p = self.state["positions"].get(sym)
        p = p if p and p.get("id") == e_["pid"] else None
        moved = p and (float(positions[sym].qty) if sym in positions else 0.0) < float(p.get("qty") or 1) - 1e-6
        if now_ - e_.get("looked", -1e18) < (0 if e_.get("id") or moved else 15 if now_ - e_["at"] <= LATE_LOOK_S else 60):
            return
        e_["looked"] = now_
        if e_.get("id"):
            st = self._status(e_["id"])
        else:
            try:
                st = self._find(sym, "sell", e_.get("qty") or 1, e_.get("limit"), e_["sent"], e_.get("ref"))
            except Exception:
                return
            seen = st["state"]
            if seen == "unclear" and not e_.get("unclear"):
                e_["unclear"] = True
                log("order_unconfirmed", ticker=sym, side="sell", qty=e_.get("qty"), seen=seen, effect="a sale given up may be at "
                    "Robinhood after all, but it is not proven to be the trader's: not cancelled, no further sale")
                _tell(f"CHECK IN THE ROBINHOOD APP: a sell order {sym}, {_shares(e_.get('qty') or 1)}, may be the trader's; not "
                      "cancelled, and no further sale is sent")
                self._save()
            if seen == "no":
                e_["done"] = True
            if seen == "absent":
                e_.pop("unclear", None)
                if now_ - e_.setdefault("absent", now_) >= UNSURE_ABSENT_S and now_ - e_["sent"] >= UNSURE_GIVE_UP_S + 30:
                    e_["kill"] = False                 # it never arrived either: it blocks nothing, the search goes on
            if seen != "yes":
                return
            e_["id"] = st["id"]
            e_.pop("unclear", None)
            log("order_late", ticker=sym, side="sell", order=e_["id"], filled=st["filled"],
                effect="a sale given up is at Robinhood after all; only one sale of this stock may stay open")
            if p and not e_["kill"] and st["open"] and (st["filled"] or not p.get("selling")):
                self._second_sale_off(sym, p)
                p["selling"] = {"order_id": e_["id"], "since": e_["sent"],
                                **{k_: e_.get(k_) for k_ in ("ref", "sent", "qty", "limit", "px", "why", "session")}}
                e_["done"] = True
                self._save()
                return
        if st is None or st["open"]:                   # to be cancelled, by its number, until it is listed as cancelled
            e_["kill"] = True
            if now_ - e_.get("asked", -1e18) < CANCEL_AGAIN_S:
                return
            self.broker.cancel_order(e_["id"])
            e_["asked"] = self.clock()
            if self.clock() - e_.setdefault("first_asked", self.clock()) >= UNSURE_HOLD_S and not e_.get("told"):
                e_["told"] = True
                self._cancel_unconfirmed(sym, e_.get("qty"), e_["id"])
            st = self._status(e_["id"])
            if st is None or st["open"]:
                self._save()
                return
        e_["done"] = True
        self._stale = True
        if st["filled"] and p:
            n = min(st["filled"], float(p.get("qty") or 1))
            if float((p.get("selling") or {}).get("qty") or 0) > float(p.get("qty") or 1) - n + 1e-6:
                self._second_sale_off(sym, p)          # it would sell more than is left
            self._book_sale(sym, p, n, st.get("avg"), e_)
        self._save()

    def _second_sale_off(self, sym, p) -> None:
        second = p.pop("selling", None)
        if second:
            self._late_add(p, second, sym, kill=True)

    def _missed_sales(self) -> None:
        """(r164, RULES.md X11) After the close: a sale of a sell-off position that did not go through. The user is told once."""
        now_, today = self.et_now(), self.et_now().date()
        for sym, p in list(self.state["positions"].items()):
            s_ = p.get("sale_try")
            if not s_ or (s_["day"] == today.isoformat() and close_clock(now_) < 16 * 60):
                continue
            pend = p.get("selling") or {}
            if pend and not pend.get("unsure") and s_["day"] == today.isoformat() and close_clock(now_) < 16 * 60 + 5:
                continue                               # Robinhood is about to say whether it was filled
            pos = self._shares_now(sym)
            if pos is None or not pos.qty:
                continue
            p.pop("sale_try")
            day = SO.nth_day(dt.date.fromisoformat(s_["day"]), 1)
            if day < today or (day == today and close_clock(now_) >= 16 * 60):        # told late: the trader was off
                day = today if close_hm(today) and close_clock(now_) < 16 * 60 else SO.nth_day(today, 1)
            at_close = f"{day:%a %m-%d} at {'15:50' if close_hm(day) == 16 * 60 else '12:50'} ET"
            when = at_close
            if s_["kind"] == "stop":
                when = (f"{day:%a %m-%d} from 9:30 ET if the price is still 20% or more under the entry, otherwise "
                        + (at_close if p.get("sale_due") else "it stays under its normal rules"))
            log("sale_missed", ticker=sym, qty=pos.qty, why=s_["why"], next_sale=when)
            _tell(f"NOT SOLD TODAY: {sym}, {_shares(pos.qty)} ({s_['why'].split(':')[0]} sale). Next: {when}")
            self._save()

    def _trading_equity(self) -> float | None:
        """Account value without manual/transferred positions (r112/r114)."""
        try:
            eq_ = float(self.broker.equity(getattr(self, "_px", {}) or {}))
        except Exception:
            return None
        px_ = getattr(self, "_px", {}) or {}
        man_ = sum(float(p_.get("qty") or 0) * float(px_.get(s_) or p_.get("entry") or 0)
                   for s_, p_ in self.state["positions"].items() if p_.get("ekind") == SU.MANUAL.EKIND)
        return max(0.0, eq_ - man_)

    def _account_ready(self) -> bool:
        """(r157, RULES.md S6) After an order: no buy, no guard decision and no new peak until cash and positions show it."""
        ready = getattr(self.broker, "account_ok", None)
        if ready is None or ready():
            return True
        if self.clock() - getattr(self, "_settle_logged", -1e18) > 60:
            self._settle_logged = self.clock()
            log("account_wait", effect="cash and positions do not show the last order yet: no buy, guard or peak meanwhile")
        return False

    def _guard_ok(self) -> bool:
        """(r114) Crash breakers. guard.json: {day, start, peak, halted, day_halted}; `resume` clears `halted`."""
        if not self._account_ready():
            return False
        eq = self._trading_equity()
        if eq is None:
            return False                               # (r162, RULES.md S7) unknown: no decision, no buy
        if not eq:
            return True
        gf = GUARD_FILE()
        hold = MN.check(self, gf)                      # (r163, RULES.md B5) unanswered money in the account; None: not known now
        g = read_json(gf, {}) or {}
        day_ = self.et_now().date().isoformat()
        changed = False
        if g.get("day") != day_:
            g.update({"day": day_, "start": round(eq, 2), "day_halted": False}); changed = True
            MN.mark(self, "start")                     # the whole account: an answer must not shift it by that money again
        if not g.get("peak") or (hold is not None and eq - hold > g["peak"]):
            g["peak"] = round(eq - (hold or 0), 2); changed = True
            if not hold:
                MN.mark(self, "peak")
        breach = ((not g.get("halted") and eq <= g["peak"] * (1 - GUARD_PEAK_PCT / 100))
                  or (not g.get("day_halted") and eq <= g["start"] * (1 - GUARD_DAY_PCT / 100)))
        if not breach:
            self._guard_breach_at = None
        elif getattr(self, "_guard_breach_at", None) is None or self.clock() - self._guard_breach_at < GUARD_CONFIRM_S:
            # (r149) 12-10 15:55: right after three sells the account read $5,457 (positions gone, cash not yet
            # credited; one sold stock adopted back) vs $6,114 real -> a false 7% stop for the day. Confirm first;
            # meanwhile no setup buys, but nothing is latched.
            if getattr(self, "_guard_breach_at", None) is None:
                self._guard_breach_at = self.clock()
                log("guard_check", equity=round(eq, 2), day_start=g.get("start"), peak=g.get("peak"),
                    effect=f"possible account-guard breach: re-read in {GUARD_CONFIRM_S} s before stopping buys")
            if changed:
                write_json(gf, g)
            return False
        if not g.get("halted") and eq <= g["peak"] * (1 - GUARD_PEAK_PCT / 100):
            g["halted"] = True; changed = True
            log("ACCOUNT_GUARD", rule=f"{GUARD_PEAK_PCT:.0f}% under the peak", equity=round(eq, 2), peak=g["peak"],
                effect="no new setup buys until `python -m trader resume`; stops and exits keep working")
        if not g.get("day_halted") and eq <= g["start"] * (1 - GUARD_DAY_PCT / 100):
            g["day_halted"] = True; changed = True
            log("ACCOUNT_GUARD", rule=f"{GUARD_DAY_PCT:.0f}% down today", equity=round(eq, 2), day_start=g["start"],
                effect="no new setup buys today; stops and exits keep working")
        if changed:
            write_json(gf, g)
        return not (g.get("halted") or g.get("day_halted"))

    def _setup_want(self, px) -> tuple[int, str]:
        """(r107) Shares for one setup pick: account / slots in whole shares, at least 1."""
        n_sl = SU.slots(self.cfg)
        # (r112) shares bought by hand or transferred in are not trading capital: a transferred holding must not
        # make every pick bigger while the cash stays the same
        eq_ = self._trading_equity()
        if eq_ is None:
            raise AccountUnknown("account value not readable")      # (r162, RULES.md S7) it counted as $0: 1 share
        slot = eq_ / n_sl
        # (r122, user 11-20) While sell-off positions are open (a multi-day sell-off), the pick size never grows:
        # it is locked at the slot of the first pick of the episode (deposits or gains do not raise it; a falling
        # account still lowers it). The lock is cleared once no sell-off position is open.
        from . import selloff as _SO
        so_open = any(p_.get("ekind") == _SO.EKIND for p_ in self.state["positions"].values())
        lock = self.state.get("slot_lock")
        note = ""
        if not so_open:
            self.state.pop("slot_lock", None)
        elif lock:
            if slot > lock:
                note = f", held at ${lock:,.0f} during the sell-off"
            slot = min(slot, lock)
        else:
            self.state["slot_lock"] = slot
        self._slot = slot
        want = SU.pick_qty(px, slot * n_sl, n_sl)
        return want, f"setup size: 1/{n_sl} of the account (${slot:,.0f}{note}) per pick = {want} share(s)"

    def _make_room(self, shortfall: float, session, for_sym: str) -> bool:
        """(r108, user) A new setup pick would be cut or skipped for cash: sell sell-off positions that are on
        their 4th trading day (sold tomorrow anyway) and in profit, the largest profit first, until the pick
        fits. Losers and younger positions are never sold for this (they still recover: data/research/review/
        day5_odds.out). Regular hours only. Returns True if anything was sold."""
        from . import selloff as _SO
        if (session or "regular") != "regular" or self._paused():         # (r165, RULES.md B6)
            return False
        if any(str((p_.get("selling") or {}).get("why")).startswith("making room") for p_ in self.state["positions"].values()):
            return False                               # (r164, RULES.md L5) that sale is open or without an answer: no other stock
        today = self.et_now().date()
        px_now = getattr(self, "_px", {}) or {}
        cands = []
        for s_, p_ in self.state["positions"].items():
            if p_.get("ekind") != _SO.EKIND or not p_.get("filled") or p_.get("selling"):
                continue
            if _SO.days_held(p_.get("at") or 0, today) != _SO.HOLD_DAYS - 1:
                continue
            q_ = px_now.get(s_)
            if not q_ or q_ <= p_["entry"]:
                continue
            cands.append((q_ / p_["entry"] - 1, s_, q_))
        freed, sold = 0.0, []
        for pr_, s_, q_ in sorted(cands, reverse=True):
            if freed >= shortfall:
                break
            qty_ = float(self.state["positions"][s_].get("qty") or 1)
            self._sell(s_, q_, f"making room for a new signal ({for_sym}): day 4 of 5, in profit {pr_ * 100:+.2f}%",
                       session, protective=True)
            p_after = self.state["positions"].get(s_)
            if p_after is None or p_after.get("selling"):
                freed += qty_ * q_ * 0.997
                sold.append(s_)
                self.state.setdefault("backoff", {})[s_] = self.clock() + ROOM_NO_REBUY_MIN * 60
            if p_after is not None and p_after.get("selling"):
                break                                  # (r164, RULES.md L5) not filled yet: the next one only after it
        if sold:
            log("room_made", for_pick=for_sym, sold=sold, short_by=round(shortfall, 2), freed=round(freed, 2),
                rule="sell-off positions on day 4 and in profit, largest profit first")
            self._save()
        return bool(sold)

    def _setup_cap(self, sym, px) -> str | None:
        """(r105) Hard ceilings for setup buys (limits.max_position_usd / max_total_usd, scaled from the account at
        start: 25% / 50%). Exposure = every position in the account (broker) plus bought-but-unfilled ones (state),
        at the latest price. Returns (why a 1-share buy at px would break a ceiling or None, dollars still allowed
        for this pick or None = no ceiling). (r107) Larger orders are cut to the allowed dollars by the caller."""
        L = self.cfg.get("limits") or {}
        pos_max, tot_max = L.get("max_position_usd"), L.get("max_total_usd")
        if pos_max and px > pos_max:
            return f"1 share ${px:,.2f} over the max position ${pos_max:,.2f}", 0.0
        if not tot_max:
            return None, pos_max or None
        px_now = getattr(self, "_px", {}) or {}
        held = {}
        try:
            for s_, p_ in (self.broker.positions() or {}).items():
                held[s_] = p_.qty * (px_now.get(s_) or p_.avg_cost)
        except Exception:
            pass
        for s_, p_ in self.state["positions"].items():
            whole = (p_.get("qty") or 1) * (px_now.get(s_) or p_.get("entry") or 0)
            # (r164, RULES.md L4) a buy that is still open counts with its whole quantity, arrived shares included, once
            held[s_] = held.get(s_, whole) if p_.get("cost_confirmed") else max(held.get(s_, 0), whole)
        total = sum(held.values())
        if total + px > tot_max:
            return f"open ${total:,.2f} + ${px:,.2f} over the max total ${tot_max:,.2f}", 0.0
        return None, min(pos_max or 1e18, tot_max - total)

    def _shadow_add(self, sym, px, kind, group, stop_px=None, info=None):
        """(r68) A shadow trade for an opening setup (bought or not)."""
        from . import learnshadow as LS
        try:
            opened = LS.load_open()
            key = f"{sym}:{kind}"
            if key in opened or len(opened) >= LS.MAX_OPEN:
                return
            sp = self._spread(sym)
            cost = round(sp * 100, 4) if sp is not None else (0.05 if group == "regular" else 0.15)
            inf = {"kind": kind, "group": group, "daytype": self._daytype(), "regime": self._daytype(),
                   "macro": (self.state.get("macro") or {}).get("score"),
                   "macro_side": (self.state.get("macro") or {}).get("side"),
                   "mag7": (self.state.get("mag7") or {}).get("score"),
                   "window": window_of(self.clock()), "leader": True, "spread_pct": cost,
                   "day_pct": round((getattr(self, "_daymap", {}) or {}).get(sym, 0), 2), **(info or {})}
            opened[key] = LS.new(sym, self.clock(), px, cost, inf, stop_px=stop_px,
                                 live_policy=self._policy_for(kind, group))
            LS.save_open(opened)
        except Exception as e:
            log("shadow_error", where="opening", error=repr(e)[:150])

    def _drop_unfilled(self, sym, p, why, again=False) -> bool:
        """(r141) Cancels the open buy order of a position that never filled and drops it (no trade record).
        False if it filled after all, or is not listed as ended yet (the caller keeps it). again: see `_buy_ended`."""
        if p.get("unsure") or p.get("buy_cancel"):
            return False                               # (r162, RULES.md O6) no id to cancel it with yet: kept (r165: cancel under way)
        if self._buy_open(p):                          # (r166, O4) followed until it is listed as ended (`_cancel_buys`)
            p["buy_cancel"] = {"why": "not filled in time", "late": why, **({"again": True} if again else {})}
            self._cancel_buy(sym, p, {}, False)
            if p.get("buy_cancel"):
                p["buy_cancel"]["late"] = "buy order not filled in time: the cancel worked at last, " \
                    + ("bought now if it is not after 9:38" if again else "no trade")
                self._save()
            return self.state["positions"].get(sym) is not p
        old = p.get("buy_over") or (hasattr(self.broker, "order_status") and p.get("buy_order"))      # ended, or its day is over
        ok = self.broker.cancel_order(p.get("buy_order")) if hasattr(self.broker, "cancel_order") and not old else bool(old)
        if hasattr(self.broker, "_pf_time"):
            self.broker._pf_time = 0.0
        if sym in self.broker.positions():
            p["filled"], p["missing"] = True, 0
            self._save()
            return False
        self.state["positions"].pop(sym, None)
        if p.get("more"):
            self._follow_rest(sym, p)                  # listed as filled, not in the account yet: the pick's when they arrive
        log("buy_unfilled", ticker=sym, cancelled=ok, setup=p.get("ekind"), limit=p.get("entry"), why=why)
        self._save()
        return True

    def _cancel_unfilled(self) -> None:
        """(r68) Bid orders not filled in time are cancelled; the position is dropped (no trade).
        (r71) Stage 1 (bid) -> stage 2 at the midpoint for the second half of the wait -> cancel."""
        for sym, p in list(self.state["positions"].items()):
            if p.get("filled") or not p.get("passive_until") or self.clock() < p["passive_until"]:
                continue
            if self._paused() or p.get("buy_cancel"):
                continue                                 # (r165, RULES.md B6) `_cancel_buys` cancels it
            ok = self.broker.cancel_order(p.get("buy_order")) if hasattr(self.broker, "cancel_order") else False
            if hasattr(self.broker, "_pf_time"):
                self.broker._pf_time = 0.0
            if sym in self.broker.positions():
                p["filled"] = True                       # it filled after all
                continue
            bid, ask = self._bid_ask(sym)
            if p.get("passive_stage") == 1 and bid and ask and ask >= bid:
                mid = round_px((bid + ask) / 2)
                rec = self._new_order(sym, "buy", p.get("qty", 1), mid)
                r = self._send(rec, p.get("session") or "regular")
                log("ORDER " + ("sent" if r.ok else "FAILED"), ticker=sym, side="buy", qty=p.get("qty", 1), limit=mid,
                    session=p.get("session"), ref=rec["ref"], why="bid not filled: moved to the midpoint", note=(r.message or "")[:100])
                if r.ok:
                    grp = "regular" if (p.get("session") or "regular") == "regular" else "extended"
                    p.update({"buy_order": r.order_id, "passive_stage": 2, "filled": bool(r.fill_price),
                              "passive_until": self.clock() + PB.PASSIVE_WAIT_MIN[grp] * 30,
                              "entry": r.fill_price or mid})
                    self._save()
                    continue
            self.state["positions"].pop(sym, None)
            self.state.setdefault("backoff", {})[sym] = self.clock() + 10 * 60
            log("buy_unfilled", ticker=sym, cancelled=ok, why="bid order not filled in time: cancelled, no trade")
            self._save()

    def _spy_bars(self):
        c = getattr(self, "_spy_cache", None)
        if c and self.clock() - c[0] < 300:
            return c[1]
        bars_ = []
        try:
            if self._custom_intraday:
                bars_ = self.intraday("SPY")
            else:
                if hasattr(self.broker, "historicals"):
                    try:
                        bars_ = (self.broker.historicals(["SPY"], lookback_hours=BATCH_LOOKBACK_HOURS) or {}).get("SPY") or []
                    except TypeError:
                        bars_ = (self.broker.historicals(["SPY"]) or {}).get("SPY") or []
                if len(bars_) < 30:
                    bars_ = self.intraday("SPY")
        except Exception as e:
            log("bars_error", source="SPY", error=repr(e)[:120])
        self._spy_cache = (self.clock(), bars_ or [])
        return self._spy_cache[1]

    def _regime(self) -> str:
        """(r67) 'up' when SPY's 5-min momentum is on, or SPY is above its VWAP and up on the day; else
        'weak' (unknown counts as weak: cautious). Changes are logged."""
        if self.clock() - getattr(self, "_regime_at", -1e9) < 60:
            return self._regime_v
        m = momentum(self._spy_bars()) or {}
        day = self._day_pct("SPY")
        above = m.get("vwap") is not None and (m.get("close") or 0) > m["vwap"]
        v = "up" if (m.get("on") or (above and day is not None and day > 0)) else "weak"
        self._regime_at, self._regime_v = self.clock(), v
        if self.state.get("regime") != v:
            log("market_regime", regime=v, spy_day_pct=round(day, 2) if day is not None else None,
                spy_momentum=m.get("on"), spy_above_vwap=above,
                exits=("stop -1%, trail 1% after +1%, max 120 min" if v == "up" else
                       "take +0.3%, stop -0.25%, max 15 min"))
            self.state["regime"] = v
            self._save()
        return v

    def _shadow_scan(self, candidates: list, session) -> None:
        """(r67) Every 5 min: a virtual entry for every actively traded stock with momentum on, whether
        the rules would buy it or not (also while buys are paused or limited). Nothing is ordered."""
        from . import learnshadow as LS
        if self.clock() - getattr(self, "_shadow_scan_at", -1e9) < SHADOW_SCAN_SECONDS or not candidates:
            return
        self._shadow_scan_at = self.clock()
        try:
            opened = LS.load_open()
            cands = [c for c in dict.fromkeys(candidates) if c not in opened]
            if session == "overnight":
                from .universe import overnight_ineligible
                bad = overnight_ineligible()
                cands = [c for c in cands if c not in bad]
            if not cands or len(opened) >= LS.MAX_OPEN:
                return
            bars = self._batch_bars(cands)
            on = []
            for sym in cands:
                b_ = bars.get(sym) or []
                if not liquidity_ok(b_, session, self.cfg)[0]:
                    continue
                m = momentum(b_)
                if m and m.get("on"):
                    on.append((sym, m))
            on = on[:max(0, LS.MAX_OPEN - len(opened))]
            if not on:
                return
            q = {}
            syms = [s_ for s_, _ in on] + ["SPY"]
            for k in range(0, len(syms), 50):
                q.update(self.broker.quotes(syms[k:k + 50]) or {})
            regime = self._daytype() if self._playbook() else self._regime()
            for sym, m in on:
                px = q.get(sym)
                if not px:
                    continue
                sp = self._spread(sym)
                kind = self._kind(session)
                cost = round(sp * 100, 4) if sp is not None else (0.05 if kind == "regular" else 0.15)
                lead, day, vs = self._leader(sym, px)
                ek = PB.entry_kind(kind, self._daytype())
                opened[sym] = LS.new(sym, self.clock(), px, cost, {
                    "kind": ek, "daytype": self._daytype(),
                    "macro": (self.state.get("macro") or {}).get("score"),
                    "macro_side": (self.state.get("macro") or {}).get("side"),
                    "mag7": (self.state.get("mag7") or {}).get("score"),
                    "overnight": (self.state.get("overnight") or {}).get("score"),
                    "roll": bool(getattr(self, "_roll_on", False)),
                    "regime": regime, "group": kind, "window": window_of(self.clock()), "leader": bool(lead),
                    "day_pct": round(day, 2) if day is not None else None, "vs_spy": round(vs, 2) if vs is not None else None,
                    "vwap_atr": round(m["vwap_atr"], 2) if m.get("vwap_atr") is not None else None,
                    "range_pos": round(m["range_pos"], 2) if m.get("range_pos") is not None else None,
                    "pullback": bool(m.get("pullback")), "rel_volume": round(m.get("rel_volume") or 0, 2),
                    "on_filter": ((overnight_entry_block(sp, m, ON_MAX_SPREAD_PCT if session == "overnight" else PM_MAX_SPREAD_PCT)
                                   or "pass") if session in ("overnight", "premarket") else None),
                    "spread_pct": cost}, live_policy=self._policy_for(ek, kind) if self._playbook() else None)
            LS.save_open(opened)
        except Exception as e:
            log("shadow_error", where="scan", error=repr(e)[:150])

    def _shadow_step(self) -> None:
        """(r67) Every minute: score every open shadow trade on live quotes under all exit rules."""
        from . import learnshadow as LS
        if self.clock() - getattr(self, "_shadow_step_at", -1e9) < SHADOW_STEP_SECONDS:
            return
        self._shadow_step_at = self.clock()
        try:
            opened = LS.load_open()
            if not opened:
                return
            q = {}
            syms = sorted({sh_["sym"] for sh_ in opened.values()})       # keys may be "SYM:orb" (r68)
            for k in range(0, len(syms), 50):
                q.update(self.broker.quotes(syms[k:k + 50]) or {})
            regime = self._regime() if not self._playbook() else self._daytype()
            for sym in list(opened):
                sh = opened[sym]
                px = q.get(sh["sym"])
                if px is None and (self.clock() - sh["t"]) / 60 < LS.HORIZON_MIN:
                    continue
                hm_ = self._et_hm()
                if LS.step(sh, self.clock(), px if px is not None else sh["px"], regime, regime_exit,
                           now_hm=hm_, regular_now=current_session(self.et_now()) == "regular",
                           roll=bool(getattr(self, "_roll_on", False))):
                    LS.finish(sh, self.clock())
                    opened.pop(sym)
            LS.save_open(opened)
        except Exception as e:
            log("shadow_error", where="step", error=repr(e)[:150])

    def _day_pct(self, sym, px=None) -> float | None:
        """% change vs the previous session's close (Robinhood quote), None if unknown."""
        f = getattr(self.broker, "prev_close", None)
        pc = f(sym) if f else None
        px = px if px is not None else (getattr(self, "_px", {}) or {}).get(sym)
        return (px / pc - 1) * 100 if pc and px else None

    def _leader(self, sym, px=None) -> tuple[bool, float | None, float | None]:
        """(A) Up >= 1% on the day and >= 1 point more than SPY. Unknown previous close: not judged."""
        day = self._day_pct(sym, px)
        spy = self._day_pct("SPY")
        if day is None:
            return True, None, None
        vs = day - (spy or 0.0)
        mn = float((self.cfg.get("management") or {}).get("leader_min_day_pct", LEADER_MIN_DAY_PCT))
        ms = float((self.cfg.get("management") or {}).get("leader_min_vs_spy", LEADER_MIN_VS_SPY))
        return (day >= mn and vs >= ms), day, vs

    def _session_high(self, sym) -> float | None:
        """Highest price of the current session from the cached bars."""
        bars_ = (self._bars_cache.get(sym) or (None, None))[1] or ((self._batch_cache or (0, {}))[1].get(sym) or [])
        if not bars_:
            return None
        key = bars_[-1][5]
        return max(b[1] for b in bars_ if b[5] == key)

    def _cash_short(self, event, sym, **kw):
        """Log (and so count) a buy blocked or shrunk by buying power: once per stock per 30 min."""
        seen = self.state.setdefault("cash_logged", {})
        key = f"{event}:{sym}"
        if self.clock() - seen.get(key, 0) < CASH_LOG_MIN * 60:
            return
        seen[key] = self.clock()
        log(event, ticker=sym, positions=len(self.state["positions"]), **kw)

    def _spread(self, sym) -> float | None:
        """Quoted spread as a fraction of the mid (None if the broker gives no bid/ask)."""
        f = getattr(self.broker, "spread_pct", None)
        try:
            return f(sym) if f else None
        except Exception:
            return None

    def _bid_ask(self, sym):
        q = (getattr(self.broker, "quote_info", {}) or {}).get(sym) or {}
        return q.get("bid"), q.get("ask")

    @staticmethod
    def _kind(session) -> str:
        return "regular" if (session or "regular") == "regular" else "extended"

    def _overnight_riskoff_full(self) -> bool:
        """(r92) Risk-off night (overnight score <= ON_RISKOFF_SCORE): True when ON_RISKOFF_MAX_POS positions
        opened in this overnight session are already held (positions from earlier sessions don't count)."""
        sc = (self.state.get("overnight") or {}).get("score")
        if sc is None or sc > ON_RISKOFF_SCORE:
            return False
        cyc = cycle_of(self.clock())
        n = sum(1 for p in self.state["positions"].values()
                if p.get("at") and window_of(p["at"]) == "overnight" and cycle_of(p["at"]) == cyc)
        n += sum(1 for p in self._picks().values() if p.get("at") and window_of(p["at"]) == "overnight")
        if n >= ON_RISKOFF_MAX_POS and self.clock() - getattr(self, "_onriskoff_logged", 0) > 1800:
            log("overnight_riskoff_cap", score=sc, held=n, max=ON_RISKOFF_MAX_POS)
            self._onriskoff_logged = self.clock()
        return n >= ON_RISKOFF_MAX_POS

    def _pm_anchor(self) -> float | None:
        om = self.state.get("open_macro") or {}
        return om.get("pm") if om.get("cycle") == cycle_of(self.clock()) else None

    def _premarket_full(self) -> bool:
        """(r93) Premarket position caps (positions opened in this premarket only): 4:00-8:00 at most
        PM_EARLY_MAX_POS; a 9:00-9:29 macro reading <= TIER_RISKOFF: at most PM_RISKOFF_MAX_POS."""
        hm = self._et_hm()
        pm = self._pm_anchor()
        cap = None
        if hm < PB.PM_EARLY_UNTIL:
            cap = PB.PM_EARLY_MAX_POS
        if pm is not None and pm <= PB.TIER_RISKOFF:
            cap = PB.PM_RISKOFF_MAX_POS
        if cap is None:
            return False
        cyc = cycle_of(self.clock())
        n = sum(1 for p in self.state["positions"].values()
                if p.get("at") and window_of(p["at"]) == "premarket" and cycle_of(p["at"]) == cyc)
        if n >= cap and self.clock() - getattr(self, "_pmcap_logged", 0) > 1800:
            log("premarket_cap", held=n, max=cap, why="before 8:00" if cap == PB.PM_EARLY_MAX_POS else f"premarket macro {pm:+.2f}")
            self._pmcap_logged = self.clock()
        return n >= cap

    def _picks(self) -> dict:
        """Candidates being watched for their pullback: {symbol: pick}. (Before r61 there was one
        `pick`; an old one is moved in.)"""
        picks = self.state.setdefault("picks", {})
        old = self.state.get("pick")
        if old and old.get("symbol"):
            picks.setdefault(old["symbol"], old)
        self.state["pick"] = None
        return picks

    def _drop_pick(self, sym):
        self._picks().pop(sym, None)

    def max_picks(self) -> int:
        return int((self.cfg.get("management") or {}).get("learn_max_picks", MAX_PICKS))

    def pick(self, candidates: list, session: str | None = None) -> str | None:
        """The single best new candidate (see pick_many)."""
        got = self.pick_many(candidates, session, 1)
        return got[0] if got else None

    def pick_many(self, candidates: list, session: str | None = None, n: int = 1) -> list:
        """Scan the WHOLE universe for momentum (one batch download), then score the best 20 fully
        (context + momentum, with the learned weights) among stocks where one share fits the budget;
        the n best not held, resting or already watched become new picks."""
        cash = self.broker.cash()
        held = set(self.state["positions"]) | set(self._picks())
        cool = self.state.get("cooldown", {})
        rest = self.state.get("backoff", {})
        resting = {c for c, t in rest.items() if self.clock() < t}
        cands, cooled = [], set()
        for c in dict.fromkeys(candidates):
            if c in held or c in resting:
                continue
            if self.clock() - cool.get(c, 0) >= REENTRY_COOLDOWN_MIN * 60:
                cands.append(c)
            else:                                     # exited within 6 h: only at a deep pullback (d)
                cands.append(c)
                cooled.add(c)
        if session == "overnight":
            from .universe import overnight_ineligible
            bad = overnight_ineligible()
            cands = [c for c in cands if c not in bad]
            if self._overnight_riskoff_full():
                return []
        if session in ("overnight", "premarket"):
            # (r92/r93) no second try in a stock after a losing exit this cycle (overnight: 49 of 90 were repeats)
            cyc0 = cycle_of(self.clock())
            cands = [c for c in cands if c not in cooled or (self.state.get("exit_won") or {}).get(c) == cyc0]
        if session == "premarket" and self._premarket_full():
            return []
        if not cands:
            return []
        bars = self._batch_bars(cands)
        thin = [sym for sym in cands if not liquidity_ok(bars.get(sym) or [], session, self.cfg)[0]]
        cands = [sym for sym in cands if sym not in thin]
        if not cands:
            log("learn_pick", result=f"no stock trading actively enough now ({len(thin)} too thin)", session=session)
            return []
        pre, reentry, lower_re = [], set(), set()
        cyc = cycle_of(self.clock())
        for sym in cands:
            m = momentum(bars.get(sym) or [])
            if sym in cooled:
                if not (m and m.get("on") and m.get("vwap_atr") is not None and m["vwap_atr"] <= REENTRY_VWAP_ATR):
                    continue
                # (r79) after a profitable exit (gain locked): back in on the pullback, no new high needed
                won = (self.state.get("exit_won") or {}).get(sym) == cyc
                # (D) after a losing exit: once per stock per day, and only after a new session high
                if not won and (self.state.get("reentered") or {}).get(sym) == cyc and not (
                        session == "regular" and self._cautious()):
                    continue
                hi_exit = (self.state.get("exit_high") or {}).get(sym)
                b_ = bars.get(sym) or []
                hi_now = max((x[1] for x in b_ if x[5] == b_[-1][5]), default=None) if b_ else None
                # (r95, user) cautious day: after a loss, back in only well under the last exit, on a reversal
                # (momentum on again); no new high needed and not limited to once a day (each one lower)
                ex_px = (self.state.get("exit_px") or {}).get(sym)
                lower = (session == "regular" and self._cautious() and ex_px and m.get("close")
                         and m["close"] <= ex_px * (1 - PB.REENTRY_LOWER_PCT / 100))
                if session == "regular" and self._cautious() and not won and not lower:
                    continue
                if not won and not lower and hi_exit is not None and (hi_now is None or hi_now <= hi_exit):
                    continue
                reentry.add(sym)
                if lower and not won:
                    lower_re.add(sym)
            if m:
                pre.append(((bool(m.get("on")), bool(m.get("pullback")), m.get("rel_volume") or 0), sym))
        pre.sort(reverse=True)
        top = [sym for _, sym in pre[:20]]       # (r66) no fallback to any candidate: it bypassed the re-entry rules
        q = self.broker.quotes(list(dict.fromkeys(top + ["SPY"])))
        if q.get("SPY"):
            self._px = {**(getattr(self, "_px", {}) or {}), "SPY": q["SPY"]}
        w, scored, too_dear = weights(self._kind(session)), [], []
        not_leading = 0
        on_blocked: list = []
        for sym in top:
            px = q.get(sym)
            if px and px * 1.003 > cash:
                too_dear.append(sym)
            if not px or px * 1.003 > cash:
                continue
            c = self._ctx(sym, px)
            if not c:
                continue
            f_ = c["features"]
            lead, day, vs = self._leader(sym, px)
            if self._playbook():
                # (r68) leaders are preferred, not required (the trader keeps trading); momentum stays required
                if not f_.get("momentum_on"):
                    not_leading += 1
                    continue
                sp_ = self._spread(sym)
                if session in ("overnight", "premarket"):
                    why_ = overnight_entry_block(sp_, c.get("momentum") or {},
                                                 ON_MAX_SPREAD_PCT if session == "overnight" else PM_MAX_SPREAD_PCT)
                    if why_:
                        on_blocked.append(f"{sym} ({why_})")
                        continue
                defensive = PB.mode(self._kind(session), self._daytype()) == "defensive"
                rank = (-(sp_ if sp_ is not None else 0.01) * 1000) if defensive else ((1 if lead else 0) * 100 + (vs or 0))
                scored.append((score(f_, w), sym, c, day, rank))
                continue
            # (A) a momentum trader's candidates: momentum on, volume rising, leading the market today
            if not f_.get("momentum_on") or f_.get("volume_rising") is False or not lead:
                not_leading += 1
                continue
            scored.append((score(f_, w), sym, c, day, vs))
        if on_blocked and self.clock() - getattr(self, "_onblock_logged", 0) > 900:
            log("overnight_entry_filter" if session == "overnight" else "premarket_entry_filter",
                skipped=len(on_blocked), examples=on_blocked[:6],
                rule=f"spread < {ON_MAX_SPREAD_PCT if session == 'overnight' else PM_MAX_SPREAD_PCT}%, "
                     f"volume < {ON_MAX_REL_VOLUME}x, within {ON_MAX_VWAP_ATR} ATR of VWAP")
            self._onblock_logged = self.clock()
        if too_dear:
            self._cash_short("pick_skipped_cash", ",".join(too_dear[:8]), count=len(too_dear), cash=round(cash, 2),
                             why="candidates priced above the buying power were not considered")
        if not scored:
            if not_leading and self.clock() - getattr(self, "_noleader_logged", 0) > 1800:
                log("learn_pick", result=f"no leaders now: {not_leading} candidate(s) without momentum, rising volume, "
                                         f"or a day gain of {LEADER_MIN_DAY_PCT:.0f}%+ and {LEADER_MIN_VS_SPY:.0f}+ points over SPY",
                    scanned=len(cands), session=session)
                self._noleader_logged = self.clock()
            elif not not_leading:
                log("learn_pick", result="no stock fits the buying power right now", cash=round(cash, 2),
                    scanned=len(cands))
            return []
        # strongest vs SPY first (0.5-point steps); the learned score breaks ties
        scored.sort(key=lambda x: (-(round((x[4] or 0) * 2) / 2), -x[0]))
        out = []
        for sc, sym, c, day, vs in scored[:max(1, n)]:
            self._picks()[sym] = {"symbol": sym, "at": self.clock(), "score": round(sc, 2), "context": c,
                                  "reentry": sym in reentry, "lower_reentry": sym in lower_re, "day_pct": round(day, 2) if day is not None else None,
                                  "vs_spy": round(vs, 2) if vs is not None else None}
            out.append(sym)
            log("learn_pick", ticker=sym, score=round(sc, 2), scanned=len(cands) + len(thin), too_thin=len(thin),
                momentum=c["features"].get("momentum_on"), day_pct=round(day, 2) if day is not None else None,
                vs_spy=round(vs, 2) if vs is not None else None,
                pullback=c["features"].get("pullback_to_trend"), watching=len(self._picks()),
                reentry=sym in reentry,
                levels={k: c["levels"].get(k) for k in ("price", "y_poc", "vwap", "y_vwap", "support")})
        self._save()
        return out

    def _login_watch(self) -> None:
        """(r142) Robinhood login expiry warnings (24 h, 2 h, inside the next regular session), once a minute."""
        if self.clock() - getattr(self, "_login_watch_at", 0) < 60:
            return
        self._login_watch_at = self.clock()
        try:
            from . import robinhood as _R
            reader = getattr(self, "login_expiry_reader", None) or (lambda: _R.login_expiry()[0])
            w = self.state.setdefault("login_warned", {})
            for x in _R.expiry_warnings(reader(), self.clock(), w):
                log("login_expiring", by="Robinhood", **x,
                    effect="log in again before then (python -m trader restart opens the login)")
                print(chr(10) + f"*** ROBINHOOD LOGIN EXPIRES {x['expires']} ({x['when']}) ***" + chr(10))
            self._save()
        except Exception as e:
            log("login_watch_error", error=repr(e)[:120])

    def tick(self, session: str | None, candidates: list) -> None:
        """One loop: exits, then buys; the reading that only shows whether the ref_id is kept comes last."""
        self._one_loop(session, candidates)
        self._check_ref(session)

    def _one_loop(self, session: str | None, candidates: list) -> None:
        for line in self.state.pop("tell", None) or []:
            _tell(line)                                # (r164, RULES.md O9) what the start found
            self._save()
        self._login_watch()
        if session not in self.cfg["sessions"]:
            return
        from .common import CLOSE_FILE
        closing = CLOSE_FILE.exists()                  # (r165) one answer for the whole loop: buys are cancelled before the sales
        try:
            positions = self._read_positions()
        except Exception:
            self._look_up_orders({})                   # (r162, O6) the user is told also when the account cannot be read
            self._cancel_buys({}, closing)
            self._check_pending_sells(None)
            raise
        self._stale = False
        self._look_up_orders(positions)
        self._late_orders(positions)
        self._cancel_buys(positions, closing)
        self._watch_buys(positions)
        self._late_sales(positions)
        # adopt shares in the account that the trader isn't tracking (e.g. bought before a restart)
        for sym, pos in positions.items():
            if sym not in self.state["positions"] and pos.qty >= 1:
                late, new_ = (self.state.get("gave_up") or {}).get(sym), False
                if self.clock() - (self.state.get("cooldown") or {}).get(sym, -1e18) < ADOPT_AFTER_SELL_S:
                    new_ = bool(late) and self._late_arrived(sym, late, pos)
                    if not new_:
                        continue                       # (r149) just sold by the trader: the account list lags the fill
                if new_ or late and self._late_is_ours(sym, late, pos):
                    # (r162, RULES.md O6) shares of an order given up arrive after all: under its setup's exits, not manual
                    self._take_late(sym, late, pos, (late.get("given_up") or {}).get("id"))
                    continue
                self._adopt(sym, pos)
        self._check_pending_sells(positions)
        if self._stale:                                # a sale was booked or given up: compare with the account as it is now
            try:
                positions = self._read_positions()
            except Exception as e:
                self._trouble("account", e)
        self._missed_sales()
        if self._playbook() and self.clock() - getattr(self, "_guard_at", 0) >= 300:
            self._guard_at = self.clock()             # (r114) day start / peak tracked all day, not only at buys
            try:
                self._guard_ok()
            except Exception as e:
                log("guard_error", error=repr(e)[:120])
        # a position missing from the account: still filling (wait up to 10 min), or sold outside
        for sym, p in list(self.state["positions"].items()):
            if p.get("selling") or p.get("unsure"):
                continue
            if sym in positions and p.get("seek"):
                # (r164, RULES.md O6) the order is not listed yet: the exits work, quantity and rest are settled once it is known
                p["missing"], p["filled"], p["entry"] = 0, True, positions[sym].avg_cost or p["entry"]
                p["qty"] = max(p.get("qty") or 1, positions[sym].qty)
                continue
            if sym in positions:
                p["missing"] = 0
                real = positions[sym].avg_cost
                if not p.get("cost_confirmed") and real:
                    if abs(real - p["entry"]) > 1e-9:
                        log("entry_corrected", ticker=sym, recorded=p["entry"], robinhood_avg_cost=real)
                    p["entry"], p["cost_confirmed"] = real, True
                    got_ = float(positions[sym].qty)
                    if p.get("ekind") in SU.BY_EKIND and got_ < float(p.get("qty") or 1):
                        # (r107) a setup buy of several shares filled only in part: keep what filled, cancel the rest
                        # (setups do not chase: the gap-down edge is gone within minutes of the open)
                        wanted, p["qty"] = p.get("qty"), int(got_) if got_.is_integer() else got_
                        if self._buy_open(p):          # (r166) asked again until it is listed as ended (`_cancel_buys`)
                            self._start_cancel(p, "filled in part")
                            self._cancel_buy(sym, p, positions, closing)
                            ok_ = bool(p.get("buy_over"))
                        else:
                            ok_ = bool(p.get("buy_over")) or (
                                self.broker.cancel_order(p.get("buy_order")) if hasattr(self.broker, "cancel_order")
                                and not hasattr(self.broker, "order_status") else False)
                        log("buy_partial", ticker=sym, wanted=wanted, filled=got_, rest_cancelled=ok_)
                    self._save()
                elif p.get("cost_confirmed") and not p.get("selling"):
                    part = p.get("part_sold") or {"at": -1e18, "qty": 0}
                    if not (p["qty"] < positions[sym].qty <= p["qty"] + part["qty"]
                            and self.clock() - part["at"] < ADOPT_AFTER_SELL_S):      # the account list lags the fill
                        self._sync_manual(sym, p, positions[sym])
                p["filled"] = True
                if p.get("more") and positions[sym].qty >= p["more"] - 1e-6:
                    p.pop("more")
                continue
            if not p.get("filled") and (p.get("buy_cancel") or self.clock() - p.get("at", 0) < 600):
                continue                              # order still filling: don't treat it as closed
            if not self._gone(p):                     # confirm on several fresh reads before believing it
                continue
            if not p.get("filled"):
                # (r141) a buy that never filled is not a trade: cancel its order at Robinhood (it stayed open
                # all day before: 12-03 COIN gap-down limit $95.70) and drop it without a closed-trade record
                # (r166, O4) not dropped: its cancel goes on, or its shares arrived. It is not a trade either way
                self._drop_unfilled(sym, p, "buy order not filled in 10 minutes: cancelled, no trade")
                continue
            fill = self._outside_sale(sym, p)
            self._closed(sym, fill, "closed outside the trader (sold by hand)" if fill
                         else "no longer in the account (closed outside the trader, or never filled)")
        pb = self._playbook()
        if pb:
            self._cancel_unfilled()
        elif any(not p.get("filled") for p in self.state["positions"].values()):
            return                                    # wait for the fill before anything new
        n_before = len(self.state["positions"])
        for sym, p in list(self.state["positions"].items()):
            if p.get("kind") == "adopted" and not p.get("rebuild_tried"):
                self._rebuild(sym, p)
        picks = self._picks()
        for s_ in [s_ for s_ in picks if s_ in self.state["positions"]]:
            picks.pop(s_)
        wanted = list(self.state["positions"]) + list(picks) + ["SPY", "QQQ"]
        self._px = self.broker.quotes(list(dict.fromkeys(wanted))) if wanted else {}   # ONE request per loop
        if closing and self._close_all(session, positions):
            return                                    # (r118) closing everything: nothing else this loop
        if pb:
            self._rollover(session)
            self._reopen_track(session)
        rule = friday_rule(self.et_now(), playbook=pb)
        if rule == "flatten":                          # never hold over the weekend ...
            setups_ = pb and self._entry_mode() != "playbook"
            if setups_:
                # (r145) the setups first: the sell-off check (15:50) may hand today's gap-down pick over (r109)
                # before the weekend sale. It used to run after it, so the handover never fired on a Friday or
                # the day before a holiday (6 of 24 handovers in the replay, data/research/review/handover_r137.out)
                self._run_setups(session, rule)
            for sym in list(self.state["positions"]):
                p_ = self.state["positions"].get(sym, {})
                if SU.holds_overnight(p_.get("ekind")):
                    if p_.get("filled") and pb:
                        self._hold_safe(sym, p_, session)   # ... except multi-day setups (r101): own exit rule
                    continue
                px = self._px.get(sym)
                if px and not p_.get("selling"):
                    self._sell(sym, px, "Friday close: no positions over the weekend", session, protective=True)
            self._raise_trouble()
            return
        for sym, p in list(self.state["positions"].items()):
            if p.get("filled") or not pb:
                self._hold_safe(sym, p, session)
        self._raise_trouble()
        # (r115, user) the momentum research (day type, shadow trades) is off while the tested setups trade:
        # 902 shadow trades lost under every exit tested and no evolved strategy was ever adopted
        momentum = not pb or self._entry_mode() == "playbook"
        if pb and momentum:
            self._market(candidates)                   # (r68) day type: up / neutral / down
        if momentum:
            self._shadow_step()                        # (r67) virtual trades keep learning ...
            self._shadow_scan(candidates, session)     # ... even when the guards below block real buys
        protected = self._day_guard()                  # day's total (realized + open), logged every 5 min
        if pb:
            if self._entry_mode() != "playbook":
                # (r99/r101, user) entries only from tested setups (setups.py), several side by side;
                # regular hours only; nothing is bought in premarket, after hours or overnight
                self._run_setups(session, rule)
                return
            self._playbook_buys(candidates, session, rule, protected, n_before, picks)
            return
        if rule == "no_buys":
            return                                     # Friday afternoon: too late for new trades
        if protected:
            return                                     # the day's gains are protected: no new buys
        if self._window_guard():
            return                                     # this time of day has a losing record
        if self._breadth_guard(candidates):
            return                                     # (C) weak market: few stocks up on the day
        if len(self.state["positions"]) < n_before:
            return                                   # just closed a trade: no re-entry in the same moment
        if len(self.state["positions"]) >= allowed_stocks(self.cfg):
            return
        # several candidates are watched at once (not one at a time for up to an hour); still at most
        # ONE buy per loop, and nothing new until that buy has filled
        want = min(self.max_picks(), allowed_stocks(self.cfg) - len(self.state["positions"]))
        if len(picks) < want and self.clock() >= getattr(self, "_next_scan", 0):
            if not self.pick_many(candidates, session, want - len(picks)):
                self._next_scan = self.clock() + PICK_RESCAN_SECONDS
        n0 = len(self.state["positions"])
        for sym in sorted(picks, key=lambda s_: -(picks[s_].get("score") or 0)):
            if sym in picks:
                self._maybe_enter(picks[sym], session)
            if len(self.state["positions"]) > n0:
                break

    def _read_positions(self) -> dict:
        """The positions, and which account reading they come from (`_read_at`; 0: an old one, no new one was possible)."""
        got = self.broker.positions()
        self._reads = getattr(self, "_reads", 0) + 1   # a broker that does not say when it read: always new
        self._read_at = getattr(self.broker, "_pf_time", self._reads)
        return got

    def _gone(self, p) -> bool:
        """(r165, RULES.md X12) The last reading does not show this position's shares. True once 3 new readings in a row did not."""
        if self._read_at and self._read_at != p.get("missing_at"):
            p["missing"], p["missing_at"] = p.get("missing", 0) + 1, self._read_at
        if p.get("missing", 0) >= 3:
            return True
        if hasattr(self.broker, "_pf_time"):
            self.broker._pf_time = 0.0
        self._save()
        return False

    def _late_is_ours(self, sym, late, pos) -> bool:
        """(r162, r164, RULES.md O6) Shares of a stock whose order was given up: the pick's, unless other orders explain all of them,
        or the pick has sold all that the order bought."""
        g = late.get("given_up") or {}
        try:
            res = self._find_given_up(sym, late)
            if res["state"] == "yes" and not g.get("id"):
                g["id"] = res["id"]                    # known now: its rest is cancelled however late it is
            if res.get("filled"):
                return self._late_left(late, res["filled"]) > 1e-6
            if res["state"] in ("yes", "absent", "no"):
                n_ = res["others"]
                return n_["buy"][0] - n_["sell"][0] < pos.qty - 1e-6
        except Exception:
            pass
        return not g.get("manual") and pos.qty <= self._late_left(late, float(g.get("qty") or late.get("qty") or 0))

    def _adopt(self, sym, pos) -> None:
        """Shares no setup bought: followed from now on."""
        late = ((self.state.get("gave_up") or {}).get(sym) or {}).get("given_up")
        if late:
            late["manual"] = True                      # (r164, O6) the search for the trader's own order goes on all the same
        c = self._ctx(sym, pos.avg_cost)
        self.state["positions"][sym] = {"entry": pos.avg_cost, "at": self.clock(), "kind": "adopted", "qty": pos.qty,
                                        "entry_context": c or {"features": {}, "levels": {}},
                                        "last_assess": 0, "id": f"{sym}-{int(self.clock())}", "filled": True}
        if self._playbook():
            # (r111, user) bought by hand or transferred in: kept, with the sell-off stop under the average
            self.state["positions"][sym].update({"ekind": SU.MANUAL.EKIND, "policy": SU.MANUAL.POLICY, "cost_confirmed": True})
            log("learn_adopt", ticker=sym, qty=pos.qty, avg_cost=pos.avg_cost, stop=SU.MANUAL.stop_px(pos.avg_cost),
                note=f"kept until you sell it; sold only at -{SU.MANUAL.STOP_PCT:.0f}% under the average cost "
                     f"(regular hours); shares added later move the average and the stop")
        else:
            log("learn_adopt", ticker=sym, qty=pos.qty, avg_cost=pos.avg_cost,
                note="managed from now on (profit-taking, trailing stop)")
        self._save()

    def _close_all(self, session, positions) -> bool:
        """(r118) `python -m trader close`: sell every position at the bid (protective); the setups then carry on
        as usual. Returns True while closing. (r165, RULES.md O10) A buy that is not known to have ended is cancelled first
        (`_cancel_buys`), then what arrived is sold; done only when no buy is open any more."""
        from .common import CLOSE_FILE
        if not CLOSE_FILE.exists():
            return False
        req = read_json(CLOSE_FILE, {}) or {}
        if not req.get("started"):
            req["started"] = self.clock()
            write_json(CLOSE_FILE, req)
            log("CLOSE_ALL", by="you (python -m trader close)", positions=sorted(self.state["positions"]))
        left = [s_ for s_ in self.state["positions"]] + [s_ for s_ in positions if s_ not in self.state["positions"]]
        if not left:
            if any(self._late_open(x.get("given_up") or {}) for x in (self.state.get("gave_up") or {}).values()):
                return True                            # `_late_buy` is cancelling it
            CLOSE_FILE.unlink(missing_ok=True)
            log("close_all_done", effect="every position sold; the setups carry on as usual")
            return False
        for sym in left:
            p_ = self.state["positions"].get(sym)
            if p_ is None or p_.get("selling"):
                continue
            seek = p_.get("seek")                      # shares there, the order not listed: looked for as long as O6 does
            if p_.get("unsure") or self._buy_open(p_) or (seek and self.clock() - seek["since"] < UNSURE_GIVE_UP_S):
                if p_.get("filled"):
                    self._hold_safe(sym, p_, session)  # what arrived waits for the cancel, its stop doesn't
                continue
            if not p_.get("filled"):
                continue                               # the shares of an ended buy are not in the account yet
            px = (self._px or {}).get(sym) or (self.broker.quotes([sym]) or {}).get(sym)
            if px:
                self._sell(sym, px, "closed by you (python -m trader close)", session or "regular", protective=True)
        return True

    def _entry_mode(self) -> str:
        """(r99) 'gapdown' (default: tested setups, see setups.py) or 'playbook' (the r68-r98 momentum entries)."""
        return (self.cfg.get("management") or {}).get("entry_mode", "gapdown")

    def _run_setups(self, session, rule) -> None:
        """(r101) Each enabled setup checks its own signal; Friday's no-buy/flatten window only lets setups that
        hold overnight buy (their entry is at the close)."""
        try:                                          # (r139, user) SPY +3% rally record, once a day after the close
            from . import rallies as RL
            RL.daily(self)
        except Exception as e:
            log("rally_error", error=repr(e)[:160])
        if "gapdown" in SU.ON_HOLD:
            self._gapdown_housekeeping()              # (r154) the sell-off list needs the daily member-list refresh
        for name in SU.enabled(self.cfg):
            su = SU.SETUPS[name]
            if rule in ("no_buys", "flatten") and not su.HOLDS_OVERNIGHT:
                if name == "gapdown":
                    self._gapdown_housekeeping()
                continue
            try:
                su.run(self, session)
            except Exception as e:
                log("setup_error", setup=name, error=repr(e)[:200])

    def _gapdown_housekeeping(self) -> None:
        """Daily member-list refresh still runs when gap-down entries are blocked (Friday evening)."""
        day_ = self.et_now().date().isoformat()
        if self._et_hm() >= GD.POOL_REFRESH_HM and self.state.get("gd_pool_day") != day_:
            self.state["gd_pool_day"] = day_
            changed, summary = GD.refresh_pool(getattr(self, "gd_pool_fetch", None), day_)
            log("gapdown_pool", changed=changed, summary=summary)
            self._save()

    def _gapdown(self, session) -> None:
        """(r99) From 8:00 build the day's list of volatile S&P 1500 stocks (20-day range >= GD.MIN_RANGE_PCT);
        at 9:30 on a market gap-down day (SPY <= GD.SPY_GAP_MAX) pick the GD.N_PICKS most volatile stocks
        that gapped down <= GD.STOCK_GAP_MAX; (r110) each is bought GD.DIP_PCT under its 9:30 price or at GD.BUY_AT_HM. They are sold at GD.SELL_HM (see _hold)."""
        hm, cyc = self._et_hm(), cycle_of(self.clock())
        day_ = self.et_now().date().isoformat()
        if hm >= GD.POOL_REFRESH_HM and self.state.get("gd_pool_day") != day_:
            # (r100) S&P 1500 member list refreshed once a day after the close (free: Wikipedia, no Claude)
            self.state["gd_pool_day"] = day_
            changed, summary = GD.refresh_pool(getattr(self, "gd_pool_fetch", None), day_)
            log("gapdown_pool", changed=changed, summary=summary)
            self._save()
        st_ = self.state.setdefault("gd", {})
        if session in ("premarket", "regular") and hm >= GD.PREP_FROM and st_.get("cycle") != cyc:
            loader = getattr(self, "gd_ranges_loader", None) or GD.yahoo_ranges
            try:
                ranges = loader(GD.pool()) or {}
            except Exception as e:
                log("gapdown_error", error=repr(e)[:160])
                ranges = {}
            vol = GD.volatile(ranges)
            st_.clear()
            st_.update({"cycle": cyc, "ranges": {s_: round(ranges[s_], 2) for s_ in vol}, "done": False, "bought": []})
            log("gapdown_list", stocks=len(vol), of=len(ranges), most_volatile=vol[:8],
                rule=f"20-day range >= {GD.MIN_RANGE_PCT}%; bought only if SPY opens <= {GD.SPY_GAP_MAX}%")
            record("gapdown_list", ranges=st_["ranges"])         # (r160) the names, for the audit
            self._save()
        if session != "regular" or st_.get("done") or not (GD.ENTRY_FROM <= hm < GD.ENTRY_UNTIL):
            return
        if st_.get("cycle") != cyc or not st_.get("ranges"):
            return
        if st_.get("order") is not None:
            spy_gap = st_["spy_gap"]                      # (r143) the signal is decided once at the open (12-04:
            # SPY -0.72% at 9:30, a re-check at 9:32 saw -0.49% and called off 2 of the 3 picks)
        else:
            q = self.broker.quotes(["SPY"]) or {}
            spy_gap = GD.gap_pct(q.get("SPY"), self.broker.prev_close("SPY"))
        if spy_gap is None:
            return                                        # no SPY quote yet: try again next loop
        if not GD.market_ok(spy_gap):
            log("gapdown_no_signal", spy_gap=round(spy_gap, 2), needs=GD.SPY_GAP_MAX, effect="no buys today")
            st_["done"] = True
            self._save()
            return
        syms = list(st_["ranges"])
        px, errs_ = {}, []
        for k in range(0, len(syms), 50):
            try:
                px.update(self.broker.quotes(syms[k:k + 50]) or {})
            except Exception as e:                    # (r149) one bad batch must not end the whole check
                errs_.append(repr(e)[:120])
        self._px = {**(getattr(self, "_px", {}) or {}), **px}
        bought = st_.setdefault("bought", [])
        if st_.get("order") is None:
            have_ = sum(1 for s_ in syms if px.get(s_))
            if have_ < SO.MIN_COVERAGE * len(syms):
                # (r149) the candidates are fixed once: never from part of the list (12-10 sell-off: A-B stocks only)
                if self.clock() - st_.get("wait_logged", 0) >= 60:
                    st_["wait_logged"] = self.clock()
                    log("gapdown_wait", spy_gap=round(spy_gap, 2), quotes=have_, of=len(syms), errors=errs_[:2],
                        effect=f"candidates fixed only with quotes for >= {SO.MIN_COVERAGE:.0%} of the list; retrying")
                return
            # (r110) the candidates and their reference prices are fixed at the first look after 9:30
            gaps = {s_: GD.gap_pct(px.get(s_), self.broker.prev_close(s_)) for s_ in syms}
            order = GD.picks(gaps, st_["ranges"], n=len(syms))
            st_["order"] = order
            st_["ref"] = {s_: px[s_] for s_ in order}
            st_["gaps"] = {s_: round(gaps[s_], 2) for s_ in order}
            st_["spy_gap"] = round(spy_gap, 2)
            log("gapdown_signal", spy_gap=round(spy_gap, 2), candidates=len(order),
                first=[f"{s_} {gaps[s_]:+.1f}%" for s_ in order[:6]],
                entry=f"each pick is bought {GD.DIP_PCT}% under its price now, or at "
                      f"{GD.BUY_AT_HM // 60}:{GD.BUY_AT_HM % 60:02d}, whichever comes first")
        order, ref, late, waiting = st_["order"], st_["ref"], hm >= GD.BUY_AT_HM, 0
        for s_ in order:
            if len(bought) + waiting >= GD.N_PICKS:
                break
            pos_ = self.state["positions"].get(s_)
            if late and pos_ and pos_.get("ekind") == "gapdown" and not pos_.get("filled") and s_ in bought:
                # (r141) a dip order not filled by the cut-off (the price bounced away from the limit) is
                # cancelled and the pick bought at the cut-off price, as the rule says (12-03 COIN: limit at the
                # ask on a -2.5% dip, never filled, the pick was lost)
                sent_ = dt.datetime.fromtimestamp(pos_.get("at") or 0, SO.NY)
                if self._drop_unfilled(s_, pos_, "dip order not filled by the cut-off: cancelled, bought now",
                                       again=sent_.hour * 60 + sent_.minute < GD.BUY_AT_HM):     # (r166) a dip order for sure (P31)
                    if s_ in bought:                   # (r166) else `_buy_ended` has freed its place already
                        bought.remove(s_)
                else:
                    continue
            if s_ in bought or s_ in self.state["positions"]:
                if s_ not in bought and s_ not in st_.setdefault("held_logged", []):
                    st_["held_logged"].append(s_)      # (r160) for the audit of rule L3
                    log("gapdown_skip", ticker=s_, reason=f"already held ({self.state['positions'][s_].get('ekind')})",
                        effect="the next pick is bought instead")
                continue
            p_ = px.get(s_)
            if not p_:
                waiting += 0 if late else 1
                continue
            dip = GD.entry_due(ref[s_], p_, hm)
            if not dip:
                waiting += 1                             # keeps its place: bought on the dip or at the cut-off
                continue
            self._bt_ref = {s_: ref[s_]}
            self._buy_throttled = False
            if self._buy_now(s_, p_, session, "gapdown",
                             f"market gap-down day (SPY {st_['spy_gap']:+.2f}%): {s_} gapped {st_['gaps'][s_]:+.2f}%, "
                             f"20-day range {st_['ranges'][s_]:.1f}%; {dip} (9:30 price ${ref[s_]:.2f})",
                             None, GD.SPREAD_CAP):
                bought.append(s_)
            elif self._buy_throttled:
                break                                    # (r159, RULES.md O2) rate limit: same pick on the next loop
            elif not late:
                waiting += 1                             # not filled yet (cash wait, spread): tried again next loop
        pending_ = [s_ for s_ in bought if not (self.state["positions"].get(s_) or {}).get("filled", True)]
        if (len(bought) >= GD.N_PICKS and not pending_) or hm >= GD.ENTRY_UNTIL - 1:
            st_["done"] = True                           # (r141) not while a dip order is still unfilled
        self._save()

    def _playbook_buys(self, candidates, session, rule, reduced, n_before, picks) -> None:
        """(r68) New buys under the playbook: never switched off, only sized. Full mode (regular hours,
        up/neutral day): up to 15 positions, opening setups first, then momentum with patient exits. Defensive
        mode (down day, extended hours): up to 3 positions, tightest spreads, bid orders, fast exits. Giving
        back half the day's best total cuts the limit to 3 instead of stopping."""
        if rule == "no_buys":
            return
        if any(not p.get("filled") for p in self.state["positions"].values()):
            return                                     # one pending order at a time
        if len(self.state["positions"]) < n_before:
            return
        group = self._kind(session)
        md = PB.mode(group, self._daytype())
        max_pos = min(PB.MAX_POSITIONS[md], allowed_stocks(self.cfg))
        if reduced:
            max_pos = min(max_pos, PB.MAX_POSITIONS["defensive"])
        if session == "premarket" and PB.starter_from(self._pm_anchor()) <= self._et_hm() < PB.PREMARKET_WINDOW[1]:
            max_pos = max(max_pos, PB.PREMARKET_STARTERS)
        if len(self.state["positions"]) >= max_pos:
            return
        if self._opening(candidates, session, max_pos):
            return
        if self._waiting_to_stabilize(session):
            return                                       # (r80) risk-off open: wait for QQQ to stop drifting
        if self._reopen_wait(session):
            return                                       # (r81) 18:00 futures reopen: wait for the dip to prove fake
        boost = PB.morning_boost(self._et_hm(), md, session)
        want = min(PB.MORNING_MAX_PICKS if boost else self.max_picks(), max_pos - len(self.state["positions"]))
        if boost and not getattr(self, "_morning_logged", None) == cycle_of(self.clock()):
            log("morning_boost", picks=PB.MORNING_MAX_PICKS, rescan_s=PB.MORNING_RESCAN_SECONDS,
                why="10:00-11:30 on an up/neutral day: more candidates watched (user, r94)")
            self._morning_logged = cycle_of(self.clock())
        if len(picks) < want and self.clock() >= getattr(self, "_next_scan", 0):
            if not self.pick_many(candidates, session, want - len(picks)):
                self._next_scan = self.clock() + (PB.MORNING_RESCAN_SECONDS if boost else PICK_RESCAN_SECONDS)
        n0 = len(self.state["positions"])
        for sym in sorted(picks, key=lambda s_: -(picks[s_].get("score") or 0)):
            if sym in picks:
                self._maybe_enter(picks[sym], session)
            if len(self.state["positions"]) > n0:
                break

    def _day_guard(self) -> bool:
        """Day's total = realized (this cycle) + open positions at current prices. Logged every 5 min.
        Once the best total reached PROTECT_MIN_BEST_USD and half of it is given back: no new buys
        until the next cycle (open positions are still managed)."""
        cyc = cycle_of(self.clock())
        d = self.state.get("day") or {}
        if d.get("cycle") != cyc:
            d = {"cycle": cyc, "best": 0.0, "best_at": None, "stopped": None}
        if self.clock() - d.get("realized_at", 0) > 60:
            d["realized"] = round(sum(float(t.get("pnl") or 0) for t in trades()
                                      if t.get("exit") and t.get("closed") and cycle_of(t["closed"]) == cyc), 2)
            d["realized_at"] = self.clock()
        px = getattr(self, "_px", {}) or {}
        open_ = sum((px[s_] - p["entry"]) * float(p.get("qty", 1)) for s_, p in self.state["positions"].items()
                    if px.get(s_) and p.get("filled"))
        total = round(d["realized"] + open_, 2)
        if total > d["best"]:
            d["best"], d["best_at"] = total, self.clock()
        d["total"], d["open"] = total, round(open_, 2)
        if self.clock() - d.get("logged", 0) >= 300:
            log("learn_equity", cycle=cyc, realized=d["realized"], open=round(open_, 2), total=total, best=d["best"],
                positions=len(self.state["positions"]))
            d["logged"] = self.clock()
        mn = float((self.cfg.get("management") or {}).get("learn_protect_min_usd", PROTECT_MIN_BEST_USD))
        gb = float((self.cfg.get("management") or {}).get("learn_protect_giveback", PROTECT_GIVEBACK))
        if not d.get("stopped") and d["best"] >= mn and total <= d["best"] * (1 - gb):
            d["stopped"] = f"best ${d['best']:+.2f}, now ${total:+.2f}: gave back {gb:.0%}"
            if not self._playbook() or self._entry_mode() == "playbook":      # (r160) the setups do not use it: not reported
                log("buys_stopped" if not self._playbook() else "positions_reduced",
                    why=f"protecting the day's gains ({d['stopped']})",
                    effect=("no new buys until the next trading day; open positions still managed" if not self._playbook()
                            else "at most 3 positions for the rest of the day; trading continues"))
        self.state["day"] = d
        return bool(d.get("stopped"))

    def _breadth_guard(self, candidates: list) -> bool:
        """(C) Share of the watched universe trading above yesterday's close, checked every 5 min. Under
        25% (11-10 at 10:30: 9 of 68): at most 3 open positions."""
        if self.clock() - getattr(self, "_breadth_at", -1e9) >= BREADTH_EVERY_SECONDS and candidates:
            self._breadth_at = self.clock()
            up = n = 0
            syms = list(dict.fromkeys(candidates))[:150]
            for k in range(0, len(syms), 50):
                q = self.broker.quotes(syms[k:k + 50]) or {}
                for s_, px in q.items():
                    f = getattr(self.broker, "prev_close", None)
                    pc = f(s_) if f else None
                    if pc and px:
                        n += 1
                        up += px > pc
            self._breadth = (up / n, up, n) if n >= 10 else None
        b = getattr(self, "_breadth", None)
        if not b or b[0] >= BREADTH_MIN or len(self.state["positions"]) < BREADTH_MAX_POSITIONS:
            return False
        key = f"{cycle_of(self.clock())} breadth"
        if self.state.get("breadth_logged") != key:
            log("buys_limited", why=f"weak market: {b[1]} of {b[2]} stocks up on the day ({b[0]:.0%}, under "
                                    f"{BREADTH_MIN:.0%}): at most {BREADTH_MAX_POSITIONS} positions")
            self.state["breadth_logged"] = key
            self._save()
        return True

    def _window_guard(self) -> bool:
        """Time windows (open, morning, midday, ...) with a losing record of their own: at most
        WINDOW_LOSING_MAX positions open while in that window, so it still learns there, but little."""
        name = window_of(self.clock())
        if self.clock() - getattr(self, "_win_at", -1e9) > 60:
            self._win, self._win_at = window_record(), self.clock()
        rec = self._win.get(name)
        if not rec or rec["n"] < WINDOW_MIN_TRADES or rec["net"] >= 0:
            return False
        if len(self.state["positions"]) < WINDOW_LOSING_MAX:
            return False
        key = f"{cycle_of(self.clock())} {name}"
        if self.state.get("window_logged") != key:
            log("buys_limited", window=name, record=f"{rec['n']} trades, net ${rec['net']:+.2f}",
                why=f"this time of day loses so far: at most {WINDOW_LOSING_MAX} positions while in it")
            self.state["window_logged"] = key
            self._save()
        return True

    def _maybe_enter(self, pk, session=None):
        sym = pk["symbol"]
        if self._buy_paused(sym):
            return                                       # (r165, RULES.md B6)
        px = (getattr(self, "_px", {}) or {}).get(sym)
        if px is None:
            px = self.broker.quotes([sym]).get(sym)           # a new pick, not in this loop's batch
        if not px:
            return
        c = self._ctx(sym, px)
        if not c:
            return
        f = c["features"]
        m = c.get("momentum") or {}
        waited = (self.clock() - pk["at"]) / 60
        good = f.get("momentum_on") and f.get("pullback_to_trend") and not f.get("inside_lvn")
        if self._playbook() and PB.mode(self._kind(session), self._daytype()) == "defensive" and f.get("momentum_on"):
            good = True        # (r71) defensive learning trades: momentum is enough, fast exits manage the risk
        if pk.get("reentry"):                            # (d) back in after an exit: deep pullback only
            good = good and m.get("vwap_atr") is not None and m["vwap_atr"] <= REENTRY_VWAP_ATR
            if not good:
                if waited >= EXPLORE_AFTER_MIN:
                    self._drop_pick(sym)
                    self._save()
                return
        if not good and waited < EXPLORE_AFTER_MIN:
            return
        if not good and not f.get("momentum_on"):
            log("learn_repick", ticker=sym, why="no momentum after 60 min: looking at other stocks")
            self._drop_pick(sym)                         # don't buy a stock without momentum; pick another
            self.state.setdefault("cooldown", {})[sym] = self.clock()
            self._save()
            return
        if not good and (m.get("vwap_atr") is None or m["vwap_atr"] > VWAP_MAX_ATR):
            # (a) no exploration buys at the highs: an extended stock that never came back toward VWAP
            log("learn_repick", ticker=sym, why=f"extended ({m.get('vwap_atr') or 0:.1f} ATR above VWAP) for 60 min: "
                                                "not buying at the high; looking at other stocks")
            self._drop_pick(sym)
            self.state.setdefault("backoff", {})[sym] = self.clock() + FAILED_BUY_BACKOFF_MIN * 60
            self._save()
            return
        sp = self._spread(sym)
        cap = float(((self.cfg.get("management") or {}).get("spread_max") or SPREAD_MAX).get(self._kind(session),
                                                                                            SPREAD_MAX[self._kind(session)]))
        if sp is not None and sp > cap:                  # (e) wide quote: wait (the pick stays watched)
            last = (self.state.setdefault("spread_logged", {})).get(sym, 0)
            if self.clock() - last > 1800:
                log("buy_waiting", ticker=sym, why=f"spread {sp:.2%} is over the {cap:.2%} cap ({self._kind(session)} hours)")
                self.state["spread_logged"][sym] = self.clock()
            return
        atr_pct = (m.get("atr") or 0) / px if px else 0
        r_max = float((self.cfg.get("management") or {}).get("spread_atr_max", SPREAD_ATR_MAX))
        if sp is not None and atr_pct > 0 and sp > r_max * atr_pct and not (self._playbook() and self._kind(session) == "extended"):
            # (r64) the spread must be small next to the stock's normal 5-minute move; overnight on 11-10 it was
            # 1-3x the move, so every normal wiggle triggered an exit that lost the spread (8 of 8 trades)
            last = (self.state.setdefault("spread_logged", {})).get(sym, 0)
            if self.clock() - last > 1800:
                log("buy_waiting", ticker=sym, why=f"spread {sp:.2%} is over half the normal 5-min move "
                                                   f"({atr_pct:.2%}): a wiggle would cost the spread")
                self.state["spread_logged"][sym] = self.clock()
            return
        lead, day, vs = self._leader(sym, px)
        if not lead and not self._playbook():           # (A) faded since it was picked
            log("learn_repick", ticker=sym, why=f"no longer leading (day {day:+.1f}%, {vs:+.1f} vs SPY)")
            self._drop_pick(sym)
            self._save()
            return
        recent = [t_ for t_ in self.state.get("buy_times", []) if self.clock() - t_ < PACE_WINDOW_MIN * 60]
        # (r96, user) cautious day: a lower re-entry after a stop replaces a closed position, not a new bet
        skip_pace = bool(pk.get("lower_reentry")) and session == "regular" and self._cautious()
        if skip_pace and len(recent) >= PACE_MAX_BUYS:
            log("pace_skipped", ticker=sym, why="cautious-day re-entry >= 0.5% under the last exit (r96)")
        if len(recent) >= PACE_MAX_BUYS and not skip_pace:                # (B) pacing
            if self.clock() - self.state.get("pace_logged", 0) > 300:
                log("buy_paced", ticker=sym, why=f"{len(recent)} buys in the last {PACE_WINDOW_MIN} min: waiting")
                self.state["pace_logged"] = self.clock()
            return
        cash_now = self.broker.cash()
        if px * 1.003 > cash_now:
            self._cash_short("buy_skipped_cash", sym, price=px, cash=round(cash_now, 2),
                             why="ready to buy, but one share costs more than the buying power")
            return
        if hasattr(self.broker, "_pf_time"):
            self.broker._pf_time = 0.0                    # fresh account read right before buying
        if sym in self.broker.positions():
            log("buy_skipped", ticker=sym, why="already held in the account: adopting it instead of buying more")
            self._drop_pick(sym)
            self._save()
            return
        bars_now = (self._bars_cache.get(sym) or (None, None))[1] or []
        liq_ok, liq_why = liquidity_ok(bars_now, session, self.cfg) if bars_now else (True, "")
        if not liq_ok:
            log("buy_skipped", ticker=sym, why=f"trading too thin right now: {liq_why}")
            self._drop_pick(sym)                           # pick a more active stock
            self._save()
            return
        kind = ("re-entry (deep pullback)" if pk.get("reentry") else
                "pullback in momentum" if good else "momentum, no pullback (exploration)")
        bid, ask = self._bid_ask(sym)
        limit = round_px(min(ask, px * (1 + cap)) if ask and sp is not None else px * 1.002)   # pay the ask, capped
        passive = None
        if self._playbook() and bid and sp is not None:
            # (r68) momentum and defensive entries rest at the bid (11-06..11-10: halved the loss of entries
            # without an edge; breakouts still pay the ask). (r71) after half the wait the order moves to the
            # midpoint, then it is cancelled: on 11-10 after hours two bid orders never filled.
            limit = round_px(bid)
            passive = self.clock() + PB.PASSIVE_WAIT_MIN[self._kind(session)] * 30
        want, why_q = shares_per_position()
        qty = max(1, min(want, int(self.broker.cash() // (px * 1.003))))     # never more than buying power allows
        if qty < want:
            self._cash_short("size_cut_cash", sym, wanted=want, bought=qty, cash=round(self.broker.cash(), 2),
                             why="fewer shares than the size rule: buying power")
        rec = self._new_order(sym, "buy", qty, limit)
        r = self._send(rec, session or "regular")
        log("ORDER " + ("sent" if r.ok else "FAILED"), ticker=sym, side="buy", qty=qty, limit=limit, size=why_q,
            session=session, ref=rec["ref"],
            why=f"learning mode: {kind} entry (bullish {bullish(f)}, support {c['levels'].get('support')})",
            note=r.message[:100])
        if not r.ok:
            self.state.setdefault("backoff", {})[sym] = self.clock() + FAILED_BUY_BACKOFF_MIN * 60
            self._drop_pick(sym)                          # try another stock; this one rests for an hour
            self._save()
            log("buy_backoff", ticker=sym, minutes=FAILED_BUY_BACKOFF_MIN, why=(r.message or "")[:100])
            return
        self.state["positions"][sym] = {"entry": r.fill_price or px, "at": self.clock(), "kind": kind, "qty": qty,
                                        "filled": bool(r.fill_price), "buy_order": r.order_id,
                                        "entry_context": c, "last_assess": self.clock(), "id": f"{sym}-{int(self.clock())}",
                                        "spread_pct": round(sp * 100, 3) if sp is not None else None,
                                        "day_pct": round(day, 2) if day is not None else None,
                                        "vs_spy": round(vs, 2) if vs is not None else None}
        if self._playbook():
            ek = PB.entry_kind(self._kind(session), self._daytype())
            pol_ = self._policy_for(ek, self._kind(session))
            if getattr(self, "_roll_on", False) and pol_ == "patient":
                pol_ = "fast"                            # (r79) market rolling over: take quick gains only
            self.state["positions"][sym].update({"ekind": ek, "policy": pol_,
                                                 "pstate": {}, "daytype": self._daytype(), "passive_until": passive,
                                                 "passive_stage": 1 if passive else None, "session": session})
        self.state["buy_times"] = [t_ for t_ in self.state.get("buy_times", [])
                                   if self.clock() - t_ < PACE_WINDOW_MIN * 60] + [self.clock()]
        if pk.get("reentry"):
            self.state.setdefault("reentered", {})[sym] = cycle_of(self.clock())
        self._drop_pick(sym)
        self._save()

    def _hold_safe(self, sym, p, session) -> None:
        """(r164) An error with one position: the others get their exits and stops first, then it is raised."""
        try:
            self._hold(sym, p, session)
        except Exception as e:
            self._hold_error = getattr(self, "_hold_error", None) or e
            self._trouble(sym, e)

    def _raise_trouble(self) -> None:
        e, self._hold_error = getattr(self, "_hold_error", None), None
        if e:
            raise e

    def _hold(self, sym, p, session=None):
        if p.get("selling"):
            return                                       # a sell is in flight: wait for it
        """No stop, no adding. Every 30 min (every 5 min while in profit): record the context; take
        profit when the context says the move is likely done; exit if the entry location proves bad."""
        px = (getattr(self, "_px", {}) or {}).get(sym)          # from the loop's single batched request
        if not px:
            return
        # Loose stop (bad news only), then trailing at a fair distance once price moves up.
        rng0 = (p["entry_context"].get("levels") or {}).get("daily_range") or 0.03
        if "stop" not in p:
            p["stop"] = round_px(p["entry"] * (1 - 3 * rng0))         # ~3 daily ranges below entry
            p["high"] = p["entry"]
        p["high"] = max(p.get("high", p["entry"]), px)
        if self._playbook() and p.get("ekind") in SU.BY_EKIND:
            # (r99/r101) setup trades exit by their setup's own rule (gap-down: 15:55 + emergency stop;
            # sell-off: day 5 or 10, rally exit, -20% stop)
            why = SU.BY_EKIND[p["ekind"]].exit(self, p, px, session)
            if why:
                self._sell(sym, px, why, session, protective=True)
            return
        if self._playbook():
            # (r68) exits by policy (chosen per context from shadow results); stops and cuts sell at once
            pol = p.get("policy") or PB.default_policy(
                "momentum" if PB.mode(self._kind(session), self._daytype()) == "full" else "defensive", self._kind(session),
                window_of(self.clock()))
            if (pol in ("patient", "fast") and (session or "regular") == "regular" and p.get("ekind") != "adopted"
                    and self._cautious()):
                # (r98, user) cautious day: open patient/fast trades move to the tight ladder, keeping their best
                # price; the 2-min check counts as passed and the 30-min limit runs from the switch
                best = max((p.get("pstate") or {}).get("best", p["entry"]), p.get("high", p["entry"]))
                log("policy_changed", ticker=sym, was=pol, now="tight", why="cautious day (r98): ladder stop",
                    best_pct=round((best / p["entry"] - 1) * 100, 2))
                pol, p["pstate"], p["policy_at"] = "tight", {"best": best, "judged": True}, self.clock()
            p["policy"] = pol
            held_min = (self.clock() - max(p.get("at", self.clock()), p.get("policy_at", 0))) / 60
            why = PB.policy_exit(pol, p["entry"], px, held_min, self._et_hm(), p.setdefault("pstate", {}),
                                 stop_px=p.get("stop_px"), regular_now=(session or "regular") == "regular",
                                 roll=bool(getattr(self, "_roll_on", False)))
            self._save()
            if why:
                self._sell(sym, px, f"{why} [{pol}]", session, protective=PB.protective(why))
            return
        if (self.cfg.get("management") or {}).get("exit_mode", "regime") == "regime":
            # (r67) exits follow the market's direction; the classic exits below stay available
            # (management.exit_mode: classic) for comparison or rollback
            reg = self._regime()
            held_min = (self.clock() - p.get("at", self.clock())) / 60
            why = regime_exit(p["entry"], px, p["high"], held_min, reg)
            if why:
                self._sell(sym, px, why, session, protective=why.startswith(("stop", "trailing")))
            return
        be = max(BREAKEVEN_MIN_PCT / 100, 0.25 * rng0)
        if p["high"] >= p["entry"] * (1 + be) and p["stop"] < p["entry"]:   # a small gain: no more losing trade
            p["stop"], p["breakeven"] = round_px(p["entry"] * 1.001), True
            log("stop_moved", ticker=sym, to=p["stop"], why=f"break-even: was up {be:.1%}")
            self._save()
        if p["high"] >= p["entry"] * (1 + LOCK_START_PCT / 100):        # (E) up >= 1%: keep half the gain
            lock = round_px(p["entry"] + LOCK_SHARE * (p["high"] - p["entry"]))
            if lock > p["stop"]:
                p["stop"] = lock
                if self.clock() - p.get("lock_logged", 0) > 300:
                    log("stop_moved", ticker=sym, to=lock, why=f"locks half the gain (high {p['high']})")
                    p["lock_logged"] = self.clock()
                self._save()
        if p["high"] > p["entry"] * (1 + rng0):                       # up more than a daily range
            trail = round_px(p["high"] * (1 - 1.5 * rng0))            # 1.5 daily ranges behind the high
            if trail > p["stop"]:
                p["stop"] = trail
                log("stop_moved", ticker=sym, to=trail, why="trailing 1.5 daily ranges below the high")
                self._save()
        if px <= p["stop"]:
            why = (f"loose stop {p['stop']} hit" if p["stop"] < p["entry"]
                   else f"trailing stop {p['stop']} hit (locks a gain)" if p["stop"] > p["entry"] * 1.0011
                   else f"break-even stop {p['stop']} hit (a gain turned back)")
            self._sell(sym, px, why, session, protective=True)
            return
        in_profit = px > p["entry"]
        if px > p.get("high_px", 0):
            p["high_px"], p["high_time"] = px, self.clock()   # new high since entry
        if (self.clock() - p.get("last_assess", 0)) / 60 < 1:  # momentum checked every minute
            return
        c = self._ctx(sym, px)
        p["last_assess"] = self.clock()
        if not c:
            self._save()
            return
        ret = (px / p["entry"] - 1) * 100
        lv = c.get("levels") or {}
        sup = (p["entry_context"].get("levels") or {}).get("support")
        rng = lv.get("daily_range") or 0.03
        b_now, b_entry = bullish(c["features"]), bullish(p["entry_context"]["features"])
        if (self.clock() - p.get("last_log", 0)) / 60 >= ASSESS_EVERY_MIN:
            log("learn_assess", ticker=sym, return_pct=round(ret, 2), bullish_now=b_now, bullish_at_entry=b_entry,
                entry_support=sup, levels={k: lv.get(k) for k in ("price", "vwap", "y_poc", "support", "resistance")})
            p["last_log"] = self.clock()
            p.setdefault("assessments", []).append({"t": round(self.clock()), "ret": round(ret, 2), "bullish": b_now})
            p["assessments"] = p["assessments"][-48:]
        self._save()
        why = None
        m = c.get("momentum") or {}
        held_min = (self.clock() - p.get("at", self.clock())) / 60
        since_high = (self.clock() - p.get("high_time", p.get("at", self.clock()))) / 60
        atr_pct = (m.get("atr") or 0) / px if px else 0
        below_vwap = m.get("vwap") is not None and (m.get("close") or px) < m["vwap"]
        if m and not m.get("on") and m.get("closes_below_ema20", 0) >= 2 and below_vwap:
            # (b) r62: 2 closes under the 20-EMA alone is ordinary noise (the same entries held 60 min did
            # better than these exits); momentum counts as gone once price also closes below VWAP
            why = (("take profit: " if in_profit else "") +
                   f"momentum gone ({m['closes_below_ema20']} closes below the 20-EMA and a close below VWAP)")
        elif in_profit and since_high >= STALL_MIN:
            why = f"take profit: momentum stalled (no new high for {since_high:.0f} min)"
        elif (not in_profit and held_min >= NO_FOLLOW_THROUGH_MIN
              and p.get("high_px", p["entry"]) < p["entry"] * (1 + 0.5 * max(atr_pct, 0.001))):
            why = f"no follow-through in {held_min:.0f} min: freeing the slot"
        elif sup is not None and px < sup * (1 - 0.5 * rng) and b_now <= -1:
            why = f"bad entry location: price {px} broke below the entry support {sup} and context turned bearish"
        if why:
            self._sell(sym, px, why, session)

    def _rebuild(self, sym, p):
        """Replace an adopted position's 'as of adoption' context with the context at its real fill
        time (from Robinhood's order history). If that's not possible, it learns at half weight."""
        import datetime as dt
        from zoneinfo import ZoneInfo
        p["rebuild_tried"] = True
        fill = self.broker.last_buy_fill(sym) if hasattr(self.broker, "last_buy_fill") else None
        ctx = {}
        if fill and fill.get("time"):
            try:
                when = dt.datetime.fromisoformat(fill["time"].replace("Z", "+00:00"))
                when = when.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
                ctx = context_at(self.intraday(sym), self.daily(sym), when, fill.get("price") or p["entry"])
            except Exception as e:
                log("context_error", ticker=sym, error=repr(e)[:120])
        if ctx:
            p["entry_context"], p["rebuilt"] = ctx, True
            p["entry"] = fill.get("price") or p["entry"]
            log("entry_context_rebuilt", ticker=sym, filled_at=fill["time"],
                bullish_at_entry=bullish(ctx["features"]), support=ctx["levels"].get("support"))
        else:
            log("entry_context_approx", ticker=sym,
                why="fill time or price history not available; this trade will teach at half weight")
        self._save()

    def _sell(self, sym, px, why, session, protective=False):
        """Sell after confirming, with a fresh account read, that the shares are held.
        Spread rule (r62): stops and the Friday close sell at the bid right away. Other exits wait while
        the quoted spread is wider than SPREAD_EXIT_MAX (0.5% regular / 1% extended), at most 30 min,
        then sell at the bid."""
        pos0 = self.state["positions"].get(sym, {})
        sp = self._spread(sym)
        if not protective and sp is not None:
            k = self._kind(session)
            cap = SPREAD_EXIT_MAX[k]
            if sp > cap:
                since = pos0.setdefault("exit_wait_since", self.clock())
                if self.clock() - since < SPREAD_EXIT_WAIT_MIN * 60:
                    if not pos0.get("exit_wait_logged"):
                        log("sell_waiting", ticker=sym, why=f"{why}; spread {sp:.2%} is over {cap:.2%}: waiting up to "
                                                            f"{SPREAD_EXIT_WAIT_MIN} min for a tighter quote")
                        pos0["exit_wait_logged"] = True
                    self._save()
                    return
        pos0.pop("exit_wait_since", None)
        pos0.pop("exit_wait_logged", None)
        kind_ = _sale_kind(why) if pos0.get("ekind") == SO.EKIND else None
        if kind_:                                         # (r164, RULES.md X11) by day or by a rally: decided, whatever SPY does later
            day_ = self.et_now().date().isoformat()
            pos0["sale_try"] = {"kind": kind_, "why": why, "day": day_}
            if kind_ != "stop":
                pos0.setdefault("sale_due", {"kind": kind_, "why": why, "day": day_})
        if pos0.get("selling") or self._sale_blocked(sym):
            return                                        # (r164, RULES.md O5, O7) an earlier sale may still be open at Robinhood
        if pos0.get("missing"):
            return                                        # (r165, RULES.md X12) this loop's reading does not show the shares either
        if hasattr(self.broker, "_pf_time"):
            self.broker._pf_time = 0.0                # force a fresh portfolio read
        held = self._read_positions().get(sym)
        if not held and pos0:
            log("sell_skipped", ticker=sym, why="this account reading does not show the shares: nothing sent. Back at the next "
                "readings: sold then; 3 new readings without them: the position is over")
            self._gone(pos0)                              # the first of the three; the next ones are the loop's
            return
        if not held or held.qty < 1:
            log("sell_skipped", ticker=sym, why="share no longer in the account (closed outside?); nothing sold")
            self._closed(sym, None, "closed outside the trader")
            return
        pos_ = self.state["positions"].get(sym, {})
        if self.clock() < pos_.get("retry_sell_at", 0):
            return                                        # rate limited: again as soon as the limit ends
        no_ = pos_.get("sell_refused")
        if no_ and self.clock() - no_["at"] < self._sell_wait(no_):
            return                                        # (r164, RULES.md O5) refused: 5 minutes, 60 seconds from 15:54
        pos_.pop("sell_refused", None)
        if pos_.get("seek") or not pos_.get("cost_confirmed"):
            pos_["qty"] = min(held.qty, pos_.get("qty", held.qty)) or held.qty      # a buy filled in part: what is there
        qty = min(held.qty, pos_.get("qty", held.qty)) or held.qty
        qty = int(qty) if float(qty).is_integer() else qty   # whole shares as integers ("1", not "1.0")
        pos_.setdefault("exit_ref", px)                       # (r114) the quote the sell was decided on
        bid, _ask = self._bid_ask(sym)
        if (session or "regular") == "regular":
            ref = min(bid, px) if bid and sp is not None else px
            limit = round_px(ref * (1 - SELL_BUFFER_REG))     # (r132) marketable: fills at the best bid
        else:
            limit = round_px(bid if bid and sp is not None else px * 0.998)   # extended hours: at the bid
        # (r164, RULES.md O7, O8) saved before it goes out, as an order without an answer; not saved: it is sent all the same (O9)
        noref = self._without_ref(pos_.get("no_ref"))
        if noref:
            self._tell_no_ref(sym, "sell", noref)
        rec = self._new_order(sym, "sell", qty, limit, noref=bool(noref))
        pend = pos_["selling"] = {"order_id": None, "ref": rec["ref"], "sent": rec["sent"], "since": rec["sent"], "why": why, "qty": qty,
                                  "px": px, "limit": limit, "session": session or "regular", "held": held.qty, "all": qty >= held.qty,
                                  "unsure": {"sent": rec["sent"], "since": rec["sent"], "from": rec["sent"]}}
        self._save()
        r = self._send(rec, session or "regular")
        answered = r.ok and (r.order_id or r.fill_price is not None or not hasattr(self.broker, "find_order"))
        log("ORDER " + ("sent" if r.ok else "UNANSWERED" if r.unknown else "FAILED"), ticker=sym, side="sell", qty=qty, limit=limit,
            bid=bid, session=session, ref=None if noref else rec["ref"], **({"no_ref": noref} if noref else {}), why=why,
            note=(r.message or "")[:200])
        throttled = not r.ok and not r.unknown and "throttl" in (r.message or "").lower()
        named = not r.ok and not throttled and names_ref(r.message)
        if named:
            pos_["no_ref"] = NAMED_REF
        if not r.ok and not r.unknown:
            pos_.pop("selling")
            if throttled:
                pos_["retry_sell_at"] = max(self.clock(), getattr(self.broker, "throttled_until", 0) or 0)
            elif named and not noref and self._without_ref(NAMED_REF):
                self._save()                              # (r164, RULES.md O8) clearly refused, so not placed: at once without it
                self._sell(sym, px, why, session, protective=True)
                return
            else:
                self._sale_refused(pos_, self.clock(), session)
            self._save()
            return
        if not answered:
            pend["unsure"].update({"since": self.clock(), "from": self.clock()})
            self._save()
            return
        pend.pop("unsure")
        pos_.pop("sales_lost", None)
        pend["order_id"] = r.order_id
        fill = r.fill_price
        if fill is None:
            self._save()
            if hasattr(self.broker, "order_status"):      # usually fills in seconds; filled in part: stays pending
                st = self._status(r.order_id, wait_seconds=6)
                if st and not st["open"]:
                    self._sale_over(sym, pos_, pend, st)
                    return
            elif hasattr(self.broker, "order_fill"):
                fill = self.broker.order_fill(r.order_id, wait_seconds=6)
        if fill is not None:
            self._closed(sym, fill, why, qty)
            return
        # Not filled yet (e.g. thin after-hours): the trade is NOT recorded until the share really
        # leaves the account; if it hasn't within 5 minutes, the order is cancelled and resent.
        log("sell_pending", ticker=sym, order=r.order_id, why="waiting for the fill before recording the trade")
        self._save()

    def _sell_wait(self, pend) -> int:
        """(r132) Seconds an unfilled sell may wait: 60 s for a regular-hours sell in the last minutes before
        the close (so it is re-priced before 16:00), else 5 min."""
        import datetime as dt
        from zoneinfo import ZoneInfo
        from .common import close_clock
        if pend.get("session", "regular") == "regular":
            t = dt.datetime.fromtimestamp(self.clock(), ZoneInfo("America/New_York"))
            if 15 * 60 + 54 <= close_clock(t) < 16 * 60:          # 12:54-13:00 on an early close
                return SELL_WAIT_NEAR_CLOSE
        return 300

    def _check_pending_sells(self, positions):
        """Positions with a submitted sell: record when filled; cancel and retry if stuck > 5 min. positions None: the account is not
        readable, only orders without an answer are looked up."""
        for sym, p in list(self.state["positions"].items()):
            pend = p.get("selling")
            if not pend or (positions is None and not pend.get("unsure")):
                continue
            try:
                if hasattr(self.broker, "order_status"):
                    self._pending_sale(sym, p, pend, positions)
                elif positions is not None:              # paper broker: no order list
                    self._pending_simple(sym, p, pend, positions)
            except Exception as e:
                self._trouble(sym, e)

    def _pending_simple(self, sym, p, pend, positions):
        if sym not in positions:                         # the share left the account: filled
            fill = self.broker.order_fill(pend.get("order_id"), wait_seconds=0) if hasattr(self.broker, "order_fill") else None
            if fill is None:
                self._sold_at_quote(sym, p, pend)
                return
            self._closed(sym, fill, pend["why"], pend.get("qty"))
        elif self.clock() - pend["since"] > self._sell_wait(pend):   # stuck: cancel, a new sell is decided fresh
            wait = self._sell_wait(pend)
            ok = self.broker.cancel_order(pend.get("order_id")) if hasattr(self.broker, "cancel_order") else False
            log("sell_cancelled", ticker=sym, order=pend.get("order_id"), cancelled=ok,
                why=f"not filled within {_wait_text(wait)}; will resend at the current price")
            p.pop("selling", None)
            p["retry_sell_at"] = 0
            self._save()

    def _outside_sale(self, sym, p) -> float | None:
        """(r90) Price of a sale made by hand since the trader bought (Robinhood's last filled sell), or None."""
        f = getattr(self.broker, "last_sell_fill", None)
        if not f:
            return None
        try:
            r = f(sym)
        except Exception:
            return None
        if not r or not r.get("price"):
            return None
        try:
            import datetime as _dt
            t = _dt.datetime.fromisoformat(str(r["time"]).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
        return float(r["price"]) if t >= p.get("at", 0) - 60 else None

    SPLIT_PRICE_KEYS = ("ref_px", "bt_px", "exit_ref", "high", "stop", "high_px", "stop_px")

    def _rescale(self, p, f) -> None:
        """(r144) Multiply the position's stored prices by f (a split of k shares for 1: f = 1/k)."""
        for k_ in self.SPLIT_PRICE_KEYS:
            if isinstance(p.get(k_), (int, float)):
                p[k_] = round_px(p[k_] * f)
        ps = p.get("pstate") or {}
        if isinstance(ps.get("best"), (int, float)):
            ps["best"] = round_px(ps["best"] * f)

    def _split_repair(self, sym, p) -> None:
        """(r144) A position whose split was taken for shares added by hand before r144 (12-07 SITM): its quote at
        the buy (ref_px) is a whole multiple of the entry; rescale the stored prices once."""
        ref, e = p.get("ref_px"), p.get("entry")
        if not ref or not e or p.get("split_fixed"):
            return
        r = ref / e
        k = round(r) if r >= 1 else 1 / round(1 / r)
        if (r >= 1.8 or r <= 0.55) and abs(r / k - 1) < 0.03:
            self._rescale(p, 1 / k)
            p["split_fixed"] = True
            log("stock_split", ticker=sym, ratio=round(k, 4), effect="stored prices rescaled (split recorded as added "
                "shares before r144)")
            self._save()

    def _sync_manual(self, sym, p, pos) -> None:
        """(r90) Shares added or sold by hand: the trader manages the whole position as it is in the account.
        Added shares: quantity and average cost follow Robinhood (stops and profit locks keep working on the
        new average). Shares sold by hand: that part is recorded as a trade at the real sale price."""
        real_q, real_c = float(pos.qty), float(pos.avg_cost or p["entry"])
        old_q = float(p.get("qty", 1))
        if abs(real_q - old_q) < 1e-9:
            self._split_repair(sym, p)
            return
        if (pos.avg_cost and old_q > 0 and p.get("entry")
                and abs(real_q * real_c / (old_q * p["entry"]) - 1) < 0.01 and abs(real_c / p["entry"] - 1) > 0.2):
            # (r144) same cost basis, more (or fewer) shares at a proportionally lower (higher) price: a stock split,
            # not shares added or sold by hand (12-07 SITM 3-for-1: 1 share at $428.97 -> 3 at $142.99)
            k = real_q / old_q
            self._rescale(p, 1 / k)
            log("stock_split", ticker=sym, ratio=round(k, 4), qty_was=old_q, qty_now=real_q, entry_was=p["entry"],
                entry_now=real_c, effect="prices of the position rescaled; same cost, same rules")
            p["qty"], p["entry"] = real_q, real_c
            self._save()
            return
        if real_q > old_q:
            own_ = real_q <= max(p.get("more") or 0, (self._buy_rec(p).get("qty") or 0) if p.get("buy_cancel") else 0) + 1e-6
            stop_ = SU.BY_EKIND[p["ekind"]].stop_px(real_c) if hasattr(SU.BY_EKIND.get(p.get("ekind")), "stop_px") else None
            log("position_changed", ticker=sym, change="more shares of the buy arrived" if own_ else "shares added by hand",
                qty_was=old_q, qty_now=real_q, entry_was=p["entry"], entry_now=real_c, stop_now=stop_,
                effect="the whole position is managed now: exits sell all shares; stops/locks use the new average")
            p["qty"], p["entry"] = real_q, real_c
        else:
            sold = old_q - real_q
            fill = self._outside_sale(sym, p)
            pnl = round((fill - p["entry"]) * sold, 2) if fill else None
            log("position_changed", ticker=sym, change="shares sold by hand", qty_was=old_q, qty_now=real_q,
                sold=sold, price=fill, pnl=pnl, effect="the remaining shares stay managed")
            if fill:
                self._part_trade(sym, p, sold, fill, "sold by hand (part)", "hand")
            p["qty"] = real_q
        self._save()

    def _part_trade(self, sym, p, sold, fill, why, tag) -> None:
        """A sale of a part of the position: its own trade record, the rest stays managed."""
        pnl = round((fill - p["entry"]) * sold, 2)
        t = {"status": "closed", "ticker": sym, "id": f"{p['id']}-{tag}{int(self.clock())}", "kind": p["kind"],
             "ekind": p.get("ekind"),             # (r148) setup of the position (shadowhold needs it)
             "entry": p["entry"], "qty": sold, "exit": fill, "pnl": pnl,
             "return_pct": round((fill / p["entry"] - 1) * 100, 2), "why": why,
             "entry_context": p.get("entry_context"), "assessments": [], "approx_context": False,
             "spread_pct": p.get("spread_pct"), "day_pct": p.get("day_pct"), "vs_spy": p.get("vs_spy"),
             "closed": now().isoformat(timespec="minutes")}
        TRADES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(TRADES_FILE, "a") as f_:
            f_.write(json.dumps(t) + "\n")
        log("TRADE closed", ticker=sym, trade=t["id"], qty=sold, entry=p["entry"], exit=fill, pnl=pnl, why=why,
            lesson="recorded, not learned from " + ("(a manual decision)" if tag == "hand" else "(a part of the position)"))

    def _closed(self, sym, exit_px, why, sold=None):
        """The position is over: its trade record. sold: the shares of the trader's own sale; without one all of the position's."""
        hi = self._session_high(sym)
        if hi is not None:
            self.state.setdefault("exit_high", {})[sym] = hi     # (D) a re-entry needs a new high above this
        p = self.state["positions"].pop(sym, None)
        if p and p.get("seek"):
            self._give_up_buy(sym, dict(p), p["seek"])          # (r164, O6) its buy order was not found yet: a rest is still cancelled
        elif p and (p.get("buy_cancel") or p.get("more")):
            self._follow_rest(sym, p)                           # sold (a stop) while its buy still works: it is cancelled on
        self.state.setdefault("cooldown", {})[sym] = self.clock()   # no immediate re-entry in this stock
        won = bool(p and exit_px and exit_px > p["entry"])
        self.state.setdefault("exit_won", {})[sym] = cycle_of(self.clock()) if won else None
        if exit_px:
            self.state.setdefault("exit_px", {})[sym] = exit_px          # (r95) cautious re-entry must be lower
        self._save()
        if not p:
            return
        qty = sold or p.get("qty", 1)
        pnl = (exit_px - p["entry"]) * qty if exit_px else 0.0
        t = {"status": "closed", "ticker": sym, "id": p["id"], "kind": p["kind"], "ekind": p.get("ekind"),
             "entry": p["entry"], "qty": qty,
             "exit": exit_px, "pnl": round(pnl, 2), "return_pct": round((exit_px / p["entry"] - 1) * 100, 2) if exit_px else 0.0,
             "why": why, "entry_context": p["entry_context"], "assessments": p.get("assessments", [])[-10:],
             "approx_context": bool(p.get("kind") == "adopted" and not p.get("rebuilt")),
             "spread_pct": p.get("spread_pct"), "day_pct": p.get("day_pct"), "vs_spy": p.get("vs_spy"),
             "closed": now().isoformat(timespec="minutes")}
        fc = fill_cost(p, exit_px)
        if fc:
            t["fill"] = fc
            log("fill_cost", ticker=sym, setup=p.get("ekind"), **fc)
        TRADES_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(TRADES_FILE, "a") as f:
            f.write(json.dumps(t) + "\n")
        if exit_px:
            if self.explain and p.get("ekind") not in SU.BY_EKIND:
                # (r105) no Claude explanation for tested-setup trades: its momentum-era framing ("no entry
                # context") produced misleading lessons; setups are judged on their per-setup results instead
                try:
                    self.explain(t)
                except Exception as e:
                    log("explain_error", error=repr(e)[:120])
            w = learn_from(t)
            log("TRADE closed", ticker=sym, trade=p["id"], qty=qty, entry=p["entry"], exit=exit_px, pnl=t["pnl"],
                why=why, lesson="feature weights updated",
                strongest=", ".join(k for k, _ in sorted(w.items(), key=lambda kv: -kv[1])[:3]))


def _default_intraday(sym):
    from .backtest import load_intraday
    return load_intraday(sym, period="5d", prepost=True)


_daily_cache: dict = {}


def _default_daily(sym):
    import yfinance as yf
    from .universe import quiet
    c = _daily_cache.get(sym)
    if c and time.time() - c[0] < 6 * 3600:
        return c[1]
    try:
        with quiet():
            df = yf.download(sym, period="1y", interval="1d", progress=False, auto_adjust=False)
        cols = {k[0] if isinstance(k, tuple) else k: k for k in df.columns}
        rows = [(o, h, l, c_, v) for o, h, l, c_, v in zip(df[cols["Open"]], df[cols["High"]], df[cols["Low"]],
                                                            df[cols["Close"]], df[cols["Volume"]])
                if not any(map(math.isnan, (o, h, l, c_)))]
    except Exception:
        rows = []
    _daily_cache[sym] = (time.time(), rows)
    return rows


def summary() -> str:
    ts = trades()
    closed = [t for t in ts if t.get("status") == "closed" and t.get("exit")]
    st = read_json(STATE_FILE) or {}
    top = sorted(weights("regular").items(), key=lambda kv: -kv[1])
    top_x = sorted(weights("extended").items(), key=lambda kv: -kv[1])
    return (f"open: {', '.join(st.get('positions', {})) or 'none'}; size: {shares_per_position()[0]} share(s); "
            f"closed: {len(closed)}, net "
            f"${sum(t['pnl'] for t in closed):+.2f}; most trusted signals (regular hours): "
            + ", ".join(f"{k} {v:+.2f}" for k, v in top[:3]) + "; least: "
            + ", ".join(f"{k} {v:+.2f}" for k, v in top[-2:])
            + "; extended hours: " + ", ".join(f"{k} {v:+.2f}" for k, v in top_x[:3]))


# ---------------------------------------------------------------- `show`: what changed since the previous cycle
def cycle_of(when) -> str:
    """Trading cycle (New York date) of a time: the overnight session (8 pm-4 am) and the evening
    before belong to the NEXT trading day, so 'Sunday 9 pm' counts toward Monday."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    if isinstance(when, (int, float)):
        t = dt.datetime.fromtimestamp(when, dt.timezone.utc)
    else:
        t = dt.datetime.fromisoformat(str(when).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
    return (t.astimezone(ZoneInfo("America/New_York")) + dt.timedelta(hours=4)).strftime("%Y-%m-%d")


def opened_at(t: dict) -> float | None:
    """Entry time of a trade (epoch seconds), from its id 'SYM-<epoch>'."""
    try:
        return float(str(t.get("id", "")).rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return None


def closed_at(t: dict) -> float | None:
    import datetime as dt
    try:
        c = dt.datetime.fromisoformat(str(t.get("closed")).replace("Z", "+00:00"))
        return (c if c.tzinfo else c.replace(tzinfo=dt.timezone.utc)).timestamp()
    except ValueError:
        return None


def replay_weights(ts: list, group: str | None = None) -> dict:
    """Weights after learning from these trades, in order, starting from the defaults (only the
    trades of one group - regular/extended hours by entry time - when given)."""
    w = dict(DEFAULT_WEIGHTS)
    for t in ts:
        if t.get("status") == "closed" and t.get("exit") and (group is None or trade_group(t) == group):
            w = _update(w, t)
    return w


def _exit_kind(why: str) -> str:
    why = why or ""
    return ("momentum stalled" if "stalled" in why else "momentum gone" if "momentum gone" in why else
            "no follow-through" if "follow-through" in why else "Friday close" if "Friday" in why else
            "trailing stop" if "trailing" in why else "break-even stop" if "break-even" in why else
            "loose stop" if "loose stop" in why else
            "bad entry location" if "bad entry" in why else "take profit (context)" if "take profit" in why
            else "other")


def cycle_stats(ts: list) -> dict:
    """Results of one cycle's closed trades, incl. the realized high-water mark and what was given back."""
    ts = sorted([t for t in ts if t.get("exit")], key=lambda t: closed_at(t) or 0)
    pnls = [float(t.get("pnl") or 0) for t in ts]
    wins = [p for p in pnls if p > 0.005]
    losses = [p for p in pnls if p < -0.005]
    run, peak, peak_at = 0.0, 0.0, None
    for t, p in zip(ts, pnls):
        run += p
        if run > peak:
            peak, peak_at = run, closed_at(t)
    exits: dict = {}
    for t in ts:
        e = exits.setdefault(_exit_kind(t.get("why")), [0, 0.0])
        e[0] += 1
        e[1] += float(t.get("pnl") or 0)
    return {"n": len(ts), "net": round(sum(pnls), 2), "wins": len(wins), "losses": len(losses),
            "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
            "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
            "best": max(ts, key=lambda t: t.get("pnl") or 0) if ts else None,
            "worst": min(ts, key=lambda t: t.get("pnl") or 0) if ts else None,
            "peak": round(peak, 2), "peak_at": peak_at, "end": round(run, 2),
            "gave_back": round(peak - run, 2), "exits": exits}


def signal_results(ts: list, min_n: int = 3) -> list:
    """For each feature: how trades did when it was present at entry vs absent (this cycle only)."""
    out = []
    feat = lambda t, f: (t.get("entry_context", {}).get("features") or {}).get(f)
    avg = lambda g: sum(float(t.get("return_pct") or 0) for t in g) / len(g)
    win = lambda g: sum(1 for t in g if (t.get("pnl") or 0) > 0.005) / len(g)
    for f in FEATURES:
        on = [t for t in ts if t.get("exit") and feat(t, f) is True]
        off = [t for t in ts if t.get("exit") and feat(t, f) is False]
        if len(on) < min_n or len(off) < min_n:
            continue
        out.append({"feature": f, "n_on": len(on), "win_on": win(on), "avg_on": avg(on),
                    "n_off": len(off), "win_off": win(off), "avg_off": avg(off), "edge": avg(on) - avg(off)})
    return sorted(out, key=lambda r: -abs(r["edge"]))


FRIDAY_RULE_SINCE = "2026-11-09"       # r49: trades opened before this weren't under the Friday rule


def plan_check(all_trades: list, cycle: str, events: list, max_stocks: int) -> list:
    """Did the trader follow its own rules during this cycle? Returns (ok, text) pairs."""
    import datetime as dt
    import re
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    mine = [t for t in all_trades if t.get("closed") and cycle_of(t["closed"]) == cycle]
    out = []
    # 1. re-entry cooldown: no buy within 6 h after closing the same stock
    bad = []
    for t in mine:
        o = opened_at(t)
        if o is None or t.get("kind") == "adopted" or str(t.get("kind", "")).startswith("re-entry"):
            continue
        prev = [closed_at(x) for x in all_trades if x is not t and x.get("ticker") == t.get("ticker")
                and x.get("exit") and (closed_at(x) or 0) <= o]
        if prev and o - max(prev) < REENTRY_COOLDOWN_MIN * 60:
            bad.append(f"{t['ticker']} {(o - max(prev)) / 3600:.1f} h after its exit")
    out.append((not bad, "re-entry cooldown (6 h) respected" if not bad else "re-entered too soon: " + ", ".join(bad)))
    # 2. never more positions than allowed
    ev = []
    for t in all_trades:
        o, c = opened_at(t), closed_at(t)
        if o and c and t.get("exit") is not None and (cycle_of(o) == cycle or cycle_of(c) == cycle):
            ev += [(o, 1), (c, -1)]
    n = top = 0
    for _, d in sorted(ev):
        n += d
        top = max(top, n)
    out.append((top <= max_stocks, f"at most {top} positions at once (limit {max_stocks})"))
    # 3. Friday: no buys after 2:30 pm, nothing held over the weekend (rule exists since FRIDAY_RULE_SINCE)
    late, kept, friday = [], [], False
    for t in mine:
        o, c = opened_at(t), closed_at(t)
        if not o or not c or dt.datetime.fromtimestamp(o, et).strftime("%Y-%m-%d") < FRIDAY_RULE_SINCE:
            continue
        ot, ct = dt.datetime.fromtimestamp(o, et), dt.datetime.fromtimestamp(c, et)
        friday = friday or ot.weekday() == 4
        if ot.weekday() == 4 and ot.hour * 60 + ot.minute >= 14 * 60 + 30 and t.get("kind") != "adopted":
            late.append(t["ticker"])
        if any((ot.date() + dt.timedelta(days=k)).weekday() == 5 for k in range((ct.date() - ot.date()).days + 1)):
            kept.append(t["ticker"])
    if friday or late or kept:
        parts = ([f"bought after 2:30 pm: {', '.join(late)}"] if late else []) + \
                ([f"held over the weekend: {', '.join(kept)}"] if kept else [])
        out.append((not parts, "Friday rule respected" if not parts else "Friday rule broken: " + "; ".join(parts)))
    # 4. 'momentum gone' should fire at 2 closes below the 20-EMA: late exits
    slow = []
    for t in mine:
        m = re.search(r"momentum gone \((\d+) closes", t.get("why") or "")
        if m and int(m.group(1)) > 3 and "close below VWAP" not in (t.get("why") or ""):   # r62 waits for VWAP
            slow.append(f"{t['ticker']} {m.group(1)} closes {float(t.get('pnl') or 0):+.2f}")
    out.append((not slow, "momentum exits on time (2-3 closes below the 20-EMA)" if not slow else
                f"{len(slow)} momentum exit(s) came late: " + ", ".join(slow[:6])))
    # 5. the same order failing again and again
    fails: dict = {}
    for r in events:
        if r.get("event") == "ORDER FAILED" and r.get("ts") and cycle_of(r["ts"]) == cycle:
            k = f"{r.get('ticker')} {r.get('side')}"
            fails[k] = fails.get(k, 0) + 1
    rep = {k: v for k, v in fails.items() if v >= 3}
    out.append((not rep, "no order retried over and over" if not rep else
                "orders retried over and over: " + ", ".join(f"{k} x{v}" for k, v in rep.items())))
    return out


CASH_EVENTS = ("buy_skipped_cash", "size_cut_cash", "pick_skipped_cash")


def cash_counts(events: list, cycle: str) -> dict:
    """How often buying power got in the way during a cycle (each counted once per stock per 30 min),
    plus buys Robinhood rejected for buying power."""
    out = {"skipped": 0, "skipped_stocks": set(), "size_cut": 0, "unaffordable": 0, "rejected": 0}
    for r in events:
        if not r.get("ts") or cycle_of(r["ts"]) != cycle:
            continue
        e = r.get("event")
        if e == "buy_skipped_cash":
            out["skipped"] += 1
            out["skipped_stocks"].add(r.get("ticker"))
        elif e == "size_cut_cash":
            out["size_cut"] += 1
        elif e == "pick_skipped_cash":
            out["unaffordable"] += int(r.get("count") or 1)
        elif e == "ORDER FAILED" and r.get("side") == "buy" and "can only purchase" in str(r.get("note") or ""):
            out["rejected"] += 1
    out["skipped_stocks"] = sorted(x for x in out["skipped_stocks"] if x)
    return out


def compare(cycle: str | None = None, events: list | None = None, max_stocks: int = 15) -> dict | None:
    """Everything `python -m trader show` prints: one cycle vs the one before it."""
    ts = [t for t in trades() if t.get("status") == "closed" and t.get("closed")]
    ts.sort(key=lambda t: closed_at(t) or 0)
    days = sorted({cycle_of(t["closed"]) for t in ts if t.get("exit")})
    if not days:
        return None
    cycle = cycle or days[-1]
    if cycle not in days:
        return {"error": f"no closed trades in cycle {cycle}; cycles with trades: {', '.join(days)}"}
    prev = ([d for d in days if d < cycle] or [None])[-1]
    w0 = {g: replay_weights([t for t in ts if cycle_of(t["closed"]) < cycle], g) for g in GROUPS}
    w1 = {g: replay_weights([t for t in ts if cycle_of(t["closed"]) <= cycle], g) for g in GROUPS}
    stored = (_weights_data().get("groups") or {})
    in_cycle = [t for t in ts if cycle_of(t["closed"]) == cycle]
    prev_ts = [t for t in ts if prev and cycle_of(t["closed"]) == prev]
    events = events or []
    lesson = lambda r: r.get("event") == "lesson" and r.get("ts") and r.get("text")
    seen = {r["text"] for r in events if lesson(r) and cycle_of(r["ts"]) < cycle}
    new_lessons = list(dict.fromkeys(r["text"] for r in events if lesson(r) and cycle_of(r["ts"]) == cycle
                                     and r["text"] not in seen))
    eq = [r for r in events if r.get("event") == "learn_equity" and r.get("cycle") == cycle and r.get("total") is not None]
    equity = ({"best": max(r["total"] for r in eq), "best_ts": max(eq, key=lambda r: r["total"])["ts"],
               "last": eq[-1]["total"]} if eq else None)
    return {"cycle": cycle, "previous": prev, "this": cycle_stats(in_cycle), "prev": cycle_stats(prev_ts),
            "cash": cash_counts(events, cycle), "cash_prev": cash_counts(events, prev) if prev else None,
            "equity": equity, "windows": window_record(in_cycle), "windows_all": window_record(ts),
            "w_before": w0, "w_after": w1,
            "replay_matches": cycle != days[-1] or all(abs(w1[g].get(k, 0) - v) < 1e-6
                                                       for g in GROUPS for k, v in (stored.get(g) or {}).items()),
            "groups_n": {g: sum(1 for t in ts if t.get("exit") and cycle_of(t["closed"]) == cycle and trade_group(t) == g)
                         for g in GROUPS},
            "signals": signal_results(in_cycle), "lessons": new_lessons,
            "plan": plan_check(ts, cycle, events, max_stocks), "cycles": days}
