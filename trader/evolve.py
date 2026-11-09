"""Fast self-improvement: Claude rewrites the intraday strategy, the backtester judges it.

Each round: Claude sees the current strategy code, its results, and every earlier attempt (so it
doesn't repeat failed ideas), and returns an improved version. The new code is checked, run in an
isolated process, and backtested on ~60 days of 5-minute bars across several liquid stocks.
It is adopted only if it beats the current strategy on the newest 30% of the data, which the
earlier rounds' choices never depended on, with enough trades and without a much deeper drawdown.
"""
from __future__ import annotations

import json
import re

from . import backtest
from .common import DATA, log, now, read_json, write_json
from .strategy import ACTIVE_FILE, active_source, validate

HISTORY_FILE = DATA / "evolve_history.jsonl"
CHALLENGER_FILE = DATA / "strategy_challenger.py"
CHALLENGER_META = DATA / "strategy_challenger.json"
FORWARD_MIN_TRADES = 20
ARCHIVE = DATA / "strategies"
MIN_VALID_TRADES = 20

SYSTEM = """You improve an intraday stock-trading entry strategy written in Python.

The strategy file must define signals(bars) and may only `import math`. bars is a list of
(open, high, low, close, volume, day) 5-minute regular-hours bars, oldest first. It returns
(i, stop_distance, target_r) tuples: enter at the open of bar i+1, stop at entry - stop_distance,
take-profit at entry + target_r * stop_distance (target_r between 0.5 and 10).

Entry placement is done by the trader's code after your signal: it waits (up to 30 minutes) for a
dip below the nearest obvious level (swing low, day low, prior-day low, round number), where other
traders' stops sit, to close back above that level, then buys with the stop below that dip's low
plus a buffer. No such failed stop run = no trade. So your signal decides WHEN conditions favor a
long (and target_r); stop_distance is a minimum. The owner wants enough trades to learn from:
aim for at least about one setup per stock per trading day, as long as expectancy stays positive.

Fixed by the trader's code (you can't change these): position size (fixed risk per trade),
breakeven stop at +{be}R, selling {frac:.0%} at +{part}R, trailing stop {trail}R below the high,
selling everything at the end of each day, one position at a time per stock, and a cost of 0.05R
per trade for spread and slippage. Results are in R (1R = amount risked).

Goal: higher expectancy (average R per trade) on unseen recent data, with a smaller drawdown,
and enough setups to keep trading (too few trades = too little to learn from).
Prefer simple, robust rules over many finely tuned conditions; avoid ideas already tried below
that failed. Use only information available at bar i (no look-ahead: never read bars after i).

Reply with exactly:
<idea>one sentence describing what you changed and why</idea>
<strategy>
...the complete new Python file...
</strategy>"""


def _history(n=25) -> list[dict]:
    if not HISTORY_FILE.exists():
        return []
    rows = []
    for line in HISTORY_FILE.read_text(errors="replace").splitlines()[-n:]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def _record(row: dict) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY_FILE, "a") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _fmt(m: dict) -> str:
    return (f"{m['trades']} trades, expectancy {m['expectancy_r']:+.3f}R, win {m['win_rate']:.0%}, "
            f"not losing {m['not_losing']:.0%}, profit factor {m['profit_factor']}, max drawdown {m['max_dd_r']}R")


MAX_ROUNDS_PER_DAY = 10


def rounds_today() -> int:
    day = now().strftime("%Y-%m-%d")
    return sum(1 for h in _history(200) if h.get("ts", "").startswith(day))


def _better(new: dict, cur: dict, tries: int = 0) -> bool:
    """Each extra round judged on the same day's data must clear a higher bar: the more versions
    are tried on one dataset, the likelier one looks good by luck. The locked holdout (newest data,
    never used to choose) must not be negative."""
    v, c = new["valid"], cur["valid"]
    margin = 0.01 + 0.005 * tries
    h = new.get("holdout") or {"trades": 0, "expectancy_r": 0}
    return (v["trades"] >= MIN_VALID_TRADES and new["train"]["expectancy_r"] > 0
            and v["expectancy_r"] > max(c["expectancy_r"], 0) + margin
            and v["max_dd_r"] <= c["max_dd_r"] * 1.3 + 2
            and (h["trades"] < 5 or h["expectancy_r"] > 0))


