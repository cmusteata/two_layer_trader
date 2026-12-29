"""Random stories: made-up trading days with trouble, which the real trader code plays against a pretend Robinhood (stories_world.py).
Nothing real is reached. Used by compare.py, which gate.py runs. The judge and the commands of 2026-12-24 are not here.
A story is made only from its number and GEN. GEN 2: about every third story has values close to a limit of the rules (close_to_limits).
"""
import datetime as dt
import hashlib
import json
import math
import multiprocessing
import multiprocessing.connection
import os
import random
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

GEN = 2                                    # raise it when a number would give another story
MOST_PROCS = 7
NY = ZoneInfo("America/New_York")
now_real = time.time
# NYSE calendar (public): holidays and 13:00 closes from 2026-10 to 2027-03
HOLIDAYS = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26"}
EARLY = {"2026-11-27", "2026-12-24"}


# ---------------------------------------------------------------------------------------------------------------- a story
def trading_days(first, n):
    out, d = [], first
    while len(out) < n:
        if d.weekday() < 5 and d.isoformat() not in HOLIDAYS:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def apart(rng, lo, hi, levels):
    """A change of SPY (percent) that is clearly on one side of every level."""
    for _ in range(200):
        x = rng.uniform(lo, hi)
        if all(abs(x - v) >= 0.2 for v in levels):
            return round(x, 3)
    return round((lo + hi) / 2, 3)


def make(n):
    """The story with this number: the one of GEN 1, in about every third with values close to a limit."""
    story, r = basic(n), random.Random(f"near-{GEN}-{n}")
    return close_to_limits(story, r) if r.random() < 1 / 3 else story


def basic(n):
    r = random.Random(f"story-1-{n}")                  # the stories of GEN 1 stay as they are
    count = r.choice([1, 1, 2, 2, 3, 3, 4, 5, 6, 6, 7, 8, 11, 12])
    dates = trading_days(dt.date(2026, 10, 1) + dt.timedelta(days=r.randrange(115)), count)
    stocks = []
    for i in range(r.randint(20, 40)):
        wide = r.random() < 0.1
        stocks.append({"sym": f"S{i + 1:02d}", "px": round(math.exp(r.uniform(math.log(2), math.log(900))), 2),
                       "beta": None if r.random() < 0.03 else round(r.uniform(0.3, 3.2), 3),
                       "spread": round(r.uniform(0.75, 3) if wide else r.uniform(0.01, 0.45), 3)})
    spy0 = round(r.uniform(400, 700), 2)
    wild = r.choice([0.0, 0.01, 0.01, 0.03, 0.08])     # how often a stock crashes or jumps on a day
    days, level, spy = [], {}, spy0
    for i, date in enumerate(dates):
        early = date in EARLY
        close = 3.5 * 3600 if early else 6.5 * 3600    # seconds after the open
        kind = r.random()
        kind = ("signal" if kind < (0.8 if i == 0 else 0.3) else "rally" if kind > 0.9 else "quiet")
        old = [100 * (p / spy - 1) for p in level.get(i - 5, ())] + [-1.0, 3.0]
        span = {"signal": (-4.0, -1.2), "rally": (3.2, 6.0), "quiet": (-0.8, 2.8)}[kind]
        main = apart(r, *span, old)
        path = [[0, round(main * r.uniform(-0.3, 1.0), 3)], [round(r.uniform(1800, close - 1800)), round(main * r.uniform(0.0, 1.3), 3)],
                [round(close - 700), main]]
        if r.random() < 0.1 and kind != "rally":       # SPY crosses -1% between 15:50 and 15:57
            path.append([round(close - r.uniform(170, 610)), apart(r, *((-0.8, 1.0) if main < -1 else (-3.0, -1.2)), old)])
        elif r.random() < 0.5:
            x = main + r.uniform(-0.1, 0.1)
            if all(abs(x - v) >= 0.15 and (x > v) == (main > v) for v in old):
                path.append([round(close - r.uniform(100, 600)), round(x, 3)])
        moves = {"SPY": path}
        level[i] = {spy * (1 + p / 100) for s, p in path if s >= close - 700}
        for s in stocks:
            b = s["beta"] or 1.0
            day = r.gauss(b * main * 0.8, 2.2)
            m = [[0, round(day * r.uniform(-0.2, 0.9), 3)], [round(r.uniform(600, close - 900)), round(day * r.uniform(0.2, 1.4), 3)],
                 [round(close - 720 + r.uniform(0, 60)), round(day, 3)]]
            if r.random() < 0.25:
                m.append([round(close - r.uniform(0, 640)), round(day + r.gauss(0, 0.4), 3)])
            if r.random() < wild:
                at = r.uniform(0, close - 5) if r.random() < 0.5 else close - r.uniform(5, 700)
                jump = r.uniform(5, 60) * (1 if r.random() < 0.25 else -1)
                m = [x for x in m if x[0] < at] + [[round(at), round(((1 + (day if at > close - 700 else 0) / 100) * (1 + jump / 100) - 1) * 100, 3)]]
            moves[s["sym"]] = [[t, max(-95.0, p)] for t, p in sorted(m)]
        days.append({"date": date, "early": early, "kind": kind, "moves": moves})
        spy *= 1 + path[-1][1] / 100
    server = {"keeps_ref": r.random() < 0.75, "limit": r.random() < 0.25, "day_end": round(r.uniform(0, 60)) if r.random() < 0.5 else 0,
              "lag": [round(r.uniform(0, 2), 1), round(r.uniform(0, 3), 1)] if r.random() < 0.5 else [0, 0], "split_orders": r.random() < 0.5}
    return {"n": n, "gen": GEN, "start": dates[0], "cash": round(math.exp(r.uniform(math.log(300), math.log(60000)))), "spy": spy0,
            "stocks": stocks, "days": days, "events": events(r, days), "server": server}


