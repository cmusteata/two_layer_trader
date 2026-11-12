"""Shadow trades for learning mode (r67): virtual trades on every momentum candidate, real or not.

Every few minutes each stock with momentum on (and enough trading) gets a virtual entry at the current
price, whether or not the rules would buy it. Every minute the open ones are scored on live quotes under
several exit rules at once, including the live market-direction rule; the spread at entry is charged.
Nothing is ever ordered. Results feed `show` and the size rule (1 share until the live rule's shadow
average is positive over enough trades).
"""
from __future__ import annotations

import json

from .common import DATA, read_json, write_json

OPEN_FILE = DATA / "learn_shadow_open.json"
DONE_FILE = DATA / "learn_shadow.jsonl"
HORIZON_MIN = 240                # every shadow is closed after 4 h at the latest
MAX_OPEN = 80
LIVE_RULE = "live (market-aware)"
MIN_FOR_SIZE = 100               # shadow results needed before the live rule can allow more than 1 share

# name -> (kind, a, b, minutes); same families as the 11-10 exit search
RULES = {
    "hold 5m": ("hold", None, None, 5), "hold 15m": ("hold", None, None, 15), "hold 30m": ("hold", None, None, 30),
    "hold 60m": ("hold", None, None, 60), "hold 120m": ("hold", None, None, 120),
    "tp 0.3 / sl 0.25 / 15m": ("tpsl", 0.3, 0.25, 15), "tp 0.5 / sl 0.25 / 30m": ("tpsl", 0.5, 0.25, 30),
    "tp 0.5 / sl 0.5 / 60m": ("tpsl", 0.5, 0.5, 60), "tp 1.0 / sl 0.5 / 120m": ("tpsl", 1.0, 0.5, 120),
    "trail 1% after +1% / 120m": ("trail", 1.0, 1.0, 120), "trail 0.5% after +0.5% / 60m": ("trail", 0.5, 0.5, 60),
    "trail 1.5% after +1% / 240m": ("trail", 1.0, 1.5, 240),
}


def load_open() -> dict:
    return read_json(OPEN_FILE) or {}


def save_open(d: dict) -> None:
    write_json(OPEN_FILE, d)


POLICY_RULES = ("patient", "fast", "fast_ext", "ext_slow", "pm_hold", "tight", "hold_close")    # (r68) the playbook's exit policies


def new(sym: str, t: float, px: float, cost_pct: float, info: dict, stop_px: float | None = None,
        live_policy: str | None = None) -> dict:
    """A virtual entry. With `live_policy` (r68) the live rule's result is the result of the policy the
    trader would use in this context; the four playbook policies are scored on every shadow."""
    return {"sym": sym, "t": t, "px": px, "hi": px, "cost": cost_pct, "info": info, "stop_px": stop_px,
            "live_policy": live_policy, "pstate": {n: {} for n in POLICY_RULES},
            "rules": {n: None for n in list(RULES) + list(POLICY_RULES) + [LIVE_RULE]}}


def _rule(kind, a, b, lim, ret, hi_ret, held):
    """None while open, else the % result (before cost) for one exit rule at one moment."""
    if kind == "hold":
        return ret if held >= lim else None
    if kind == "tpsl":
        if ret <= -b or ret >= a or held >= lim:
            return ret
        return None
    if kind == "trail":
        stop = -b
        if hi_ret >= a:
            stop = max(stop, ((1 + hi_ret / 100) * (1 - b / 100) - 1) * 100)
        if ret <= stop or held >= lim:
            return ret
    return None


def step(sh: dict, t: float, px: float, regime: str, regime_exit, now_hm: int | None = None,
         regular_now: bool = True, roll: bool = False) -> bool:
    """Advance one shadow by one price; True once every rule has closed (or the horizon is reached)."""
    from . import playbook as PB
    held = (t - sh["t"]) / 60
    sh["hi"] = max(sh["hi"], px)
    ret, hi_ret = (px / sh["px"] - 1) * 100, (sh["hi"] / sh["px"] - 1) * 100
    for name, (kind, a, b, lim) in RULES.items():
        if sh["rules"][name] is None:
            sh["rules"][name] = _rule(kind, a, b, lim, ret, hi_ret, held)
    for name in POLICY_RULES:
        if name in sh["rules"] and sh["rules"][name] is None:
            ps = sh.setdefault("pstate", {}).setdefault(name, {})
            if PB.policy_exit(name, sh["px"], px, held, now_hm if now_hm is not None else 0, ps,
                              stop_px=sh.get("stop_px"), regular_now=regular_now and now_hm is not None,
                              roll=roll):
                sh["rules"][name] = ret
    if sh.get("live_policy") in sh["rules"]:
        sh["rules"][LIVE_RULE] = sh["rules"][sh["live_policy"]]
    elif sh["rules"][LIVE_RULE] is None and regime_exit(sh["px"], px, sh["hi"], held, regime) is not None:
        sh["rules"][LIVE_RULE] = ret
    if held >= HORIZON_MIN:
        for name in sh["rules"]:
            if sh["rules"][name] is None:
                sh["rules"][name] = ret
    return all(v is not None for v in sh["rules"].values())


def finish(sh: dict, t: float) -> dict:
    """Closed shadow record: every rule's result after the spread."""
    rec = {"sym": sh["sym"], "t": sh["t"], "closed": t, "px": sh["px"], "cost": sh["cost"], "info": sh["info"],
           "res": {n: round(v - sh["cost"], 4) for n, v in sh["rules"].items()}}
    DONE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(DONE_FILE, "a") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def done(cycle: str | None = None, cycle_of=None) -> list:
    if not DONE_FILE.exists():
        return []
    out = []
    for line in DONE_FILE.read_text(errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if cycle is None or (cycle_of and cycle_of(r["t"]) == cycle):
            out.append(r)
    return out


def summarize(recs: list) -> dict:
    """{rule: {"n", "avg", "won"}} plus the same split by market direction, leaders and hours."""
    def agg(rs):
        out = {}
        for n in list(RULES) + list(POLICY_RULES) + [LIVE_RULE]:
            v = [r["res"][n] for r in rs if r["res"].get(n) is not None]
            if v:
                out[n] = {"n": len(v), "avg": sum(v) / len(v), "won": sum(1 for x in v if x > 0) / len(v)}
        return out
    split = lambda key: {k: agg([r for r in recs if r["info"].get(key) == k])
                         for k in sorted({r["info"].get(key) for r in recs if r["info"].get(key) is not None}, key=str)}
    ctx = {}
    for r in recs:
        i = r["info"]
        if i.get("kind"):
            ctx.setdefault(f"{i['kind']}|{i.get('group')}|{i.get('daytype')}", []).append(r)
    return {"all": agg(recs), "regime": split("regime"), "leader": split("leader"), "group": split("group"),
            "kind": split("kind"), "daytype": split("daytype"), "macro_side": split("macro_side"),
            "context": {k: agg(v) for k, v in ctx.items()},
            "n": len(recs)}


def live_rule_ok() -> tuple[bool, str]:
    """May real trades use more than 1 share? Only once the live rule's shadow average is positive."""
    s = summarize(done()).get("all", {}).get(LIVE_RULE)
    if not s or s["n"] < MIN_FOR_SIZE:
        return False, f"shadow trades: {s['n'] if s else 0} of {MIN_FOR_SIZE} needed"
    if s["avg"] <= 0:
        return False, f"shadow average {s['avg']:+.3f}% over {s['n']} (not positive)"
    return True, f"shadow average {s['avg']:+.3f}% over {s['n']}"