def variants(src: str, scales=(0.85, 1.15)) -> list[str]:
    """Copies of the strategy with every number in PARAMS nudged (robustness check)."""
    import ast
    tree = ast.parse(src)
    out = []
    for f in scales:
        t = ast.parse(src)
        found = False
        for node in ast.walk(t):
            if isinstance(node, ast.Assign) and any(isinstance(x, ast.Name) and x.id == "PARAMS" for x in node.targets) \
                    and isinstance(node.value, ast.Dict):
                found = True
                for v in node.value.values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, (int, float)) and not isinstance(v.value, bool):
                        nv = v.value * f
                        v.value = max(1, int(round(nv))) if isinstance(v.value, int) else nv
        if found:
            out.append(ast.unparse(t))
    del tree
    return out


def robust(src: str, res: dict, data: dict, M: dict) -> tuple[bool, str]:
    """A real edge survives small parameter changes; a lucky one usually doesn't."""
    vs = variants(src)
    if not vs:
        return True, "no PARAMS to vary"
    exps = [backtest.evaluate_strategy(v, data, M)["valid"]["expectancy_r"] for v in vs]
    base = res["valid"]["expectancy_r"]
    ok = all(e > 0 and e >= 0.4 * base for e in exps)
    return ok, f"nudged PARAMS -> expectancy {', '.join(f'{e:+.3f}R' for e in exps)} (base {base:+.3f}R)"


def _challenger_meta() -> dict:
    return read_json(CHALLENGER_META) or {}


def forward_check(cfg: dict, symbols: list, loader=None) -> dict:
    """Champion/challenger: a new version must also beat the live strategy on days AFTER it was
    chosen (data it could not have been fitted to) before it trades real money."""
    meta = _challenger_meta()
    if not CHALLENGER_FILE.exists() or not meta.get("created_day"):
        return {"status": "no challenger"}
    loader = loader or backtest.load_intraday
    M = cfg["management"]
    data = {s: b for s in dict.fromkeys(list(symbols) + backtest.basket()) if len(b := loader(s)) > 500}
    if not data:
        return {"status": "no data"}
    ch = backtest.evaluate_strategy(CHALLENGER_FILE.read_text(), data, M, after_day=meta["created_day"])["forward"]
    cp = backtest.evaluate_strategy(active_source(), data, M, after_day=meta["created_day"])["forward"]
    result = {"challenger": ch, "champion": cp, "since": meta["created_day"]}
    if ch["trades"] < FORWARD_MIN_TRADES:
        result["status"] = f"waiting: {ch['trades']} of {FORWARD_MIN_TRADES} forward trades"
    elif ch["expectancy_r"] > max(cp["expectancy_r"], 0):
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        (ARCHIVE / f"champion_{now().strftime('%Y%m%d_%H%M%S')}.py").write_text(active_source(), encoding="utf-8")
        ACTIVE_FILE.write_text(CHALLENGER_FILE.read_text(), encoding="utf-8")
        CHALLENGER_FILE.unlink(missing_ok=True)
        CHALLENGER_META.unlink(missing_ok=True)
        result["status"] = "PROMOTED: challenger now trades live"
    else:
        CHALLENGER_FILE.unlink(missing_ok=True)
        CHALLENGER_META.unlink(missing_ok=True)
        result["status"] = "discarded: did not beat the live strategy on new days"
    log("forward_check", status=result["status"], challenger=_fmt(ch), champion=_fmt(cp))
    return result


