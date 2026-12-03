"""LAYER 1: Claude reviews prices, positions and news, and proposes levels. It never places orders."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict

from . import learning
from . import plan as plan_mod
from .common import JOURNAL, current_session, log, now, scale_limits

PROMPT = """You are the analyst in a two-layer trading system. You do not place orders.
You set price levels; separate code enforces them within hard limits.

For each stock give:
- stance: "buy" (buy if price drops to entry_below), "hold" (no new buys, keep stops), or "exit" (sell now)
- entry_below: buy at or below this price (for "buy"; at or below the current price)
- target_usd: position size in dollars (code caps it at {max_pos})
- stop_loss: sell everything at or below this ({lo:.0%} to {hi:.0%} below current price)
- take_profit: sell everything at or above this, or null
- reason: 1-3 sentences of evidence
- event_risk: true if earnings, an FDA/court/regulatory decision, an offering, or other scheduled
  major news is within about one trading day (check the date); otherwise false

Prefer "hold" when evidence is weak or a big event is close. Base levels on the prices given.

How the code manages a trade after entry (so set levels with this in mind):
- Size: each trade risks {risk_pct:.1%} of the account between entry and stop, so a tighter
  stop means more shares. Put the stop where the trade idea is clearly wrong (below support).
- Buys need take_profit >= {min_rr}x the risk (entry - stop) or they become "hold".
- At +1R the stop moves to breakeven; at +{partial_r}R half is sold; the rest trails 1R below
  the high. So take_profit is the full target for the remaining shares.
- An "exit" stance sells immediately; use it when the reason for owning the stock is gone.

