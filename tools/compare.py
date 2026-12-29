"""compare.py: two versions of the trader play the same made-up stories (stories.py, stories_world.py); what they do is laid side by side.
It says what is different, never what is right. gate.py runs it when trader/ changes and decides what a difference means. Nothing real is reached: no
network, no settings file, made-up account.

    python tools/compare.py run --old r171 --new r173 --stories 1-300 --name NAME
    python tools/compare.py run --old r173 --new-patch FILE --stories 1-300 --name NAME      only to test this tool: a patch on top of --old, only trader/

--old and --new are a git tag, a commit or `index` (what is staged), never a folder.
Compared per story, in this order: orders sent, fills, trades with their reason, positions at the end (shares, and the
average cost in the trader's list), what the user is told (the lines
with ***), errors. The first of these that differs gives the group; stories in which nothing but the time is different (the same entries in the
same sequence on the same days) are the last group, "only the time". A story that breaks off is a difference, also if both break off; one whose
worker process dies breaks off too, and the run goes on with a new worker.
Everything else in the log (cancels, readings, the journal) is no difference; the summary says in how many stories it differs.
Results: ../reports/<name>/gen<n>_<stories>/<old>-<new>/summary.txt and .json. <name> is a new folder, or one with results of the same two versions and
story maker; with anything else in it, it is refused. What a version did is kept in ../reports/stories-saved/ for all names, under its commit, the
content of its trader/ and the version of the story maker, and used again; 20 stories are played again each time, all of them if both
versions have the same trader/. The exit code is 3 if one of these gave another log. It does not run on trading days from 15:30 to 16:05 (13:00 close: 12:30 to 13:05).
"""
import _thread
import argparse
import datetime as dt
import hashlib
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stories                             # noqa: E402

REPORTS = stories.REPO.parent / "reports"
SAVED = REPORTS / "stories-saved"
REPEAT = 20                                # this many stories of each version are played again in every run
LONGEST = 300                              # real seconds for one story (usual: 2 to 6); then it is broken off
STOP_BEFORE = dt.timedelta(minutes=2)
SAME_MOMENT = 60                           # seconds: the same order this far apart or more is one at another time, whatever its limit is
# NYSE calendar (public) for the real clock; stories.py has the one for the stories. After KNOWN_UNTIL every weekday counts, with both times
CLOSED = {"2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06",
          "2027-11-25", "2027-12-24"}
EARLY = {"2026-11-27", "2026-12-24", "2027-11-26"}
KNOWN_UNTIL = "2027-12-31"
COMPARED = ("send", "fill", "trade", "told", "error", "note")
SHOWN = COMPARED + ("day", "start", "killed", "user", "file", "vanish", "split", "end", "cancel", "answer")     # kept for the plain words
ONLY_TIME = "only the time"
KINDS = ("order", "fill", "trade", "position at the end", "message", "error")


# ---------------------------------------------------------------------------------------------------------------- the clock
def busy(at):
    """The live trader buys and sells near the close: no stories then."""
    day, hm = at.date().isoformat(), at.strftime("%H:%M")
    if at.weekday() > 4 or day in CLOSED:
        return False
    late, early = "15:30" <= hm < "16:05", "12:30" <= hm < "13:05"
    return late or early if day > KNOWN_UNTIL else early if day in EARLY else late


def must_stop():
    now = dt.datetime.fromtimestamp(stories.now_real(), stories.NY)
    return busy(now) or busy(now + STOP_BEFORE)


# ---------------------------------------------------------------------------------------------------------------- in a worker
_WRONG = None


def _begin(folder, base):
    """A version that can't be loaded must not end the worker: each of its stories breaks off with the reason."""
    global _WRONG
    try:
        stories._begin(folder, base)
    except BaseException as e:
        _WRONG = f"this version does not load: {_reason(e)}"


def _reason(e):
    return re.sub(r"[A-Za-z]:[\\/]\S+", "<path>", f"{type(e).__name__}: {e}")[:200]


def _nothing(n, why):
    return {"n": n, "log": [], "hits": {}, "account": {}, "book": {}, "rest": {}, "hash": "", "broke": why}


