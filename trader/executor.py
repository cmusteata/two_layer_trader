"""LAYER 2: plain code, every few seconds. Follows the plan within the limits, sizes each trade by
risk, and manages open positions: breakeven stop, partial profit, trailing stop.

Terms: R = the risk per share at entry (entry price minus initial stop). +1R means the price has
risen by that same amount."""
from __future__ import annotations

import math
import time

import datetime as dt
from zoneinfo import ZoneInfo

from . import learning
from . import plan as plan_mod
from .common import MANAGED_FILE, current_session, log, read_json, round_px, write_json
from .risk import Risk


class LiveSignals:
    """Auto mode: runs the active (possibly evolved) strategy on recent 5-minute bars about once a
    minute, then applies the entry placement:
    - reclaim (default): after a signal, wait up to 30 min for a dip below the nearest obvious level
      (where other traders' stops are) that closes back above it; buy then, with the stop below the
      sweep low plus a buffer. No failed stop run = no trade.
    - limit: a resting buy inside the stop zone. - market: buy at once.
    Each setup is used once."""
    def __init__(self, loader=None, refresh_seconds=60, mode="reclaim", placement=None, dynamic=False):
        self.loader, self.refresh, self.mode, self.P = loader, refresh_seconds, mode, placement or {}
        self.dynamic = dynamic                          # follow the activity level (autopilot)
        self.cache, self.used, self.setups = {}, set(), {}
        self.watch = set()                              # every stock being watched (batch download)

    def regime(self) -> dict:
        """Market mood from SPY 5-minute bars (cached ~2 min): risk_off when SPY is below both its
        VWAP and today's open (long setups fail more often then)."""
        c = self.cache.get("__regime")
        if c and time.time() - c[0] < 120:
            return c[1]
        r = {"risk_off": False, "why": "unknown"}
        try:
            bars = self._bars("SPY")[:-1]
            if bars:
                day = bars[-1][5]
                today = [b for b in bars if b[5] == day]
                vol = sum(b[4] for b in today)
                vwap = sum((b[1] + b[2] + b[3]) / 3 * b[4] for b in today) / vol if vol else today[-1][3]
                px, op = today[-1][3], today[0][0]
                r = {"risk_off": px < vwap and px < op,
                     "why": f"SPY {px:.2f} vs VWAP {vwap:.2f}, open {op:.2f}"}
        except Exception as e:
            r = {"risk_off": False, "why": f"regime unavailable: {e!r}"[:120]}
        self.cache["__regime"] = (time.time(), r)
        return r

    def dollar_volume_5m(self, t) -> float | None:
        """Average dollars traded per 5-minute bar over the last regular session(s)."""
        try:
            bars = [b for b in self._bars(t)[:-1] if " " not in str(b[5])][-156:]   # regular-hours bars
            if len(bars) < 20:
                return None
            return sum(b[3] * b[4] for b in bars) / len(bars)
        except Exception:
            return None

    def high_volatility(self, t) -> bool:
        """True when the stock's recent 5-minute ranges are 1.5x their 5-day typical size."""
        try:
            from .placement import atr
            bars = self._bars(t)[:-1]
            if len(bars) < 100:
                return False
            now_atr = atr(bars, 14) / bars[-1][3]
            typical = sum(atr(bars[:k], 14) / bars[k - 1][3] for k in range(60, len(bars), 20))
            typical /= len(range(60, len(bars), 20))
            return now_atr > 1.5 * typical
        except Exception:
            return False

    def _bars(self, t):
        from . import backtest
        if self.loader:
            return self.loader(t)
        c = self.cache.get("__batch")
        if not c or time.time() - c[0] > self.refresh or t not in c[1]:
            wanted = sorted(set(self.watch) | {t, "SPY"})
            data = backtest.load_intraday_many(wanted, period="5d", prepost=True)
            self.cache["__batch"] = (time.time(), data)
            c = self.cache["__batch"]
        return c[1].get(t, [])

    def get(self, t):
        c = self.cache.get(t)
        if c and time.time() - c[0] < self.refresh:
            return c[1] if c[1] and c[1]["key"] not in self.used else None
        sig = None
        try:
            sig = self._compute(t)
        except Exception as e:
            log("signal_error", ticker=t, error=repr(e)[:160])
        self.cache[t] = (time.time(), sig)
        return sig if sig and sig["key"] not in self.used else None

    def _compute(self, t):
        from .placement import PLACEMENT_DEFAULTS, atr, find_reclaim, obvious_levels, place_long, reclaim_stop
        from .strategy import active_source, run_signals
        if self.dynamic:
            from . import activity
            a_ = activity.settings()
            self.mode, self.P = a_["mode"], a_["placement"]
        P = {**PLACEMENT_DEFAULTS, **self.P}
        done = self._bars(t)[:-1]                       # the newest bar may still be forming
        if len(done) <= 40:
            return None
        last = len(done) - 1
        pos_in_day = lambda i: sum(1 for k in range(i, -1, -1) if done[k][5] == done[i][5]) - 1
        sigs = run_signals(active_source(), {t: done}, timeout=60).get(t, [])
        if sigs and sigs[-1][0] == last:                # new signal on the newest completed bar
            i, sd, tr = sigs[-1]
            if self.mode == "market":
                return {"stop": None, "stop_distance": sd, "target_r": tr, "key": f"{t}|{done[i][5]}|{pos_in_day(i)}"}
            if self.mode == "market_safe":              # enter now; stop beyond the obvious levels
                window = done[max(0, i - 400):i + 1]
                a = atr(window)
                px = done[last][3]
                stop0 = px - sd
                stop = reclaim_stop(stop0 + P["stop_beyond_atr"] * a, obvious_levels(window, P["lookback_bars"]), px, a)
                stop = min(stop, stop0)
                return {"stop": stop, "target_r": tr, "key": f"{t}|{done[i][5]}|{pos_in_day(i)}",
                        "note": "active level: immediate entry, stop beyond obvious levels"}
            plc = place_long(done[max(0, i - 400):i + 1], self.P)
            if plc:
                self.setups[t] = {"day": done[i][5], "pos": pos_in_day(i), "plc": plc, "sd": sd, "tr": tr,
                                  "levels": obvious_levels(done[max(0, i - 400):i + 1], P["lookback_bars"])}
                log("setup", ticker=t, mode=self.mode, level=round(plc["level"], 4),
                    note="waiting for a stop run below the level to fail" if self.mode == "reclaim"
                    else f"resting buy at {plc['limit']:.4f}")
            else:
                log("setup_skipped", ticker=t, why="no obvious level below the price: no safe placement")
        su = self.setups.get(t)
        if not su:
            return None
        idx = next((k for k in range(last, -1, -1) if done[k][5] == su["day"] and pos_in_day(k) == su["pos"]), None)
        if idx is None or last - idx > P["valid_bars"] or done[last][5] != su["day"]:
            log("setup_expired", ticker=t, why="no entry within the window: trade missed (by design)")
            self.setups.pop(t, None)
            return None
        key = f"{t}|{su['day']}|{su['pos']}"
        if self.mode == "limit":
            return {"limit": su["plc"]["limit"], "stop": su["plc"]["stop"], "target_r": su["tr"], "key": key}
        hit = find_reclaim(done, idx + 1, last + 1, su["plc"], self.P)
        if hit and hit["bar"] == last:                  # the reclaim just completed: buy now
            stop = reclaim_stop(hit["sweep_low"], su["levels"], done[last][3], su["plc"]["atr"], self.P)
            self.setups.pop(t, None)
            return {"stop": stop, "target_r": su["tr"], "key": key,
                    "note": f"stop run to {hit['sweep_low']:.4f} failed; reclaimed {su['plc']['level']:.4f}"}
        return None


