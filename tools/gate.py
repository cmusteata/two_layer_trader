"""gate.py: runs the tests of a build on the old and the new code (no AI, changes nothing in the repo).

  python tools/gate.py        on the build branch, with everything staged (git add -A)
  python tools/gate.py suite  in any copy: only the suite, on the files of the script's folder as they are on disk (never ignored ones), in a
                              temporary copy with the example settings. No gate result, no reports

CLAUDE.md, RULES.md and .claude/agents/*.md change as whole files in ../reports/<build>/draft/, under their repo path. What is tested, audited
and released is the staged tree with these drafts laid over it; the repo's own files change only after the user's yes (release.py).

First the check of the records and the file sizes (records.py). Then three runs of the whole suite, in temporary copies with the example
settings: old code with its own tests, old code with the new tests, new code with the new tests. Then the 16 replays on the new code.
Every new check carries its case in its name, such as [C1], from ../reports/<build>/cases.json:
[{"id": "C1", "rule": "O6", "type": "bug" or "guard", "inputs": ..., "calculation": ..., "expected": ...}, ...]
bug: fails on the old code, passes on the new. guard: passes on both. "replaces": [names] in a case lists old checks that an approved
rule change removes. A build without cases has a task.md there instead. Writes gate.json and diff.patch next to it.
These need a reason in checks.json there: an old check that no longer runs or whose call in selftest.py changed; every old function or
class there that is gone or differs, also only by a new check; changed lines outside them; a new one that holds an old check or uses an old name:
[{"names": [...], "reason": "..."}, ...], each name exactly as the gate's line shows it.
"""
import ast, hashlib, io, json, os, re, subprocess, sys, tarfile, tempfile
from collections import Counter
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