Stop and entry placement (the owner's rule): most traders put stops just below obvious levels
(recent swing lows, the day's low, the prior day's low, round numbers), and price often dips through
them before reversing. Never put the stop just under such a level: put it clearly below the zone an
overshoot reaches. Prefer entries after such a dip has happened and price is back above the level.
Missing a trade is better than being stopped out; if no safe stop location exists, choose "hold".
The code also moves any stop that sits just under an obvious level or round number further down.
Outside regular hours (premarket, afterhours, overnight) liquidity is thin and spreads are wide:
be more conservative with entries and sizes.

Lessons you wrote after reviewing your own past trades (apply them):
{lessons}

Owner's notes:
{notes}

Reply with JSON inside <plan></plan> tags only, like:
<plan>{{"stocks": [{{"ticker": "GRML", "stance": "hold", "entry_below": null, "target_usd": 0,
"stop_loss": 5.40, "take_profit": null, "reason": "...", "event_risk": false}}]}}</plan>"""


def daily_ranges(tickers, loader=None) -> dict:
    """Typical daily range (high-low)/close per stock, from the last few regular sessions."""
    from . import backtest
    out = {}
    for t in tickers:
        try:
            bars = (loader or (lambda s_: backtest.load_intraday(s_, period="5d")))(t)
        except Exception:
            continue
        days = {}
        for b in bars:
            if " " in str(b[5]):
                continue                                   # premarket/after-hours keys
            d = days.setdefault(b[5], [b[1], b[2], b[3]])
            d[0], d[1], d[2] = max(d[0], b[1]), min(d[1], b[2]), b[3]
        rs = [(h - l) / c for h, l, c in days.values() if c]
        if rs:
            out[t] = sum(rs) / len(rs)
    return out


def harden_stops(plans, prices, cfg, min_rr, loader=None) -> None:
    """Move stops that sit just under obvious levels or round numbers further down (never up),
    re-check reward/risk, and turn a buy that no longer qualifies into hold."""
    from . import backtest
    from .common import round_px
    from .placement import PLACEMENT_DEFAULTS, atr, obvious_levels, reclaim_stop
    lo, hi = cfg["limits"]["stop_distance_pct"]
    for t, p in plans.items():
        if not p.stop_loss or t not in prices:
            continue
        try:
            bars = (loader or (lambda s: backtest.load_intraday(s, period="5d")))(t)
        except Exception:
            bars = []
        if len(bars) < 30:
            continue
        a = atr(bars)
        levels = obvious_levels(bars, PLACEMENT_DEFAULTS["lookback_bars"])
        new = round_px(reclaim_stop(p.stop_loss + PLACEMENT_DEFAULTS["stop_beyond_atr"] * a, levels,
                                    prices[t], a))
        new = min(new, p.stop_loss)
        if new < p.stop_loss:
            if (prices[t] - new) / prices[t] > hi:
                p.stance = "hold" if p.stance == "buy" else p.stance
                log("stop_hardened", ticker=t, old=p.stop_loss, new=new,
                    note="safe stop is too far away; buy -> hold (missing beats being stopped out)")
            log("stop_hardened", ticker=t, old=p.stop_loss, new=new, note="moved off an obvious level")
            p.stop_loss = new
        if p.stance == "buy" and p.entry_below and p.take_profit and p.entry_below > p.stop_loss:
            if (p.take_profit - p.entry_below) / (p.entry_below - p.stop_loss) < min_rr - 1e-9:
                p.stance = "hold"
                log("plan_fixed", ticker=t, fixes="after hardening the stop, reward/risk is too low -> hold")


_last_switch_log: dict = {}


def ask(cfg, system: str, user: str, task: str = "plan") -> str:
    """Send one Claude call through the engine the usage governor picks."""
    from . import usage
    engine, why = usage.route(task, cfg)
    if engine is None:
        raise RuntimeError(f"skipped by usage governor: {why}")
    global _last_switch_log
    if engine != cfg["analyst"]["engine"] and time.time() - _last_switch_log.get(task, 0) > 1800:
        log("engine_switch", task=task, to=engine, why=why)          # at most every 30 min per task
        _last_switch_log[task] = time.time()
    log("claude_call", task=task, engine="Claude Pro subscription (Claude Code)" if engine == "claude_code"
        else "Claude API" + (" (backup)" if engine != cfg["analyst"]["engine"] else ""))
    if engine == "claude_code":
        try:
            return _ask_claude_code(cfg, system, user)
        except Exception as e:
            # (r70) the Claude API is always the backup: any Claude Code failure (missing, error, limit)
            # falls back to the API within the daily backup cap, if a key is set
            import os
            cap = float((cfg.get("management") or {}).get("api_backup_daily_usd", 1.0))
            if not os.environ.get("ANTHROPIC_API_KEY") or usage.api_today() >= cap:
                raise
            if "auth" in repr(e).lower() and _last_switch_log.get("auth_day") != time.strftime("%Y-%m-%d"):
                _last_switch_log["auth_day"] = time.strftime("%Y-%m-%d")     # (r142) once a day
                log("claude_login_failed", error=repr(e)[:120],
                    effect="Claude API backup used; log in to Claude Code again (claude /login)")
            if time.time() - _last_switch_log.get("fallback:" + task, 0) > 1800:
                log("engine_switch", task=task, to="api", why=f"Claude Code failed ({repr(e)[:100]}); API backup")
                _last_switch_log["fallback:" + task] = time.time()
            return _ask_api(cfg, system, user, search=False, max_tokens=2000 if task == "review" else None)
    return _ask_api(cfg, system, user, search=task not in ("explain", "review"),   # explanations: no search
                    max_tokens=2000 if task == "review" else None)


def has_key() -> bool:
    import os
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def claude_path():
    import shutil
    return shutil.which("claude")


def ready(cfg) -> tuple[bool, str]:
    """Can the chosen engine run? Returns (ok, message for the user)."""
    if cfg["analyst"]["engine"] == "claude_code":
        if claude_path():
            return True, "Claude Code (your Claude subscription)"
        return False, ("Claude Code isn't installed or isn't on PATH. Install it, run `claude` once "
                       "and log in with your Claude subscription, then open a new window.")
    if has_key():
        return True, "Claude API (API credits)"
    return False, 'Set your API key first:  setx ANTHROPIC_API_KEY "your-key"  (then open a new window)'


def _ask_api(cfg, system: str, user: str, search: bool = True, max_tokens: int | None = None) -> str:
    import anthropic
    try:
        msg = _api_call(cfg, system, user, search, max_tokens)
    except Exception as e:
        text = str(e).lower()
        if any(k in text for k in ("credit balance", "rate limit", "rate_limit", "billing", "429")):
            from . import usage
            usage.limit_hit(f"API: {str(e)[:120]}")
        raise
    return _api_text(msg)


def _api_call(cfg, system: str, user: str, search: bool = True, max_tokens: int | None = None):
    import anthropic
    return anthropic.Anthropic().messages.create(
        model=cfg["analyst"]["model"], max_tokens=max_tokens or (4000 if search else 800), system=system,
        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}] if search else [],
        messages=[{"role": "user", "content": user}])


def _api_text(msg) -> str:
    try:                                                 # estimated cost (Sonnet-class list prices)
        u = msg.usage
        searches = getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0
        usd = u.input_tokens * 2 / 1e6 + u.output_tokens * 10 / 1e6 + searches * 0.01
        log("api_cost", usd=round(usd, 4), input_tokens=u.input_tokens, output_tokens=u.output_tokens,
            searches=searches)
        from . import usage
        usage.record(usd, "api")
    except Exception:
        pass
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def _ask_claude_code(cfg, system: str, user: str) -> str:
    """One scripted Claude Code run on your own subscription login.
    - ANTHROPIC_API_KEY is removed from its environment: with it set, Claude Code would bill API credits.
    - Not --bare: bare mode can't use a subscription login.
    - Runs in an empty folder, may only search/read the web, and can't edit files or run commands."""
    import os
    import subprocess
    from .common import DATA
    exe = claude_path()
    if not exe:
        raise RuntimeError("Claude Code not found on PATH")
    work = DATA / "claude_code"
    work.mkdir(parents=True, exist_ok=True)
    sys_file = work / "system_prompt.txt"
    sys_file.write_text(system, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    args = [exe, "-p", "--output-format", "json",
            "--model", cfg["analyst"].get("claude_code_model", "sonnet"),
            "--append-system-prompt-file", str(sys_file),
            "--allowedTools", "WebSearch,WebFetch",
            "--permission-mode", "dontAsk",
            "--max-turns", "15"]
    r = subprocess.run(args, input=user, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=str(work), env=env, timeout=600)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(f"Claude Code exit {r.returncode}: {(r.stdout or r.stderr).strip()[:300]}")
    if r.returncode != 0 or out.get("is_error"):
        msg = str(out.get("result") or out.get("subtype"))
        if "limit" in msg.lower():
            from . import usage
            usage.limit_hit(msg)
        raise RuntimeError(f"Claude Code: {msg[:300]}")
    if out.get("total_cost_usd") is not None:
        log("subscription_use", equivalent_usd=round(float(out["total_cost_usd"]), 4),
            note="covered by your Claude plan, not billed per token")
        from . import usage
        usage.record(float(out["total_cost_usd"]), "sub")
    return out.get("result", "")


def run(cfg, broker) -> bool:
    a, L = cfg["analyst"], cfg["limits"]
    prices = broker.quotes(cfg["tickers"])
    if not prices:
        log("analyst_skipped", reason="no prices available")
        return False
    recent = []
    if JOURNAL.exists():
        recent = [json.loads(l) for l in JOURNAL.read_text().splitlines() if '"ORDER' in l][-10:]
    current, _ = plan_mod.load(cfg["tickers"])
    try:
        scale_limits(cfg, broker.equity(prices))
    except Exception:
        pass
    M = cfg.get("management") or {}
    context = json.dumps({
        "time_utc": now().isoformat(timespec="minutes"), "session": current_session() or "closed",
        "prices": prices,
        "cash": round(broker.cash(), 2),
        "positions": {t: asdict(p) for t, p in broker.positions().items()},
        "current_plan": {t: asdict(p) for t, p in current.items()},
        "recent_orders": recent,
        "risk_level": dict(zip(("multiplier", "why"), learning.risk_multiplier(M))),
        "completed_trades_recent": learning.summary_for_prompt(8) or "none yet"}, indent=1, default=str)
    M = cfg.get("management") or {}
    system = PROMPT.format(max_pos=L["max_position_usd"], lo=L["stop_distance_pct"][0],
                           hi=L["stop_distance_pct"][1], notes=a.get("notes", ""),
                           risk_pct=M.get("risk_per_trade_pct", 0.005), min_rr=M.get("min_reward_risk", 1.5),
                           partial_r=M.get("partial_at_r", 1.5),
                           lessons="\n".join(f"- {x}" for x in learning.lessons()) or "- none yet")
    user = f"Check recent news, then plan for: {', '.join(cfg['tickers'])}\n\n{context}"
    engine = a["engine"]
    try:
        text = ask(cfg, system, user, "plan")
        found = re.search(r"<plan>(.*?)</plan>", text, re.S)
        if not found:
            raise ValueError("no <plan> in Claude's reply: " + text.strip()[:150])
        raw = json.loads(found.group(1).strip().removeprefix("```json").removesuffix("```"))
    except Exception as e:
        log("analyst_error", engine=engine, error=repr(e)[:250], effect="keeping previous plan")
        return False
    plans = plan_mod.check(raw, prices, L, cfg["tickers"], (cfg.get("management") or {}).get("min_reward_risk", 1.5),
                           ranges=daily_ranges(cfg["tickers"]))
    if (cfg.get("management") or {}).get("harden_stops", True):
        harden_stops(plans, prices, cfg, (cfg.get("management") or {}).get("min_reward_risk", 1.5))
    plan_mod.save(plans, engine)
    for t, p in plans.items():
        log("plan", ticker=t, stance=p.stance, entry=p.entry_below, stop=p.stop_loss,
            take_profit=p.take_profit, size=p.target_usd, reason=p.reason[:100])
    return True


REVIEW_PROMPT = """You are reviewing the completed trades of a two-layer trading system that you plan for.
Code enforces risk limits, breakeven stops, partial profits and trailing stops; you choose stance,
entry, stop and take-profit. Find what separated losing trades from winning ones and write at most
{n} short, specific lessons (one sentence each, at most 60 words) that will improve future plans. Only state lessons the
trades below actually support; keep earlier lessons that still hold, drop ones the data contradicts.
Never suggest changing risk limits or sizes. If there is too little data, return fewer lessons.

Current lessons:
{current}

Reply with JSON inside <lessons></lessons> tags only, like:
<lessons>{{"lessons": ["...", "..."]}}</lessons>"""


def review(cfg) -> bool:
    """Daily self-review: turn completed trades into lessons for future plans."""
    trades = learning.closed_trades()
    from . import shadow
    if not trades and not shadow.recent():
        log("review_skipped", reason="no completed or shadow trades yet")
        return False
    system = REVIEW_PROMPT.format(n=learning.MAX_LESSONS,
                                  current="\n".join(f"- {x}" for x in learning.lessons()) or "- none")
    from . import shadow
    user = ("Completed trades, oldest first:\n" + learning.summary_for_prompt(40)
            + "\n\nShadow trades (what the strategy would have done on every stock in the daily universe, "
              "no money involved):\n" + shadow.summary_text())
    engine = cfg["analyst"]["engine"]
    try:
        text = ask(cfg, system, user, "review")
        found = re.search(r"<lessons>(.*?)</lessons>", text, re.S)
        if not found:
            raise ValueError("no <lessons> in reply: " + text.strip()[:150])
        items = json.loads(found.group(1).strip().removeprefix("```json").removesuffix("```")).get("lessons", [])
    except Exception as e:
        learning.review_failed()
        log("review_error", engine=engine, error=repr(e)[:250],
            effect=f"keeping previous lessons; next try in {learning.REVIEW_RETRY_MIN} min")
        return False
    saved = learning.save_lessons(items, len(trades))
    for x in saved:
        log("lesson", text=x)
    return True



EXPLAIN_PROMPT = """You are learning to trade one share at a time. A position just closed. Using the market
context recorded at entry (yesterday's range/POC/VWAP, overnight and premarket range/POC, today's VWAP
vs yesterday's, 20/50/150/200 SMAs, support level, HVN/LVN) and the assessments while holding,
explain in 2-3 plain sentences (at most 90 words) why price moved the way it did, and whether the entry location was
good or bad and why. Then give ONE short lesson for choosing better entry locations.
Reply as: <explain>...</explain><lesson>...</lesson>"""


EXPLAIN_MAX_CHARS = 1200      # r78: was 400, which cut explanations mid-sentence


def explain_trade(cfg, trade: dict) -> None:
    """Claude's plain-words explanation of a closed learning-mode trade, plus one lesson."""
    ok, _ = ready(cfg)
    if not ok:
        return
    text = ask(cfg, EXPLAIN_PROMPT, json.dumps({k: trade[k] for k in ("ticker", "kind", "entry", "exit", "pnl",
                                                                       "return_pct", "why", "entry_context",
                                                                       "assessments")}, default=str), "explain")
    ex = re.search(r"<explain>(.*?)</explain>", text, re.S)
    le = re.search(r"<lesson>(.*?)</lesson>", text, re.S)
    if ex:
        log("trade_explained", ticker=trade["ticker"], explanation=learning.clip(ex.group(1), EXPLAIN_MAX_CHARS))
    if le:
        lessons = learning.lessons()
        learning.save_lessons(([" ".join(le.group(1).split())] + lessons)[:learning.MAX_LESSONS],
                              len(learning.closed_trades()))
        log("lesson", text=learning.clip(le.group(1), learning.LESSON_MAX_CHARS))
