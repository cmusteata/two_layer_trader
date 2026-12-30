"""The world of the random stories: clock, market, pretend Robinhood, kills. Plays ONE story against ONE unpacked code folder and
returns the log (compare.py reads it). Started only by stories.py, in a worker process of its own.

Safety: open_code() refuses any folder that stories.py did not unpack below the system's temp folder; TRADER_HOME and the current
directory are a new temporary folder; no socket can be opened; the settings are the dict below, config.yaml is never read; the only
account number is 900000001. The trader's own classes run unchanged: RobinhoodBroker(cfg, conn=World) and Engine (until r174: LearnTrader).
"""
import builtins
import copy
import concurrent.futures as cf
import datetime as dt
import functools
import heapq
import importlib
import io
import json
import math
import os
import random
import re
import shutil
import socket
import sys
import tempfile
import time
import types
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ACCOUNT = "900000001"
MARK = "stories_code_"                     # the folder names stories.py gives to the unpacked code
OPEN_STATES = ("confirmed", "partially_filled")
RealDateTime = dt.datetime
CURRENT = None                             # the World that plays now
T = types.SimpleNamespace()                # the modules of the unpacked trader


class Killed(BaseException):
    """The trader is killed: no `except Exception` of its own may swallow this."""


class ClosedResourceError(Exception):
    """The name the real connection library gives to a broken connection."""


def block_network():
    """No connection and no name lookup can leave this process."""
    def no(*a, **k):
        raise OSError("network blocked (random stories)")
    socket.socket.connect = no
    socket.socket.connect_ex = no
    socket.getaddrinfo = no
    socket.create_connection = no


class _Mem(io.StringIO):
    """A file the trader writes, in memory until something reads it another way."""
    def __init__(self, done, name):
        super().__init__(newline="")
        self.done, self.name = done, name

    def fileno(self):
        return -1

    def close(self):
        if not self.closed:
            self.done(self.getvalue())
        super().close()


class Files:
    """The trader's files in its temporary home, kept in memory and written to the disk only when somebody looks at them in a way that
    needs the disk (size, folder list, reading an appended file). What is written, the order of the swaps and the moments of a kill
    are the same; STORIES_ON_DISK=1 turns this off, the logs must not differ. Reason: the virus scanner makes each real swap cost milliseconds."""

    def __init__(self, home):
        self.home = os.path.normcase(str(home)) + os.sep
        self.tmp, self.whole, self.more, self.lines, self.n = {}, {}, {}, {}, 0
        self.on = os.environ.get("STORIES_ON_DISK") != "1"
        self.real = types.SimpleNamespace(open=io.open, mkstemp=tempfile.mkstemp, fdopen=os.fdopen, replace=os.replace, stat=os.stat,
                                          exists=os.path.exists, unlink=os.unlink, remove=os.remove, scandir=os.scandir, listdir=os.listdir)
        builtins.open = io.open = self.open
        tempfile.mkstemp, os.fdopen = self.mkstemp, self.fdopen
        os.stat, os.path.exists, os.unlink, os.remove = self.stat, self.exists, self.unlink, self.unlink
        os.scandir, os.listdir = self.scandir, self.listdir

    def key(self, p):
        """The name of a file below the home; None for everything else."""
        if not isinstance(p, (str, os.PathLike)):
            return None
        k = os.path.normcase(os.fspath(p))
        return k if isinstance(k, str) and k.startswith(self.home) else None

    def forget(self):
        self.tmp, self.whole, self.more, self.lines = {}, {}, {}, {}

    def flush(self, k):
        if k in self.whole:
            with self.real.open(k, "w") as f:
                f.write(self.whole.pop(k))
        if k in self.more:
            with self.real.open(k, "a") as f:
                f.write("".join(self.more.pop(k)))

    def new(self, k):
        """What was appended to this file since the last call."""
        return "".join(self.lines.pop(k, ()))

    def appended(self, k, text):
        self.lines.setdefault(k, []).append(text)
        self.append_(k, text)
        if CURRENT:
            CURRENT.wrote(k)

    def append_(self, k, text):
        if self.on and k not in self.whole:
            self.more.setdefault(k, []).append(text)
        else:
            self.flush(k)
            with self.real.open(k, "a") as f:
                f.write(text)

    def open(self, p, mode="r", *a, **k):
        x = self.key(p)
        if x is None:
            return self.real.open(p, mode, *a, **k)
        if mode == "a":
            if not self.real.exists(os.path.dirname(x)):
                raise FileNotFoundError(2, "No such file or directory", str(p))
            return _Mem(lambda text: self.appended(x, text), str(p))
        if x in self.whole and mode in ("r", "rt"):
            return io.StringIO(self.whole[x])
        if x in self.whole and mode == "rb":
            return io.BytesIO(self.whole[x].replace("\n", os.linesep).encode())
        self.flush(x)
        return self.real.open(p, mode, *a, **k)

    def mkstemp(self, suffix=None, prefix=None, dir=None, text=False):
        if not self.on or dir is None or self.key(os.path.join(dir, "x")) is None:
            return self.real.mkstemp(suffix, prefix, dir, text)
        self.n += 1
        name = os.path.join(str(dir), f"{prefix or 'tmp'}{self.n:08d}{suffix or ''}")
        self.tmp[self.key(name)] = ""
        T.fd = (-1000 - self.n, self.key(name))
        return T.fd[0], name

    def fdopen(self, fd, mode="r", *a, **k):
        if fd > -1000:
            return self.real.fdopen(fd, mode, *a, **k)
        x = T.fd[1]
        return _Mem(lambda text: self.tmp.__setitem__(x, text), x)

    def replace(self, a, b, **k):
        x, y = self.key(a), self.key(b)
        if x in self.tmp:
            self.more.pop(y, None)
            self.whole[y] = self.tmp.pop(x)
            return
        self.flush(x)
        self.whole.pop(y, None)
        self.more.pop(y, None)
        self.real.replace(a, b, **k)

    def stat(self, p, *a, **k):
        x = self.key(p) if self.whole or self.more else None
        if x is not None:
            self.flush(x)
        return self.real.stat(p, *a, **k)

    def exists(self, p):
        x = self.key(p)
        return x is not None and (x in self.whole or x in self.more or x in self.tmp) or self.real.exists(p)

    def unlink(self, p, *a, **k):
        x = self.key(p)
        if x is not None and x in self.tmp:
            del self.tmp[x]
            return
        had = x is not None and (self.whole.pop(x, None) is not None) | (self.more.pop(x, None) is not None)
        if had and not self.real.exists(p):
            return
        self.real.unlink(p, *a, **k)

    def all_out(self):
        for x in list(self.whole) + list(self.more):
            self.flush(x)

    def scandir(self, p="."):
        self.all_out()
        return self.real.scandir(p)

    def listdir(self, p="."):
        self.all_out()
        return self.real.listdir(p)