def close_to_limits(story, r):
    """GEN 2: values shortly before or after a limit of the rules, on both sides. `near` in the story counts what was laid in; whether it matters
    is up to the trader: a stock can only fall to its stop if it was bought, and that is guessed here from E4."""
    near, spread, beta = {}, {}, {}

    def lay(what):
        near[what] = near.get(what, 0) + 1

    def off(lo, hi):
        return r.choice([-1, 1]) * r.uniform(lo, hi)

    for s in story["stocks"]:
        if s["px"] >= 15 and r.random() < 0.3:         # under that a cent is too much of the spread
            s["spread"] = round(0.6 + off(0.0, 0.06), 3)
            lay("spread 0.6%")
        spread[s["sym"]], beta[s["sym"]] = s["spread"], s["beta"]
    cents = lambda px: round(px, 4 if px < 1 else 2)
    spy, last, buys, falls = story["spy"], {s["sym"]: s["px"] for s in story["stocks"]}, {}, {}
    for i, d in enumerate(story["days"]):
        close = 3.5 * 3600 if d["early"] else 6.5 * 3600
        path = d["moves"]["SPY"]
        level = buys.get(i - 5)                        # SPY at the buy, 5 trading days ago (X2)
        if r.random() < 0.6:
            if level and abs(level / spy - 1) < 0.08 and r.random() < 0.9:
                limit, what = 100 * (level / spy - 1), "SPY at its level at the buy"
            elif buys and r.random() < 0.3:
                limit, what = 3.0, "SPY +3%"
            else:
                limit, what = -1.0, "SPY -1%"
            path[2:] = [[path[2][0], round(limit + off(0.005, 0.15), 3)]]
            if r.random() < 0.3:                       # and once more to the same or the other side between 15:50 and 15:57
                path.append([round(close - r.uniform(170, 610)), round(limit + off(0.005, 0.15), 3)])
            lay(what)
        signal = path[2][1] <= -1.0
        if signal and r.random() < 0.25:               # SPY can't be read until about 15:57: the signal is seen shortly before or after it
            start = times(d)[0] + close
            begin, end = start - r.uniform(660, 720), start - 180 + r.uniform(-75, 60)
            story["events"].append({"kind": "quotes_down", "t": round(begin, 1), "d": round(end - begin, 1), "how": r.choice(["broken", "502", "500"])}
                                   if r.random() < 0.5 else {"kind": "kill", "t": round(begin, 1), "touch": 0, "down": round(end - begin)})
            lay("signal at 15:57")
        for sym, at, target in falls.get(i, ()):
            m = d["moves"][sym]
            m.append([at, round(max(-95.0, 100 * (target / last[sym] - 1)), 3)])
            m.sort()
        if signal:
            buys[i] = cents(spy * (1 + path[2][1] / 100))
            now = {sym: [p for t, p in d["moves"][sym] if t <= close - 590][-1] for sym in last}
            losers = sorted(last, key=lambda x: now[x])[:20]
            for sym in sorted((x for x in losers if beta[x] is not None and spread[x] <= 0.6), key=lambda x: -beta[x])[:5]:
                j = i + r.randint(1, 5)
                if j < len(story["days"]) and r.random() < 0.2:
                    until = 3.5 * 3600 if story["days"][j]["early"] else 6.5 * 3600
                    px = last[sym] * (1 + now[sym] / 100)
                    falls.setdefault(j, []).append((sym, round(r.uniform(600, until - 20)), px * (1 + spread[sym] / 200) * (0.8 + off(0.0005, 0.012))))
                    lay("stock at -20%")
        spy = cents(spy * (1 + path[-1][1] / 100))
        for sym in last:
            last[sym] = cents(max(0.02, last[sym] * (1 + d["moves"][sym][-1][1] / 100)))
    story["events"].sort(key=lambda e: (e.get("t", 0), e.get("n", 0)))
    return dict(story, near=near)


