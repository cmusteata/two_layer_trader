"""(r101) Registry of live entry setups. Several run side by side; each tags its positions with its own `ekind`
and exits them by its own rule. To add a setup: write a module with NAME, EKIND, POLICY, HOLDS_OVERNIGHT,
run(trader, session) and an exit (see exit_reason below), register it in SETUPS, add self-tests and research
evidence (CLAUDE.md: live money only on setups positive after costs on history).
Enabled list: config management.setups (default DEFAULT); management.entry_mode: playbook = r98 entries instead."""
from __future__ import annotations

from . import gapdown as GD
from .common import close_clock, round_px
from . import selloff as SO


class _GapDown:
    NAME = EKIND = "gapdown"
    POLICY = "gd_close"
    HOLDS_OVERNIGHT = False

    @staticmethod
    def run(t, session):
        t._gapdown(session)

    @staticmethod
    def exit(t, p, px, session):
        return GD.exit_reason(p["entry"], px, close_clock(t.et_now()))     # (r102) 12:55 on early closes


class _SellOff:
    NAME, EKIND, POLICY, HOLDS_OVERNIGHT = SO.NAME, SO.EKIND, SO.POLICY, SO.HOLDS_OVERNIGHT

    @staticmethod
    def run(t, session):
        SO.run(t, session)

    @staticmethod
    def exit(t, p, px, session):
        if (session or "regular") != "regular":
            return None                                # multi-day hold: exits only in regular hours
        now_ = t.et_now()
        hm = close_clock(now_)
        due = p.get("sale_due")
        if due and hm >= SO.SELL_FROM and px > p["entry"] * (1 - SO.STOP_PCT / 100):
            return due["why"]                          # (r164, RULES.md X11) decided before, not sold yet: whatever SPY does now
        spy_now = spy_entry = spy_day = None
        extended = p.get("so_extended")
        n_held = SO.days_held(p.get("at") or 0, now_.date())
        if hm >= SO.SELL_FROM and n_held >= 1:           # (r137) rally exit: SPY's change today
            try:
                spy_now = (t.broker.quotes(["SPY"]) or {}).get("SPY")
                spy_day = GD.gap_pct(spy_now, t.broker.prev_close("SPY"))
            except Exception:
                spy_day = None
        if hm >= SO.SELL_FROM and n_held >= SO.HOLD_DAYS:
            # (r121) extended hold check: SPY now vs SPY at the entry (positions from before r121: that day's close)
            spy_entry = p.get("spy_entry")
            if not spy_entry:
                loader = getattr(t, "spy_close_loader", None) or SO.yahoo_spy_close
                try:
                    spy_entry = loader(SO.entry_date(p.get("at") or 0))
                except Exception:
                    spy_entry = None
                if spy_entry:
                    p["spy_entry"] = spy_entry
            try:
                spy_now = (t.broker.quotes(["SPY"]) or {}).get("SPY")
            except Exception:
                spy_now = None
            if extended is None and n_held < SO.EXT_DAYS:
                # (r156, rule X2) hold or sell is decided once, on day 5. Trader off at that close: decided from SPY's
                # closing price of day 5, at the first look from 15:50 afterwards.
                late = n_held > SO.HOLD_DAYS
                ref = _SellOff._day5_close(t, p, now_) if late else spy_now
                if ref and spy_entry:
                    extended = p["so_extended"] = SO.extend(ref, spy_entry)
                    if hasattr(t, "_save"):
                        t._save()
                elif late:
                    extended = hm < SO.BUY_UNTIL           # closing price not readable yet: ask again up to 15:57
        return SO.exit_reason(p["entry"], px, p.get("at") or 0, now_.date(), hm, spy_now, spy_entry, spy_day, extended)

    @staticmethod
    def _day5_close(t, p, now_):
        if now_.timestamp() - p.get("so_close_try", 0) < 60:
            return None
        p["so_close_try"] = now_.timestamp()
        loader = getattr(t, "spy_close_loader", None) or SO.yahoo_spy_close
        try:
            return loader(SO.nth_day(SO.entry_date(p.get("at") or 0), SO.HOLD_DAYS))
        except Exception:
            return None


