"""(r163, RULES.md B5) Deposits and withdrawals: money no trade explains is noticed and asked about, never shifted by itself.

Each guard check compares cash (with the money of resting buys) and shares with the last reading that added up:
change in cash + cost of shares bought - proceeds of shares sold = unexplained. A price move does not change the cash.

- under LOG_PCT of the account: nothing. Under ASK_PCT: recorded only, a normal gain or loss.
- ASK_PCT or more: from the first reading on it does not raise the peak. The same in ASK_READS readings over ASK_AFTER_S seconds
  with no order open: the status asks the user what it was.
- The answer (`python -m trader money ...`) is applied by the running trader at its next guard check. It never ends a breaker stop.

One writer per file: the running trader writes money.json, the command writes money_answer.json.
money.json: {base: {cash, held, at}, seen: the amount being watched, open: [asked], confirmed: [for `report`], done: last answer id}.
start_has / peak_has of an amount: how much of it the day's start / the peak already contains; an answer shifts only the rest."""
from __future__ import annotations

import datetime as dt
import json
import math

from .common import log, now, read_json, scale_limits, write_json

ASK_PCT, LOG_PCT = 1.0, 0.1      # % of the account
ASK_READS, ASK_AFTER_S = 3, 300
SAME_PCT = 0.25                  # % of the account: two readings show the same amount
WHEN = "The running trader applies it at its next check (every 5 minutes while a session is open)."
USE = ("Use: python -m trader money [deposit | withdrawal | neither]\n"
       "     python -m trader money record deposit|withdrawal AMOUNT YYYY-MM-DD   (an old one, for `report` only)")


def files():
    from . import learnmode as LM
    d = LM.STATE_FILE.parent
    return d / "money.json", d / "money_answer.json"


def load() -> dict:
    f = files()[0]
    m = read_json(f)
    if f.exists() and not isinstance(m, dict):       # not the same as "nothing saved yet": an open question would be lost
        raise ValueError(f"{f.name} is not readable")
    return m or {}


# ---------------------------------------------------------------- the running trader (called by learnmode._guard_ok)
def check(t, guard_file) -> float | None:
    """Applies the user's answers, looks for new money, and returns how much of the account must not raise the peak (0 or more).
    None: not known now, the peak is not raised. Never raises an error: exits and breakers go on without it."""
    try:
        _answers(t, guard_file)
        return _watch(t, guard_file)
    except Exception as e:
        _error(t, e)
        return None


def mark(t, field: str) -> None:
    """The day's start or the peak ("start" / "peak") is being set to the whole account: it contains every amount seen so far."""
    try:
        m = load()
        items = [*m.get("open", []), *([m["seen"]] if m.get("seen") else [])]
        if any(i[field + "_has"] != i["amount"] for i in items):
            for i in items:
                i[field + "_has"] = i["amount"]
            write_json(files()[0], m)
    except Exception as e:
        _error(t, e)


def _error(t, e) -> None:
    if t.clock() - getattr(t, "_money_error_at", -1e18) > 60:
        t._money_error_at = t.clock()
        try:
            log("money_error", error=repr(e)[:160], effect="deposits and withdrawals not checked now; the peak is not raised meanwhile")
        except Exception:
            pass


def _unexplained(t, cash: float, held: dict, base: dict, small: float, exact: bool = False) -> tuple[float, float]:
    """(money in + or out - since `base` that no trade explains, the same if every change in shares was a trade)."""
    px, own, by_hand, sold = getattr(t, "_px", {}) or {}, 0.0, 0.0, None
    for s in {*base["held"], *held}:
        (q0, c0), (q1, c1) = base["held"].get(s, (0.0, 0.0)), held.get(s, (0.0, 0.0))
        if abs(q1 - q0) < 1e-9:
            continue
        pos = t.state["positions"].get(s) or {}
        if q1 > q0:
            cost = q1 * c1 - q0 * c0 if c1 and (c0 or not q0) else (q1 - q0) * float(pos.get("entry") or px.get(s) or 0)
            mine = bool(pos) and pos.get("ekind") != "manual" and float(pos.get("qty") or 0) >= q1 - 1e-9
        else:
            if sold is None:                         # sales recorded since `base`, the last one per stock
                from .learnmode import trades
                sold = {x.get("ticker"): x for x in trades() if x.get("exit") and str(x.get("closed") or "") >= base["at"]}
            x, price = sold.get(s), None
            if x:
                price, mine = float(x["exit"]), not any(w in str(x.get("why") or "") for w in ("by hand", "by Robinhood"))
            else:
                mine = bool(pos.get("selling"))
                if exact and hasattr(t.broker, "last_sell_fill"):
                    price = (t.broker.last_sell_fill(s) or {}).get("price")
            cost = -(q0 - q1) * float(price or px.get(s) or c0)
        own, by_hand = own + (cost if mine else 0.0), by_hand + (0.0 if mine else cost)
    rest = cash - base["cash"] + own
    full = rest + by_hand
    if by_hand and abs(full) >= small and abs(rest) < small:
        return rest, full                            # shares moved, the cash did not: transferred, or the cash follows later
    return full, full