# ---------------------------------------------------------------------------------------------------------------- the code folder
class _VDateTime(RealDateTime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(CURRENT.now if CURRENT else 0, tz)

    @classmethod
    def utcnow(cls):
        return cls.fromtimestamp(CURRENT.now if CURRENT else 0, dt.timezone.utc).replace(tzinfo=None)


class _VDate(dt.date):
    @classmethod
    def today(cls):
        d = RealDateTime.fromtimestamp(CURRENT.now if CURRENT else 0, NY)
        return cls(d.year, d.month, d.day)


class _Uuid4:
    def __call__(self):
        return uuid.UUID(int=CURRENT.ids.getrandbits(128), version=4)


def open_code(folder):
    """Once per worker: checks the folder, moves into a new home, blocks the network, takes over the clock, imports the trader."""
    folder, temp = Path(folder).resolve(), Path(tempfile.gettempdir()).resolve()
    if temp not in folder.parents or not folder.name.startswith(MARK) or not (folder / "trader" / "__init__.py").exists():
        raise SystemExit(f"refused: {folder} is not a folder that stories.py unpacked below {temp}")
    if (folder / "config.yaml").exists():
        raise SystemExit("refused: there is a config.yaml in the unpacked code")
    if "trader" in sys.modules:
        raise SystemExit("refused: a trader is already loaded in this process")
    home = Path(tempfile.mkdtemp(prefix="stories_home_"))
    os.chdir(home)
    os.environ.update(TRADER_HOME=str(home), TRADER_MODE="live", TRADER_QUIET="1", TRADER_CONNECT_WAIT="20")
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        os.environ.pop(k, None)
    sys.dont_write_bytecode = True
    block_network()
    os.fsync = lambda fd: None                         # the disk's own write-through: not needed here, very slow
    import zoneinfo._common, yaml                      # noqa: F401, E401 (loaded before the clock is replaced)
    time.time = lambda: CURRENT.now if CURRENT else 0.0
    time.sleep = lambda s: CURRENT.sleep(s)
    dt.datetime, dt.date = _VDateTime, _VDate
    uuid.uuid4 = _Uuid4()
    sys.modules["yfinance"] = None                     # an import of it fails at once instead of trying the network
    sys.path.insert(0, str(folder))
    import trader.common as CM, trader.robinhood as RH     # noqa: E401
    LM = importlib.import_module("trader.engine" if (folder / "trader/engine.py").exists() else "trader.learnmode")     # its name until r174
    import trader.__main__ as MAIN
    for name in ("selloff", "rallies", "learnshadow", "setups", "money", "gapdown"):
        if (folder / "trader" / f"{name}.py").exists():            # rallies and learnshadow are gone since r171
            importlib.import_module("trader." + name)
    if folder not in Path(LM.__file__).resolve().parents:
        raise SystemExit("refused: the trader was not loaded from the unpacked folder")
    if Path(CM.ROOT).resolve() != home.resolve() or CM.CLOSE_FILE.parent.resolve() != home.resolve():
        raise SystemExit("refused: the trader's files are not in the temporary home")
    T.CM, T.RH, T.LM, T.MAIN, T.home = CM, RH, LM, MAIN, home
    T.files = Files(home.resolve())
    T.kept = {T.files.key(LM.TRADES_FILE): "trade", T.files.key(CM.JOURNAL): "event"}
    RH._norm = functools.lru_cache(None)(RH._norm)     # a pure function of a field name, called a million times a story
    os.replace = lambda a, b, **k: CURRENT.swap(a, b, **k) if CURRENT else T.files.replace(a, b, **k)
    _snapshot()


_SIMPLE = (int, float, str, bool, type(None), tuple)


def _snapshot():
    """The modules' own variables after the import: a restart of the real trader starts with these again."""
    T.globals = []
    for name, m in list(sys.modules.items()):
        if m is None or not (name == "trader" or name.startswith("trader.")):
            continue
        for k, v in list(vars(m).items()):
            if not k.startswith("__") and isinstance(v, (dict, list, set) + _SIMPLE):
                try:
                    T.globals.append((m, k, v, copy.deepcopy(v) if isinstance(v, (dict, list, set)) else v))
                except Exception:
                    pass
    T.names = {m: set(vars(m)) for m in {g[0] for g in T.globals}}


def _fresh_modules():
    for m, k, v, was in T.globals:
        if isinstance(v, (dict, list, set)):
            if v != was:
                v.clear()
                v.extend(copy.deepcopy(was)) if isinstance(v, list) else v.update(copy.deepcopy(was))
        if vars(m).get(k) is not v:
            setattr(m, k, v)
    for m, names in T.names.items():
        for k in set(vars(m)) - names:
            if not isinstance(vars(m)[k], (types.ModuleType, types.FunctionType, type)):
                delattr(m, k)


# ---------------------------------------------------------------------------------------------------------------- one story
class _Screen(io.TextIOBase):
    def __init__(self, world):
        self.w, self.rest = world, ""

    def write(self, s):
        self.rest += s
        while "\n" in self.rest:
            line, self.rest = self.rest.split("\n", 1)
            if line.lstrip().startswith("***"):
                self.w.log("told", text=line.strip())
        return len(s)

    def flush(self):
        pass


def day_times(date, early):
    d = dt.date.fromisoformat(date)
    at = lambda h, m=0: RealDateTime(d.year, d.month, d.day, h, m, tzinfo=NY).timestamp()
    return at(9, 30), at(13 if early else 16), at(7), at(4)


class World:
    def __init__(self, story):
        self.st, self.n = story, story["n"]
        self.rng = random.Random(f"world-{self.n}")
        self.ids = random.Random(f"ids-{self.n}")
        self.logs, self.hits, self.queue, self.seq = [], {}, [], 0
        self.server = story["server"]
        self.cash, self.pos, self.cost = float(story["cash"]), {}, {}
        self.lagging = []                              # [from when seen in positions, in cash, sym, qty, cash]
        self.orders, self.sent_n = [], 0
        self.px, self.prev = {}, {}
        self.spread = {s["sym"]: s["spread"] for s in story["stocks"]}
        self.beta = {s["sym"]: s["beta"] for s in story["stocks"]}
        self.running, self.in_trader, self.quiet = False, False, 0
        self.kill_at, self.kill_touch, self.damage = None, None, None
        self.dirty, self.blocked, self.last_active = False, 0.0, -1e18
        self.tokens, self.token_t = 15.0, 0.0
        self.windows, self.once, self.cancels, self.cancel_n = [], [], [], 0
        self.spy_closes, self.seen_cash, self.last_shown = {}, None, None
        self.state_text = None                         # the state file on disk; None: read it
        self.book = None
        self.order_events = {}
        for i, e in enumerate(story["events"]):
            if e["kind"] == "order":
                self.order_events.setdefault(e["n"], []).append(i)
        self.now = day_times(story["days"][0]["date"], False)[2]
        self.token_t = self.now

    # ---- log, clock
    def log(self, k, **f):
        self.logs.append({"t": round(self.now, 3), "k": k, **f})

    def hit(self, e):
        name = e if isinstance(e, str) else e["kind"] + ("." + e["what"] if "what" in e else "." + e["cmd"] if "cmd" in e else "")
        self.hits[name] = self.hits.get(name, 0) + 1

    def at(self, t, f, *a):
        self.seq += 1
        heapq.heappush(self.queue, (t, self.seq, f, a))

    def go_to(self, t):
        """The clock moves; whatever is due happens in its order."""
        while self.queue and self.queue[0][0] <= t:
            when, _, f, a = heapq.heappop(self.queue)
            self.now = max(self.now, when)
            f(*a)
        self.now = max(self.now, t)

    def touch(self):
        """A moment at which the trader can be killed."""
        if self.quiet or not self.in_trader:
            return
        if self.kill_touch is not None:
            self.kill_touch -= 1
        if (self.kill_at is not None and self.now >= self.kill_at) or (self.kill_touch is not None and self.kill_touch <= 0):
            self.kill_at = self.kill_touch = None
            raise Killed()

    def sleep(self, s):
        self.go_to(self.now + max(0.0, float(s)))
        self.touch()

    def swap(self, a, b, **k):
        self.touch()
        T.files.replace(a, b, **k)
        if Path(b) == T.LM.STATE_FILE:
            self.state_text = None
            self.positions_saved()
        self.touch()

    # ---- the market
    def set_px(self, sym, px, prev=None):
        px = round(px, 4 if px < 1 else 2)
        jump = abs(px / self.px.get(sym, px) - 1) > 0.04
        self.px[sym] = px
        if prev is not None:
            self.prev[sym] = prev
        bid, ask = self.bid_ask(sym)
        self.log("px", sym=sym, px=px, prev=self.prev[sym], bid=bid, ask=ask)
        for o in self.orders:
            if o["sym"] == sym and o["state"] in OPEN_STATES:
                self.plan_fill(o)
        if jump and self.pos.get(sym):
            self.last_active = self.now

    def bid_ask(self, sym):
        """In whole cents from $1 up, in 4 decimals under it, as real quotes are."""
        px = self.px[sym]
        half, n = px * self.spread.get(sym, 0.02) / 200, 4 if px < 1 else 2
        step = 10 ** -n
        return round(max(step, math.floor((px - half) / step + 1e-6) * step), n), round(math.ceil((px + half) / step - 1e-6) * step, n)

    def begin_day(self, i):
        d = self.st["days"][i]
        self.date, self.open_, self.close = d["date"], *day_times(d["date"], d["early"])[:2]
        self.log("day", date=d["date"], open=self.open_, close=self.close, spy_prev=self.px.get("SPY", self.st["spy"]))
        for s, px in list(self.px.items()) or [(x["sym"], x["px"]) for x in self.st["stocks"]] + [("SPY", self.st["spy"])]:
            self.prev[s] = px
            self.set_px(s, px, px)
        for sym, moves in sorted(d["moves"].items()):
            for sec, pct in moves:
                self.at(self.open_ + sec, self.move, sym, pct)
        self.at(self.close, self.end_of_day, d["date"])
        self.at(self.close + self.server["day_end"], self.end_orders, False)
        self.at(self.close + 4 * 3600, self.end_orders, True)
        self.log("list", stocks=[[s["sym"], s["beta"]] for s in self.st["stocks"]])

    def move(self, sym, pct):
        """The price at `pct` percent over the previous close."""
        self.set_px(sym, max(0.02, self.prev[sym] * (1 + pct / 100)))

    def end_of_day(self, date):
        self.spy_closes[date] = self.px["SPY"]

    def end_orders(self, ext):
        for o in self.orders:
            if o["state"] in OPEN_STATES and (ext or not o["ext"]) and o["at"] < self.close:
                self.end(o, "cancelled")
            elif ext and o["state"] in OPEN_STATES and o["ext"]:
                self.end(o, "cancelled")

    # ---- orders at Robinhood
    def arrive(self, o):
        o["at"], o["state"] = self.now, "confirmed"
        self.orders.append(o)
        self.log("arrive", id=o["id"], ref_kept=bool(o["ref"]) and o["listed_ref"] == o["ref"])
        self.last_active = self.now
        if o["how"].get("reject"):
            self.end(o, "rejected")
        else:
            self.plan_fill(o)

    def tradable(self, o):
        """Price and hours allow a fill."""
        reg = self.open_ <= self.now < self.close
        ext = o["ext"] and self.close - 14 * 3600 <= self.now < self.close + 4 * 3600
        bid, ask = self.bid_ask(o["sym"])
        return (reg or ext) and (o["limit"] >= ask - 1e-9 if o["side"] == "buy" else o["limit"] <= bid + 1e-9)

    def plan_fill(self, o):
        how = o["how"]
        if o["planned"] or how.get("never") or not self.tradable(o):
            return
        o["planned"] = True
        self.at(self.now + (how.get("delay", 0.3) if o["got"] == 0 else how.get("gap", 1.0)), self.fill, o)

    def fill(self, o):
        o["planned"] = False
        if o["state"] not in OPEN_STATES or not self.tradable(o):
            return
        how, left = o["how"], o["q"] - o["got"]
        n = left
        if how.get("only"):                            # only a part, the rest never
            n = max(1, int(o["q"] * how["only"])) if o["got"] == 0 else 0
            n = min(n, left)
        elif how.get("parts"):
            n = min(left, max(1, int(o["q"] / how["parts"])))
        if n <= 0:
            return
        s, buy = o["sym"], o["side"] == "buy"
        bid, ask = self.bid_ask(s)
        px = round(ask if buy else bid, 4)
        if buy:
            n = min(n, max(0.0, self.cash // px))
            if n <= 0:
                return self.end(o, "cancelled")
        else:
            n = min(n, self.pos.get(s, 0.0))
            if n <= 0:
                return self.end(o, "cancelled")
        had = self.pos.get(s, 0.0)
        if buy:
            self.cost[s] = (self.cost.get(s, 0.0) * had + n * px) / (had + n)
        sign = 1 if buy else -1
        self.pos[s] = had + sign * n
        if self.pos[s] < 1e-9:
            self.pos[s] = 0.0
        self.cash -= sign * n * px
        lag = self.lag_now()
        self.lagging.append([self.now + lag[0], self.now + lag[1], s, sign * n, -sign * n * px, self.now])
        o["avg"] = (o["avg"] * o["got"] + n * px) / (o["got"] + n)
        o["got"] += n
        o["filled_at"] = self.now
        self.last_active = self.now
        self.log("fill", id=o["id"], qty=n, px=px)
        if o["got"] < o["q"]:
            self.hit("fill.part")
            o["state"] = "partially_filled"
            self.plan_fill(o)
        else:
            self.end(o, "filled")

    def end(self, o, state):
        o["state"] = state
        self.log("end", id=o["id"], state=state, filled=o["got"])
        self.last_active = self.now

    def lag_now(self):
        for e in self.windows:
            if e["kind"] == "account_lags" and e["t"] <= self.now < e["t"] + e["d"]:
                self.hit(e)
                return e["pos"], e["cash"]
        return self.server["lag"]

    # ---- the pretend server: what RobinhoodBroker calls
    def list_tools(self):
        st = {"type": "string"}
        acct = {"account_number": st}
        order = {**acct, "symbol": st, "side": st, "quantity": st, "type": st, "limit_price": st, "time_in_force": st}
        more = {"ref_id": st, "extended_hours": {"type": "boolean"}}
        tool = lambda n, p, req: types.SimpleNamespace(name=n, input_schema={"type": "object", "properties": p, "required": req})
        return [tool("get_accounts", {}, []), tool("get_portfolio", acct, ["account_number"]),
                tool("get_equity_positions", acct, ["account_number"]),
                tool("get_equity_quotes", {"symbols": {"type": "array", "items": st}}, ["symbols"]),
                tool("get_equity_orders", {**acct, "symbol": st, "order_id": st, "cursor": st}, ["account_number"]),
                tool("cancel_equity_order", {**acct, "order_id": st}, ["account_number", "order_id"]),
                tool("place_equity_order", {**order, **more}, list(order))]

    def fail(self, how, name):
        self.dirty = True
        if how == "timeout":
            self.go_to(self.now + 30)
            self.touch()
            raise cf.TimeoutError()
        if how == "broken":
            raise ClosedResourceError()
        raise RuntimeError(f"{name}: API error {how}: <html>{how}</html>")

    def down(self, name):
        kinds = {"get_equity_orders": "list_down", "get_portfolio": "account_down", "get_equity_positions": "account_down",
                 "get_equity_quotes": "quotes_down", "cancel_equity_order": "cancel_down"}
        for e in self.windows:
            if e["t"] <= self.now < e["t"] + e["d"] and e["kind"] in (kinds.get(name), "all_down"):
                return e
        return None

    def nth_cancel(self, kind):
        return next((e for e in self.cancels if e["kind"] == kind and e["n"] <= self.cancel_n < e["n"] + e["times"]), None)

    def throttled(self, name):
        for e in self.windows:
            if e["kind"] == "throttle" and e["t"] <= self.now < e["t"] + e["d"]:
                self.hit(e)
                wait = int(e["t"] + e["d"] - self.now) + 1
                break
        else:
            if not self.server["limit"]:
                return
            self.tokens = min(15.0, self.tokens + (self.now - self.token_t) * 0.6)
            self.token_t = self.now
            if self.tokens >= 1:
                self.tokens -= 1
                return
            wait = int((1 - self.tokens) / 0.6) + 1
            self.hit("request_limit")
        self.dirty, self.blocked = True, self.now + wait + 1
        raise RuntimeError(f"{name}: API error 429: Request was throttled. Expected available in {wait} seconds.")

    def call(self, name, args):
        if name == "place_equity_order":
            return self.place(args)
        if name not in ("get_accounts", "get_portfolio", "get_equity_positions", "get_equity_quotes", "get_equity_orders", "cancel_equity_order"):
            raise RuntimeError(f"unknown tool {name}")
        if args.get("account_number", ACCOUNT) != ACCOUNT:
            raise RuntimeError("wrong account number")
        self.touch()
        self.go_to(self.now + 0.1)
        e = self.down(name)
        if name == "cancel_equity_order":
            self.cancel_n += 1
            e = e or self.nth_cancel("cancel_down")
        try:
            self.throttled(name)
            if e:
                self.hit(e)
                self.fail(e["how"], name)
            out = getattr(self, "_" + name)(args)
        except Exception:
            if name == "get_equity_orders":
                self.log("orders", ok=False, sym=args.get("symbol"), shown={})
            elif name in ("get_equity_positions", "get_portfolio"):
                self.log("account", ok=False, shown={}, cash=None, wrong=False)
            elif name == "cancel_equity_order":
                self.log("cancel", id=self.own(args["order_id"]), taken=False)
            raise
        self.touch()
        self.go_to(self.now + 0.1)
        self.touch()
        return out

    def own(self, number):
        return next((o["id"] for o in self.orders if o["num"] == number), number)

    def _get_accounts(self, args):
        return {"data": {"accounts": [{"account_number": ACCOUNT, "agentic_allowed": True}]}}

    def one_off(self, kinds):
        """A single wrong reading that is due."""
        for e in self.once:
            if e["t"] <= self.now < e["t"] + 1800 and e["left"] > 0 and e["kind"] in kinds:
                return e
        return None

    def hit_once(self, e):
        """A wrong single reading hits: the next loops are 5 seconds apart, as the real ones are, so a second wrong one follows at once."""
        e["left"] -= 1
        self.last_active = self.now
        self.hit(e)

    def _get_portfolio(self, args):
        cash = self.cash - sum(x[4] for x in self.lagging if x[1] > self.now)
        reserved = sum((o["q"] - o["got"]) * o["limit"] for o in self.orders if o["side"] == "buy" and o["state"] in OPEN_STATES)
        out = {"total_value": "1", "cash": f"{cash:.4f}", "buying_power": {"buying_power": f"{cash - reserved:.4f}",
               "unleveraged_buying_power": f"{cash - reserved:.4f}"}, "crypto_buying_power": {"buying_power": "0"}}
        e = self.one_off(("wrong_account",))
        self.tainted = False                           # does the last account reading differ from what the account should show?
        if e and e["what"] in ("cash", "no_cash"):
            self.tainted = self.dirty = True
            self.hit_once(e)
            if e["what"] == "cash":
                cash = cash * e["part"]
                out["cash"] = f"{cash:.4f}"
            else:
                cash = None
                del out["cash"]
        self.seen_cash = (self.now, cash)
        return {"data": out}

    def _get_equity_positions(self, args):
        shown = dict(self.pos)
        for x in self.lagging:
            if x[0] > self.now:
                shown[x[2]] = shown.get(x[2], 0.0) - x[3]
        self.lagging = [x for x in self.lagging if max(x[0], x[1]) > self.now]
        shown = {s: q for s, q in shown.items() if q > 1e-9}
        e = self.one_off(("wrong_account",))
        if e and shown and e["what"] in ("lacks", "fewer", "empty"):
            s = sorted(shown)[e["pick"] % len(shown)]
            if e["what"] == "lacks":
                del shown[s]
            elif e["what"] == "empty":
                shown = {}
            elif shown[s] >= 2:
                shown[s] = float(max(1, int(shown[s] * e["part"])))
            self.tainted = self.dirty = True
            self.hit_once(e)
        cash = self.seen_cash[1] if self.seen_cash and self.now - self.seen_cash[0] < 5 else None
        true = {s: q for s, q in self.pos.items() if q > 1e-9}
        wrong = shown != true or (cash is not None and abs(cash - self.cash) > 0.01)
        self.last_shown = (not wrong)
        self.log("account", ok=True, shown=dict(shown), cash=None if cash is None else round(cash, 4), wrong=wrong)
        return {"data": {"positions": [{"symbol": s, "quantity": f"{q:.6f}", "average_buy_price": f"{self.cost.get(s, 0):.4f}"}
                                       for s, q in shown.items()]}}

    def _get_equity_quotes(self, args):
        out = []
        for s in args["symbols"]:
            if s in self.px:
                bid, ask = self.bid_ask(s)
                out.append({"symbol": s, "last_trade_price": str(self.px[s]), "bid_price": f"{bid:.4f}", "ask_price": f"{ask:.4f}",
                            "state": "active", "adjusted_previous_close": str(self.prev[s])})
        return {"results": out}

    def _get_equity_orders(self, args):
        rows = [o for o in self.orders if self.now >= o["visible"] and o["sym"] == args.get("symbol", o["sym"])
                and o["num"] == args.get("order_id", o["num"])]
        iso = lambda x: RealDateTime.fromtimestamp(x, dt.timezone.utc).isoformat().replace("+00:00", "Z")
        e = self.one_off(("list_wrong",)) if rows else None
        older = None
        if e:
            rows = list(rows)
            o = rows[-1 - e["pick"] % min(3, len(rows))]
            if e["what"] == "lacks":
                rows.remove(o)
            else:
                older = o
            self.hit_once(e)
            self.dirty = True
        shown, listed = {}, []
        for o in rows[::-1]:
            state, got = o["state"], o["got"]
            if o is older and o["state"] != "rejected":
                state, got = "confirmed", 0.0
            elif state in OPEN_STATES and o["how"].get("odd"):
                state = o["how"]["odd"]
                self.hit("order.unknown_state")
            elif state == "cancelled" and got and o["how"].get("rest_name"):
                state = "partially_filled_rest_cancelled"
            shown[o["id"]] = [state, got]
            listed.append({"id": o["num"], "symbol": o["sym"], "side": o["side"], "type": "limit", "state": state,
                           "quantity": f"{o['q']:.6f}", "cumulative_quantity": f"{got:.6f}", "price": str(o["limit"]),
                           "average_price": f"{o['avg']:.4f}" if got else None, "ref_id": o["listed_ref"],
                           **({"last_transaction_at": iso(o["filled_at"])} if o["filled_at"] and got else {}),
                           "placed_agent": "agentic", "created_at": iso(o["at"])})
        self.log("orders", ok=True, sym="#" + self.own(args["order_id"]) if args.get("order_id") else args.get("symbol"), shown=shown)
        return {"data": {"orders": listed, "next": ""}}

    def _cancel_equity_order(self, args):
        o = next((o for o in self.orders if o["num"] == args["order_id"]), None)
        if o is None:
            raise RuntimeError('cancel_equity_order: API error 404: {"detail":"Not found."}')
        slow = next((e for e in self.windows if e["kind"] == "cancel_slow" and e["t"] <= self.now < e["t"] + e["d"]), None) or self.nth_cancel("cancel_slow")
        self.log("cancel", id=o["id"], taken=True)
        if o["state"] in OPEN_STATES and not o["cancelling"]:
            o["cancelling"] = True
            if slow:
                self.hit(slow)
            self.at(self.now + (slow["later"] if slow else 0.05), lambda: o["state"] in OPEN_STATES and self.end(o, "cancelled"))
            self.go_to(self.now + 0.05)
        return {"ok": True}

    def place(self, args):
        if args["account_number"] != ACCOUNT:
            raise RuntimeError("wrong account number")
        self.touch()
        self.throttled("place_equity_order")
        self.sent_n += 1
        evs = self.order_events.get(self.sent_n, [])
        sym, side, q, limit = args["symbol"], args["side"].lower(), float(args["quantity"]), float(args["limit_price"])
        ref, oid = args.get("ref_id") or None, f"o{self.sent_n}"
        how = self.how([self.st["events"][i] for i in evs], ref)
        bid, ask = self.bid_ask(sym)
        ses = "regular" if self.open_ <= self.now < self.close else "pre" if self.now < self.open_ else "after"
        self.log("send", id=oid, sym=sym, side=side, qty=q, limit=limit, ref=ref, session=ses, bid=bid, ask=ask,
                 held=self.pos.get(sym, 0.0), cash=round(self.cash, 4), saved=self.saved(ref, sym))
        self.last_active = self.now
        o = {"id": oid, "num": f"order-{self.sent_n:05d}", "sym": sym, "side": side, "q": q, "limit": limit, "ref": ref, "at": self.now,
             "ext": bool(args.get("extended_hours")) and str(args.get("extended_hours")).lower() != "false", "state": "on its way",
             "got": 0.0, "avg": 0.0, "how": how, "planned": False, "visible": 0.0, "filled_at": None, "cancelling": False,
             "listed_ref": ref if ref and self.server["keeps_ref"] else f"rh-{self.sent_n:05d}"}
        self.asked = o
        e = self.down("place_equity_order")
        if e:                                          # everything is down: the order does not arrive
            self.hit(e)
            how = o["how"] = {"answer": e["how"], "arrives": None}
        for i in evs:
            self.hit(self.st["events"][i])
        self.go_to(self.now + 0.3)
        answer = how.get("answer", "ok")
        no = None
        if answer == "refused":
            no = ("refused", 'API error 400: {"detail":"Order rejected: this stock cannot be traded right now."}')
        elif answer == "refused_ref":
            no = ("refused_ref", 'API error 400: {"ref_id":["This field is not supported."]}')
        elif side == "buy" and q * limit > self.cash - sum((x["q"] - x["got"]) * x["limit"] for x in self.orders
                                                           if x["side"] == "buy" and x["state"] in OPEN_STATES) + 1e-6:
            no = ("refused", 'API error 400: {"detail":"Not enough buying power."}')
        elif side == "sell" and q > self.pos.get(sym, 0.0) - sum(x["q"] - x["got"] for x in self.orders if x["sym"] == sym
                                                                 and x["side"] == "sell" and x["state"] in OPEN_STATES) + 1e-6:
            no = ("refused", 'API error 400: {"detail":"Not enough shares to sell."}')
        if no and answer in ("ok", "refused", "refused_ref"):
            self.touch()
            self.asked, self.refused = None, True
            self.log("answer", id=oid, what=no[0])
            self.touch()
            raise RuntimeError("place_equity_order: " + no[1])
        late = how.get("arrives", 0)
        if late is not None and not no:
            o["visible"] = self.now + late + how.get("hide", 0)
            if late:
                self.at(self.now + late, self.arrive, o)
            else:
                self.arrive(o)
                self.touch()
            if how.get("hide"):
                self.hit("list_late")
        if answer == "ok":
            self.go_to(self.now + 0.3)
            self.touch()
            self.asked = None
            self.log("answer", id=oid, what="ok")
            self.touch()
            return {"data": {"order": {"id": o["num"], "ref_id": ref or o["listed_ref"], "state": "queued", "symbol": sym, "side": side}}}
        try:
            self.fail(answer, "place_equity_order")
        except Exception:
            self.asked = None
            self.log("answer", id=oid, what="none")
            raise

    @staticmethod
    def how(evs, ref):
        """What happens to one order when several events hit it. One answer only: refused; else refused because of the ref_id (if it
        carries one); else the lost answer with its `arrives`; else ok, and it is there at once. The other keys combine."""
        out = {k: v for e in evs for k, v in e.items() if k not in ("kind", "n", "what", "answer", "arrives")}
        rank = lambda e: {"refused": 0, "refused_ref": 1}.get(e["answer"], 2)
        said = sorted((e for e in evs if e.get("answer", "ok") != "ok" and (ref or e["answer"] != "refused_ref")), key=rank)
        if said:
            out["answer"] = said[0]["answer"]
            if rank(said[0]) == 2:
                out["arrives"] = said[0].get("arrives", 0)
        return out

    tainted = refused = False                          # refused: an order got the answer no in this loop
    asked = None                                       # the order whose reply is still on its way

    def saved(self, ref, sym):
        if ref is None:                                # sent without a number: is an order of this stock saved?
            ref = f'"{sym}"'
        return ref in self.state_on_disk()

    def state_on_disk(self):
        if self.state_text is None:
            try:
                self.state_text = T.LM.STATE_FILE.read_text()
            except (OSError, ValueError):
                return ""
        return self.state_text

    # ---- the user, the shares, the splits
    def do_event(self, e):
        self.quiet += 1
        try:
            getattr(self, "do_" + e["kind"])(e)
        finally:
            self.quiet -= 1
        self.last_active = self.now

    def do_user(self, e):
        cmd = e["cmd"]
        if cmd == "close":
            T.CM.write_json(T.CM.CLOSE_FILE, {"requested": self.now})
        else:
            argv, out = list(sys.argv), sys.stdout
            env = {k: os.environ.get(k) for k in ("TRADER_MODE",)}
            try:
                sys.argv, sys.stdout = ["trader", cmd], io.StringIO()
                T.MAIN.main()
            finally:
                sys.argv, sys.stdout = argv, out
                os.environ.update({k: v for k, v in env.items() if v is not None})
        self.hit(e)
        self.log("user", cmd=cmd)

    def do_vanish(self, e):
        held = sorted(s for s, q in self.pos.items() if q >= 1)
        if held:
            s = held[e["pick"] % len(held)]
            busy = sum(o["q"] - o["got"] for o in self.orders if o["sym"] == s and o["side"] == "sell" and o["state"] in OPEN_STATES)
            q = min(self.pos[s] - busy, self.pos[s] if e["part"] >= 1 else max(1.0, float(int(self.pos[s] * e["part"]))))
            if q >= 1:
                self.pos[s] -= q
                self.hit(e)
                self.log("vanish", sym=s, qty=q)

    def do_split(self, e):
        """Robinhood's help pages (read 2026-12-24): a forward split leaves fractional shares; about reverse splits two pages disagree (kept / cash),
        and cash comes 3 to 4 weeks later, so after the story. By story number: forward kept, every fifth story cash; reverse half and half."""
        names = sorted(s for s, q in self.pos.items() if q >= 1) or [s["sym"] for s in self.st["stocks"]]
        s, f = names[e["pick"] % len(names)], e["factor"]
        px = self.px[s] / f
        if self.pos.get(s):
            exact = round(self.pos[s] * f, 6)
            in_cash = self.st["n"] % 5 == 0 if f > 1 else self.st["n"] % 2 == 0
            left = float(math.floor(exact + 1e-6)) if in_cash else exact
            if left <= 0:
                return                                 # nothing would be left: no such split
            self.hit(e)
            self.pos[s] = left
            self.cost[s] /= f
        self.log("split", sym=s, factor=f, qty=self.pos.get(s, 0.0), cash=0.0)
        self.set_px(s, px, round(self.prev[s] / f, 4))
        if self.server["split_orders"]:
            for o in self.orders:
                if o["sym"] == s:
                    o["q"], o["got"], o["avg"], o["limit"] = o["q"] * f, o["got"] * f, o["avg"] / f, round(o["limit"] / f, 4)

    def do_kill(self, e):
        if not self.running:
            return
        if e.get("touch"):
            self.kill_touch = e["touch"]
        else:
            self.kill_at = self.now
        self.killed_by = e
        self.kill_soon = True

    do_state_file = do_kill
    killed_by, kill_soon = None, False

    # ---- the trader's process
    def config(self):
        CM = T.CM
        return {"tickers": [], "sessions": ["premarket", "regular", "afterhours", "overnight"], "paper_cash": 5000,
                "advanced": dict(CM.ADVANCED_DEFAULTS), "analyst": {"engine": "api"},
                "management": {**CM.MANAGEMENT_DEFAULTS, "exit_mode": "policy", "entry_mode": "gapdown", "setups": ["selloff"],
                               "max_order_pct": 1.0, "max_position_pct": 1.0, "max_total_pct": 1.0},
                "limits": {"max_order_usd": 200, "max_position_usd": 500, "max_total_usd": 1000, "daily_loss_usd": 100,
                           "max_trades_per_day": 10, "stop_distance_pct": [0.02, 0.15]}}

    def start(self):
        """What `cmd_run` does around the broker: three tries for the connection and for the first account reading."""
        _fresh_modules()
        CM, cfg = T.CM, self.config()
        CM.CLOSE_FILE.unlink(missing_ok=True)
        for k in range(1, 4):
            try:
                b = T.RH.RobinhoodBroker(cfg, conn=self)
                break
            except (Exception, SystemExit):
                if k == 3:
                    return False
                self.sleep(20 * k)
        eq = None
        for _ in range(3):
            try:
                eq = b.equity({})
                b.positions()
                break
            except Exception:
                self.sleep(20)
        CM.scale_limits(cfg, eq)
        if eq is None:
            cfg["limits_unknown"] = True
        trader_class = T.LM.Engine if hasattr(T.LM, "Engine") else T.LM.LearnTrader     # its name until r174
        t = trader_class(cfg, b, intraday_loader=lambda s: [], daily_loader=lambda s: [], clock=lambda: self.now,
                             et_now=lambda: _VDateTime.fromtimestamp(self.now, NY))
        t.overnight_reader, t.gd_pool_fetch, t.login_expiry_reader = (lambda: None), (lambda: []), (lambda: None)
        t.gd_ranges_loader = lambda syms: {}
        t.so_liquid_loader = lambda syms: [s["sym"] for s in self.st["stocks"]]
        t.so_beta_loader = lambda syms: {s: self.beta[s] for s in syms if self.beta.get(s) is not None}
        t.so_allday_loader = lambda syms: {s: {"overnight": True} for s in syms}
        t.spy_close_loader = lambda day: self.spy_closes.get(day.isoformat())
        t.rally_loader, t.rally_news_loader = (lambda start: {}), (lambda: [])
        self.t = t
        return True

    def loop(self):
        """One loop of `_run`: the session, tick, the 5 seconds."""
        self.dirty, self.refused = self.now < self.blocked, False
        session = T.CM.current_session(_VDateTime.fromtimestamp(self.now, NY))
        try:
            self.t.tick(session, [])
        except Exception as e:
            self.dirty = True
            self.log("error", text=repr(e)[:200])
        hidden = any(self.now < o["visible"] for o in self.orders[-12:])
        late = any(max(x[0], x[1]) > self.now for x in self.lagging)
        true = self.last_shown and self.reading_is_new()
        # `trouble`: not clean for another reason than that the account does not show a fill of the last seconds yet
        slow = any(max(x[0], x[1]) > self.now and max(x[0], x[1]) - x[5] > 5 for x in self.lagging)
        # `other`: trouble that is more than an order refused with a clear no (O2 says what follows then)
        other = self.dirty or self.tainted or hidden or slow or self.now < self.blocked
        self.log("loop", trouble=other or self.refused, other=other,
                 clean=not (self.dirty or self.refused or hidden or late or not true or self.now < self.blocked),
                 session="regular" if self.open_ <= self.now < self.close else "pre" if self.now < self.open_ else "after")

    def reading_is_new(self):
        """The last account reading came after the last thing that changed the account."""
        for e in reversed(self.logs):
            if e["k"] == "account" and e["ok"]:
                return not e["wrong"]
            if e["k"] in ("fill", "vanish", "split"):
                return False
        return True

    def wrote(self, k):
        """The trader has just added lines to the trade file or the journal: into the log at this moment, only to be judged."""
        name, new = T.kept.get(k), T.files.new(k)
        if name:
            for line in new.splitlines():
                try:
                    x = json.loads(line)
                except ValueError:
                    continue
                if name == "trade":
                    if x.get("status", "closed") == "closed" and "qty" in x:
                        self.log("trade", sym=x.get("symbol") or x.get("ticker") or x.get("sym") or str(x.get("id", "")).split("-")[0],
                                 qty=x["qty"], entry=x.get("entry"), exit=x.get("exit") or None, why=x.get("why") or x.get("exit_reason"))
                else:
                    self.log("event", name=x.get("event"), sym=x.get("ticker"), text=json.dumps(
                        {k: v for k, v in x.items() if k not in ("ts", "event", "ticker", "effect", "note")}, default=str)[:300])
                    if x.get("event") in ("setup_error", "order_check_error", "error"):
                        self.log("note", text=f"{x.get('event')}: {x.get('error') or x.get('detail')}")

    def positions_saved(self):
        """The trader has just swapped in its state file: the positions in it, if they changed."""
        try:
            ps = json.loads(self.state_on_disk())["positions"]
        except (ValueError, KeyError):
            return
        book = {s: {"setup": p.get("ekind"), "qty": float(p.get("qty") or 0), "entry": p.get("entry")}
                for s, p in sorted(ps.items()) if p.get("filled", True)}
        if book != self.book:
            self.book = book
            self.log("book", picks=book)

    def begin(self):
        """The trader starts; not possible (Robinhood down): again after a minute, as the user would."""
        self.log("start")
        self.running = self.in_trader = True
        if not self.start():
            self.log("killed")
            self.running, self.restart_at = False, self.now + 60
        self.last_active = self.now
        self.in_trader = False

    def die(self):
        if self.asked is not None:
            self.log("answer", id=self.asked["id"], what="killed")
            self.asked = None
        self.in_trader = False
        self.log("killed")
        self.running, self.kill_soon, self.t = False, False, None
        self.kill_at = self.kill_touch = None
        e = self.killed_by or {"kind": "kill", "down": 30}
        self.hit(e)
        if e["kind"] == "state_file":
            self.spoil(e)
        self.restart_at = self.now + e["down"]

    def spoil(self, e):
        self.state_text = None
        for w, f in (("state", T.LM.STATE_FILE), ("copy", T.LM.STATE_FILE.with_name("learn_state.copy.json"))):
            if e["what"] in (w, "both") and f.exists():
                if e["how"] == "gone":
                    f.unlink()
                else:
                    raw = f.read_bytes()
                    f.write_bytes(raw[:int(len(raw) * e["part"])])
                self.log("file", what=w, how=e["how"])

    restart_at = 0.0

    def step(self):
        """How long until the next loop."""
        c, t = self.close, self.now
        if t - self.last_active < 300 or self.kill_soon:
            return 5.0
        if c - 720 <= t < c + 360:                     # 15:48 to 16:06
            return 5.0
        for o in self.orders[-12:]:
            if o["state"] in OPEN_STATES and t - o["at"] < 1500:
                return 5.0
        nxt = t + self.rng.randint(300, 1200)
        for edge in (c - 720, self.day7 + 3900, self.open_ + 5):
            if t < edge < nxt:
                nxt = edge
        if self.queue and t < self.queue[0][0] < nxt:
            nxt = self.queue[0][0] + 1
        return max(5.0, nxt - t)

    def play(self):
        global CURRENT
        CURRENT = self
        self.clear_home()
        out = sys.stdout
        try:
            sys.stdout = _Screen(self)
            for e in self.st["events"]:
                k = e["kind"]
                if k in ("user", "vanish", "split", "kill", "state_file"):
                    self.at(e["t"], self.do_event, e)
                elif k in ("wrong_account", "list_wrong"):
                    self.once.append(dict(e, left=e.get("times", 1)))
                elif k in ("cancel_down", "cancel_slow") and "n" in e:
                    self.cancels.append(e)
                elif k != "order":
                    self.windows.append(e)
            self.restart_at = self.now
            for i, d in enumerate(self.st["days"]):
                self.day7 = day_times(d["date"], d["early"])[2]
                self.open_, self.close = day_times(d["date"], d["early"])[:2]
                self.go_to(self.day7 - 3600)
                self.begin_day(i)
                end = self.close + 4 * 3600 - 60
                self.go_to(self.day7 + 60)
                while self.now < min(end, self.st.get("until", end)):
                    try:
                        if not self.running:
                            if self.restart_at >= end:
                                break
                            self.go_to(max(self.now, self.restart_at))
                            self.begin()
                            continue
                        self.in_trader = True
                        self.loop()
                        s = self.step()
                        self.sleep(min(5.0, s))
                        self.in_trader = False
                        if s > 5:                      # quiet hours: loops in which nothing happens are left out
                            self.go_to(self.now + s - 5)
                    except Killed:
                        self.die()
                self.in_trader = False
                if self.now >= self.st.get("until", 1e18):     # a shortened story ends after its breach
                    break
                self.go_to(end)
        finally:
            sys.stdout = out
            CURRENT = None
        return self.logs, self.hits

    def clear_home(self):
        home = T.home.resolve()
        if not home.name.startswith("stories_home_"):
            raise SystemExit("refused: not a temporary home")
        T.files.forget()
        for f in home.iterdir():
            shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink()


def play(story):
    return World(story).play()
