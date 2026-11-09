"""Usage governor: keeps Claude calls within a daily budget and backs off at usage limits.

Cost per call is measured, not guessed: the API reply's token counts (real dollars), or the
cost-equivalent Claude Code reports for subscription use. Under budget pressure, the least
important work pauses first:
  1. live checks (Claude's hourly plan / news veto)  - keep longest
  2. trade reviews (lessons)
  3. strategy evolution                              - pause first
Stops, exits and all risk limits never depend on Claude and are never paused.
"""
from __future__ import annotations

import datetime as dt
import os

from .common import DATA, log, now, read_json, write_json

USAGE_FILE = DATA / "usage.json"
TOTALS_FILE = DATA.parent / "live" / "token_totals.json"   # all-time API spend paid from profits
DEFAULT_BUDGETS = {"claude_code": 15.0, "api": 2.0}  # per day: subscription-equivalent (prepaid Pro) /
                                                     # real API dollars
PAUSE_AT = {"evolve": 0.60, "review": 0.85, "plan": 1.00}    # share of the daily budget


def _today() -> str:
    from zoneinfo import ZoneInfo
    return dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")


def _state() -> dict:
    d = read_json(USAGE_FILE) or {}
    if d.get("day") != _today():
        d = {"day": _today(), "spent": 0.0, "calls": 0, "backoff_until": d.get("backoff_until"),
             "backoffs": d.get("backoffs", 0)}
    return d


def record(usd: float, kind: str = "sub") -> None:
    """kind: 'sub' (subscription-equivalent) or 'api' (real dollars)."""
    usd = max(0.0, float(usd or 0))
    d = _state()
    key = "spent" if kind == "sub" else "api_spent"
    d[key] = round(d.get(key, 0.0) + usd, 4)
    d["calls"] += 1
    d["backoffs"] = 0                                  # a successful call resets the backoff ladder
    write_json(USAGE_FILE, d)
    if kind == "api":
        t = read_json(TOTALS_FILE) or {}
        t["api_spent_total"] = round(t.get("api_spent_total", 0.0) + usd, 4)
        write_json(TOTALS_FILE, t)


# ---------- profit-funded API budget ----------
def live_realized_profit() -> float:
    """Realized profit from completed LIVE trades only (paper and open positions never count)."""
    import json
    j = DATA.parent / "live" / "journal.jsonl"
    total = 0.0
    if j.exists():
        for line in j.read_text(errors="replace").splitlines():
            if '"TRADE' in line:
                try:
                    total += float(json.loads(line).get("pnl") or 0)
                except ValueError:
                    pass
    return total


def profit_pool(cfg: dict) -> dict:
    """Money available for extra API tokens: reinvest share of net profit, minus what was spent."""
    M = cfg.get("management") or {}
    reinvest = float(M.get("token_reinvest_pct", 0.5))
    spent = (read_json(TOTALS_FILE) or {}).get("api_spent_total", 0.0)
    profit = live_realized_profit()
    net = profit - spent
    available = max(0.0, reinvest * max(0.0, profit) - spent)
    return {"profit": round(profit, 2), "api_spent_total": round(spent, 2), "net": round(net, 2),
            "available": round(available, 2), "daily_cap": round(available / 3, 2)}


def api_today() -> float:
    return _state().get("api_spent", 0.0)


def route(task: str, cfg: dict) -> tuple[str | None, str]:
    """Which engine may run this Claude call: the configured one if its budget allows; otherwise
    (subscription only) the API, paid from the profit pool. (None, reason) = skip the call."""
    import os
    engine = cfg["analyst"]["engine"]
    ok, why = allowed(task, cfg)
    if ok:
        return engine, why                             # API mode: only ever "api" (never the subscription)
    # Claude Code hit its usage limit: explanations/reviews fall back to the API (no web search),
    # up to a small daily cap; once the limit resets, `allowed` succeeds again and Claude Code is used.
    if (engine == "claude_code" and why.startswith("usage-limit backoff") and task in ("explain", "review")
            and os.environ.get("ANTHROPIC_API_KEY")):
        cap = float((cfg.get("management") or {}).get("api_backup_daily_usd", 1.0))
        used = _state().get("api_spent", 0.0)
        if used < cap:
            return "api", f"Claude Code limit reached; API backup (${used:.2f} of ${cap:.2f} today)"
    if engine == "claude_code" and os.environ.get("ANTHROPIC_API_KEY"):
        pool = profit_pool(cfg)
        room = pool["daily_cap"] - api_today()
        if room > 0.25:                                # enough for at least one more call
            return "api", f"subscription paused ({why}); using API paid from profits (${room:.2f} left today)"
    return None, why