def times(day):
    """(the open as a time, seconds until the close)"""
    return dt.datetime.fromisoformat(day["date"] + "T09:30").replace(tzinfo=NY).timestamp(), 3.5 * 3600 if day["early"] else 6.5 * 3600


def events(r, days):
    """The troubles. Each kind has its own frequency in this story: never, now and then, or often."""
    out = []
    times = [(dt.datetime.fromisoformat(d["date"] + "T09:30").replace(tzinfo=NY).timestamp(), 3.5 * 3600 if d["early"] else 6.5 * 3600) for d in days]

    def often(now_and_then, often_):
        x = r.random()
        return 0.0 if x < 0.6 else now_and_then if x < 0.87 else often_

    def when(day):
        """Mostly where something happens: 15:49 to 16:05; else in regular hours, sometimes before or after them."""
        op, close = times[day]
        x = r.random()
        if x < 0.6:
            return round(op + close + r.uniform(-660, 300) if r.random() < 0.4 else op + close + r.uniform(-605, -400), 1)
        return round(op + (r.uniform(0, close) if x < 0.92 else r.uniform(-7200, 0) if x < 0.96 else close + r.uniform(0, 7200)), 1)

    def per_day(rate, f):
        for d in range(len(days)):
            k = r.random()
            while k < rate:
                out.append(f(when(d)))
                k += r.random()

    how = lambda: r.choice(["timeout", "timeout", "broken", "502", "500"])
    # what happens to the n-th order of the story
    family = {
        "no_answer": lambda: r.choice([{"what": "no_answer_arrived", "answer": how()},
                                       {"what": "no_answer_late", "answer": how(), "arrives": round(math.exp(r.uniform(0, math.log(1200))), 1)},
                                       {"what": "no_answer_lost", "answer": how(), "arrives": None}]),
        "refused": lambda: {"what": "refused", "answer": "refused"},
        "refused_ref": lambda: {"what": "refused_ref", "answer": "refused_ref"},
        "rejected": lambda: {"what": "rejected", "reject": True},
        "fills": lambda: r.choice([{"what": "slow", "delay": round(math.exp(r.uniform(1, math.log(900))), 1)},
                                   {"what": "in_parts", "parts": r.randint(2, 5), "gap": round(math.exp(r.uniform(0, math.log(200))), 1)},
                                   {"what": "only_part", "only": round(r.uniform(0.1, 0.9), 2)}, {"what": "no_fill", "never": True}]),
        "names": lambda: r.choice([{"what": "unknown_state", "odd": "pending_review"}, {"what": "rest_name", "rest_name": True}]),
        "list_late": lambda: {"what": "list_late", "hide": round(math.exp(r.uniform(0, math.log(600))), 1)}}
    for k, f in family.items():
        rate = often(0.12, 0.4) if k == "fills" else often(0.06, 0.3)     # what hardly fills is what gets cancelled
        for i in range(1, 41):
            if r.random() < rate:
                out.append({"kind": "order", "n": i, **f()})
    # what happens to the n-th cancel request of the story (cancels are rare: by time alone hardly any would meet trouble)
    for f in (lambda: {"kind": "cancel_down", "how": how(), "times": r.choice([1, 1, 2, 5, 20])},
              lambda: {"kind": "cancel_slow", "times": 1, "later": round(math.exp(r.uniform(0.5, math.log(400))), 1)}):
        rate = often(0.1, 0.4)
        for i in range(1, 21):
            if r.random() < rate:
                out.append({**f(), "n": i})
    for k in ("list_down", "account_down", "quotes_down", "cancel_down", "all_down"):
        per_day(often(0.15, 0.7), lambda t, k=k: {"kind": k, "t": t, "d": round(math.exp(r.uniform(1, math.log(900))), 1), "how": how()})
    per_day(often(0.15, 0.7), lambda t: {"kind": "throttle", "t": t, "d": round(r.uniform(3, 90))})
    per_day(often(0.15, 0.7), lambda t: {"kind": "cancel_slow", "t": t, "d": round(r.uniform(60, 1500)), "later": round(math.exp(r.uniform(0.5, math.log(400))), 1)})
    per_day(often(0.2, 1.0), lambda t: {"kind": "wrong_account", "t": t, "what": r.choice(["lacks", "lacks", "fewer", "empty", "cash", "no_cash"]),
                                        "pick": r.randrange(30), "part": round(r.uniform(0.1, 0.9), 2), "times": r.choice([1, 1, 2])})
    per_day(often(0.2, 0.8), lambda t: {"kind": "account_lags", "t": t, "d": round(r.uniform(30, 900)), "pos": round(r.uniform(0, 60), 1), "cash": round(r.uniform(0, 60), 1)})
    per_day(often(0.15, 0.7), lambda t: {"kind": "list_wrong", "t": t, "what": r.choice(["lacks", "older"]), "pick": r.randrange(3), "times": 1})
    down = lambda: round(math.exp(r.uniform(1, math.log(900)))) if r.random() < 0.7 else round(math.exp(r.uniform(math.log(900), math.log(3 * 86400))))
    per_day(often(0.2, 1.0), lambda t: {"kind": "kill", "t": t, "touch": r.choice([0, r.randint(1, 60)]), "down": down()})
    per_day(often(0.06, 0.25), lambda t: {"kind": "state_file", "t": t, "what": r.choice(["state", "state", "copy", "both"]), "how": r.choice(["cut", "gone"]),
                                          "part": round(r.uniform(0, 0.99), 2), "down": down()})
    per_day(often(0.08, 0.3), lambda t: {"kind": "vanish", "t": t, "pick": r.randrange(30), "part": r.choice([1, 1, 0.5, 0.2])})
    rate = often(0.1, 0.4)
    for d in range(1, len(days)):
        if r.random() < rate:
            out.append({"kind": "split", "t": times[d][0] - 9 * 3600, "pick": r.randrange(30), "factor": r.choice([2, 3, 1.5, 1.25, 0.1])})
    for cmd, now_, much in (("pause", 0.12, 0.5), ("close", 0.08, 0.3)):
        rate = often(now_, much)

        def user(t, cmd=cmd):
            if cmd == "pause" and r.random() < 0.8:    # and `resume` seconds, minutes or hours later, sometimes twice
                for _ in range(r.choice([1, 1, 2])):
                    out.append({"kind": "user", "t": round(t + math.exp(r.uniform(0.5, math.log(90000))), 1), "cmd": "resume"})
            return {"kind": "user", "t": t, "cmd": cmd}
        per_day(rate, user)
    per_day(often(0.05, 0.2), lambda t: {"kind": "user", "t": t, "cmd": "resume"})
    return sorted(out, key=lambda e: (e.get("t", 0), e.get("n", 0)))


