"""Settings, files, logging, small helpers."""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path

import yaml

ROOT = Path(os.environ.get("TRADER_HOME", Path.cwd()))
# Paper and live keep completely separate records.
MODE = os.environ.get("TRADER_MODE", "paper")
DATA = ROOT / "data" / MODE
JOURNAL = DATA / "journal.jsonl"
RUN_OUTPUT = DATA / "run_output.log"      # screen output of a background run
PEAK_FILE = DATA / "peak.json"                    # highest equity seen, for the drawdown breaker

# Defaults apply without any config change; override in config.yaml under
# `management:` if you want.
MANAGEMENT_DEFAULTS = {
    # Account limits as a share of equity, so they grow and shrink with the account.
    # (These replace the dollar limits in config.yaml; set one to null to use the dollar value.)
    "max_order_pct": 0.10,         # largest single order: 10% of equity
    "max_position_pct": 0.25,      # largest position in one stock: 25%
    "max_total_pct": 0.50,         # all positions combined: 50%
    "daily_loss_pct": 0.01,        # daily_loss_usd in the limits: 1% of equity
    "robinhood_lists": None,       # None = all your Robinhood lists; or e.g. ["My Momentum"]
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
TOKEN_FILE = ROOT / ".robinhood_login.json"

# Settings you rarely need to change. Add an `advanced:` section to config.yaml to override.
ADVANCED_DEFAULTS = {
    "poll_seconds": 5,             # how often the trader checks prices
    "max_quote_age_seconds": 300,  # live quotes older than this (market open) are ignored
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
    cfg["advanced"] = {**ADVANCED_DEFAULTS, **(cfg.get("advanced") or {})}
    cfg["management"] = {**MANAGEMENT_DEFAULTS, **(cfg.get("management") or {})}
    cfg["sessions"] = [x.lower() for x in (cfg.get("sessions") or ["regular"])]
    bad = [x for x in cfg["sessions"] if x not in SESSIONS]
    if bad:
        raise SystemExit(f"Unknown session(s) {bad}. Use any of: {list(SESSIONS)}")
    # Starting values for the limits (on a ~$2,000 account); the trader rescales them from the account
    # size. Any missing from config.yaml are filled in here, so a shorter config never breaks anything.
    cfg["limits"] = {"max_order_usd": 200, "max_position_usd": 500, "max_total_usd": 1000,
                     "daily_loss_usd": 100, **(cfg.get("limits") or {})}
    cfg.setdefault("paper_cash", 5000)
    return cfg


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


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