def git(*a, ok=True, raw=False, stdin=None, index=None):
    """index: another index file than the repo's."""
    r = subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, input=stdin,
                       env={**os.environ, "GIT_INDEX_FILE": str(index)} if index else None)
    if ok and r.returncode:
        sys.exit(f"refused: git {' '.join(a)}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout if raw else r.stdout.decode("utf-8", "replace").strip()


def branch():
    return git("branch", "--show-current")


def folder():
    return WORK / "reports" / branch().split("/")[-1]


def drafts():
    """{repo path: text as git stores it, with LF} of the build's draft folder."""
    d, out, odd = folder() / "draft", {}, []
    if not branch().startswith(("build/", "docs/")) or not d.exists():
        return {}
    for f in sorted(d.rglob("*")) if d.is_dir() else [d]:
        name = f.relative_to(d).as_posix()
        if f.is_dir() and not f.is_symlink():
            continue
        if f.is_symlink() or not re.fullmatch(r"CLAUDE\.md|RULES\.md|\.claude/agents/[a-z0-9-]+\.md", name):
            odd.append(name)
            continue
        out[name] = f.read_bytes().replace(b"\r\n", b"\n")
        try:
            out[name].decode("utf-8")
        except UnicodeDecodeError:
            odd.append(f"{name} (not UTF-8 text)")
    if odd:
        sys.exit(f"refused: only CLAUDE.md, RULES.md and .claude/agents/*.md can be drafts, not: {', '.join(odd)}")
    return out


def staged_tree(again=False):
    """The tree a commit would have, with the drafts laid over it. Nothing may be left out of it. The repo and its index stay as they are.
    again: a release that broke off may have staged the drafts already, exactly these texts."""
    left = git("diff", "--name-only") + "\n" + git("ls-files", "-o", "--exclude-standard")
    if left.strip():
        sys.exit("refused: not staged: " + ", ".join(left.split()))
    tree, new = git("write-tree"), drafts()
    if not new:
        return tree
    with tempfile.TemporaryDirectory(prefix="index_", ignore_cleanup_errors=True) as t:
        blobs = {n: git("hash-object", "-w", "--no-filters", "--stdin", stdin=raw) for n, raw in new.items()}
        both = [n for n in git("diff", "--cached", "--name-only", "--no-renames", "HEAD").splitlines() if n in new
                and not (again and git("rev-parse", "--verify", "-q", f"{tree}:{n}", ok=False) == blobs[n])]
        if both:
            sys.exit(f"refused: changed in the repo and in draft/ too: {', '.join(both)}. Only the draft may change: "
                     f"git restore --source=dev --staged --worktree -- {' '.join(both)}")
        git("read-tree", tree, index=Path(t) / "index")
        for n, blob in blobs.items():
            git("update-index", "--add", "--cacheinfo", f"100644,{blob},{n}", index=Path(t) / "index")
        return git("write-tree", index=Path(t) / "index")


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
    """Names exactly this diff, with exactly these cases (or task), this commit message and these reasons for changed checks."""
    h, reasons = hashlib.sha256(f"{base} {tree}".encode()), folder() / "checks.json"
    for f in (folder() / "cases.json", folder() / "message.txt", folder() / "task.md", *([reasons] if reasons.exists() else [])):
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


def suite_here():
    """The suite on this folder's files, tracked and new ones. The settings and other ignored files are never read, even if git tracks one."""
    names = lambda *a: {n for n in git("ls-files", "-z", *a, "--exclude-standard", raw=True).decode("utf-8", "surrogateescape").split("\0") if n}
    with tempfile.TemporaryDirectory(prefix="suite_", ignore_cleanup_errors=True) as t:
        for n in names("-c", "-o") - names("-c", "-i") - {"config.yaml"}:
            if (ROOT / n).is_file() and not (ROOT / n).is_symlink():
                (Path(t) / n).parent.mkdir(parents=True, exist_ok=True)
                (Path(t) / n).write_bytes((ROOT / n).read_bytes())
        (Path(t) / "config.yaml").write_bytes((Path(t) / "config.example.yaml").read_bytes())
        s = suite(Path(t))
    bad = failures(s)
    print(f"SUITE {'FAIL' if bad else 'PASS'}: {len(s['checks'])} checks, {sum(not ok for ok in s['checks'].values())} failed. No gate result. {ROOT}",
          *(b + (f"  [{s['why'][b[7:]]}]" if s["why"].get(b[7:]) else "") for b in bad), sep="\n")
    return 1 if bad else 0


def replays(d):
    """December 10 and a normal day, also with one timed-out order: 5 positions, or only the first pick when nobody can say what happened to the second (O6)."""
    r = subprocess.run([sys.executable, str(WORK / "d2/grid_timeout.py"), str(d)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900)
    lines = r.stdout.splitlines()
    bad = [l[:200] for l in lines if f"| positions {1 if ' unknown' in l[:18] else 5} [" not in l]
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


def read_tests(src):
    """Of a selftest.py: {function or class: its code}, the checks with their calls, the checks with their functions."""
    code, calls, places = {}, Counter(), Counter()
    for f in ast.parse(src).body:
        if isinstance(f, (ast.FunctionDef, ast.ClassDef)):
            top = ("class " if isinstance(f, ast.ClassDef) else "def ") + f.name
            code[top] = ast.dump(f)
            for n in ast.walk(f):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("check", "case") and n.args:
                    texts = [a.value if isinstance(a, ast.Constant) else ast.unparse(a) for a in n.args[:1 if n.func.id == "check" else None]
                             if isinstance(a, ast.JoinedStr) or isinstance(a, ast.Constant) and isinstance(a.value, str)]
                    name = " ".join(texts) or ast.unparse(n.args[0])     # a case(...) is named by all its texts
                    calls[name, ast.unparse(n)] += 1
                    places[name, top] += 1
        else:                                                       # imports and constants can be inputs too
            code["lines outside functions"] = code.get("lines outside functions", "") + ast.dump(f)
    return code, calls, places


def changed_checks(old, new, ran_old, ran_new):
    """{name: what happened to it}. old, new: the two selftest.py; ran_old, ran_new: the names of the checks that ran."""
    (code, calls, places), (code2, calls2, places2) = read_tests(old), read_tests(new)
    left, words = {n for n, _ in places - places2}, set(re.findall(r"\w+", old.decode("utf-8")))
    return {**{f: "code differs or removed" for f in code if code[f] != code2.get(f)},
            **{f: "new, but the old file uses this name" for f in code2 if f not in code and f.split()[1] in words},
            **{f: "an old check moved into it" for n, f in places2 - places if n in left},
            **{n: "check changed or removed" for n, _ in calls - calls2},
            **{n: "check removed" for n in ran_old if n not in ran_new}}


def unexplained(changed, reasons):
    given = {n for r in reasons if str(r.get("reason") or "").strip() for n in r["names"]}
    return [f"no reason in checks.json, {what}: {n}" for n, what in changed.items() if n not in given] + \
           [f"checks.json: not removed or changed: {n}" for n in sorted({n for r in reasons for n in r["names"]} - set(changed))]


def main():
    if not branch().startswith("build/"):
        sys.exit("refused: run it on a build branch")
    base, tree, out = base_commit(), staged_tree(), folder()
    out.mkdir(parents=True, exist_ok=True)
    f = out / "cases.json"
    cases, this = json.loads(f.read_text(encoding="utf-8")) if f.exists() else [], diff_id(base, tree)
    f = out / "checks.json"
    reasons = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    (out / "gate.json").unlink(missing_ok=True)
    (out / "diff.patch").write_bytes(git("diff", "--binary", base, tree, raw=True))
    folder_bad, size_bad, _ = records.check(drafts=drafts())
    with tempfile.TemporaryDirectory(prefix="gate_", ignore_cleanup_errors=True) as t:
        a, b, c = (export(ref, Path(t) / n) for ref, n in ((base, "before"), (base, "old"), (tree, "new")))
        (b / "trader/selftest.py").write_bytes((c / "trader/selftest.py").read_bytes())
        with ThreadPoolExecutor(3) as ex:
            runs = list(ex.map(suite, (a, b, c)))
        odd = replays(c)
        tests = [(d / "trader/selftest.py").read_bytes() for d in (a, c)]
    bad, rows = compare(cases, *runs)
    bad += unexplained(changed_checks(*tests, runs[0]["checks"], runs[2]["checks"]), reasons)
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
    what = {(): main, ("suite",): suite_here}.get(tuple(sys.argv[1:]))
    sys.exit(what() if what else __doc__)
