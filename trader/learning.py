"""Learning from completed trades.

Two parts, both bounded so they can never loosen your safety limits:
- Code: risk per trade shrinks after losing streaks or negative recent results, and a stock that
  lost several times in a row is paused for a while. Risk never rises above your normal setting.
- Claude: after the close, it reviews completed trades and writes a few lessons that every later
  plan sees. Lessons only shape plans; the code still checks every plan against the limits.
"""
from __future__ import annotations

import datetime as dt
import json

from .common import DATA, JOURNAL, now, read_json, write_json

LESSONS_FILE = DATA / "lessons.json"
MAX_LESSONS = 5
LESSON_MAX_CHARS = 500       # r77: was 220, which cut reviews mid-sentence; longer ones end at a word + "..."


_cache: dict = {}


def closed_trades(limit: int | None = None) -> list[dict]:
    """Completed trades, oldest first: partial and final sales of one trade combined."""
    if not JOURNAL.exists():
        return []
    st = JOURNAL.stat()
    key = (str(JOURNAL), st.st_mtime_ns, st.st_size)
    if _cache.get("key") != key:
        _cache.update(key=key, done=_parse())
    done = _cache["done"]
    return done[-limit:] if limit else list(done)


def _parse() -> list[dict]:
    trades: dict[str, dict] = {}
    for line in JOURNAL.read_text(errors="replace").splitlines():
        if '"TRADE' not in line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        t = trades.setdefault(r.get("trade", "?"), {
            "trade": r.get("trade"), "ticker": r.get("ticker"), "entry": r.get("entry"),
            "pnl": 0.0, "qty": 0.0, "exits": [], "closed": False, "plan_reason": r.get("plan_reason", ""),
            "risk_per_share": r.get("risk_per_share")})
        t["pnl"] += r.get("pnl") or 0.0
        t["qty"] += r.get("qty") or 0.0
        t["exits"].append({"price": r.get("exit"), "qty": r.get("qty"), "why": r.get("why"),
                           "r": r.get("r")})
        if r.get("event") == "TRADE closed":
            t["closed"], t["closed_at"] = True, r.get("ts")
    done = [t for t in trades.values() if t["closed"]]
    for t in done:
        rps = t.get("risk_per_share")
        t["result_r"] = round(t["pnl"] / (rps * t["qty"]), 2) if rps and t["qty"] else None
    return done


def _is_loss(t) -> bool:
    return t["pnl"] < -0.01


def risk_multiplier(M: dict) -> tuple[float, str]:
    """1.0 = normal risk. Shrinks (min 0.25) after losing streaks or when recent trades lose money."""
    recent = closed_trades(limit=M.get("learn_window", 10))
    if not recent:
        return 1.0, "no completed trades yet"
    streak = 0
    for t in reversed(recent):
        if not _is_loss(t):
            break
        streak += 1
    mult, why = 1.0, []
    if streak >= 3:
        mult = min(mult, 0.25)
        why.append(f"{streak} losses in a row")
    elif streak == 2:
        mult = min(mult, 0.5)
        why.append("2 losses in a row")
    if len(recent) >= 5:
        total = sum(t["pnl"] for t in recent)
        if total < 0:
            mult = min(mult, 0.5)
            why.append(f"last {len(recent)} trades lost ${-total:.2f} overall")
    return mult, ("; ".join(why) or "recent results OK")


def cooldown_until(ticker: str, M: dict) -> str | None:
    """After N losses in a row on one stock, no new buys in it for a few days (ISO time or None)."""
    n, days = M.get("cooldown_after_losses", 3), M.get("cooldown_days", 2)
    mine = [t for t in closed_trades() if t["ticker"] == ticker]
    if len(mine) < n or not all(_is_loss(t) for t in mine[-n:]):
        return None
    last = mine[-1].get("closed_at")
    try:
        until = dt.datetime.fromisoformat(last) + dt.timedelta(days=days)
    except (TypeError, ValueError):
        return None
    return until.isoformat() if until > now() else None


def lessons() -> list[str]:
    return (read_json(LESSONS_FILE) or {}).get("lessons", [])


def clip(text, limit: int) -> str:
    """One line of text, at most `limit` chars; a longer one ends at a whole word with "..." (r78)."""
    x = " ".join(str(text).split())
    if len(x) > limit:
        x = x[:limit - 3].rsplit(" ", 1)[0].rstrip(",;:") + "..."
    return x


def save_lessons(items: list, reviewed_trades: int) -> list[str]:
    clean = []
    for x in items[:MAX_LESSONS]:
        x = clip(x, LESSON_MAX_CHARS)
        if x:
            clean.append(x)
    write_json(LESSONS_FILE, {"lessons": clean, "updated": now().isoformat(timespec="minutes"),
                              "reviewed_trades": reviewed_trades,
                              "reviewed_date": now().strftime("%Y-%m-%d")})
    return clean


REVIEW_RETRY_MIN = 30          # a failed review is retried after 30 min, not on every loop (r61)


def review_failed() -> None:
    d = read_json(LESSONS_FILE) or {}
    d["review_failed_at"] = now().isoformat(timespec="seconds")
    write_json(LESSONS_FILE, d)


def review_due(daily: bool = True) -> bool:
    d0 = read_json(LESSONS_FILE) or {}
    if d0.get("review_failed_at"):
        try:
            import datetime as _dt
            if now() - _dt.datetime.fromisoformat(d0["review_failed_at"]) < _dt.timedelta(minutes=REVIEW_RETRY_MIN):
                return False
        except ValueError:
            pass
    from .shadow import recent
    if not closed_trades() and recent(1):
        d = read_json(LESSONS_FILE) or {}
        return d.get("reviewed_date") != now().strftime("%Y-%m-%d")
    """When there are completed trades the last review didn't see (with daily=True, at most once
    a day; with daily=False, after every new completed trade)."""
    d = read_json(LESSONS_FILE) or {}
    n = len(closed_trades())
    if n == 0 or n == d.get("reviewed_trades"):
        return False
    return not daily or d.get("reviewed_date") != now().strftime("%Y-%m-%d")


def summary_for_prompt(limit: int = 15) -> str:
    rows = closed_trades(limit=limit)
    out = []
    for t in rows:
        exits = "; ".join(f"{e['qty']:g} @ {e['price']} ({e['why']})" for e in t["exits"])
        out.append(f"- {t['ticker']} bought {t['entry']}, result {t['result_r']}R (${t['pnl']:.2f}). "
                   f"Sold: {exits}. Reason for buying: {t['plan_reason'][:200]}")
    return "\n".join(out)


def measured_cost_r(minimum: float = 0.05) -> float:
    """Round-trip trading cost in R, measured from live entry slippage (x2 for the exit).
    Until there are 5 measurements, the default 0.05R is used."""
    import statistics
    j = DATA.parent / "live" / "journal.jsonl"
    vals = []
    if j.exists():
        for line in j.read_text(errors="replace").splitlines():
            if '"slippage"' in line:
                try:
                    vals.append(float(json.loads(line).get("slippage_r") or 0))
                except ValueError:
                    pass
    if len(vals) < 5:
        return minimum
    return max(minimum, 2 * statistics.median(vals))
