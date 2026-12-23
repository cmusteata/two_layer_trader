"""gate.py: runs the tests of a build on the old and the new code (no AI, changes nothing in the repo).

  python tools/gate.py        on the build branch, with everything staged (git add -A)

First the check of the records and the file sizes (records.py). Then three runs of the whole suite, in temporary copies with the example
settings: old code with its own tests, old code with the new tests, new code with the new tests. Then the 16 replays on the new code.
Every new check carries its case in its name, such as [C1], from ../reports/<build>/cases.json:
[{"id": "C1", "rule": "O6", "type": "bug" or "guard", "inputs": ..., "calculation": ..., "expected": ...}, ...]
bug: fails on the old code, passes on the new. guard: passes on both. "replaces": [names] in a case lists old checks that an approved
rule change removes. A build without cases has a task.md there instead. Writes gate.json and diff.patch next to it.
"""
import hashlib, io, json, os, re, subprocess, sys, tarfile, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import records

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT.parent

RUNNER = """
import json, os, re, sys, tempfile
from pathlib import Path
os.environ.update(TRADER_HOME=tempfile.mkdtemp(prefix="trader_test_"), TRADER_MODE="paper", TRADER_QUIET="1")
sys.path.insert(0, os.getcwd())
import trader.selftest as T
seen, why, crashed, real, count = {}, {}, {}, T.check, {}
def check(name, ok, detail=""):
    count[name] = count.get(name, 0) + 1
    key = name if count[name] == 1 else f"{name} (no. {count[name]})"
    seen[key] = bool(ok)
    if not ok:
        why[key] = str(detail)[:300]
    return real(name, ok, detail)
T.check = check
def guarded(n, f):
    def run(*a, **k):
        try:
            return f(*a, **k)
        except (Exception, SystemExit) as e:
            crashed[n] = repr(e)[:300]
    return run
for n in [n for n in vars(T) if n.endswith("_tests")]:
    setattr(T, n, guarded(n, getattr(T, n)))
code = T.run_all(25.0, "SPY", real_home=Path.cwd())
json.dump({"code": code, "checks": seen, "why": why, "crashed": crashed}, open("suite.json", "w", encoding="utf-8"))
"""