def _play(n):
    """One story. Returns what is compared and shown, and a fingerprint of the whole log."""
    if _WRONG:
        return _nothing(n, _WRONG)
    import stories_world
    broke, late, w = None, False, None
    alarm = threading.Timer(LONGEST, _thread.interrupt_main)
    alarm.daemon = True
    alarm.start()
    try:
        w = stories_world.World(stories.make(n))
        w.play()
    except KeyboardInterrupt:
        broke, late = f"no end after {LONGEST} seconds", True
    except BaseException as e:
        broke = _reason(e)
    finally:
        alarm.cancel()
    log = w.logs if w else []
    rest = {}
    for e in log:
        if e["k"] not in COMPARED:
            rest.setdefault(e["k"], []).append(e)
    return {"n": n, "log": [e for e in log if e["k"] in SHOWN], "hits": w.hits if w else {}, "account": {s: q for s, q in sorted(w.pos.items()) if q > 1e-9} if w else {},
            "book": (w.book or {}) if w else {}, "rest": {k: stories._short_hash(v)[:12] for k, v in rest.items()}, "hash": stories._short_hash(log),
            "broke": broke, **({"late": True} if late else {})}


# ---------------------------------------------------------------------------------------------------------------- a version and its saved results
def git(*a, index=None):
    r = subprocess.run(["git", "-C", str(stories.REPO), *a], capture_output=True, env={**os.environ, **({"GIT_INDEX_FILE": str(index)} if index else {})})
    if r.returncode:
        raise SystemExit(f"refused: git {a[0]}: {r.stderr.decode('utf-8', 'replace').strip()[:500]}")
    return r.stdout.decode().strip()


def maker():
    """The version of the story maker: everything that decides what a story is and what is kept of it."""
    h = hashlib.sha256()
    for f in ("stories.py", "stories_world.py"):
        h.update((stories.HERE / f).read_bytes().replace(b"\r\n", b"\n"))
    h.update((inspect.getsource(_play) + repr((COMPARED, SHOWN))).encode())
    return f"gen{stories.GEN}-{h.hexdigest()[:12]}"


