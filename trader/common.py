"""Settings, files, logging, small helpers."""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path

import yaml

ROOT = Path(os.environ.get("TRADER_HOME", Path.cwd()))
# Paper and live keep completely separate records (plans, daily limits, order log).
MODE = os.environ.get("TRADER_MODE", "paper")
DATA = ROOT / "data" / MODE
PLAN_FILE = DATA / "plan.json"
STATE_FILE = DATA / "state.json"
JOURNAL = DATA / "journal.jsonl"
RUN_OUTPUT = DATA / "run_output.log"      # screen output of a background run
MANAGED_FILE = DATA / "managed_positions.json"   # entry, initial stop, moved stop, high, partial taken
PEAK_FILE = DATA / "peak.json"                    # highest equity seen, for the drawdown breaker

# Risk management. Defaults apply without any config change; override in config.yaml under
# `management:` if you want.
MANAGEMENT_DEFAULTS = {
    "risk_per_trade_pct": 0.0025,  # each trade risks 0.25% of account equity (entry to stop)
    "min_reward_risk": 1.5,        # buys need take-profit >= 1.5x the risk, else -> hold
    "breakeven_at_r": 0.5,         # after +0.5R, stop moves up to the entry (trade can't lose)
    "partial_at_r": 0.75,          # at +0.75R, take a small win on part of the position...
    "partial_fraction": 0.5,       # ...half of it
    "trail_r": 0.75,               # after the partial sale, stop trails 0.75R below the highest price
    "max_drawdown_pct": 0.04,      # account 4% below its peak => no new buys until `resume`
    "max_spread_pct": 0.005,       # no buys when bid-ask spread is wider than 0.5% (live quotes)
    "max_spread_pct_extended": 0.02,   # stock selection outside regular hours: spread up to 2%
    # Account limits as a share of equity, so they grow and shrink with the account.
    # (These replace the dollar limits in config.yaml; set one to null to use the dollar value.)
    "max_order_pct": 0.10,         # largest single order: 10% of equity
    "max_position_pct": 0.25,      # largest position in one stock: 25%
    "max_total_pct": 0.50,         # all positions combined: 50%
    "daily_loss_pct": 0.01,        # 1% loss in a day (about 4 full-risk losses) => no new buys today
    # Learning from results (can only reduce risk, never raise it above normal):
    "learn_window": 10,            # judge recent results on the last 10 completed trades
    "cooldown_after_losses": 3,    # 3 losses in a row on one stock...
    "cooldown_days": 2,            # ...=> no new buys in it for 2 days
    "evolve_rounds": 5,            # auto mode: strategy improvement rounds each day after the close
    "placement_mode": "reclaim",   # entries: wait for a stop run below an obvious level to fail
                                   # (reclaim), a resting buy in the zone (limit), or immediate (market)
    "harden_stops": True,          # move stops off obvious levels and round numbers (never closer)
    "max_target_r": 1.5,           # auto mode: take-profit at most 1.5R (favor small, frequent wins)
    "time_stop_bars": 6,           # auto mode: exit after 30 min if the trade hasn't reached +0.25R
    "probation_trades": 3,         # live: first 3 trades are 1 share, until real fills are confirmed
    "subscription_monthly_usd": 17.0,  # Claude Pro billed yearly, counted as a daily expense in `report`
    "api_backup_daily_usd": 1.0,   # Claude Code limit reached: explanations use the API, up to $1/day
    "token_reinvest_pct": 0.5,     # up to 50% of realized LIVE profit may be spent on extra Claude API
                                   # tokens (faster learning); spread over ~3 days; never paper profit
    "max_symbols": 3,              # auto mode trades up to 3 stocks at once (shared limits)
    "max_trades_per_stock": 3,     # per stock per day (no churning one name)
    "scale_trades_with_stocks": True,  # account trades/day = max(config, 2 x stocks watched), max 30
    "max_pct_of_5m_volume": 0.05,  # position <= 5% of the stock's average 5-minute dollar volume
    "robinhood_lists": None,       # None = all your Robinhood lists; or e.g. ["My Momentum"]
    "regime_filter": True,         # auto mode: no new longs while SPY is below its VWAP and its open
    "high_vol_risk_mult": 0.5,     # auto mode: half risk when volatility is unusually high
}

_PCT_TO_USD = {"max_order_pct": "max_order_usd", "max_position_pct": "max_position_usd",
               "max_total_pct": "max_total_usd"}