def git(*a, ok=True, raw=False):
    r = subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True)
    if ok and r.returncode:
        sys.exit(f"refused: git {' '.join(a)}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout if raw else r.stdout.decode("utf-8", "replace").strip()


def branch():
    return git("branch", "--show-current")


def folder():
    return WORK / "reports" / branch().split("/")[-1]


def staged_tree():
    """The tree a commit would have. Nothing may be left out of it."""
    left = git("diff", "--name-only") + "\n" + git("ls-files", "-o", "--exclude-standard")
    if left.strip():
        sys.exit("refused: not staged: " + ", ".join(left.split()))
    return git("write-tree")


def base_commit():
    """dev. The build branch has no commits of its own: they would become public without a check."""
    base = git("rev-parse", "dev")
    head, fork = git("rev-parse", "HEAD"), git("merge-base", "HEAD", "dev")
    if head != base:
        moved = "git stash, git merge --ff-only dev, git stash pop, git add -A"
        sys.exit("refused: the build branch must stand on dev. " + (
            f"dev moved on: {moved}" if fork == head else
            "It has own commits, dev did not move: git reset --soft dev" if fork == base else
            f"It has own commits and dev moved on: git reset --soft {fork[:7]}, then {moved}. Never git reset --soft dev here: it undoes work in dev"))
    return base


def diff_id(base, tree):
    """Names exactly this diff, with exactly these cases (or task) and this commit message."""
    h = hashlib.sha256(f"{base} {tree}".encode())
    for f in (folder() / "cases.json", folder() / "message.txt", folder() / "task.md"):
        h.update(hashlib.sha256(f.read_bytes() if f.exists() else b"").digest())
    return h.hexdigest()[:12]


def export(ref, to):
    with tarfile.open(fileobj=io.BytesIO(git("archive", ref, raw=True))) as t:
        t.extractall(to, filter="data")
    (Path(to) / "config.yaml").write_bytes((Path(to) / "config.example.yaml").read_bytes())
    return Path(to)


def suite(d):
    (d / "suite.json").unlink(missing_ok=True)
    r = subprocess.run([sys.executable, "-c", RUNNER], cwd=d, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900)
    if r.returncode or not (d / "suite.json").exists():
        sys.exit("refused: the suite broke off: " + (r.stderr or r.stdout)[-600:])
    return json.loads((d / "suite.json").read_text(encoding="utf-8"))


def failures(s):
    return [f"fails: {n}" for n, ok in s["checks"].items() if not ok] + [f"crashed: {n}: {e}" for n, e in s["crashed"].items()] + \
           (["the suite did not pass"] if s["code"] else [])


def replays(d):
    """December 10 and a normal day, also with one timed-out order: 5 positions, or 4 when nobody can say what happened (O6)."""
    r = subprocess.run([sys.executable, str(WORK / "d2/grid_timeout.py"), str(d)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900)
    lines = r.stdout.splitlines()
    bad = [l[:200] for l in lines if f"| positions {4 if ' unknown' in l[:18] else 5} [" not in l]
    return bad if len(lines) == 16 else bad + [f"{len(lines)} of 16 replays ran {r.stderr[-300:]}"]


def compare(cases, before, old, new):
    """before: old code, old tests. old: old code, new tests. new: new code, new tests."""
    bad = failures(new) + [f"old suite, {x}" for x in failures(before)]
    gone = {n for c in cases for n in c.get("replaces", [])}
    bad += [f"check removed or renamed: {n}" for n in before["checks"] if n not in new["checks"] and n not in gone]
    bad += [f"cases.json: replaces names no old check: {n}" for n in sorted(gone) if n not in before["checks"]]
    by, rows = {c["id"]: c for c in cases}, []
    if len(by) != len(cases) or any(c["type"] not in ("bug", "guard") for c in cases):
        bad.append("cases.json: every case needs its own id, and type bug or guard")
    for n, ok in new["checks"].items():
        if n in before["checks"]:
            continue
        c = by.get((re.findall(r"\[(\w+)\]", n) or [""])[0])
        was = old["checks"].get(n)                 # None: never reached on the old code, so nothing is proved
        rows.append({"check": n, "case": c and c["id"], "type": c and c["type"], "old": was, "why_old": old["why"].get(n), "new": ok})
        if not c:
            bad.append(f"new check without a case: {n}")
        elif was is not (c["type"] == "guard"):
            bad.append(f"{c['type']} check {'is never reached' if was is None else 'passes' if was else 'fails'} on the old code: {n}")
    bad += [f"case without a check: {i}" for i in by if i not in {r["case"] for r in rows}]
    return bad, rows


def main():
    if not branch().startswith("build/"):
        sys.exit("refused: run it on a build branch")
    base, tree, out = base_commit(), staged_tree(), folder()
    out.mkdir(parents=True, exist_ok=True)
    f = out / "cases.json"
    cases, this = json.loads(f.read_text(encoding="utf-8")) if f.exists() else [], diff_id(base, tree)
    (out / "gate.json").unlink(missing_ok=True)
    (out / "diff.patch").write_bytes(git("diff", "--binary", base, tree, raw=True))
    folder_bad, size_bad, _ = records.check()
    with tempfile.TemporaryDirectory(prefix="gate_", ignore_cleanup_errors=True) as t:
        a, b, c = (export(ref, Path(t) / n) for ref, n in ((base, "before"), (base, "old"), (tree, "new")))
        (b / "trader/selftest.py").write_bytes((c / "trader/selftest.py").read_bytes())
        with ThreadPoolExecutor(3) as ex:
            runs = list(ex.map(suite, (a, b, c)))
        odd = replays(c)
    bad, rows = compare(cases, *runs)
    bad = [f"records: {x}" for x in folder_bad + size_bad] + [f"replay: {x}" for x in odd] + bad
    res = {"id": this, "verdict": "FAIL" if bad else "PASS", "problems": bad, "new_checks": rows,
           "checks": {"before": len(runs[0]["checks"]), "new": len(runs[2]["checks"])}, "replays": odd or "16 of 16 good",
           "crashed_on_old_code": runs[1]["crashed"]}
    (out / "gate.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"GATE {res['verdict']} {this}  {res['checks']}  new checks: {len(rows)}",
          f"replays: {'BAD' if odd else '16 of 16 good'}  {out / 'gate.json'}", *bad[:20], sep="\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
