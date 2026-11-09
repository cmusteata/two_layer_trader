"""Shadow learning: every day, replay the live strategy on TODAY's bars for the whole universe and
record every trade it would have taken and how it would have ended. Fresh, out-of-sample data each
day, with no money at risk, so the system keeps learning even when real trades are few."""
from __future__ import annotations

import json

from . import backtest
from .common import DATA, log, now, read_json

SHADOW_FILE = DATA / "shadow.jsonl"


def run_day(cfg: dict, day: str, symbols: list, loader=None) -> dict:
    """Replay today's regular session for `symbols` with the live strategy, placement and management."""
    from .strategy import active_source, run_signals
    from . import activity
    M = dict(cfg["management"])
    a = activity.settings()
    mode = a["mode"]
    placement = None if mode in ("market",) else ({"mode": "reclaim", **a["placement"]} if mode == "reclaim" else {})
    loader = loader or (lambda s: backtest.load_intraday(s, period="5d"))
    data = {s: b for s in symbols if (b := loader(s))}
    if not data:
        return {"day": day, "trades": 0, "signals": 0}
    sigs = run_signals(active_source(), data)
    rows, n_sig = [], 0
    for sym, bars in data.items():
        today = [i for i, b in enumerate(bars) if b[5] == day]
        if not today:
            continue
        first = today[0]
        day_sigs = [x for x in sigs.get(sym, []) if x[0] >= first]
        n_sig += len(day_sigs)
        if mode == "market_safe":
            placement_ = {}
        else:
            placement_ = placement
        for i, r in backtest.simulate_entries(bars, day_sigs, M, placement=placement_):
            rows.append({"day": day, "ticker": sym, "bar": i - first, "result_r": round(r - backtest_cost(), 3)})
    SHADOW_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SHADOW_FILE, "a") as f:
        for r_ in rows:
            f.write(json.dumps(r_) + "\n")
    rs = [r_["result_r"] for r_ in rows]
    summary = {"day": day, "stocks": len(data), "signals": n_sig, "trades": len(rows),
               "wins": sum(1 for x in rs if x > 0.01), "total_r": round(sum(rs), 2),
               "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0.0}
    log("shadow_day", **summary)
    return summary


def backtest_cost() -> float:
    from .learning import measured_cost_r
    return measured_cost_r()


def recent(days: int = 10) -> list[dict]:
    if not SHADOW_FILE.exists():
        return []
    rows = []
    for line in SHADOW_FILE.read_text(errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    keep = sorted({r["day"] for r in rows})[-days:]
    return [r for r in rows if r["day"] in keep]


def summary_text(days: int = 10) -> str:
    rows = recent(days)
    if not rows:
        return "none yet"
    rs = [r["result_r"] for r in rows]
    by = {}
    for r in rows:
        by.setdefault(r["ticker"], []).append(r["result_r"])
    best = sorted(by.items(), key=lambda kv: sum(kv[1]), reverse=True)[:5]
    return (f"{len(rows)} shadow trades over {len({r['day'] for r in rows})} days, expectancy "
            f"{sum(rs) / len(rs):+.3f}R, win {sum(1 for x in rs if x > 0.01) / len(rs):.0%}; best stocks: "
            + ", ".join(f"{k} {sum(v):+.1f}R/{len(v)}" for k, v in best))