def scale_limits(cfg: dict, equity: float | None, day_start_equity: float | None = None) -> dict:
    """Set the dollar limits in cfg["limits"] from equity and the percentage settings."""
    if not equity or equity <= 0:
        return cfg["limits"]
    M, L = cfg.get("management") or {}, cfg["limits"]
    for pct_key, usd_key in _PCT_TO_USD.items():
        if M.get(pct_key) is not None:
            L[usd_key] = round(equity * M[pct_key], 2)
    if M.get("daily_loss_pct") is not None:
        L["daily_loss_usd"] = round((day_start_equity or equity) * M["daily_loss_pct"], 2)
    return L
PAPER_FILE = ROOT / "data" / "paper" / "paper_account.json"
PAUSE_FILE = ROOT / "PAUSED"
CLOSE_FILE = ROOT / "CLOSE_ALL"          # (r118) `python -m trader close`: sell every position now
STOP_FILE = ROOT / "STOP"                 # `python -m trader stop` asks a running trader to exit
RUN_LOCK = ROOT / "run.lock"
SYMBOL_FILE = ROOT / "symbol.json"
TOKEN_FILE = ROOT / ".robinhood_login.json"

# Settings you rarely need to change. Add an `advanced:` section to config.yaml to override.
ADVANCED_DEFAULTS = {
    "poll_seconds": 5,             # how often the executor checks prices
    "plan_max_age_minutes": 120,   # older plan => no new buys (stops still enforced)
    "max_quote_age_seconds": 300,  # live quotes older than this (market open) are ignored
    "limit_buffer_pct": 0.002,     # orders are limit orders 0.2% through the market price
    "buy_cooldown_seconds": 300,   # per stock, between buys
    "exit_cooldown_seconds": 60,   # avoids sending the same sell twice while it fills
    "mcp_url": "https://agent.robinhood.com/mcp/trading",
    "login_port": 8765,
}


# Trading sessions in US Eastern time (Robinhood's hours) on a normal day. (r102) Exchange holidays and 13:00
# early closes come from the NYSE calendar below (no trading at all on a holiday; early close: regular until
# 13:00, after hours 13:00-17:00).
SESSIONS = {
    "premarket": ("07:00", "09:30"),
    "regular": ("09:30", "16:00"),
    "afterhours": ("16:00", "20:00"),
    "overnight": ("20:00", "07:00"),     # crosses midnight; Sunday 20:00 through Friday 07:00
}

# (r102) NYSE holidays and early closes as published by NYSE (2026-2027). Extend before 2028 (a self-test fails
# when the calendar ends within 60 days).
_D = dt.date
HOLIDAYS = {
    _D(2026, 1, 1), _D(2026, 1, 19), _D(2026, 2, 16), _D(2026, 4, 3), _D(2026, 5, 25), _D(2026, 6, 19),
    _D(2026, 7, 3), _D(2026, 9, 7), _D(2026, 11, 26), _D(2026, 12, 25),
    _D(2027, 1, 1), _D(2027, 1, 18), _D(2027, 2, 15), _D(2027, 3, 26), _D(2027, 5, 31), _D(2027, 6, 18),
    _D(2027, 7, 5), _D(2027, 9, 6), _D(2027, 11, 25), _D(2027, 12, 24),
}
EARLY_CLOSE = {_D(2026, 11, 27), _D(2026, 12, 24), _D(2027, 11, 26)}     # regular session ends 13:00
CALENDAR_END = _D(2027, 12, 31)