# ---------------------------------------------------------------------------------------------------------------- code and workers
def unpack(code, base):
    """`git archive` of the trader folder into a new folder below `base`. A path is refused."""
    if not code or code.startswith("-") or Path(code).is_absolute() or code[0] in "./\\" or "\\" in code or ":" in code or (
            Path(code).exists() or (REPO / code).exists()):
        raise SystemExit(f"refused: --code {code!r} must be a git tag, branch or commit, or `index`; a folder is not accepted")
    git = lambda *a, **k: subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, **k)
    p = git("write-tree") if code == "index" else git("rev-parse", "--verify", "--quiet", code + "^{commit}")
    tree = p.stdout.decode().strip()
    if p.returncode or not tree:
        raise SystemExit(f"refused: git does not know {code!r}")
    folder = base / f"stories_code_{tree[:12]}"
    folder.mkdir()
    tar = base / "code.tar"
    if git("archive", "--format=tar", "-o", str(tar), tree, "trader").returncode:
        raise SystemExit(f"git archive of {code} failed")
    with tarfile.open(tar) as f:
        f.extractall(folder, filter="data")
    tar.unlink()
    return folder


def _stand_back():
    """Lowest priority: the live trader may run on the same computer and goes first."""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x40)


def _begin(folder, base):
    _stand_back()
    import stories_world as W
    make_home = tempfile.mkdtemp
    tempfile.mkdtemp = lambda prefix="x", **k: make_home(prefix=prefix, dir=base) if prefix == "stories_home_" else make_home(prefix=prefix, **k)
    W.block_network()
    W.open_code(folder)
    tempfile.mkdtemp = make_home