def _watch(t, guard_file) -> float:
    b = t.broker
    cash = round(float(b.cash()) + float(getattr(b, "_resting", 0) or 0), 2)
    held = {s: [float(p.qty), float(p.avg_cost or 0)] for s, p in b.positions().items() if p.qty}
    account = float(b.equity(getattr(t, "_px", {}) or {}))
    ask, small, same = (pct / 100 * account for pct in (ASK_PCT, LOG_PCT, SAME_PCT))
    m = load()
    before = json.dumps(m)
    base, seen = m.get("base"), m.get("seen")
    if not read_json(guard_file):
        base = None                                  # no peak and no day's start saved: everything starts from this reading
    amount, full = _unexplained(t, cash, held, base, small) if base else (0.0, 0.0)
    hold = max(amount, full)
    settled = max(abs(amount), abs(full)) < small
    if not settled:
        # the time of the account reading; 0 = Robinhood did not answer and this is the old one: not a new reading
        stamp = getattr(b, "_pf_time", None)
        stamp = t.clock() if stamp is None else stamp
        if not seen or abs(seen["amount"] - amount) > same:
            seen = {"amount": round(amount, 2), "at": t.clock(), "day": t.et_now().date().isoformat(), "reads": 1, "stamp": stamp,
                    **{k: (seen or {}).get(k, 0.0) for k in ("start_has", "peak_has")}}
        elif stamp and stamp != seen["stamp"]:
            seen.update(reads=seen["reads"] + 1, stamp=stamp)
        busy = bool(getattr(b, "_sent", None)) or any(p.get("selling") or p.get("unsure") or not p.get("filled", True)
                                                      for p in t.state["positions"].values())
        if seen["reads"] >= ASK_READS and t.clock() - seen["at"] >= ASK_AFTER_S and not busy:
            amount = round(_unexplained(t, cash, held, base, small, exact=True)[0], 2)      # sales by hand: their real price
            if abs(amount) >= ask:
                has = {k: amount if seen[k] == seen["amount"] else seen[k] for k in ("start_has", "peak_has")}
                m.setdefault("open", []).append({"at": seen["at"], "day": seen["day"], "amount": amount, **has})
                log("money_moved", amount=amount, day=seen["day"], effect="no trade explains it; the peak and the day's start "
                    "are not shifted until you say what it was: " + how(amount))
            elif abs(amount) >= small:
                log("money_small", amount=amount, effect="under 1% of the account (dividend, interest, fee?): only recorded")
            settled = True
    if settled:
        seen = None
        if not base or base["cash"] != cash or base["held"] != held:
            base = {"cash": cash, "held": held, "at": now().isoformat(timespec="minutes")}
    m["base"], m["seen"] = base, seen
    if json.dumps(m) != before:
        write_json(files()[0], m)
    total = sum(i["amount"] - i["peak_has"] for i in m.get("open", []))
    if seen and abs(hold) >= ask:
        total += hold - seen["peak_has"]
    return round(max(total, 0.0), 2)