def evolve(cfg: dict, symbols: list, rounds: int = 5, ask=None, loader=None) -> dict:
    from . import analyst
    ask = ask or (lambda c, sy, us: analyst.ask(c, sy, us, "evolve"))
    loader = loader or backtest.load_intraday
    M = cfg["management"]
    from . import usage
    extra = usage.extra_capacity(cfg)                       # profits fund learning on more stocks
    basket = backtest.basket(8 + int(round(extra * 12)))   # more profit -> more stocks (dynamic universe)
    data = {s: b for s in dict.fromkeys(list(symbols) + basket) if len(b := loader(s)) > 500}
    if not data:
        log("evolve_skipped", reason="no intraday price history available")
        return {"rounds": 0, "adopted": 0, "reason": "no data"}
    cur_src = CHALLENGER_FILE.read_text() if CHALLENGER_FILE.exists() else active_source()
    cur = backtest.evaluate_strategy(cur_src, data, M)
    log("evolve_start", stocks=len(data), current_valid=_fmt(cur["valid"]))
    system = SYSTEM.format(be=M["breakeven_at_r"], frac=M["partial_fraction"], part=M["partial_at_r"],
                           trail=M["trail_r"])
    adopted, rnd = 0, 0
    from . import usage
    rounds = min(rounds, max(0, MAX_ROUNDS_PER_DAY - rounds_today()))
    if rounds == 0:
        log("evolve_skipped", reason=f"already {MAX_ROUNDS_PER_DAY} rounds on today's data")
    for rnd in range(1, rounds + 1):
        eng_u, why_u = usage.route("evolve", cfg)
        ok_u = eng_u is not None
        if not ok_u:
            log("evolve_paused", reason=why_u)
            break
        tried = "\n".join(f"- {'ADOPTED' if h.get('adopted') else 'rejected'}: {h.get('idea', '?')} -> "
                          f"{h.get('result', h.get('error', ''))}" for h in _history()) or "- nothing yet"
        user = (f"Current strategy results:\n  older 70%: {_fmt(cur['train'])}\n"
                f"  newest 30%: {_fmt(cur['valid'])}\n\nEarlier attempts:\n{tried}\n\n"
                f"Current strategy file:\n<current>\n{cur_src}\n</current>")
        row = {"ts": now().isoformat(timespec="seconds"), "round": rnd}
        try:
            text = ask(cfg, system, user)
            idea = re.search(r"<idea>(.*?)</idea>", text, re.S)
            body = re.search(r"<strategy>(.*?)</strategy>", text, re.S)
            row["idea"] = " ".join((idea.group(1) if idea else "?").split())[:240]
            if not body:
                raise ValueError("no <strategy> in reply")
            src = re.sub(r"^```(?:python)?\s*|\s*```$", "", body.group(1).strip())
            why = validate(src)
            if why:
                raise ValueError(f"code rejected: {why}")
            res = backtest.evaluate_strategy(src, data, M)
            row["result"] = f"newest 30%: {_fmt(res['valid'])}"
            row["adopted"] = _better(res, cur, tries=rounds_today())
            if row["adopted"]:
                ok_r, why_r = robust(src, res, data, M)
                row["robustness"] = why_r
                row["adopted"] = ok_r
                if not ok_r:
                    row["result"] += " | rejected: fragile when parameters are nudged"
            if row["adopted"]:
                ARCHIVE.mkdir(parents=True, exist_ok=True)
                (ARCHIVE / f"strategy_{now().strftime('%Y%m%d_%H%M%S')}.py").write_text(src, encoding="utf-8")
                CHALLENGER_FILE.write_text(src, encoding="utf-8")       # forward test before live use
                last_day = max((b[-1][5] for b in data.values() if b and len(b[-1]) > 5), default="")
                write_json(CHALLENGER_META, {"created_day": last_day, "idea": row.get("idea", "")})
                cur_src, cur = src, res
                adopted += 1
        except Exception as e:
            row["adopted"], row["error"] = False, str(e)[:240]
        _record(row)
        log("evolve_round", round=rnd, adopted=row["adopted"], idea=row.get("idea", "")[:100],
            result=row.get("result", row.get("error", ""))[:140])
    log("evolve_done", rounds=rnd if rounds else 0, adopted=adopted, now=_fmt(cur["valid"]))
    return {"rounds": rounds, "adopted": adopted, "valid": cur["valid"], "train": cur["train"]}


def evolve_due(hours: float = 24) -> bool:
    """True when the last evolution round is older than `hours`."""
    import datetime as dt
    rows = _history(1)
    if not rows:
        return True
    try:
        last = dt.datetime.fromisoformat(rows[-1]["ts"])
        return now() - last > dt.timedelta(hours=hours)
    except (KeyError, ValueError):
        return True