def _short_hash(log):
    return hashlib.sha256(json.dumps(log, sort_keys=True).encode()).hexdigest()


def _serve(pipe, begin, play, folder, base):
    begin(folder, base)
    while (n := pipe.recv()) is not None:
        pipe.send(play(n))


class Pool:
    """The unpacked code and the worker processes; everything temporary is removed at the end. Each worker has its own pipe, so when one dies it is
    known at once in which story, and a new one takes its place. The process itself is watched too: if it dies while starting, before it has
    fetched its end of the pipe, that end stays open here and the pipe alone would never say so."""

    def __init__(self, code, procs, begin, play, longest):
        self.base, self.free, self.busy, self.longest = Path(tempfile.mkdtemp(prefix="stories_run_")), [], {}, longest
        try:
            folder = unpack(code, self.base)
            os.environ.update(PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1")
            self.how, self.procs = (begin, play, str(folder), str(self.base)), max(1, min(MOST_PROCS, procs))
        except BaseException:
            shutil.rmtree(self.base, ignore_errors=True)
            raise

    def _worker(self):
        context = multiprocessing.get_context("spawn")
        ours, its = context.Pipe()
        p = context.Process(target=_serve, args=(its, *self.how), daemon=True)
        p.start()
        its.close()                                    # else its end would not close when it dies
        return p, ours

    def run(self, nums):
        """(number, result, None) or (number, None, why its worker died), in any order; None when nothing happened for 5 seconds."""
        todo = list(reversed(nums))
        while todo or self.busy:
            while todo and len(self.busy) < self.procs:
                p, pipe = self.free.pop() if self.free else self._worker()
                n = todo.pop()
                self.busy[pipe] = p, n, now_real()
                try:
                    pipe.send(n)
                except OSError:                        # it died meanwhile: seen below
                    pass
            ready = multiprocessing.connection.wait([*self.busy, *(p.sentinel for p, _, _ in self.busy.values())], timeout=5)
            for pipe in [x for x, (p, _, _) in self.busy.items() if x in ready or p.sentinel in ready]:
                p, n, _ = self.busy.pop(pipe)
                try:
                    if not pipe.poll():                # dead without an answer
                        raise EOFError
                    r = pipe.recv()
                except (EOFError, OSError):
                    p.join(10)
                    pipe.close()
                    yield n, None, f"the worker process died (exit code {p.exitcode})"
                    continue
                self.free.append((p, pipe))
                yield n, r, None
            for p, _, since in self.busy.values():
                if now_real() - since > self.longest:  # it does not even react to being broken off
                    p.kill()
            if not ready:
                yield None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        for p in [p for p, _ in self.free] + [p for p, _, _ in self.busy.values()]:
            p.kill()
            p.join(10)
        shutil.rmtree(self.base, ignore_errors=True)


def default_procs():
    return max(1, min(MOST_PROCS, (os.cpu_count() or 2) - 1))


# ---------------------------------------------------------------------------------------------------------------- plain words
def words(log, story=None, everything=False):
    """The log as lines to read. Without `everything`: no prices of stocks that don't matter, no loops, no right readings."""
    orders = {e["id"]: e for e in log if e["k"] == "send"}
    mine, out, px, spy = {e["sym"] for e in orders.values()}, [], {}, None
    held = {}
    last_list = None
    for e in log:
        k, at = e["k"], dt.datetime.fromtimestamp(e["t"], NY).strftime("%m-%d %H:%M:%S")
        text = None
        o = orders.get(e.get("id"))
        if k == "day":
            text = f"--- {e['date']}"
        elif k == "px":
            s = e["sym"]
            chg = 100 * (e["px"] / e["prev"] - 1) if e["prev"] else 0
            if s == "SPY":
                text = f"SPY {e['px']} ({chg:+.2f}%)"
            elif held.get(s, 0) > 0 and (s not in px or abs(e["px"] / px[s] - 1) > 0.04) or everything:
                text = f"{s} {e['px']} ({chg:+.1f}% today)"
            if held.get(s, 0) > 0 or s not in px:
                px[s] = e["px"]
        elif k == "send":
            text = (f"{'BUY' if e['side'] == 'buy' else 'SELL'} {e['qty']:g} {e['sym']} limit {e['limit']} goes out ({e['id']}); bid {e['bid']}, ask {e['ask']}, "
                    f"{e['held']:g} in the account" + ("" if e["ref"] else ", without ref_id") + ("" if e["saved"] or e["side"] == "sell" else ", NOT SAVED"))
        elif k == "answer" and e["what"] != "ok":
            text = f"  {o['sym']} {e['id']}: " + {"none": "no answer (timeout or error)", "refused": "refused", "refused_ref": "refused, the reason names the ref_id",
                                                 "throttled": "rate limit", "killed": "trader killed before the answer"}[e["what"]]
        elif k == "arrive":
            late = e["t"] - o["t"]
            text = f"  {o['sym']} {e['id']}: arrives at Robinhood {late:.0f} s after sending" if late > 5 else None
        elif k == "fill":
            held[o["sym"]] = held.get(o["sym"], 0) + (e["qty"] if o["side"] == "buy" else -e["qty"])
            text = f"  {o['side']} {o['sym']} {e['id']}: {e['qty']:g} filled at {e['px']}"
        elif k == "end" and e["state"] != "filled":
            text = f"  {o['side']} {o['sym']} {e['id']}: {e['state']}, {e['filled']:g} filled"
        elif k == "cancel":
            text = f"  cancel of {o['side'] if o else ''} {o['sym'] if o else ''} {e['id']}: {'taken' if e['taken'] else 'FAILS'}"
        elif k == "orders":
            show = " ".join(f"{i}={s}/{q:g}" for i, (s, q) in e["shown"].items()) if e["ok"] else "NOT READABLE"
            if show != last_list or everything:
                text = "  order list" + (f" ({e['sym']})" if e["sym"] else "") + ": " + (show or "empty")
            last_list = show
        elif k == "account" and (not e["ok"] or e["wrong"] or everything):
            text = "  account: NOT READABLE" if not e["ok"] else f"  account{' (WRONG)' if e['wrong'] else ''}: {e['shown']}, cash {e['cash']}"
        elif k == "user":
            text = f"USER: {e['cmd']}"
        elif k in ("start", "killed"):
            text = {"start": "TRADER STARTS", "killed": "TRADER KILLED"}[k]
        elif k == "file":
            text = f"state file ({e['what']}) {e['how']}"
        elif k == "vanish":
            text = f"{e['qty']:g} {e['sym']} vanish from the account"
        elif k == "split":
            text = f"split {e['factor']:g} for 1 in {e['sym']}: {e['qty']:g} shares, {e['cash']:g} paid out" if held.get(e["sym"]) or everything else None
        elif k == "told":
            text = f"  screen: {e['text'][:230]}"
        elif k == "trade":
            text = f"  trade record: {e['qty']:g} {e['sym']} in {e['entry']} out {e['exit']} ({str(e['why'])[:60]})"
        elif k == "book" and everything:
            text = "  trader's list: " + ", ".join(f"{s} {p['qty']:g} {p['setup']}" for s, p in e["picks"].items())
        elif k in ("error", "note"):
            text = f"  the trader's loop: {e['text'][:160]}"
        elif k in ("loop", "event") and everything:
            text = f"  loop {'clean' if e['clean'] else 'not clean'}" if k == "loop" else f"  journal: {e['name']} {e['sym'] or ''} {e.get('text', '')}"
        if text:
            if out and out[-1][15:] == text and k == "account":
                continue
            out.append(f"{at} {text}")
    return out


# ---------------------------------------------------------------------------------------------------------------- numbers and folders
def numbers(text):
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += range(int(a), int(b or a) + 1)
    return out


def out_folder(text, code):
    p = Path(text) if text else REPO.parent / "reports" / f"stories-{code.replace('/', '-')}"
    p = p.resolve()
    if p == REPO or REPO in p.parents or "two_layer_trader" in p.parts:
        raise SystemExit("refused: results never go into the repo or the live folder")
    return p