def _answers(t, guard_file) -> None:
    for a in read_json(files()[1]) or []:
        m = load()
        if a["id"] <= m.get("done", 0):
            continue
        item = next((i for i in m.get("open", []) if i["at"] == a.get("at")), None)
        shifted = item is not None and a["kind"] != "neither"
        if item:
            was, g = _shift(guard_file, item if shifted else None)
            m["open"].remove(item)
        if shifted or a["kind"] == "record":
            m.setdefault("confirmed", []).append({"day": (item or a)["day"], "amount": (item or a)["amount"],
                                                  "report_only": not item})
        m["done"] = a["id"]
        write_json(files()[0], m)
        if shifted:
            try:
                scale_limits(t.cfg, t.broker.equity(getattr(t, "_px", {}) or {}))
            except Exception as e:
                t.cfg["limits_unknown"] = True       # set again before the next setup buy (S7)
                _error(t, e)
        if item:
            log("money_answer", kind=a["kind"], amount=item["amount"], day=item["day"], peak_was=was.get("peak"), peak=g.get("peak"),
                start_was=was.get("start"), start=g.get("start"),
                effect="peak and day's start shifted by what they did not contain yet; order ceilings recalculated; a stop stays"
                if shifted else "nothing shifted: it counts as a normal gain or loss")
        elif a["kind"] == "record":
            log("money_recorded", amount=a["amount"], day=a["day"], effect="for `report` only: nothing shifted")


def _shift(guard_file, item) -> tuple[dict, dict]:
    """guard.json before and after. `shifted` names the last amount: a crash before money.json is saved cannot shift it twice."""
    was = read_json(guard_file) or {}
    g = dict(was)
    if item and g and g.get("shifted") != item["at"]:
        for k in ("peak", "start"):
            if g.get(k) is not None:
                g[k] = round(g[k] + item["amount"] - item[k + "_has"], 2)
        g["shifted"] = item["at"]
        write_json(guard_file, g)
    return was, g


# ---------------------------------------------------------------- the user's side (`python -m trader money`, status, report)
def _usd(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


def how(amount: float) -> str:
    return f"python -m trader money {'deposit' if amount > 0 else 'withdrawal'}   (or: python -m trader money neither)"


def _waiting(m: dict) -> list:
    return [a for a in read_json(files()[1]) or [] if a["id"] > m.get("done", 0)]


def status_lines() -> list[str]:
    try:
        m = load()
        said = {a.get("at"): a["kind"] for a in _waiting(m)}
        return [f"MONEY:    {_usd(i['amount'])} seen on {i['day']}, no trade explains it. "
                + (f"Your answer ({said[i['at']]}) is applied at the trader's next check." if i["at"] in said
                   else f"What was it?  {how(i['amount'])}") for i in m.get("open", [])]
    except Exception as e:
        return [f"MONEY:    deposits and withdrawals cannot be shown: {e!r}"]


def command(words: list) -> str:
    """`python -m trader money ...`: shows the open questions, answers the oldest one, or records an old amount for `report`."""
    m = load()
    waiting = _waiting(m)
    kind = words[0].lower() if words else ""
    if not words:
        done = [f"  {c['day']}  {_usd(c['amount'])}" + ("  (report only)" if c.get("report_only") else "")
                for c in m.get("confirmed", [])]
        return "\n".join([*(status_lines() or ["No open question about deposits or withdrawals."]), "Counted in `report`:",
                          *(done or ["  none"])])
    if kind == "record":
        try:
            _, what, amount, day = words
            value = round(float(amount.replace("$", "").replace(",", "")), 2)
            when = dt.date.fromisoformat(day)
            if what.lower() not in ("deposit", "withdrawal") or not (math.isfinite(value) and value > 0) or when > dt.date.today():
                raise ValueError
        except ValueError:
            return "Nothing recorded.\n" + USE
        value = value if what.lower() == "deposit" else -value
        new = {"kind": "record", "amount": value, "day": when.isoformat()}
        text = f"{_usd(value)} on {when}: for `report` only, nothing is shifted."
    elif kind in ("deposit", "withdrawal", "neither") and len(words) == 1:
        said = {a.get("at") for a in waiting}
        item = next((i for i in m.get("open", []) if i["at"] not in said), None)
        if not item:
            return "No open question about deposits or withdrawals; nothing changed."
        if kind == ("withdrawal" if item["amount"] > 0 else "deposit"):
            return f"{_usd(item['amount'])} cannot be a {kind}; nothing changed. Use: {how(item['amount'])}"
        new = {"kind": kind, "at": item["at"]}
        text = f"{_usd(item['amount'])} ({item['day']}): {kind}."
    else:
        return USE
    new["id"] = max([m.get("done", 0), *(a["id"] for a in waiting)]) + 1
    write_json(files()[1], [*waiting, new])
    return f"{text} {WHEN}"


def moved_since(day: str) -> float:
    """Deposits less withdrawals the user confirmed or recorded, from `day` (YYYY-MM-DD, "" = all) on: for `report`."""
    return sum(c["amount"] for c in load().get("confirmed", []) if c["day"] >= day)