def _near_close(minutes=5, sessions=("regular",), at=None) -> bool:
    """Day-trade exit: True in the last minutes of the last chosen session before a gap in trading.
    regular only -> 3:55 pm; up to afterhours -> 7:55 pm; with overnight -> Friday 7:55 pm
    (positions are never held over the weekend)."""
    t = at or dt.datetime.now(ZoneInfo("America/New_York"))
    hm = t.hour * 60 + t.minute
    if "overnight" in sessions:
        return t.weekday() == 4 and hm >= 20 * 60 - minutes or t.weekday() == 5
    if "afterhours" in sessions:
        return 20 * 60 - minutes <= hm or hm < 4 * 60
    return hm >= 16 * 60 - minutes


class Executor:
    def __init__(self, cfg, broker, auto: bool = False, signals: LiveSignals | None = None):
        self.cfg, self.broker, self.A = cfg, broker, cfg["advanced"]
        self.auto = auto
        self.rejected = set()
        self.live = signals or (LiveSignals(mode=(cfg.get("management") or {}).get("placement_mode", "reclaim"),
                                            dynamic=True) if auto else None)
        self.near_close = lambda: _near_close(sessions=tuple(cfg.get("sessions") or ("regular",)))
        self.M = cfg.get("management") or {}
        self.risk = Risk(cfg["limits"], self.A, self.M, cfg)
        self.managed = read_json(MANAGED_FILE, {}) or {}
        self._said_paused = False
        self._last_equity_log = 0.0
        self._last_mult = None

    # ---------- helpers ----------
    def _save(self):
        write_json(MANAGED_FILE, self.managed)

    def _order(self, t, side, qty, px, why, session):
        buf = self.A["limit_buffer_pct"]
        limit = round_px(px * (1 + buf) if side == "buy" else px * (1 - buf))
        r = self.broker.place_order(t, side, qty, limit, session)
        log("ORDER " + ("sent" if r.ok else "FAILED"), ticker=t, side=side, qty=qty, limit=limit,
            session=session, fill=r.fill_price, note=r.message[:120], why=why)
        self.risk.record(t)              # cooldown even on failure: no rapid retries
        if not r.ok and r.message.startswith("throttled"):
            return r                                        # rate limit, not a rejection: retry later
        if not r.ok:
            from .common import MODE
            if MODE == "live" and session and session != "regular" and session in self.cfg["sessions"]:
                # e.g. the stock isn't eligible for overnight trading: stop using just that session
                self.cfg["sessions"].remove(session)
                log("SESSION_DROPPED", ticker=t, session=session, note=r.message[:160],
                    effect=f"no more {session} orders this run; other sessions continue")
                if side == "buy":
                    return r
            if MODE == "live" and side == "buy":
                self.rejected.add(t)
                if len(self.rejected) < 2 and len(self.cfg["tickers"]) > 1 and t in self.cfg["tickers"]:
                    self.cfg["tickers"].remove(t)           # one stock refused: drop it, keep learning
                    log("SYMBOL_DROPPED", ticker=t, note=r.message[:160],
                        effect="no more orders in this stock this run; the other stocks continue")
                    return r
            if MODE == "live" and not self.risk.state.get("buys_halted"):
                self.risk.state["buys_halted"] = True       # systemic problem: stop opening trades
                log("ORDER_REJECTED", ticker=t, side=side, note=r.message[:160],
                    effect="no new buys today; exits keep retrying. Check `python -m trader log --live`")
        return r

    def _sell(self, t, qty, px, why, session, m, final: bool):
        r = self._order(t, "sell", qty, px, why, session)
        if r.ok and m:
            fill = r.fill_price or round_px(px * (1 - self.A["limit_buffer_pct"]))
            pnl = (fill - m["entry"]) * qty
            risk_ps = m["entry"] - m["initial_stop"]
            log("TRADE " + ("closed" if final else "partial"), ticker=t, trade=m["id"], qty=qty,
                entry=m["entry"], exit=fill, pnl=round(pnl, 2),
                r=round((fill - m["entry"]) / risk_ps, 2) if risk_ps > 0 else None, why=why,
                risk_per_share=round(risk_ps, 4), plan_reason=m.get("plan_reason", "")[:300])
        return r

    def _start_managing(self, t, entry, stop, px, reason=""):
        hi = self.cfg["limits"]["stop_distance_pct"][1]
        if not stop or stop >= entry:
            stop = round_px(entry * (1 - hi))
        import uuid
        self.managed[t] = {"id": f"{t}-{int(time.time())}-{uuid.uuid4().hex[:6]}", "entry": round_px(entry),
                           "initial_stop": round_px(stop), "stop": round_px(stop),
                           "high": max(entry, px), "partial_done": False, "plan_reason": reason,
                           "opened": time.time()}
        self._save()
        return self.managed[t]

    # ---------- main loop ----------
    def tick(self, session: str | None = "auto") -> None:
        session = current_session() if session == "auto" else session
        if session not in self.cfg["sessions"]:
            return                                          # outside your chosen sessions
        tickers = self.cfg["tickers"]
        if self.live is not None:
            self.live.watch = set(tickers)
        prices = self.broker.quotes(tickers)
        positions = self.broker.positions()
        equity = self.broker.equity(prices)
        self.risk.new_loop(equity)
        if time.time() - self._last_equity_log > 1800:
            log("equity", value=round(equity, 2))
            self._last_equity_log = time.time()
        if self.risk.paused():
            if not self._said_paused:
                log("paused", note="no orders until `python -m trader resume`")
                self._said_paused = True
            return
        self._said_paused = False

        plans, ages = plan_mod.load(tickers)
        total = sum(p.qty * prices.get(t, p.avg_cost) for t, p in positions.items())
        M = self.M

        for t in tickers:
            px, p, pos = prices.get(t), plans.get(t), positions.get(t)
            if px is None:
                continue
            held = pos.qty if pos else 0.0
            fresh = p is not None and ages[t] <= self.A["plan_max_age_minutes"]
            m = self.managed.get(t)

            # ----- manage an open position (works even without a plan) -----
            if held > 0:
                if m is None:                               # position we haven't seen yet
                    m = self._start_managing(t, pos.avg_cost or px, p.stop_loss if p else None, px)
                from .common import MODE
                if MODE == "live" and not m.get("fill_checked") and pos.avg_cost:
                    risk0 = m["entry"] - m["initial_stop"]
                    if risk0 > 0:                           # real fill vs. the price we decided on
                        log("slippage", ticker=t, decided=m["entry"], filled=pos.avg_cost,
                            slippage_r=round((pos.avg_cost - m["entry"]) / risk0, 4))
                        m["entry"] = round_px(pos.avg_cost)
                    m["fill_checked"] = True
                    self._save()
                m["high"] = max(m["high"], px)
                R = m["entry"] - m["initial_stop"]
                if R > 0:
                    if m["high"] >= m["entry"] + M.get("breakeven_at_r", 1.0) * R and m["stop"] < m["entry"]:
                        m["stop"] = m["entry"]
                        log("stop_moved", ticker=t, to=m["stop"], why="breakeven: +1R reached")
                    if m["partial_done"]:
                        trail = round_px(m["high"] - M.get("trail_r", 1.0) * R)
                        if trail > m["stop"]:
                            m["stop"] = trail
                            log("stop_moved", ticker=t, to=trail, why="trailing")
                self._save()
                # Autopilot: the strategy's stop (placed beyond obvious levels, then breakeven/trailing)
                # is the only stop; Claude's hourly plan stop is generic and could sit too close.
                stop = m["stop"] if self.auto else max(m["stop"], (p.stop_loss or 0) if p else 0)
                tp = (m.get("tp") or (p.take_profit if p else None)) if self.auto else (p.take_profit if p else None)

                if self.risk.may_sell(t):
                    if self.auto and self.near_close():
                        self._sell(t, held, px, "day trade: closing before 4 pm", session, m, final=True)
                        continue
                    tsb = M.get("time_stop_bars") or 0
                    if (self.auto and tsb and R > 0 and not m["partial_done"]
                            and time.time() - m.get("opened", time.time()) >= tsb * 300
                            and m["high"] < m["entry"] + 0.25 * R):
                        self._sell(t, held, px, f"time stop: no progress in {tsb * 5} min", session, m, final=True)
                        continue
                    if px <= stop:
                        self._sell(t, held, px, f"stop {stop} hit", session, m, final=True)
                        continue
                    if tp and px >= tp:
                        self._sell(t, held, px, f"take-profit {tp} hit", session, m, final=True)
                        continue
                    if p and p.stance == "exit" and fresh:
                        self._sell(t, held, px, "plan says exit", session, m, final=True)
                        continue
                    part_px = m["entry"] + M.get("partial_at_r", 1.5) * R
                    if R > 0 and not m["partial_done"] and px >= part_px:
                        q = math.floor(held * M.get("partial_fraction", 0.5))
                        if q >= 1:
                            r = self._sell(t, q, px, f"partial profit at +{M.get('partial_at_r', 1.5)}R",
                                           session, m, final=False)
                            if r.ok:
                                m["partial_done"] = True
                                m["stop"] = max(m["stop"], m["entry"])
                                self._save()
                            continue
                        m["partial_done"] = True            # 1 share: skip the partial, trail it
                        self._save()
                # top up toward the planned size only before the trade has moved (stop untouched)
                can_add = (not m["partial_done"] and m["stop"] == m["initial_stop"])
            else:
                if m is not None:                           # position closed (or order never filled)
                    del self.managed[t]
                    self._save()
                    m = None
                can_add = True

            # ----- new entries -----
            sig, regime_half = None, False
            if self.auto:
                if held > 0 or self.near_close() or not self.risk.may_buy(t, len(tickers)):
                    continue
                if p and fresh and (p.stance == "exit" or getattr(p, "event_risk", False)):
                    continue                                # Claude's news check vetoes buys
                if M.get("regime_filter", True):
                    rg = self.live.regime()
                    if rg["risk_off"]:
                        from . import activity
                        if activity.level() == 0:           # strict level: no longs on a red market
                            if time.time() - self.risk.last_order.get("__regime_log", 0) > 900:
                                log("buy_paused", why=f"market risk-off ({rg['why']})")
                                self.risk.last_order["__regime_log"] = time.time()
                            continue
                        regime_half = True                  # otherwise: trade, at half risk
                sig = self.live.get(t)
                if not sig:
                    continue
                if sig.get("limit") is not None and px > sig["limit"]:
                    continue                                # resting buy: price hasn't come down to it
                buy_stop = round_px(sig["stop"]) if sig.get("stop") else round_px(px - sig["stop_distance"])
                if buy_stop >= px:
                    continue
                buy_tp = round_px(px + min(sig["target_r"], M.get("max_target_r") or 99) * (px - buy_stop))
                target_usd = self.cfg["limits"]["max_position_usd"]
                reason = f"strategy signal {sig['key']}" + (f" ({sig['note']})" if sig.get("note") else "")
            elif not (can_add and p and p.stance == "buy" and fresh and p.entry_below
                      and px <= p.entry_below and self.risk.may_buy(t, len(tickers))):
                continue
            else:
                buy_stop, buy_tp, target_usd, reason = p.stop_loss, p.take_profit, p.target_usd, p.reason
            spread = self.broker.spread_pct(t)
            if spread is not None and spread > M.get("max_spread_pct", 1.0):
                log("buy_skipped", ticker=t, why=f"spread {spread:.2%} too wide")
                self.risk.last_order[t] = time.time()       # don't log this every 5 seconds
                continue
            cd = learning.cooldown_until(t, M)
            if cd and held == 0:
                log("buy_skipped", ticker=t, why=f"cooldown after repeated losses until {cd[:16]}")
                self.risk.last_order[t] = time.time()
                continue
            stop = m["initial_stop"] if m else buy_stop
            per_share = px - stop if stop else 0
            if per_share <= 0:
                continue
            mult, mwhy = learning.risk_multiplier(M)
            if mult != self._last_mult:
                log("risk_level", multiplier=mult, risk_pct=f"{M.get('risk_per_trade_pct', 0.005) * mult:.2%}",
                    why=mwhy)
                self._last_mult = mult
            if self.auto and self.live.high_volatility(t):
                mult *= M.get("high_vol_risk_mult", 0.5)
            if self.auto and regime_half:
                mult *= 0.5                                 # red market: half risk instead of no trade
            risk_usd = equity * M.get("risk_per_trade_pct", 0.005) * mult
            already_risked = held * (m["entry"] - m["initial_stop"]) if m else 0
            qty_by_risk = math.floor(max(0.0, risk_usd - already_risked) / per_share)
            usd_cap = self.risk.buy_budget(target_usd, held * px, total, self.broker.cash())
            liq = self.live.dollar_volume_5m(t) if self.auto and self.live is not None else None
            if liq:                                         # never more than 5% of a typical 5-min bar
                usd_cap = min(usd_cap, M.get("max_pct_of_5m_volume", 0.05) * liq - held * px)
            qty = min(qty_by_risk, math.floor(usd_cap / (px * (1 + self.A["limit_buffer_pct"]))))
            if qty_by_risk <= 0 and held == 0:
                log("buy_skipped", ticker=t, why=f"risk budget ${risk_usd:.2f} is less than one share's "
                    f"risk ${per_share:.2f} (entry {px} - stop {stop}); a tighter stop or larger account needed")
                self.risk.last_order[t] = time.time()       # don't log this every 5 seconds
                continue
            if qty <= 0:
                continue
            from .common import MODE
            if MODE == "live" and len(learning.closed_trades()) < M.get("probation_trades", 0):
                qty = min(qty, 1)                           # first live trades: 1 share until confirmed
            why = (f"{reason}; risk ${qty * per_share:.2f}" if self.auto
                   else f"price {px} <= entry {p.entry_below}; risk ${qty * per_share:.2f}")
            r = self._order(t, "buy", qty, px, why, session)
            if r.ok:
                total += qty * px
                if sig:
                    self.live.used.add(sig["key"])
                if m is None:
                    m = self._start_managing(t, r.fill_price or px, buy_stop, px, reason)
                    if buy_tp:
                        m["tp"] = buy_tp
                        self._save()
                elif r.fill_price:                          # top-up: blend the entry price
                    m["entry"] = round_px((m["entry"] * held + r.fill_price * qty) / (held + qty))
                    self._save()