def extra_capacity(cfg: dict) -> float:
    """0 = base budget only; grows toward 1 as profit-funded money becomes available."""
    pool = profit_pool(cfg)
    return min(1.0, pool["daily_cap"] / max(1.0, budget(cfg)))


def budget(cfg: dict) -> float:
    """Daily budget of the configured engine. For the API it grows with profit (base + profit pool)."""
    M = cfg.get("management") or {}
    engine = cfg["analyst"]["engine"]
    base = float(M.get(f"{engine}_daily_budget_usd") or DEFAULT_BUDGETS.get(engine, 2.0))
    if engine == "api":
        base += profit_pool(cfg)["daily_cap"]
    return base


def spent_today(cfg: dict | None = None) -> float:
    d = _state()
    if cfg is not None and cfg["analyst"]["engine"] == "api":
        return d.get("api_spent", 0.0)
    return d.get("spent", 0.0)


def limit_hit(message: str) -> None:
    """Claude reported a usage limit: wait 1 h, then 2 h, then 4 h (max) before trying again."""
    d = _state()
    d["backoffs"] = min(d.get("backoffs", 0) + 1, 3)
    wait = 60 * 2 ** (d["backoffs"] - 1)
    d["backoff_until"] = (now() + dt.timedelta(minutes=wait)).isoformat(timespec="minutes")
    write_json(USAGE_FILE, d)
    log("usage_limit", wait_minutes=wait, note=message[:140], effect="Claude paused; stops and exits continue")


def allowed(task: str, cfg: dict) -> tuple[bool, str]:
    """May a Claude call for `task` ('plan', 'review', 'evolve') run now?"""
    d = _state()
    if d.get("backoff_until"):
        try:
            if now() < dt.datetime.fromisoformat(d["backoff_until"]):
                return False, f"usage-limit backoff until {d['backoff_until']}"
        except ValueError:
            pass
    b = budget(cfg)
    used = d.get("spent", 0.0) if cfg["analyst"]["engine"] == "claude_code" else d.get("api_spent", 0.0)
    share = used / b if b > 0 else 1.0
    if share >= PAUSE_AT.get(task, 1.0):
        return False, f"daily budget {share:.0%} used (${used:.2f} of ${b:.2f}); {task} paused"
    return True, f"${used:.2f} of ${b:.2f} used today"


def plan_interval_minutes(cfg: dict, session: str | None) -> float:
    """Claude's live-check interval: hourly 7 am-8 pm ET, every 3 h overnight (subscription);
    slowed down 2x once 85% of the daily budget is used."""
    base = float(cfg["analyst"].get("every_minutes", 60))
    if cfg["analyst"]["engine"] == "claude_code" and session == "overnight":
        base = max(base, 180)
    b = budget(cfg)
    if b > 0 and spent_today(cfg) / b >= 0.85 and extra_capacity(cfg) < 0.5:
        base *= 2
    elif extra_capacity(cfg) >= 1.0 and base > 30:
        base = base / 2                                # well funded by profits: check twice as often
    return base



def expenses(cfg: dict) -> dict:
    """What running the trader has cost so far vs. what it earned (live only)."""
    import datetime as _dt
    M = cfg.get("management") or {}
    t = read_json(TOTALS_FILE) or {}
    if "since" not in t:
        t["since"] = _today()
        write_json(TOTALS_FILE, t)
    days = max(1, (_dt.date.fromisoformat(_today()) - _dt.date.fromisoformat(t["since"])).days + 1)
    sub_month = float(M.get("subscription_monthly_usd", 17.0))
    sub = sub_month * 12 / 365 * days
    api = float(t.get("api_spent_total", 0.0))
    profit = live_realized_profit()
    total = sub + api
    return {"days": days, "since": t["since"], "subscription": round(sub, 2), "api": round(api, 2),
            "total": round(total, 2), "profit": round(profit, 2), "net": round(profit - total, 2),
            "covered": profit >= total, "breakeven_per_day": round(total / days, 2)}
