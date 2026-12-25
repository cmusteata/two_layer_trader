"""Live Robinhood broker over Robinhood's Agentic Trading MCP server.

Self-configuring: on startup it lists Robinhood's tools, picks the quote / portfolio / order /
accounts tools by name, reads each tool's required arguments from its schema, and finds your
agentic account. Nothing to fill in by hand. `python -m trader setup` shows what it found.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time as _time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from .brokers import AccountUnknown, Broker, Position, Result
from .common import ROOT, TOKEN_FILE, read_json, write_json

ACCOUNT_FILE = ROOT / ".robinhood_account.json"

# ---------- how our values map onto whatever names Robinhood's schemas use ----------
FIELD_NAMES = {
    "account": ["account_number", "account_id", "account", "account_no"],
    "symbol": ["symbol", "symbols", "ticker", "tickers", "instrument", "instrument_symbol"],
    "side": ["side", "action", "direction", "order_side"],
    "qty": ["quantity", "qty", "shares", "share_quantity"],
    "limit": ["limit_price", "price"],
    "ref": ["ref_id"],
    "type": ["type", "order_type"],
    "tif": ["time_in_force", "tif", "duration"],
    "hours": ["market_hours", "trading_hours", "trading_session", "session"],
    "list_id": ["list_id", "watchlist_id"],
    "order_id": ["order_id"],
    "cursor": ["cursor"],
    "ext": ["extended_hours", "extended", "allow_extended_hours"],
}
# What to send for each session, in order of preference, matched against the schema's allowed values.
HOURS_VALUES = {
    "regular": ["regular_hours", "regular", "market_hours", "core"],
    "premarket": ["extended_hours", "extended", "pre_market", "premarket"],
    "afterhours": ["extended_hours", "extended", "after_hours", "afterhours", "post_market"],
    "overnight": ["all_day_hours", "24_hour_market", "24_hour", "overnight", "all_day"],
}
PREFERRED = {"type": ["limit"], "tif": ["gfd", "day", "good_for_day"]}
PRICE_KEYS = ["last_trade_price", "last_price", "price", "mark_price", "last"]
# Robinhood pairs each price with its own trade time; the newer pair is the current price.
PRICE_TIME_PAIRS = [("last_trade_price", "venue_last_trade_time"),
                    ("last_non_reg_trade_price", "venue_last_non_reg_trade_time")]
TIME_KEYS = ["venue_last_trade_time", "updated_at", "last_trade_time", "last_trade_at", "timestamp", "quote_time", "as_of", "time"]
OLD_PRICE_HINTS = ("previous", "prior", "close", "historical", "history", "yesterday", "adjusted")
QTY_KEYS = ["quantity", "qty", "shares"]
COST_KEYS = ["average_buy_price", "average_cost", "avg_cost", "cost_basis_per_share"]
CASH_KEYS = ["buying_power", "cash", "cash_available", "available_cash", "cash_balance"]

TOOL_RULES = {  # role: (name must contain one of, must contain none of, nice to contain)
    "quote": (["quote"], ["option", "crypto", "histor"], ["equity", "stock", "get"]),
    "portfolio": (["portfolio", "position", "holding"], ["option", "crypto"], ["portfolio", "get"]),
    "order": (["order"], ["option", "crypto", "cancel", "get", "list", "status", "histor", "replace"],
              ["place", "equity", "stock", "submit", "create"]),
    "accounts": (["account"], ["order", "transfer", "option", "crypto"], ["get", "list"]),
}


def _norm(s: str) -> str:
    return s.lower().replace("_", "").replace("-", "")


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _walk_ctx(obj, sym=None, path=""):
    """Like _walk, but remembers the symbol of the nearest parent and the key path."""
    if isinstance(obj, dict):
        own = _get(obj, FIELD_NAMES["symbol"])
        sym = str(own).upper() if isinstance(own, str) else sym
        yield obj, sym, path
        for k, v in obj.items():
            yield from _walk_ctx(v, sym, f"{path}/{k}")
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_ctx(v, sym, path)


def _timestamp(d: dict):
    """Epoch seconds from the first known time field in the quote, if present."""
    return _parse_time(_get(d, TIME_KEYS))


def _parse_time(v):
    """Epoch seconds from an ISO string (with or without nanoseconds) or an epoch number."""
    import datetime as _dt
    if v is None:
        return None
    try:
        if isinstance(v, (int, float)) or str(v).replace(".", "", 1).isdigit():
            v = float(v)
            return v / 1000 if v > 1e12 else v
        import re as _re
        iso = _re.sub(r"(\.\d{6})\d+", r"\1", str(v).replace("Z", "+00:00"))   # trim nanoseconds
        return _dt.datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return None


def _get(d: dict, names: list):
    """Value of the first key in d matching any of names (ignoring case/underscores)."""
    wanted = {_norm(n) for n in names}
    for k, v in d.items():
        if _norm(k) in wanted and v not in (None, ""):
            return v
    return None


def _num(d, names):
    try:
        v = _get(d, names)
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def cash_figure(reply) -> float | None:
    """(r162, RULES.md S7) The account's cash from a portfolio reply, or None if the reply does not hold it. Robinhood sends
    `cash` next to a nested `buying_power` and a `crypto_buying_power` ($0): those two never stand in for a missing `cash`."""
    import math
    for d, _sym, path in _walk_ctx(reply):
        if "crypto" in path.lower():
            continue
        have = {_norm(k): v for k, v in d.items()}
        key = "cash" if "cash" in have else next((_norm(k) for k in CASH_KEYS if _norm(k) in have), None)
        if key is None:
            continue
        try:
            v = float(have[key])
        except (TypeError, ValueError):                 # empty, or a nested block without `cash` beside it
            return None
        return v if math.isfinite(v) else None
    return None


def mask(acct) -> str:
    s = str(acct)
    return "****" + s[-4:] if len(s) > 4 else s


# ---------- schema-driven argument building ----------
class SchemaError(Exception):
    pass


class Throttled(Exception):
    """Robinhood asked us to slow down; the call was not made (or was refused)."""


def _field_for(prop: str):
    n = _norm(prop)
    for field, names in FIELD_NAMES.items():
        if n in {_norm(x) for x in names}:
            return field
    return None


def _types(spec: dict) -> list:
    """Allowed JSON types, handling "type": "x", "type": ["null", "x"], and anyOf/oneOf forms."""
    t = spec.get("type")
    out = list(t) if isinstance(t, list) else ([t] if t else [])
    for alt in spec.get("anyOf", []) + spec.get("oneOf", []):
        out += _types(alt)
    return [x for x in out if x != "null"]


def _enum(spec: dict) -> list:
    out = list(spec.get("enum") or [])
    for alt in spec.get("anyOf", []) + spec.get("oneOf", []):
        out += _enum(alt)
    return [e for e in out if e is not None]


def _pick_enum(spec: dict, preferred: list):
    """First preferred value that the schema allows (case-insensitive), or None."""
    allowed = _enum(spec)
    if not allowed:
        return None
    for want in preferred:
        for a in allowed:
            if str(a).lower() == str(want).lower():
                return a
    return None


def session_key(ts: str) -> str:
    """Session key for a bar timestamp (New York time): 'YYYY-MM-DD' regular, '... pre', '... post',
    or '... night' (8 pm-4 am, keyed to the evening it started)."""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    try:
        t = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
    except ValueError:
        return str(ts)[:10]
    hm = t.hour * 60 + t.minute
    if hm >= 20 * 60:
        return f"{t.date()} night"
    if hm < 4 * 60:
        return f"{(t - _dt.timedelta(days=1)).date()} night"
    if hm < 9 * 60 + 30:
        return f"{t.date()} pre"
    if hm >= 16 * 60:
        return f"{t.date()} post"
    return str(t.date())


def _coerce(value, spec: dict, field: str):
    enum = _enum(spec)
    if enum:
        wanted = value if isinstance(value, list) and field == "hours" else [str(value)]
        for w in wanted + PREFERRED.get(field, []):
            for e in enum:
                if str(e).lower() == str(w).lower():
                    return e
        raise SchemaError(f"no allowed value for '{field}' among {enum}")
    if field == "hours" and isinstance(value, list):
        value = value[0]                                   # free-text field: use the standard name
    types_ = _types(spec)
    if "array" in types_:
        return value if isinstance(value, list) else [value]
    if isinstance(value, list):
        value = ",".join(map(str, value)) if "string" in types_ else value[0]
    if "string" in types_:
        return str(value)
    if "integer" in types_:
        return int(value)
    if "number" in types_:
        return float(value)
    return value


def build_args(schema: dict | None, values: dict, tool: str, order: bool = False) -> dict:
    """Fill a tool's arguments from its JSON schema. Required fields we can't fill => SchemaError.
    Order type / time-in-force defaults (limit, good-for-day) are only applied to the order tool."""
    schema = schema or {}
    props, required = schema.get("properties", {}), set(schema.get("required", []))
    out = {}
    for prop, spec in props.items():
        field = _field_for(prop)
        if "object" in _types(spec) and spec.get("properties") and field is None:
            if prop in required:
                out[prop] = build_args(spec, values, f"{tool}.{prop}", order)
            continue
        val = values.get(field) if field else None
        if order and field in PREFERRED and val is None:
            val = PREFERRED[field][0]
        if val is None:
            if prop in required:
                raise SchemaError(f"{tool} requires '{prop}', which this program doesn't know how to fill")
            continue
        try:
            out[prop] = _coerce(val, spec, field)
        except SchemaError:
            if prop in required:
                raise
    if order and not any(_field_for(p) == "limit" for p in out):
        raise SchemaError(f"{tool} has no limit-price field; refusing to send market orders")
    session = values.get("session")
    if order and session and session != "regular":
        fields = {_field_for(p) for p in out}
        if "hours" not in fields and not ("ext" in fields and session != "overnight"):
            raise SchemaError(f"{tool} has no way to mark a {session} order; not sending it")
    return out


# ---------- MCP connection (persistent session on a background thread) ----------
LOGIN_WAIT_SECONDS = 30 * 60       # (r142) one browser login stays open this long, then a new one (new tab)
_LISTENER = {"srv": None, "stop": None}
_LISTENER_LOCK = threading.Lock()


class _LoginServer(HTTPServer):
    allow_reuse_address = False    # (r142) Windows: reuse let every retry bind another listener on 8765


def _stop_listener() -> None:
    """Closes the login listener of an earlier attempt, if one is still open."""
    with _LISTENER_LOCK:
        srv, stop = _LISTENER["srv"], _LISTENER["stop"]
        _LISTENER["srv"] = _LISTENER["stop"] = None
    if stop is not None:
        stop.set()
    if srv is not None:
        try:
            srv.server_close()
        except OSError:
            pass


def listener_open() -> bool:
    return _LISTENER["srv"] is not None


def _wait_for_login(port: int, stop: threading.Event | None = None, wait: float = LOGIN_WAIT_SECONDS,
                    server_cls=None) -> dict:
    """(r142) Waits for the browser callback on localhost:port, until `stop` is set or `wait` seconds pass
    (TimeoutError). Only one listener exists at a time: a new one closes the old (12-03: abandoned listeners kept
    the port and took the user's login callbacks -> "State parameter mismatch", logins lost)."""
    got = {}
    stop = stop or threading.Event()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            got.update({k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Robinhood login received. You can close this tab.")

        def log_message(self, *a):
            pass

    _stop_listener()
    srv = (server_cls or _LoginServer)(("127.0.0.1", port), H)
    srv.timeout = 1.0
    with _LISTENER_LOCK:
        _LISTENER["srv"], _LISTENER["stop"] = srv, stop
    deadline = _time.time() + wait
    try:
        while "code" not in got and "error" not in got:
            if stop.is_set() or _time.time() > deadline:
                raise TimeoutError("Robinhood login not completed in time")
            srv.handle_request()
    finally:
        with _LISTENER_LOCK:
            if _LISTENER["srv"] is srv:
                _LISTENER["srv"] = _LISTENER["stop"] = None
        try:
            srv.server_close()
        except OSError:
            pass
    return got


class _TokenFile:
    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken
        d = read_json(TOKEN_FILE, {}) or {}
        return OAuthToken(**d["tokens"]) if "tokens" in d else None

    async def set_tokens(self, tokens):
        d = read_json(TOKEN_FILE, {}) or {}
        d["tokens"] = tokens.model_dump(mode="json")
        d["saved_at"] = _time.time()                   # (r142) expiry = saved_at + expires_in
        write_json(TOKEN_FILE, d)

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull
        d = read_json(TOKEN_FILE, {}) or {}
        return OAuthClientInformationFull(**d["client"]) if "client" in d else None

    async def set_client_info(self, info):
        d = read_json(TOKEN_FILE, {}) or {}
        d["client"] = info.model_dump(mode="json")
        write_json(TOKEN_FILE, d)


def login_expiry(path=None) -> tuple[float | None, str]:
    """(r142) When the saved Robinhood login expires (epoch seconds) and how that is known."""
    import os
    path = path or TOKEN_FILE
    d = read_json(path, {}) or {}
    exp_in = (d.get("tokens") or {}).get("expires_in")
    if not exp_in:
        return None, "no expiry saved"
    if d.get("saved_at"):
        return float(d["saved_at"]) + float(exp_in), "saved_at + expires_in"
    try:
        return os.path.getmtime(path) + float(exp_in), "file time + expires_in (approx.)"
    except OSError:
        return None, "unknown"


def _next_regular(now_et):
    """Start and end (ET datetimes) of the next regular session that has not ended (weekdays; holidays ignored)."""
    import datetime as dt
    d = now_et.date()
    while True:
        o = now_et.replace(year=d.year, month=d.month, day=d.day, hour=9, minute=30, second=0, microsecond=0)
        c = o.replace(hour=16, minute=0)
        if d.weekday() < 5 and c > now_et:
            return o, c
        d += dt.timedelta(days=1)


def expiry_warnings(exp: float | None, now: float, warned: dict) -> list:
    """(r142) Warnings to log about the Robinhood login expiring, each once per expiry: 24 h and 2 h before, and
    when it expires inside the next regular session. `warned` ({"exp", "done"}) is updated in place."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    if not exp or exp <= now:
        return []
    if warned.get("exp") != exp:
        warned.clear()
        warned.update({"exp": exp, "done": []})
    ny = ZoneInfo("America/New_York")
    at = dt.datetime.fromtimestamp(exp, ny)
    hrs = (exp - now) / 3600
    out = []
    o, c = _next_regular(dt.datetime.fromtimestamp(now, ny))
    for key, due, why in (("24h", hrs <= 24, "within 24 hours"), ("2h", hrs <= 2, "within 2 hours"),
                          ("session", o <= at < c, f"during regular hours of {o:%a %m-%d}")):
        if due and key not in warned["done"]:
            warned["done"].append(key)
            out.append({"expires": at.strftime("%a %m-%d %H:%M ET"), "hours_left": round(hrs, 1), "when": why})
    return out


class Connection:
    def __init__(self, url: str, port: int, background: bool = False, wait: float = 300,
                 login_wait: float = LOGIN_WAIT_SECONDS):
        """background (r142): returns at once; `ready` is set when connected or failed (`error`). Otherwise waits
        `wait` s and, on a timeout, stops the attempt (closes its login listener) before raising."""
        self.url, self.port, self.login_wait = url, port, login_wait
        self.loop = asyncio.new_event_loop()
        self.ready, self.session, self.error = threading.Event(), None, None
        self.stop = threading.Event()
        self.login_url, self.started = None, _time.time()
        self.thread = threading.Thread(target=lambda: self.loop.run_until_complete(self._hold()), daemon=True)
        self.thread.start()
        if background:
            return
        if not self.ready.wait(wait):
            self.abandon()
            raise SystemExit("Timed out logging in to Robinhood.")
        if self.error:
            raise SystemExit(f"Could not connect to Robinhood: {self.error!r}")

    def abandon(self) -> None:
        """(r142) Stops this attempt: its login listener closes and its thread ends."""
        self.stop.set()
        if self.login_url:
            _stop_listener()

    def pending(self) -> bool:
        return not self.ready.is_set()

    async def _hold(self):
        from mcp import ClientSession
        from mcp.client.auth import OAuthClientProvider
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
        from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

        async def open_browser(url):
            if self.stop.is_set():
                raise RuntimeError("login attempt abandoned")
            self.login_url = url
            print("\nOpening your browser to log in to Robinhood. If it doesn't open, visit:\n" + url + "\n")
            webbrowser.open(url)

        async def receive_code():
            r = await asyncio.to_thread(_wait_for_login, self.port, self.stop, self.login_wait)
            if "error" in r:
                raise RuntimeError(f"Robinhood login refused: {r}")
            return AuthorizationCodeResult(code=r["code"], state=r.get("state"), iss=r.get("iss"))

        try:
            auth = OAuthClientProvider(
                server_url=self.url,
                client_metadata=OAuthClientMetadata(
                    client_name="two-layer-trader", redirect_uris=[f"http://localhost:{self.port}/callback"],
                    grant_types=["authorization_code", "refresh_token"], response_types=["code"],
                    token_endpoint_auth_method="none"),
                storage=_TokenFile(), redirect_handler=open_browser, callback_handler=receive_code)
            async with streamable_http_client(self.url, http_client=create_mcp_http_client(auth=auth)) as (r, w):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    lenient_results(session)
                    self.session = session
                    self.ready.set()
                    await asyncio.Event().wait()
        except Exception as e:
            self.error = e
            self.ready.set()

    def _run(self, coro, timeout=30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def list_tools(self):
        return self._run(self.session.list_tools()).tools

    def call(self, name: str, args: dict):
        res = self._run(self.session.call_tool(name, args))
        if getattr(res, "is_error", False) or getattr(res, "isError", False):
            raise RuntimeError(f"{name}: " + "".join(getattr(c, "text", "") for c in res.content)[:300])
        data = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
        if data is None:
            text = "".join(getattr(c, "text", "") for c in res.content)
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = {"text": text}
        return data


def lenient_results(session) -> None:
    """(r149) Read replies even when they don't match the tool's declared output schema. On 12-10 Robinhood's
    get_equity_quotes added a `not_found` field its own schema forbids; the MCP client then rejected every quote
    batch holding an unknown symbol, and the 15:50 sell-off check saw only part of its list. Our parsers walk
    the reply and take only the fields they know, so the strict check only lost data."""
    async def _skip(name, result):
        return None
    try:
        session.validate_tool_result = _skip
    except Exception:
        pass


SAME_ORDER_S = 60                  # (r164, RULES.md O8) without a ref_id: created within this long of sending
ORDER_LOOK_BACK_S = 12 * 3600       # ... the order list is read back this far: orders of the same day
# (r164, RULES.md O5) every order state of Robinhood's tool text (voided, inactive: user, 2026-12-23), and two it does not name, canceled
# and expired. A state in neither list counts as open, and the user is told its name once
OPEN_ORDER = ("new", "locating", "locate_completed", "queued", "unconfirmed", "confirmed", "inactive", "partially_filled",
              "pending_cancelled")
ENDED_ORDER = ("filled", "cancelled", "canceled", "partially_filled_rest_cancelled", "rejected", "failed", "locate_failed", "voided",
               "expired")
WITH_FILLS = ("filled", "partially_filled", "partially_filled_rest_cancelled")
SETTLE_RETRY_S = 2                 # (r157) account not settled after an order: read again after this long
RESTING_MAX_S = 3600               # ... an order still not filled after this long is no longer counted
SETTLE_MAX_S = 30                  # ... and take the reading as it is after this long
RECONNECT_AFTER = 2                # consecutive dead-session errors before a new session
RECONNECT_MIN_SECONDS = 60
UNMANAGED_LOG_SECONDS = 15 * 60    # (r142) positions_unmanaged at most this often while logged out


class LoggedOut(RuntimeError):
    """(r142) A Robinhood login is pending: calls fail at once instead of waiting on a dead session."""


def network_check(timeout: float = 3.0) -> str:
    """(r75) Why can't we reach Robinhood: this PC's internet, or Robinhood itself? On 11-11 a Wi-Fi
    roam left the PC offline 5:50-6:53 am ET and it looked like a Robinhood outage."""
    import socket
    def _ok(host):
        try:
            socket.create_connection((host, 443), timeout=timeout).close()
            return True
        except OSError:
            return False
    if not (_ok("1.1.1.1") or _ok("8.8.8.8")):
        return "this PC is offline (internet unreachable: check Wi-Fi/network)"
    try:
        socket.getaddrinfo("agent.robinhood.com", 443)
    except OSError:
        return "internet up but DNS failing on this PC (cannot resolve agent.robinhood.com)"
    if not _ok("agent.robinhood.com"):
        return "internet up; Robinhood not answering (their side)"
    return "internet and Robinhood reachable; the login/session itself failed"
_DEAD_NAMES = ("ClosedResourceError", "BrokenResourceError", "EndOfStream", "RemoteProtocolError",
               "ConnectError", "ReadError", "ReadTimeout", "ConnectTimeout")


def _connection_dead(e: BaseException) -> bool:
    """A timeout or a broken stream: the session itself is gone (not a rejected request)."""
    import concurrent.futures as _cf
    return isinstance(e, (TimeoutError, _cf.TimeoutError)) or type(e).__name__ in _DEAD_NAMES


def _refused(e: BaseException) -> bool:
    """(r162, RULES.md O6) Robinhood itself said no (API error 4xx). Everything else (timeout, broken connection, server error
    5xx, an unfamiliar text) leaves open whether the order arrived. 408 and 409 are no clear no either."""
    import re
    return isinstance(e, RuntimeError) and bool(re.search(r"API error 4(?!0[89])\d\d", str(e)))


def names_ref(text: str | None) -> bool:
    """(r164, RULES.md O8) Does an error name the trader's own order number?"""
    import re
    return bool(re.search(r"ref(erence)?[ _-]?id", text or "", re.I))


def _ref_used(text: str) -> bool:
    """(r164, RULES.md O8) Refused because the ref_id is there already: the first order may have arrived, so this is no clear no."""
    import re
    return names_ref(text) and bool(re.search(r"already|exist|duplicat|unique|conflict|\b(re-?)?used\b", text, re.I))


def refused_for_ref(r: Result) -> bool:
    """(r164, RULES.md O8) A clear refusal by Robinhood (API error 4xx) that names the ref_id: this order was not placed."""
    text = r.message or ""
    return not r.ok and not r.unknown and names_ref(text) and _refused(RuntimeError(text))


# ---------- the broker ----------
class RobinhoodBroker(Broker):
    gives_spread = True

    def __init__(self, cfg: dict, conn=None):
        adv = cfg["advanced"]
        self.conn = conn or Connection(adv["mcp_url"], adv["login_port"])
        # a dead session (every call times out) is replaced by a fresh one (r65); 11-10 04:09 the session
        # died and every loop failed for 2+ hours until a restart
        self._conn_factory = (lambda: Connection(adv["mcp_url"], adv["login_port"], background=True)) \
            if conn is None else None
        self._pending, self._login_logged, self._unmanaged_at = None, None, 0.0
        self._dead_calls, self._last_reconnect = 0, 0.0
        tools = {t.name: (getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {})
                 for t in self.conn.list_tools()}
        self.schemas = tools
        self.tool = self._pick_tools(tools, adv.get("tool_names") or {})
        self.account = str(adv["robinhood_account"]) if adv.get("robinhood_account") else self._find_account()
        self.max_quote_age = adv.get("max_quote_age_seconds", 300)
        self.portfolio_ttl = adv.get("portfolio_refresh_seconds", 30)   # Robinhood throttles frequent reads
        self._pf_time, self.throttled_until, self._last_throttle_log = 0.0, 0.0, 0.0
        self._stale_logged = {}
        self._pos_cache, self._pos_time = None, 0.0
        self.quote_info = {}
        self._portfolio = None
        self._sent, self._base, self._sent_at = [], None, 0.0       # (r157) orders the account does not show yet
        self.odd_states = []                           # (r164, RULES.md O5) order states seen that are in neither list
        self._settled, self._resting, self._unreserved = True, 0.0, 0.0
        self._cash_unknown, self._unknown_logged = False, 0.0       # (r162) the last account reply had no cash figure

    # -- discovery --
    @staticmethod
    def _pick_tools(tools: dict, overrides: dict) -> dict:
        chosen = {}
        for role, (must, never, nice) in TOOL_RULES.items():
            if role in overrides:
                chosen[role] = overrides[role]
                continue
            cands = [n for n in tools if any(m in n.lower() for m in must)
                     and not any(x in n.lower() for x in never)]
            if cands:
                chosen[role] = max(cands, key=lambda n: (sum(w in n.lower() for w in nice), -len(n)))
        missing = [r for r in ("quote", "portfolio", "order") if r not in chosen]
        if missing:
            raise SystemExit(f"Couldn't find Robinhood tools for: {missing}. Tools available: {sorted(tools)}")
        return chosen

    def _needs_account(self) -> bool:
        return any(_field_for(p) == "account" for r in ("quote", "portfolio", "order")
                   for p in self.schemas[self.tool[r]].get("properties", {}))

    def _find_account(self):
        """Pick the agentic account automatically, never by asking. Never picks an account Robinhood
        marks as not allowed for agentic trading. If it can't be sure, it stops instead of guessing."""
        if not self._needs_account():
            return None
        saved = (read_json(ACCOUNT_FILE) or {}).get("account_number")
        if saved:
            return saved
        if "accounts" not in self.tool:
            raise SystemExit("Robinhood needs an account number but has no accounts tool.")
        name = self.tool["accounts"]
        data = self.conn.call(name, build_args(self.schemas[name], {}, name))
        accts = [d for d in _walk(data) if _get(d, FIELD_NAMES["account"])]
        accts = list({str(_get(d, FIELD_NAMES["account"])): d for d in accts}.values())
        flag = lambda d: str(_get(d, ["agentic_allowed", "is_agentic", "agentic"])).lower()
        candidates = [d for d in accts if flag(d) != "false"]          # never the main account

        rules = [
            ("marked agentic by Robinhood", lambda d: flag(d) == "true"),
            ("named MCP / agentic", lambda d: any(w in str(_get(d, ["nickname", "type", "name"]) or "").lower()
                                                 for w in ("mcp", "agent"))),
            ("the only one this connection can read",
             lambda d: self._can_access(str(_get(d, FIELD_NAMES["account"])))),
        ]
        if len(candidates) == 1:
            return self._save_account(candidates[0], "the only eligible account")
        for why, rule in rules:
            hits = [d for d in candidates if rule(d)]
            if len(hits) == 1:
                return self._save_account(hits[0], why)
        raise SystemExit(f"Couldn't identify the agentic account automatically among "
                         f"{[mask(_get(d, FIELD_NAMES['account'])) for d in accts]}. Nothing was traded.")

    def _can_access(self, acct: str) -> bool:
        """Read-only probe: does Robinhood let this connection read this account's portfolio?"""
        name = self.tool["portfolio"]
        try:
            self.conn.call(name, build_args(self.schemas[name], {"account": acct}, name))
            return True
        except Exception:
            return False

    @staticmethod
    def _save_account(d, why: str) -> str:
        acct = str(_get(d, FIELD_NAMES["account"]))
        write_json(ACCOUNT_FILE, {"account_number": acct})
        print(f"Connected to agentic account {mask(acct)} ({why}).")
        return acct

    def _args(self, role, **values):
        name = self.tool[role]
        session = values.get("session")
        if role == "order" and session:
            values["hours"] = HOURS_VALUES[session]
            values["ext"] = session in ("premarket", "afterhours")
        return name, build_args(self.schemas[name], {"account": self.account, **values}, name,
                                order=(role == "order"))

    def order_args_preview(self, ticker, price, session="regular"):
        return self._args("order", symbol=ticker, side="buy", qty=1, limit=price, session=session)[1]

    # -- Broker interface --
    def _rh(self, name, args):
        """One Robinhood call, respecting its rate limit: after a 429 ("throttled ... available in N
        seconds") no calls are made until then."""
        import re
        import time as _t
        from .common import log
        if _t.time() < self.throttled_until:
            raise Throttled(f"waiting for Robinhood rate limit ({self.throttled_until - _t.time():.0f}s)")
        if getattr(self, "_pending", None) is not None and not self._poll_login():
            self._unmanaged()
            raise LoggedOut("logged out: Robinhood login pending (no orders meanwhile)")
        try:
            out = self.conn.call(name, args)
            self._dead_calls = 0
            return out
        except Exception as e:
            text = str(e)
            if _connection_dead(e):
                self._dead_calls = getattr(self, "_dead_calls", 0) + 1
                if self._dead_calls >= RECONNECT_AFTER:
                    self._reconnect(repr(e)[:120])
                raise
            if "429" in text or "throttl" in text.lower():
                m = re.search(r"available in (\d+)", text)
                wait = int(m.group(1)) + 1 if m else 15
                self.throttled_until = _t.time() + wait
                if _t.time() - self._last_throttle_log > 60:
                    log("throttled", by="Robinhood", wait_seconds=wait, effect="pausing reads; cached data used")
                    self._last_throttle_log = _t.time()
                raise Throttled(text[:120]) from e
            raise

    def _reconnect(self, why: str) -> bool:
        """Replace a dead Robinhood session with a new one (saved login; at most once a minute)."""
        import time as _t
        from .common import log
        factory = getattr(self, "_conn_factory", None)
        if factory is None or _t.time() - getattr(self, "_last_reconnect", 0.0) < RECONNECT_MIN_SECONDS:
            return False
        if getattr(self, "_pending", None) is not None:
            return self._poll_login()                  # (r142) one login at a time
        self._last_reconnect = _t.time()
        log("connection_lost", by="Robinhood", calls_failed=self._dead_calls, error=why,
            effect="opening a new session")
        try:
            c = factory()
        except BaseException as e:                     # Connection raises SystemExit when login fails
            log("reconnect_failed", error=repr(e)[:150], network=network_check(),
                effect="trying again in a minute; no orders meanwhile")
            return False
        if getattr(c, "ready", None) is not None and not c.ready.is_set():
            self._pending = c                          # (r142) logging in in the background; the loop goes on
            return self._poll_login()
        return self._use_conn(c)

    def _use_conn(self, c) -> bool:
        from .common import log
        if getattr(c, "error", None):
            log("reconnect_failed", error=repr(c.error)[:150], network=network_check(),
                effect="trying again in a minute; no orders meanwhile")
            return False
        self.conn, self._dead_calls = c, 0
        log("reconnected", by="Robinhood", effect="trading continues")
        return True

    def login_pending(self) -> bool:
        return getattr(self, "_pending", None) is not None

    def _poll_login(self) -> bool:
        """(r142) The background login: connected -> use it; failed -> a new attempt after a minute; still waiting
        for the browser -> log `login_needed` once per attempt; after LOGIN_WAIT_SECONDS a new attempt (new tab)."""
        import time as _t
        from .common import log
        c = self._pending
        if c is None:
            return True
        if c.ready.is_set():
            self._pending = None
            return self._use_conn(c)
        url = getattr(c, "login_url", None)
        if url and self._login_logged is not c:
            self._login_logged = c
            log("login_needed", by="Robinhood", url=url,
                effect="log in in the browser tab; no Robinhood calls or orders until then")
            print("\n*** ROBINHOOD LOGIN NEEDED: log in in the browser (or open the link above) ***\n")
        if _t.time() - getattr(c, "started", _t.time()) > getattr(c, "login_wait", LOGIN_WAIT_SECONDS):
            c.abandon()
            self._pending = None
            log("login_retry", by="Robinhood", effect="the login was not completed in time: opening a new one")
            self._last_reconnect = 0.0
            return self._reconnect("login not completed")
        return False

    def _unmanaged(self) -> None:
        """(r142) While logged out, held positions cannot be stopped or sold: say so every 15 min."""
        import time as _t
        from .common import log
        if _t.time() - getattr(self, "_unmanaged_at", 0.0) < UNMANAGED_LOG_SECONDS:
            return
        held = []
        if self._pos_cache is not None:
            for d in _walk(self._pos_cache):
                sym, q = _get(d, FIELD_NAMES["symbol"]), _num(d, QTY_KEYS)
                if isinstance(sym, str) and q:
                    held.append(sym.upper())
        if held:
            self._unmanaged_at = _t.time()
            log("positions_unmanaged", symbols=sorted(set(held)), why="Robinhood login pending",
                effect="stops and exits cannot run until the login is done")

    # ---------- account-level tools (lists, tradability, approvals) ----------
    def rh_tool(self, name: str, **values):
        """Call any Robinhood tool by name, filling its arguments from its schema."""
        if name not in self.schemas:
            raise RuntimeError(f"Robinhood has no tool {name}")
        args = build_args(self.schemas[name], {"account": self.account, **values}, name)
        return self._rh(name, args)

    def watchlist_symbols(self, names: list | None = None) -> dict:
        """{list name: [symbols]} for your Robinhood lists (stocks/ETFs only). names: only these lists."""
        out = {}
        lists = []
        for d in _walk(self.rh_tool("get_watchlists")):
            lid = _get(d, ["list_id", "id"])
            name = _get(d, ["display_name", "name", "title"])
            if lid and name:
                lists.append((str(lid), str(name)))
        for lid, name in lists:
            if names and name.lower() not in {n.lower() for n in names}:
                continue
            try:
                items = self.rh_tool("get_watchlist_items", list_id=lid)
            except Exception as e:
                out[name] = []
                continue
            syms = []
            for d in _walk(items):
                sym = _get(d, ["symbol"])
                kind = str(_get(d, ["object_type", "type", "asset_type"]) or "").lower()
                if isinstance(sym, str) and sym and not any(k in kind for k in ("crypto", "currency", "index", "option", "future")):
                    syms.append(sym.upper())
            out[name] = list(dict.fromkeys(syms))
        return out

    def tradability(self, symbols: list) -> dict:
        """{symbol: {"tradable": bool|None, "overnight": bool|None, "raw": {...}}} via
        get_equity_tradability (per-session eligibility), 20 symbols per call (the tool limit)."""
        out = {}
        for k in range(0, len(symbols), 20):
            chunk = symbols[k:k + 20]
            try:
                data = self.rh_tool("get_equity_tradability", symbol=chunk)
            except Exception as e:
                for s_ in chunk:
                    out[s_] = {"tradable": None, "overnight": None, "error": str(e)[:80]}
                continue
            for d, sym, path in _walk_ctx(data):
                if not sym or sym not in chunk:
                    continue
                rec = out.setdefault(sym, {"tradable": None, "overnight": None, "raw": {}})
                for key, v in d.items():
                    lk = str(key).lower()
                    val = v if isinstance(v, bool) else (str(v).lower() in ("true", "tradable", "eligible", "enabled")
                                                        if isinstance(v, str) and str(v).lower() in
                                                        ("true", "false", "tradable", "untradable", "eligible",
                                                         "ineligible", "enabled", "disabled") else None)
                    if val is None:
                        continue
                    ctx = (path + "/" + lk).lower()
                    if any(w in ctx for w in ("overnight", "24_hour", "24hour", "all_day", "allday", "24h")):
                        rec["overnight"] = val if rec["overnight"] is None else (rec["overnight"] or val)
                    elif lk in ("tradable", "tradeable", "is_tradable", "tradability"):
                        rec["tradable"] = val
                    rec["raw"][ctx[-60:]] = v
        return out

    def order_fill(self, order_id: str, wait_seconds: float = 12.0) -> float | None:
        """Actual average fill price of one order (polls briefly while it fills)."""
        import time as _t
        if not order_id:
            return None
        deadline = _t.time() + wait_seconds
        while True:
            try:
                data = self.rh_tool("get_equity_orders", order_id=order_id)
                for d in _walk(data):
                    state = str(_get(d, ["state", "status"]) or "").lower()
                    px = _num(d, ["average_price", "executed_price"])
                    if px and state in (*WITH_FILLS, ""):
                        return px
            except Exception:
                pass
            if _t.time() >= deadline:
                return None
            _t.sleep(2)

    def _order_row(self, o: dict) -> dict:
        """(r164) One order of Robinhood's list: open (still working), filled (shares), avg (price), rejected, listed_ref (ref_id)."""
        state = str(_get(o, ["state", "status"]) or "").lower()
        if state and state not in OPEN_ORDER + ENDED_ORDER + tuple(self.odd_states):
            self.odd_states.append(state)
        got, qty = _num(o, ["cumulative_quantity"]) or 0.0, _num(o, QTY_KEYS)
        if state == "filled" and not got:
            got = qty or 0.0
        return {"id": _get(o, ["id", "order_id"]), "open": state not in ENDED_ORDER, "filled": got, "qty": qty,
                "avg": _num(o, ["average_price", "executed_price"]), "rejected": state in ("rejected", "failed", "locate_failed"),
                "listed_ref": _get(o, ["ref_id"])}

    def order_status(self, order_id: str | None, wait_seconds: float = 0.0) -> dict | None:
        """(r164, RULES.md O5) The order with this number as Robinhood lists it (see _order_row), or None: not readable now.
        wait_seconds: read again until it is no longer open, at most this long."""
        import time as _t
        if not order_id:
            return None
        deadline = _t.time() + wait_seconds
        while True:
            row = None
            try:
                rows = [d for d in _walk(self.rh_tool("get_equity_orders", order_id=order_id)) if _get(d, ["state", "status"])]
                row = next((d for d in rows if _get(d, ["id", "order_id"]) == order_id),
                           rows[0] if len(rows) == 1 and not _get(rows[0], ["id", "order_id"]) else None)
            except Exception:
                pass
            row = self._order_row(row) if row else None
            if (row and not row["open"]) or _t.time() >= deadline:
                return row
            _t.sleep(2)

    def find_order(self, sym: str, side: str, qty: float, limit: float | None, since: float, ref: str | None = None,
                   known: dict | None = None, kept: bool | None = None, number: str | None = None,
                   guess: bool = False) -> dict:
        """(r162, r164, RULES.md O6 to O8) Did the order for `sym` sent at `since` reach Robinhood? Its order list says, "state":
        yes: listed; no: listed as rejected, or cancelled with nothing filled; absent: the list was read, it is not there;
        unknown: the list could not be read or understood; unclear: orders that fit, but not exactly one that is surely ours.
        Errors are raised. Ours = our ref_id, or its number if it is known. Without that proof (kept is not True, this very list shows
        another ref_id for one of our orders, or the order carried none) also: same side, quantity and limit, created within
        SAME_ORDER_S of sending, not in `known`, not marked `user`; exactly one.
        guess: `number` was found that second way itself: it finds the order again, but proves nothing about the ref_id, and it is not
        ours if Robinhood keeps our ref_id and lists another one there.
        known: {number: ref_id} of the trader's other orders. The reply also has the row's fields (_order_row), "surely" (found by
        ref_id or a number that is no guess), "ref_kept" (does this list show our ref_ids? False: another one for at least one order;
        None: not seen) and "others": shares filled by orders that are not the trader's, and price."""
        known, fits, near, foreign, own, numbered = known or {}, [], [], [], None, None
        others, shown, unclear, cursor = {"buy": [0.0, 0.0], "sell": [0.0, 0.0]}, set(), False, None
        refs = {x for x in known.values() if x}
        for _ in range(5):
            data = self.rh_tool("get_equity_orders", symbol=sym, **({"cursor": cursor} if cursor else {}))
            rows = next((v for d in _walk(data) for k, v in d.items()
                         if _norm(k) in ("orders", "results") and isinstance(v, list)), None)
            if rows is None:
                return {"state": "unknown", **({"ref_kept": False} if False in shown else {})}
            older = False
            for o in rows:
                if not isinstance(o, dict):
                    unclear = True
                    continue
                if str(_get(o, ["symbol"]) or sym).upper() != sym.upper():
                    continue
                oid, oref, at = _get(o, ["id", "order_id"]), _get(o, ["ref_id"]), _parse_time(_get(o, ["created_at"]))
                if ref and oref == ref:
                    own = o
                    shown.add(True)
                    continue
                if number and oid == number:
                    numbered = o
                    if ref and oref and not guess:
                        shown.add(False)
                    continue
                if oid in known or (oref and oref in refs):             # another order of the trader
                    if known.get(oid) and oref:
                        shown.add(known[oid] == oref)
                    continue
                if at is not None and at < since - ORDER_LOOK_BACK_S:
                    older = True
                    continue
                side_, row = str(_get(o, ["side"]) or side).lower(), self._order_row(o)
                same = (side_ == side.lower() and (row["qty"] is None or abs(row["qty"] - float(qty)) < 1e-6)
                        and (limit is None or abs((_num(o, ["price", "limit_price"]) or limit) - limit) < 1e-6))
                if same and str(_get(o, ["placed_agent"]) or "").lower() != "user":
                    (near if at is None or abs(at - since) > SAME_ORDER_S else fits).append(o)
                else:
                    foreign.append((side_, row, o))
            cursor = next((c for d in _walk(data) for c in [_get(d, ["next", "next_cursor"])] if isinstance(c, str)), None)
            if older or own or numbered or not cursor:                             # newest first: the rest is older still
                break
        else:
            unclear = True
        # one other ref_id is enough, whatever else the list shows; and what was shown before (kept False) counts for good
        ref_kept = None if not shown else False not in shown
        by_ref = bool(ref and (kept or (kept is None and ref_kept)) and ref_kept is not False)
        surely = own is not None or (numbered is not None and not guess)
        if numbered is not None:
            if own is not None or (guess and by_ref and _get(numbered, ["ref_id"])):       # the guess was wrong
                foreign.append((str(_get(numbered, ["side"]) or side).lower(), self._order_row(numbered), numbered))
            else:
                own = numbered
        if own is not None or by_ref:                                   # look-alikes are not ours
            foreign += [(side.lower(), self._order_row(o), o) for o in fits + near]
            fits, near = [], []
        for side_, row, o in foreign:
            done = _parse_time(_get(o, ["last_transaction_at", "filled_at", "updated_at", "created_at"]))
            if side_ in others and row["filled"] and (done is None or done >= since - SAME_ORDER_S):
                n = others[side_]
                n[1] = (n[0] * n[1] + row["filled"] * (row["avg"] or 0.0)) / (n[0] + row["filled"])
                n[0] += row["filled"]
        out = {"others": others, "ref_kept": ref_kept, "surely": surely}
        if own is None and len(fits) == 1:
            own = fits[0]
        if own is not None:
            row = self._order_row(own)
            return {**out, **row, "state": "yes" if row["open"] or row["filled"] else "no"}
        return {**out, "state": "unclear" if fits or near else "unknown" if unclear else "absent"}

    def order_known(self, sym: str, order_id: str | None, arrived: bool, side: str = "buy") -> None:
        """(r162) An order without an answer was looked up: the account reading (S6) now expects it, or no longer does."""
        for o in self._sent:
            if o.get("unsure") and o["sym"] == sym.upper() and o["side"] == side:
                o.update(unsure=False, id=order_id, cancelled=not arrived)
        self._pf_time = 0.0

    def order_ended(self, order_id: str | None, filled: float) -> None:
        """(r166) An answered order is listed as ended: the account reading (S6) expects only what filled, and keeps no money for the rest."""
        for o in self._sent:
            if order_id and o["id"] == order_id:
                if filled <= 0:
                    o["cancelled"] = True
                elif filled < o["qty"]:
                    o["qty"] = float(filled)

    def cancel_order(self, order_id: str) -> bool:
        if not order_id:
            return False
        try:
            self.rh_tool("cancel_equity_order", order_id=order_id)
            self._pf_time = 0.0
            for o in self._sent:
                o["cancelled"] = o["cancelled"] or o["id"] == order_id
            return True
        except Exception:
            return False

    def last_sell_fill(self, symbol: str) -> dict | None:
        """(r90) {'time', 'price'} of the most recent filled sell of `symbol` (e.g. a sale made by hand)."""
        return self.last_buy_fill(symbol, side="sell")

    def last_buy_fill(self, symbol: str, side: str = "buy") -> dict | None:
        """{'time': ISO timestamp, 'price': float} of the most recent filled buy of `symbol`."""
        try:
            data = self.rh_tool("get_equity_orders", symbol=symbol)
        except Exception:
            return None
        best = None
        for d in _walk(data):
            state = str(_get(d, ["state", "status"]) or "").lower()
            sym = str(_get(d, ["symbol"]) or symbol).upper()
            if str(_get(d, ["side"]) or "").lower() != side or state not in WITH_FILLS \
                    or sym != symbol.upper():
                continue
            ts = _get(d, ["last_transaction_at", "filled_at", "updated_at", "created_at"])
            px = _num(d, ["average_price", "executed_price"]) or _num(d, ["price"])      # (r164) `price` is the limit
            if ts and (best is None or str(ts) > best["time"]):
                best = {"time": str(ts), "price": px}
        return best

    MAX_BARS_PER_CALL = 2400        # Robinhood rejects answers over 1 MB (~5,000 bars); stay well under

    def historicals(self, symbols: list, days: int = 5, interval: str = "5minute",
                    lookback_hours: float | None = None, with_ts: bool = False) -> dict:
        """(r140) with_ts=True: {symbol: [(timestamp, (o, h, l, c, v)), ...]} (the 1-minute research collector).
        5-minute OHLCV bars from Robinhood (get_equity_historicals), including extended/overnight
        trading when Robinhood provides it. {symbol: [(o, h, l, c, v, session_key), ...]}
        Requests are split so each answer stays under Robinhood's 1 MB limit (10 symbols x 7 days of
        24/5 bars is ~4x too big: before r60 every batch failed silently and Yahoo was used instead,
        which has no premarket/overnight volume). A chunk that is still too big is halved and retried."""
        import datetime as _dt
        from .common import log
        name = "get_equity_historicals"
        if name not in self.schemas:
            return {}
        props = (self.schemas[name] or {}).get("properties", {})
        end = _dt.datetime.now(_dt.timezone.utc)
        hours = lookback_hours if lookback_hours else (days + 2) * 24
        start = end - _dt.timedelta(hours=hours)
        per_call = max(1, min(10, self.MAX_BARS_PER_CALL // max(1, int(hours * 12))))
        bound_key = next((p_ for p_ in props if p_.lower() == "bounds"), None)
        out, failed = {}, []
        queue = [symbols[k:k + per_call] for k in range(0, len(symbols), per_call)]
        while queue:
            chunk = queue.pop(0)
            args = {}
            for prop, spec in props.items():
                lp = prop.lower()
                if lp in ("symbols", "symbol"):
                    args[prop] = chunk if "array" in _types(spec) else ",".join(chunk)
                elif lp in ("start_time", "start"):
                    args[prop] = start.isoformat(timespec="seconds").replace("+00:00", "Z")
                elif lp in ("end_time", "end"):
                    args[prop] = end.isoformat(timespec="seconds").replace("+00:00", "Z")
                elif lp == "interval":
                    args[prop] = _pick_enum(spec, [interval, "5minute", "5min", "5m", "five_minute"]) or interval
                elif lp == "bounds":
                    # Robinhood lists the options in the description: regular, extended, trading, 24_5, ...
                    args[prop] = _pick_enum(spec, ["24_5", "24_7", "extended"]) or "24_5"
            data, too_big, err = None, False, ""
            for bounds in ([args.get(bound_key)] + ["extended"] if bound_key else [None]):
                if bound_key:
                    args[bound_key] = bounds
                try:
                    data = self._rh(name, args)
                except Exception as e:
                    data, err = None, str(e)
                    if "exceeded" in err or "byte limit" in err:
                        too_big = True
                        break
                if data and any(_get(d, ["begins_at", "timestamp"]) for d in _walk(data)):
                    break                                # got bars; otherwise try the next bounds
            if too_big and len(chunk) > 1:
                h = len(chunk) // 2
                queue[:0] = [chunk[:h], chunk[h:]]
                continue
            if data is None:
                failed += chunk
            for d, sym, path in _walk_ctx(data):
                ts = _get(d, ["begins_at", "timestamp", "time", "start_time"])
                o, h = _num(d, ["open_price", "open"]), _num(d, ["high_price", "high"])
                l, c = _num(d, ["low_price", "low"]), _num(d, ["close_price", "close"])
                if not (sym and ts and o and h and l and c):
                    continue
                v = _num(d, ["volume"]) or 0.0
                out.setdefault(sym, []).append((str(ts), (o, h, l, c, v)))
            if data is None and err:
                self._last_bars_error = err[:120]
        if failed and _time.time() - getattr(self, "_last_bars_log", 0) > 1800:
            log("bars_error", source="Robinhood", symbols=len(failed), error=getattr(self, "_last_bars_error", "")[:120],
                effect="those stocks use Yahoo bars (no premarket/overnight volume) until Robinhood answers")
            self._last_bars_log = _time.time()
        bars = {}
        for sym, rows in out.items():
            rows.sort()
            bars[sym] = list(rows) if with_ts else [b + (session_key(ts),) for ts, b in rows]
        return bars

    def daily_bars(self, symbols: list, start) -> dict:
        """(r128) Completed regular-hours daily bars, split-adjusted: {sym: {date: (open, low, close)}}.
        Today's bar appears once the day has closed. Up to 75 symbols per call."""
        import datetime as _dt
        name = "get_equity_historicals"
        if name not in self.schemas:
            return {}
        end = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=1)).date().isoformat()
        out = {}
        for k in range(0, len(symbols), 50):
            chunk = list(symbols[k:k + 50])
            data = self._rh(name, {"symbols": chunk, "start_time": start.isoformat(), "end_time": end,
                                   "interval": "day", "bounds": "regular", "adjustment_type": "split"})
            for d, sym, path in _walk_ctx(data):
                ts = _get(d, ["begins_at", "timestamp", "time", "start_time"])
                o, l, c = _num(d, ["open_price", "open"]), _num(d, ["low_price", "low"]), _num(d, ["close_price", "close"])
                if not (sym and ts and o and l and c) or d.get("interpolated") is True:
                    continue
                try:
                    day = _dt.date.fromisoformat(str(ts)[:10])
                except ValueError:
                    continue
                out.setdefault(sym, {})[day] = (o, l, c)
        # The day bar can lag (11-23 evening: missing for some stocks): rebuild the last trading days that are
        # missing from regular-hours 5-minute bars.
        from zoneinfo import ZoneInfo
        from .common import trading_day
        ny = ZoneInfo("America/New_York")
        now = _dt.datetime.now(ny)
        recent, d = [], now.date()
        while len(recent) < 5:
            if trading_day(d) and (d < now.date() or now.hour * 60 + now.minute >= 16 * 60 + 5):
                recent.append(d)
            d -= _dt.timedelta(days=1)
        recent = [x for x in recent if x >= start]
        need = [s_ for s_ in symbols if any(x not in out.get(s_, {}) for x in recent)]
        missing = [x for x in recent if any(x not in out.get(s_, {}) for s_ in need)]
        if missing and need:
            # only the missing days, 5 symbols per call: answers stay well under Robinhood's 1 MB limit
            t0 = _dt.datetime.combine(min(missing), _dt.time(0), ny).astimezone(_dt.timezone.utc)
            t1 = _dt.datetime.now(_dt.timezone.utc)
            for k in range(0, len(need), 5):
                try:
                    data = self._rh(name, {"symbols": need[k:k + 5],
                                           "start_time": t0.isoformat(timespec="seconds").replace("+00:00", "Z"),
                                           "end_time": t1.isoformat(timespec="seconds").replace("+00:00", "Z"),
                                           "interval": "5minute", "bounds": "regular", "adjustment_type": "split"})
                except Exception:
                    continue
                agg = {}
                for d_, sym, path in _walk_ctx(data):
                    ts = _get(d_, ["begins_at", "timestamp", "time", "start_time"])
                    o, l, c = _num(d_, ["open_price", "open"]), _num(d_, ["low_price", "low"]), _num(d_, ["close_price", "close"])
                    if not (sym and ts and o and l and c) or d_.get("interpolated") is True:
                        continue
                    t = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(ny)
                    agg.setdefault((sym, t.date()), []).append((t, o, l, c))
                for (sym, day), rows in agg.items():
                    if day in recent and day not in out.get(sym, {}):
                        rows.sort()
                        out.setdefault(sym, {})[day] = (rows[0][1], min(r[2] for r in rows), rows[-1][3])
        return out

    def approvals_required(self) -> bool | None:
        """True if Robinhood requires your manual approval before agent orders execute."""
        try:
            data = self.rh_tool("get_trade_approval_setting")
        except Exception:
            return None
        for d in _walk(data):
            for key, v in d.items():
                lk = str(key).lower()
                if "approv" in lk or "required" in lk or "enabled" in lk:
                    if isinstance(v, bool):
                        return v
                    if str(v).lower() in ("true", "on", "enabled", "required"):
                        return True
                    if str(v).lower() in ("false", "off", "disabled", "not_required"):
                        return False
        return None

    def raw_quote(self, tickers):
        return self._rh(*self._args("quote", symbol=tickers))

    def quotes(self, tickers):
        """Current prices. A quote whose timestamp is older than max_quote_age_seconds while the
        market is open is treated as missing, so no order is ever based on a stale price."""
        from .common import current_session, log
        try:
            data = self.raw_quote(tickers)
        except Throttled:
            return {}                                  # no fresh prices this moment: no orders
        if not isinstance(getattr(self, "quote_info", None), dict):
            self.quote_info = {}                       # merged across calls (several per loop)
        cands = {}
        for d, sym, path in _walk_ctx(data):
            if any(h in path.lower() for h in OLD_PRICE_HINTS):
                continue                               # skip previous-close style sub-objects
            sym = sym or (tickers[0] if len(tickers) == 1 else None)
            if sym not in tickers:
                continue
            if d.get("has_traded") is False or str(d.get("state", "active")).lower() != "active":
                self.quote_info[sym] = {"price": None, "field": f"state={d.get('state')}, "
                                        f"has_traded={d.get('has_traded')}", "age_seconds": None}
                cands.setdefault(sym, [])
                continue
            pairs = [(k, t) for k, t in PRICE_TIME_PAIRS if k in d]
            if pairs:                                  # Robinhood's quote format
                for rank, (key, tkey) in enumerate(pairs):
                    v = _num(d, [key])
                    if v:
                        ts = _parse_time(d.get(tkey)) if d.get(tkey) else _timestamp(d)
                        cands.setdefault(sym, []).append((rank, ts, key, v))
                continue
            for rank, key in enumerate(PRICE_KEYS):
                v = _num(d, [key])
                if v:
                    cands.setdefault(sym, []).append((rank, _timestamp(d), key, v))
                    break
        bids, asks, prevs, regs = {}, {}, {}, {}
        for d, sym, path in _walk_ctx(data):
            if sym in tickers and not any(h in path.lower() for h in OLD_PRICE_HINTS):
                b, a = _num(d, ["bid_price"]), _num(d, ["ask_price"])
                if b and a:
                    bids[sym], asks[sym] = b, a
                if "last_trade_price" in d and "last_non_reg_trade_price" in d:
                    r_ = _num(d, ["last_trade_price"])     # (r87) the last regular-hours trade = the 16:00 close
                    if r_:
                        regs[sym] = r_
            if sym in tickers and ("adjusted_previous_close" in d or "previous_close" in d):
                pc = _num(d, ["adjusted_previous_close", "previous_close"])
                if pc:
                    prevs[sym] = pc
        out = {}
        session_open = current_session() is not None
        for sym, lst in cands.items():
            if not lst:
                log("no_price", ticker=sym, reason=self.quote_info.get(sym, {}).get("field"),
                    effect="no orders")
                continue
            # freshest timestamped quote first, then the most specific price field
            lst.sort(key=lambda c: (c[1] is None, -(c[1] or 0), c[0]))
            rank, ts, key, px = lst[0]
            age = None if ts is None else max(0.0, __import__("time").time() - ts)
            self.quote_info[sym] = {"price": px, "field": key, "age_seconds": age,
                                    "bid": bids.get(sym), "ask": asks.get(sym), "t": __import__("time").time(),
                                    "prev_close": prevs.get(sym), "reg_last": regs.get(sym)}
            if age is not None and session_open and age > self.max_quote_age:
                import time as _t
                last = self._stale_logged.get(sym, 0)
                if len(tickers) <= 10 and not getattr(self, "quiet_stale", False) and _t.time() - last > 1800:
                    # trading requests only (r71: not scans; r89: not macro/overnight readings)
                    log("stale_quote", ticker=sym, price=px, age_min=round(age / 60, 1),
                        effect="ignored; no orders on this price (logged at most every 30 min)")
                    self._stale_logged[sym] = _t.time()
                continue
            out[sym] = px
        return out

    def index_change(self, symbol: str = "VIX") -> float | None:
        """(r69) % change of an index (e.g. VIX) vs its previous daily close; ids and closes cached."""
        import datetime as _dt
        cache = self.__dict__.setdefault("_index_cache", {})
        c = cache.get(symbol) or {}
        if not c.get("id"):
            d = self._rh("get_indexes", {"symbols": symbol})
            for x in _walk(d):
                if str(x.get("symbol", "")).upper() == symbol.upper() and x.get("id"):
                    c["id"] = x["id"]
            cache[symbol] = c
        if not c.get("id"):
            return None
        today = _dt.date.today().isoformat()
        if c.get("prev_day") != today:
            end = _dt.datetime.now(_dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            h = self._rh("get_index_historicals", {"instrument_ids": [c["id"]], "interval": "day",
                                                   "start_time": (end - _dt.timedelta(days=10)).isoformat().replace("+00:00", "Z"),
                                                   "end_time": end.isoformat().replace("+00:00", "Z")})
            closes = [(_get(x, ["begins_at"]), _num(x, ["close_value", "close_price", "close", "value"]))
                      for x in _walk(h) if not x.get("interpolated")]
            closes = sorted((t, v) for t, v in closes if t and v)
            c["prev"], c["prev_day"] = (closes[-1][1] if closes else None), today
        q = self._rh("get_index_quotes", {"instrument_ids": [c["id"]]})
        val = next((_num(x, ["value"]) for x in _walk(q) if x.get("instrument_id") == c["id"]), None)
        return (val / c["prev"] - 1) * 100 if val and c.get("prev") else None

    def crypto_change(self, pair: str = "BTC-USD") -> float | None:
        """(r69) % change of a crypto pair: mark price vs the day's open."""
        d = self._rh("get_crypto_quotes", {"symbols": [pair]})
        for x in _walk(d):
            m, o = _num(x, ["mark_price"]), _num(x, ["open_price"])
            if m and o:
                return (m / o - 1) * 100
        return None

    def prev_close(self, t):
        """Previous session's close from the latest quote (for the day's % change)."""
        return (getattr(self, "quote_info", {}).get(t) or {}).get("prev_close")

    def spread_pct(self, t):
        q = getattr(self, "quote_info", {}).get(t) or {}
        if q.get("t") and __import__("time").time() - q["t"] > 120:
            return None                                # bid/ask too old to judge
        b, a = q.get("bid"), q.get("ask")
        return (a - b) / ((a + b) / 2) if b and a and a >= b else None

    def _pf(self):
        """Portfolio (cash), read together with the positions."""
        self._read_account()
        return self._portfolio

    def _read_account(self) -> None:
        """(r157, RULES.md S6) Cash and positions are always read together, at most every 30 s and again after every
        order. Before, one could be 30 s older than the other: the account read a pick too high or too low."""
        import time as _t
        listed = "get_equity_positions" in self.schemas
        have = self._portfolio is not None and (self._pos_cache is not None or not listed)
        if have and _t.time() - self._pf_time < (SETTLE_RETRY_S if self._cash_unknown else self.portfolio_ttl):
            return
        try:
            pf = self._rh(*self._args("portfolio"))
            pos = self._read_positions() if listed else None
        except Throttled:
            if not have:
                raise
            return                                      # the older pair stays; `account_ok` knows it is old
        self._portfolio, self._pos_cache = pf, pos if listed else self._pos_cache
        self._pf_time = self._pos_time = _t.time()
        self._cash_unknown = self._raw_cash() is None
        if self._cash_unknown:                          # (r162, RULES.md S7) positions are good (stops go on); no cash, no size
            self._settled = not self._sent
            if _t.time() - self._unknown_logged > 60:
                from .common import log
                self._unknown_logged = _t.time()
                log("account_unknown", by="Robinhood", effect="the account reply has no cash figure: read again, no buy until it has")
            return
        self._settle()

    def account_age(self) -> float:
        import time as _t
        return _t.time() - self._pf_time

    def account_ok(self) -> bool:
        """(r157, RULES.md S6) False from an order until cash and positions were both read after it and agree with it.
        Robinhood lists a bought stock a second or two before it lowers the cash (11-17), so a new reading alone is
        not enough. After SETTLE_MAX_S a reading made after the order counts as it is."""
        if not self._sent and not self._cash_unknown:
            return True
        if (self._cash_unknown or not self._settled) and self.account_age() >= SETTLE_RETRY_S:
            self._pf_time = 0.0
        try:
            self._read_account()
        except Exception:
            return False
        return self._settled and not self._cash_unknown and self._pf_time > 0

    def _raw_cash(self) -> float | None:
        return cash_figure(self._portfolio)

    def _held(self) -> dict:
        out = {}
        for d in _walk(self._pos_cache or {}):
            sym, q = _get(d, FIELD_NAMES["symbol"]), _num(d, QTY_KEYS)
            if isinstance(sym, str) and q:
                out[sym.upper()] = q
        return out

    def _settle(self) -> None:
        """Does this reading show the orders sent since the last settled one? Cash must have moved by what the position
        list says was filled; a buy still resting may or may not have its money set aside already."""
        import time as _t
        from .common import log
        self._resting = self._unreserved = 0.0
        if not self._sent:
            self._settled = True
            return
        cash, now = self._raw_cash(), self._held()
        ok, open_ = False, False
        if self._base and cash is not None:
            cash0, was = self._base
            moved, rest = 0.0, 0.0
            foreign = any(now.get(x, 0) != was.get(x, 0) for x in {*now, *was} - {o["sym"] for o in self._sent})
            for x in {o["sym"] for o in self._sent}:
                mine = [o for o in self._sent if o["sym"] == x]
                sent = sum(o["qty"] if o["side"] == "buy" else -o["qty"] for o in mine)
                want = sum(o["qty"] if o["side"] == "buy" else -o["qty"] for o in mine if not o["cancelled"])
                got, px = now.get(x, 0) - was.get(x, 0), mine[-1]["px"]
                if got * sent < 0 or abs(got) > abs(sent) + 1e-9:
                    foreign = True
                moved += got * px
                if abs(got) < abs(want) - 1e-9:                 # still resting (a cancelled order is not)
                    open_ = True
                    rest += max(0.0, want - got) * px if want > 0 else 0.0
            # (r164, S6) a sale without an answer: not shown until its shares are gone, or 30 seconds after the error
            if any(o.get("unsure") and o["side"] == "sell" and now.get(o["sym"], 0) - was.get(o["sym"], 0) > -o["qty"] + 1e-9
                   for o in self._sent) and _t.time() - self._sent_at < SETTLE_MAX_S:
                foreign = True
            tol = 0.5 * min(o["qty"] * o["px"] for o in self._sent)
            aside, free = abs(cash - (cash0 - moved - rest)), abs(cash - (cash0 - moved))
            if not foreign and min(aside, free) <= tol:
                ok, self._resting = True, rest
                self._unreserved = rest if free < aside else 0.0
                if _t.time() - self._sent_at > RESTING_MAX_S:         # expired or cancelled by hand
                    open_, self._resting, self._unreserved = False, 0.0, 0.0
        if not ok and _t.time() - self._sent_at >= SETTLE_MAX_S:
            log("account_unsettled", orders=[o["sym"] for o in self._sent],
                effect=f"cash and positions still do not add up {SETTLE_MAX_S} s after the order (a trade or deposit by "
                       "hand?): this reading is used")
            ok, open_, self._resting, self._unreserved = True, False, 0.0, 0.0
        self._settled = ok
        if ok and not open_:
            self._sent, self._base = [], None

    def equity(self, prices):
        """Cash + positions + the money of buys that are not filled yet (r157)."""
        return super().equity(prices) + self._resting

    def cash(self):
        self._read_account()
        v = self._raw_cash()
        if v is None:                                    # (r162) no other tool's figure instead: it may be another account's
            raise AccountUnknown("no cash figure in Robinhood's account reply")
        return v - self._unreserved                      # money of a resting buy is not free

    def _positions_data(self):
        """Holdings from get_equity_positions (the portfolio tool only has totals), read together with the cash."""
        if "get_equity_positions" not in self.schemas:
            return self._pf()
        self._read_account()
        return self._pos_cache

    def _read_positions(self) -> dict:
        pages, cursor = [], None
        for _ in range(20):                              # Robinhood returns positions in pages
            page = self.rh_tool("get_equity_positions", cursor=cursor) if cursor else self.rh_tool("get_equity_positions")
            pages.append(page)
            nxt = next((_get(d, ["next_cursor", "cursor", "next"]) for d in _walk(page)
                        if _get(d, ["next_cursor", "cursor", "next"])), None)
            if not nxt or nxt == cursor:
                break
            cursor = str(nxt)
        return {"pages": pages}

    def positions(self):
        out = {}
        for d in _walk(self._positions_data()):
            sym = _get(d, FIELD_NAMES["symbol"])
            q = _num(d, QTY_KEYS)
            if isinstance(sym, str) and q:
                out[sym.upper()] = Position(q, _num(d, COST_KEYS) or 0.0)
        return out

    takes_ref = True                                   # (r164, RULES.md O8) place_order sends the trader's own number

    def sends_ref(self) -> bool:
        """Does the order tool have a field for it?"""
        return "ref_id" in json.dumps(self.schemas.get(self.tool.get("order")) or {})

    def ref_optional(self) -> bool:
        """Can an order go out without it?"""
        return not any(isinstance(d.get("required"), list) and "ref_id" in d["required"]
                       for d in _walk(self.schemas.get(self.tool.get("order")) or {}))

    def place_order(self, t, side, qty, limit, session="regular", ref_id=None):
        """ref_id: None = a new one; "" = the order carries none."""
        import time as _t
        import uuid
        ref_id = str(uuid.uuid4()) if ref_id is None else ref_id or None
        if not self._sent:                             # the account as it was before this order (None: not known)
            known = self._portfolio is not None and self._pf_time > 0 and self._raw_cash() is not None
            self._base = (self._raw_cash(), self._held()) if known else None
        try:
            data = self._rh(*self._args("order", symbol=t, side=side, qty=qty, limit=limit,
                                        session=session, ref=ref_id))
        except Throttled as e:
            return Result(False, message=f"throttled, will retry: {e}")
        except LoggedOut as e:                         # never sent: no rejection, same pick on the next loop
            return Result(False, message=f"throttled, not sent: {e}")
        except SchemaError as e:
            return Result(False, message=str(e))
        except Exception as e:
            self._pf_time = 0.0                        # (r157) it may have reached Robinhood: read the account again
            unknown = not _refused(e) or _ref_used(str(e))
            if unknown:                               # (r162, r164, RULES.md O6, S6) its money is not free until that is known
                self._sent.append({"sym": t.upper(), "side": side, "qty": float(qty), "px": float(limit), "id": None,
                                   "cancelled": False, "unsure": True})
                self._sent_at, self._settled = _t.time(), False
            return Result(False, message=str(e) or repr(e), unknown=unknown)
        self._pf_time = 0.0                            # re-read positions on the next loop
        oid = None
        for d, _sym, path in _walk_ctx(data):
            if "order" in path.lower() or _get(d, ["side", "state"]):
                v = _get(d, ["id", "order_id"])
                if isinstance(v, str) and len(v) >= 8:
                    oid = v
                    break
        self._sent.append({"sym": t.upper(), "side": side, "qty": float(qty), "px": float(limit), "id": oid,
                           "cancelled": False})
        self._sent_at, self._settled = _t.time(), False
        return Result(True, None, "submitted: " + json.dumps(data, default=str)[:150], oid)