class Version:
    """A git ref, or a patch on top of one. `trader`: the content of its trader/ folder; two versions with the same one are the same."""

    def __init__(self, ref, tmp, patch=None):
        with tempfile.TemporaryDirectory(prefix="stories_check_") as t:            # unpack() refuses a folder
            self.commit = stories.unpack(ref, Path(t)).name.rsplit("_", 1)[1]
        self.ref, self.name, self.index = ref, ref, None
        if patch:
            patch = Path(patch).resolve()
            self.index = tmp / "index"
            git("read-tree", self.commit, index=self.index)
            git("apply", "--cached", "--include=trader/*", str(patch), index=self.index)
            tree = git("write-tree", index=self.index)
            self.ref, self.name = "index", f"{ref}+{patch.stem}"
            if git("rev-parse", tree + ":trader") == git("rev-parse", self.commit + ":trader"):
                raise SystemExit(f"refused: {patch.name} changes nothing in trader/")
            self.trader = git("rev-parse", tree + ":trader")
        else:
            self.trader = git("rev-parse", self.commit + ":trader")
        self.name = re.sub(r"[^\w.+-]", "_", self.name)
        self.results, self.again, self.used = {}, {}, 0

    def pool(self):
        """stories.Pool unpacks the ref; for a patch `index` is the temporary one."""
        old = os.environ.get("GIT_INDEX_FILE")
        try:
            if self.index:
                os.environ["GIT_INDEX_FILE"] = str(self.index)
            return stories.Pool(self.ref, stories.default_procs(), _begin, _play, LONGEST + 60)
        finally:
            if self.index:
                os.environ.pop("GIT_INDEX_FILE")
                if old:
                    os.environ["GIT_INDEX_FILE"] = old

    def play(self, nums, saved, whole_again=False):
        """Plays what is not saved yet, saves each story at once, then plays REPEAT stories (or all) again."""
        saved.mkdir(parents=True, exist_ok=True)
        f = next(iter(sorted(saved.glob(f"*-{self.trader[:12]}.jsonl"))), None)
        if f is None:
            f = saved / f"{self.name}-{self.commit}-{self.trader[:12]}.jsonl"
            f.write_text(json.dumps({"version": self.name, "commit": self.commit, "trader": self.trader, "maker": saved.name}) + "\n", encoding="utf-8")
        self.file = f.name
        for line in f.read_text(encoding="utf-8").split("\n")[1:]:
            try:
                r = json.loads(line)
            except ValueError:                         # broken off while it was written
                continue
            self.results[r["n"]] = r
        self.results = {n: self.results[n] for n in nums if n in self.results}
        self.used = len(self.results)
        todo = [n for n in nums if n not in self.results]
        twice = nums if whole_again else nums[::max(1, len(nums) // REPEAT)][:REPEAT]
        print(f"{self.name} ({self.commit}): {self.used} stories saved, {len(todo)} to play, {len(twice)} to play again", flush=True)
        with self.pool() as p, open(f, "a", encoding="utf-8") as out:
            out.write("\n")
            for r in _work(p, todo, f"{self.name}: "):
                self.results[r["n"]] = r
                if not r.get("late"):
                    out.write(json.dumps(r) + "\n")
                    out.flush()
            for r in _work(p, twice, f"{self.name}, again: "):
                self.again[r["n"]] = r
        same = lambda a, b: all(a[k] == b[k] for k in ("hash", "broke", "account", "book"))
        return [n for n in twice if not same(self.again[n], self.results[n])]


def _work(pool, nums, text):
    """The stories in any order; ends the run before the last half hour of a trading day."""
    done, t0 = 0, stories.now_real()
    for got in pool.run(nums):
        if must_stop():
            raise SystemExit(f"stopped: the last half hour of the trading day begins. {done} of {len(nums)} stories of this part are done; "
                             "what is saved stays, the same command goes on from there")
        if got is None:
            continue
        n, r, died = got
        done += 1
        if done % 100 == 0:
            print(f"  {text}{done} of {len(nums)}, {stories.now_real() - t0:.0f} s", flush=True)
        yield {**_nothing(n, died), "late": True} if died else r


# ---------------------------------------------------------------------------------------------------------------- what is different
def entries(r):
    """{kind: list} of one story, only what is compared. t first; `key` says what it is about, `num` its numbers."""
    orders = {e["id"]: e for e in r["log"] if e["k"] == "send"}
    out = {k: [] for k in KINDS}
    for e in r["log"]:
        k, x = e["k"], None
        if k == "send":
            x = "order", (e["side"], e["sym"]), {"shares": e["qty"], "limit": e["limit"]}, ""
        elif k == "fill":
            o = orders[e["id"]]
            x = "fill", (o["side"], o["sym"]), {"shares": e["qty"], "price": e["px"]}, ""
        elif k == "trade":
            x = "trade", ("trade", e["sym"]), {"shares": e["qty"], "in": e["entry"], "out": e["exit"]}, str(e["why"])
        elif k in ("told", "error", "note"):
            x = "message" if k == "told" else "error", (e["text"],), {}, ""
        if x:
            out[x[0]].append({"t": e["t"], "key": x[1], "num": x[2], "why": x[3]})
    out[KINDS[3]] = [{"t": 0, "key": ("in the account", s), "num": {"shares": q}, "why": ""} for s, q in sorted(r["account"].items())] + \
                    [{"t": 0, "key": ("in the trader's list", s), "num": {"shares": p["qty"], "average cost": p.get("entry")}, "why": ""} for s, p in sorted(r["book"].items())]
    return out


def day(t):
    return dt.datetime.fromtimestamp(t, stories.NY).date()


def shape(text):
    """A text without its stock, order and numbers, to count the same ones."""
    return re.sub(r"[-+]?\d[\d,.:]*", "#", re.sub(r"\bS\d\d\b", "STOCK", text))[:150]


def say(kind, e):
    if e is None:
        return "nothing"
    at = f"{dt.datetime.fromtimestamp(e['t'], stories.NY):%m-%d %H:%M:%S.%f}"[:-4] + " " if e["t"] else ""
    if kind in ("message", "error"):
        return at + e["key"][0][:300]
    word = {"buy": "BUY", "sell": "SELL"}.get(e["key"][0], e["key"][0])
    return f"{at}{word} {e['key'][1]}: " + ", ".join(f"{k} {v}" for k, v in e["num"].items()) + (f" ({e['why']})" if e["why"] else "")


def first(kind, old, new):
    """(what, detail, old entry, new entry) of the first difference of this kind; None: the same."""
    i = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    a, b = old[i] if i < len(old) else None, new[i] if i < len(new) else None
    if a is None and b is None:
        return None
    about = lambda e: shape(e["key"][0]) if kind in ("message", "error") else {"buy": "a buy", "sell": "a sale"}.get(e["key"][0], e["key"][0])
    if a and b and a["key"] == b["key"] and abs(a["t"] - b["t"]) >= SAME_MOMENT:       # its price is another one then too: the time comes first
        return "other time", about(a) + (", another day" if day(a["t"]) != day(b["t"]) else ""), a, b
    if a and b and a["key"] == b["key"]:
        num = [k for k in a["num"] if a["num"][k] != b["num"].get(k)]
        if num:
            return "other number", f"{about(a)}, {' and '.join(num)}", a, b
        if a["why"] != b["why"]:
            return "other reason", f"{shape(a['why'])} -> {shape(b['why'])}", a, b
        return "other time", about(a), a, b
    later = lambda e, rest: any(x["key"] == e["key"] and day(x["t"]) == day(e["t"]) for x in rest)
    a_later, b_later = a and later(a, new[i:]), b and later(b, old[i:])
    comes = lambda e, rest: about(e) + (", there on another day" if any(x["key"] == e["key"] for x in rest) else "")
    if a_later and b_later:
        return "other time", f"{about(a)}, another sequence", a, b
    if b is None or b_later:
        return "missing", comes(a, new[i:]), a, None
    if a is None or a_later:
        return "more", comes(b, old[i:]), None, b
    if kind in ("message", "error"):
        return "other text", f"{about(a)} -> {about(b)}", a, b
    if a["key"][0] == b["key"][0] and day(a["t"]) == day(b["t"]):
        return "other stock", about(a), a, b
    return ("missing", comes(a, new[i:]), a, None) if a["t"] <= b["t"] else ("more", comes(b, old[i:]), None, b)


def compare(old, new):
    """None, or the difference of one story."""
    a, b = entries(old), entries(new)
    found = {k: x for k in KINDS if (x := first(k, a[k], b[k]))}
    if old["broke"] or new["broke"]:
        who = "both" if old["broke"] and new["broke"] else "only old" if old["broke"] else "only new"
        return {"group": f"story breaks off ({who})", "detail": shape(new["broke"] or old["broke"]), "old": old["broke"] or "plays to the end",
                "new": new["broke"] or "plays to the end", "kinds": list(found)}
    if not found:
        return None
    kind, (what, detail, x, y) = next(iter(found.items()))
    timeless = lambda es: [(day(e["t"]), e["key"], e["num"], e["why"]) for e in es]
    if all(timeless(a[k]) == timeless(b[k]) for k in KINDS):
        most = max(abs(e["t"] - f["t"]) for k in KINDS for e, f in zip(a[k], b[k]))
        size = "up to 1 second" if most <= 1 else "up to 1 minute" if most <= 60 else "more than 1 minute"
        return {"group": ONLY_TIME, "detail": size, "old": say(kind, x), "new": say(kind, y), "kinds": list(found)}
    return {"group": f"{kind}: {what}" if what.startswith("other") else f"{kind} {what}", "detail": detail, "old": say(kind, x), "new": say(kind, y), "kinds": list(found)}


def side_by_side(old, new, wide=100, before=3, after=9):
    """Both stories in plain words, from just before the first line that differs."""
    a, b = (stories.words([e for e in r["log"] if e["k"] != "answer" or e["what"] != "ok"]) for r in (old, new))
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    if a == b:
        return ["(no line differs: the difference is under a second, or only in the trader's list)"]
    cut = lambda x, k: x[k][:wide] if k < len(x) else ""
    return [f"{cut(a, k):{wide}} {'|' if cut(a, k) == cut(b, k) else '#'} {cut(b, k)}".rstrip() for k in range(max(0, i - before), i + after) if k < max(len(a), len(b))]


# ---------------------------------------------------------------------------------------------------------------- run
def other_results(base, made_by, old, new):
    """Refuses a folder that holds anything but results of these two versions and this story maker."""
    for f in base.iterdir() if base.exists() else ():
        found = [json.loads(x.read_text(encoding="utf-8")) for x in f.glob("*/summary.json")] if f.is_dir() and re.match(r"gen\d+_", f.name) else []
        if not found or any((s["maker"], s.get("trader")) != (made_by, [old.trader, new.trader]) for s in found):
            raise SystemExit(f"refused: {base} already has something else in it: {f.name}. Take another --name")


def run(a):
    if must_stop():
        raise SystemExit("refused: on trading days not from 15:30 to 16:05 (13:00 close: 12:30 to 13:05), nor just before")
    t0, nums = stories.now_real(), sorted(set(stories.numbers(a.stories)))
    stories._stand_back()
    base = stories.out_folder(str(REPORTS / a.name), "")
    if REPORTS.resolve() not in base.parents:
        raise SystemExit("refused: --name is the name of a folder in ../reports")
    if base == SAVED or SAVED in base.parents:
        raise SystemExit(f"refused: {SAVED.name} keeps what the versions did, no results")
    with tempfile.TemporaryDirectory(prefix="stories_index_") as tmp:
        old = Version(a.old, Path(tmp))
        new = Version(a.old, Path(tmp), a.new_patch) if a.new_patch else Version(a.new, Path(tmp))
        saved, twin = SAVED / maker(), old.trader == new.trader
        other_results(base, saved.name, old, new)
        odd = {"old": old.play(nums, saved, whole_again=twin)}
        if twin:                                       # the same code: the second playing is the other side
            new.results, new.file, new.used = old.again, old.file, 0
        else:
            odd["new"] = new.play(nums, saved)
    groups, same_rest, also = {}, Counter(), Counter()
    for n in nums:
        x, y = old.results[n], new.results[n]
        d = compare(x, y)
        if d:
            groups.setdefault(d["group"], []).append((len(x["log"]) + len(y["log"]), n, d))
            also.update(d["kinds"])
        else:
            same_rest.update(k for k in {**x["rest"], **y["rest"]} if x["rest"].get(k) != y["rest"].get(k))
    different = sum(map(len, groups.values()))
    laid = [x for n in nums if (x := stories.make(n).get("near"))]
    near = {"stories": len(laid), **{k: sum(k in x for x in laid) for k in sorted({k for x in laid for k in x})}}
    trades = lambda v: sum(any(e["k"] == "fill" for e in v.results[n]["log"]) for n in nums)
    closed = lambda v: sum(any(e["k"] == "trade" for e in v.results[n]["log"]) for n in nums)
    hits = lambda v, k: [sum(v.results[n]["hits"].get(k, 0) for n in nums), sum(k in v.results[n]["hits"] for n in nums)]
    s = {"old": [old.name, old.commit, old.file, old.used], "new": [new.name, new.commit, new.file, new.used], "same_code": twin, "trader": [old.trader, new.trader], "maker": saved.name, "stories": len(nums),
         "numbers": a.stories, "with_fills": [trades(old), trades(new)], "with_closed_trades": [closed(old), closed(new)], "orders": [sum(e["k"] == "send" for n in nums for e in v.results[n]["log"]) for v in (old, new)],
         "played_again": len(old.again), "played_again_differently": odd, "same": len(nums) - different, "different": different, "only_time": len(groups.get(ONLY_TIME, ())), "near": near, "seconds": round(stories.now_real() - t0),
         "also_different": dict(also), "same_but_rest_of_log_differs": dict(same_rest),
         "trouble": {k: [hits(old, k), hits(new, k)] for k in sorted({k for v in (old, new) for n in nums for k in v.results[n]["hits"]})},
         "groups": []}
    for name, found in sorted(groups.items(), key=lambda g: (g[0] == ONLY_TIME, -len(g[1]))):
        _, n, d = min(found, key=lambda x: x[:2])
        s["groups"].append({"group": name, "count": len(found), "stories": [x[1] for x in found], "details": Counter(x[2]["detail"] for x in found).most_common(6),
                            "example": {"story": n, "old": d["old"], "new": d["new"], "also": d["kinds"], "words": side_by_side(old.results[n], new.results[n])}})
    out = base / f"gen{stories.GEN}_{re.sub(r'[^0-9,-]', '', a.stories)[:60]}" / f"{old.name}-{new.name}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(s, indent=1), encoding="utf-8")
    text = as_text(s)
    (out / "summary.txt").write_text(text, encoding="utf-8")
    print(text.split("\nTrouble that")[0])
    print("\n".join(f"  {g['count']:4}  {g['group']}" for g in s["groups"]))
    print(f"written: {out / 'summary.txt'}")
    return 3 if any(odd.values()) else 0


def as_text(s):
    side = lambda v: f"{v[0]} (commit {v[1]}; {v[3]} of {s['stories']} stories were saved: {v[2]})"
    o = [f"old: {side(s['old'])}", f"new: {side(s['new'])}" + (" - the same trader/, played a second time" if s["same_code"] else ""),
         f"story maker {s['maker']}, stories {s['numbers']}, {s['seconds']} s",
         "Every story played again gave the same log" + (f" ({s['played_again']} per version)" if not s["same_code"] else f" ({s['played_again']})") if not any(s["played_again_differently"].values())
         else f"NOT RELIABLE: played again, these stories gave another log: {s['played_again_differently']}", "",
         f"{s['stories']} stories; with a filled order: old {s['with_fills'][0]}, new {s['with_fills'][1]}; with a closed trade: old {s['with_closed_trades'][0]}, new {s['with_closed_trades'][1]}; "
         f"orders: old {s['orders'][0]}, new {s['orders'][1]}", "stories with values close to a limit: " + ", ".join(f"{k} {v}" for k, v in s["near"].items()),
         f"SAME {s['same']}   DIFFERENT {s['different']}, of these only the time {s['only_time']}   (no verdict on right or wrong)"]
    if s["also_different"]:
        o.append("Of the different ones, how many differ in: " + ", ".join(f"{k} {v}" for k, v in s["also_different"].items()))
    if s["same_but_rest_of_log_differs"]:
        o.append("Of the same ones, how many differ elsewhere in the log (not compared): " + ", ".join(f"{k} {v}" for k, v in s["same_but_rest_of_log_differs"].items()))
    o += ["", "Trouble that really happened: times and stories, old; times and stories, new"]
    o += [f"  {k:30} {a[0]:6} {a[1]:5}   {b[0]:6} {b[1]:5}" for k, (a, b) in s["trouble"].items()]
    for g in s["groups"]:
        e = g["example"]
        o += ["", f"=== {g['group']}: {g['count']} stories: {', '.join(map(str, g['stories']))}"] + [f"    {n:4} x {d}" for d, n in g["details"]]
        o += [f"  Example, story {e['story']} (different in: {', '.join(e['also'])})", f"    old: {e['old']}", f"    new: {e['new']}", "    Both stories from the first line that differs (old | new):"]
        o += ["    " + w for w in e["words"]]
    return "\n".join(o) + "\n"


def main():
    p = argparse.ArgumentParser(description="Two versions of the trader play the same made-up stories")
    r = p.add_subparsers(dest="command", required=True).add_parser("run")
    r.add_argument("--old", required=True, help="git tag, commit or index")
    which = r.add_mutually_exclusive_group(required=True)
    which.add_argument("--new", help="git tag, commit or index")
    which.add_argument("--new-patch", help="only to test this tool: a patch file on top of --old")
    r.add_argument("--stories", required=True, help="1-300 or 7,23")
    r.add_argument("--name", required=True, help="new folder in ../reports, such as gate2/try1")
    sys.exit(run(p.parse_args()))


if __name__ == "__main__":
    main()