def trading_day(d: dt.date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def close_hm(d: dt.date) -> int | None:
    """Regular-session close in minutes after midnight ET (960, or 780 on an early close); None if no trading."""
    if not trading_day(d):
        return None
    return 13 * 60 if d in EARLY_CLOSE else 16 * 60


def close_clock(t: dt.datetime) -> int:
    """(r102) Minutes after midnight on a 16:00-close clock: on an early-close day the time is moved 3 hours
    later, so rules written for 'near the close' (15:50 buys, 15:55 sells, Friday flatten) fire before 13:00.
    Use only for close-relative rules, never for open-relative ones (9:30 entries)."""
    return t.hour * 60 + t.minute + (16 * 60 - (close_hm(t.date()) or 16 * 60))


def current_session(at: dt.datetime | None = None) -> str | None:
    """Which session is open right now (ET), or None (weekend / Friday night / holiday)."""
    from zoneinfo import ZoneInfo
    t = (at or dt.datetime.now(ZoneInfo("America/New_York")))
    hm, wd, d = t.strftime("%H:%M"), t.weekday(), t.date()          # Mon=0 ... Sun=6
    if hm >= "20:00":                                                  # Sun-Thu evenings, before a trading day
        return "overnight" if wd in (6, 0, 1, 2, 3) and trading_day(d + dt.timedelta(days=1)) else None
    if hm < "07:00":
        return "overnight" if trading_day(d) else None                 # Mon-Fri early mornings
    if not trading_day(d):
        return None
    close = close_hm(d)
    m = t.hour * 60 + t.minute
    if m < 9 * 60 + 30:
        return "premarket"
    if m < close:
        return "regular"
    if m < close + 4 * 60:
        return "afterhours"
    return None


def load_config() -> dict:
    p = Path.cwd() / "config.yaml"
    if not p.exists():
        raise SystemExit("config.yaml not found. Run commands from the two_layer_trader folder.")
    cfg = yaml.safe_load(p.read_text())
    cfg["tickers"] = []                       # set from the command line
    cfg["advanced"] = {**ADVANCED_DEFAULTS, **(cfg.get("advanced") or {})}
    cfg["analyst"] = {"engine": "api", "model": "claude-sonnet-5-5", "claude_code_model": "sonnet",
                      "every_minutes": 60, "notes": "", **(cfg.get("analyst") or {})}
    cfg["management"] = {**MANAGEMENT_DEFAULTS, **(cfg.get("management") or {})}
    from .backtest import apply_tuned                 # weekly self-tuning results, if adopted
    apply_tuned(cfg["management"])
    if cfg["analyst"]["engine"] not in ("api", "claude_code"):
        raise SystemExit("analyst.engine must be api or claude_code")
    cfg["sessions"] = [x.lower() for x in (cfg.get("sessions") or ["regular"])]
    bad = [x for x in cfg["sessions"] if x not in SESSIONS]
    if bad:
        raise SystemExit(f"Unknown session(s) {bad}. Use any of: {list(SESSIONS)}")
    # Starting values for the limits (on a ~$2,000 account); the trader rescales them from the account
    # size. Any missing from config.yaml are filled in here, so a shorter config never breaks anything.
    cfg["limits"] = {"max_order_usd": 200, "max_position_usd": 500, "max_total_usd": 1000,
                     "daily_loss_usd": 100, "max_trades_per_day": 10, "stop_distance_pct": [0.02, 0.15],
                     **(cfg.get("limits") or {})}
    cfg.setdefault("paper_cash", 5000)
    cfg.setdefault("sessions", ["regular"])
    lo, hi = cfg["limits"]["stop_distance_pct"]
    if not 0 < lo < hi < 1:
        raise SystemExit("limits.stop_distance_pct must be [min, max] like [0.02, 0.15]")
    return cfg


def parse_symbols(args: list) -> list:
    import re
    out = []
    for a in args:
        for t in str(a).replace(",", " ").split():
            t = t.upper()
            if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", t):
                raise SystemExit(f"'{t}' doesn't look like a stock symbol.")
            if t not in out:
                out.append(t)
    return out


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def today() -> str:
    return (now() - dt.timedelta(hours=5)).strftime("%Y-%m-%d")


def round_px(x: float) -> float:
    """Stocks under $1 trade in $0.0001 steps; above $1 in $0.01 steps."""
    return round(x, 4 if x < 1 else 2)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, default=str)
    import time as _t
    for attempt in range(20):                 # Windows refuses the swap while another process reads the file
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            _t.sleep(0.05 * (attempt + 1))
    try:                                      # still locked: write in place as a last resort
        with open(path, "w") as f:
            json.dump(data, f, indent=2, default=str)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def record(kind: str, **fields) -> None:
    """(r160) Long daily lists for the audit (names in the 8:00 lists, the full loser ranking): data/<mode>/lists.jsonl, not
    printed. Never stops anything: an error is dropped."""
    try:
        with open(JOURNAL.with_name("lists.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now().isoformat(timespec="seconds"), "list": kind, **fields}, default=str) + "\n")
    except Exception:
        pass


def log(event: str, **fields) -> None:
    """One line per decision/order in logs/journal.jsonl, also printed."""
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": now().isoformat(timespec="seconds"), "event": event, **fields}
    with open(JOURNAL, "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    if not os.environ.get("TRADER_QUIET"):
        local = dt.datetime.now().strftime("%H:%M:%S")
        print(f"{local}  {event:<18} " + "  ".join(f"{k}={v}" for k, v in fields.items()), flush=True)