class _Manual:
    """(r111, user) Shares the trader did not buy (bought by hand, or transferred in from another account): kept
    until the user sells them, protected by the sell-off setup's stop (STOP_PCT under the current average cost,
    which follows Robinhood when shares are added). Checked in regular hours only; held overnight and over
    weekends; never sold to make room. Not an entry setup (not in SETUPS): it never buys."""
    NAME = EKIND = "manual"
    POLICY = "manual_stop"
    HOLDS_OVERNIGHT = True
    STOP_PCT = SO.STOP_PCT

    @staticmethod
    def stop_px(entry: float) -> float:
        return round_px(entry * (1 - _Manual.STOP_PCT / 100))      # (r164, RULES.md X9) under $1: 4 decimals

    @staticmethod
    def exit(t, p, px, session):
        if (session or "regular") != "regular" or not px or not p.get("entry"):
            return None
        if px <= _Manual.stop_px(p["entry"]):
            return f"stop: {(px / p['entry'] - 1) * 100:+.2f}% (manual/transferred position, -{_Manual.STOP_PCT:.0f}% under the average cost)"
        return None


MANUAL = _Manual
SETUPS = {"gapdown": _GapDown, "selloff": _SellOff}
DEFAULT = ["gapdown", "selloff"]
# (r107, user 2026-11-16) Equal dollars per pick: the account is divided into SLOTS equal parts and every pick of
# every setup gets one part (whole shares, at least 1: a higher-ranked pick is never dropped for its price).
# MAX_OPEN = the most picks each setup held at once on the replay. When a setup is added, add its MAX_OPEN and
# re-run data/research/review/size_now.py to choose SLOTS again (config: management.setup_slots).
# Replay at $4,975 (2 years, both setups): 1/23 -> all 587 picks bought, at most 70% invested, drawdown -9%.
SLOTS = 23
MAX_OPEN = {"gapdown": 3, "selloff": 15}
LABEL = {"gapdown": "gap-down day (3 most volatile gap-downs, 1% dip or 9:35 -> 15:55)",
         "selloff": "sell-off reversal (5 highest-beta of the 20 biggest losers when SPY <= -1%, 15:50 -> 5 days, "
                    "10 if SPY is still below its entry level; all sold at the close on a SPY +3% day)"}
BY_EKIND = {**{s.EKIND: s for s in SETUPS.values()}, _Manual.EKIND: _Manual}
POLICY = {s.EKIND: s.POLICY for s in SETUPS.values()}


# (r154, user 2026-12-22, RULES.md G0) Setups on hold never buy, whatever the config says. Exits and stops of a
# position they still hold keep working (BY_EKIND). SLOTS stays as it is.
ON_HOLD = {"gapdown"}
ON_HOLD_SINCE = {"gapdown": "2026-12-22"}


def enabled(cfg) -> list[str]:
    m = (cfg or {}).get("management") or {}
    if m.get("entry_mode") == "playbook":
        return []
    names = m.get("setups") or DEFAULT
    return [n for n in names if n in SETUPS and n not in ON_HOLD]


def on_hold_text(n: str) -> str:
    return f"ON HOLD since {ON_HOLD_SINCE.get(n, '?')}: no buys; exits and stops of an open position keep working"


def slots(cfg) -> int:
    try:
        n = int(((cfg or {}).get("management") or {}).get("setup_slots") or SLOTS)
    except (TypeError, ValueError):
        n = SLOTS
    return max(1, n)


def pick_qty(px: float, equity: float | None, n_slots: int) -> int:
    """Whole shares for one pick: equity / n_slots dollars ROUNDED DOWN, at least 1 share.
    (r153, user 12-21) Was rounded to the nearest share, so a pick could cost up to 1.5 slots (AZZ $123.67 on a $221
    slot -> 2 shares, $247); the research (size_expensive.py) sizes with whole shares rounded down."""
    if not px or not equity or equity <= 0:
        return 1
    return max(1, int(equity / n_slots / px + 1e-9))      # 1e-9: an exact fit (2.0) is not lost to float error


def holds_overnight(ekind) -> bool:
    s = BY_EKIND.get(ekind)
    return bool(s and s.HOLDS_OVERNIGHT)
