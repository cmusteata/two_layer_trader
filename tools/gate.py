"""gate.py: runs the tests of a build on the old and the new code (no AI, changes nothing in the repo).

  python tools/gate.py        on the build branch, with everything staged (git add -A)
  python tools/gate.py suite  in any copy: only the suite, on the files of the script's folder as they are on disk (never ignored ones), in a
                              temporary copy with the example settings. No gate result, no reports

CLAUDE.md, RULES.md and .claude/agents/*.md can also change as whole files in ../reports/<build>/draft/, under their repo path. What is tested, audited
and released is the staged tree with these drafts laid over it; the repo's own files then change only after the user's yes (release.py).

First, before anything long runs, the report folder must be complete, else it ends here with FAIL:
- every file that task.md names is in the report folder (as a copy with the same content if it lies elsewhere), in the repo, or in not_needed.json there:
  [{"names": [...], "reason": "why the auditor doesn't need it"}, ...], each name exactly as the gate's line shows it
- an entry of CHANGELOG.md that is gone or changed stands word for word in a record; the gate copies that record into the folder
- opened-files.md: the list of the files the tester and the builder opened, or the sentence "No tester and no builder worked on this build."

Then the check of the records and the file sizes (records.py), and four runs of the whole suite, in temporary copies with the example settings: old
code with its own tests, old code with the new tests, new code with the new tests, new code with the old tests. Then the 16 replays on the new code,
from tools/replays/ (its prices, dec10.pkl, are not in git: only on this PC, with a copy in two_layer_trader_backup in OneDrive).
Every new check carries its case in its name, such as [C1], from ../reports/<build>/cases.json:
[{"id": "C1", "rule": "O6", "inputs": ..., "calculation": ..., "expected": ...}, ...]
The type is measured, never read from there: a check that fails on the old code is a bug, one that passes a guard; one that is never reached there
is a problem. gate.json has the type of each check and of each case (bug if one of its checks is one).
"replaces": [names] in a case lists the old checks that an approved rule change removes or changes. An old check may only go, or get another content, if it
is named there (or, with the same name, in checks.json) and fails on the new code; or isn't reached there, because its test crashes before it; one that is
named but passes there is a problem, it stays. One that isn't named, and fails or isn't reached there, is a problem if it is gone or fails in the new
tests; if it passes in its new form, checks.json must have a reason for its test function, or, if that function didn't change, for a changed helper it
uses, directly or through other helpers. gate.json lists it with that reason.
NOT SEEN HERE: a helper that is changed so that an old test no longer checks anything. The test then passes in its new form, and any reason for the
helper is enough. The gate reads no reasons: the auditor must read each changed helper with its reason.
A build without cases has a task.md there instead. Writes gate.json and diff.patch next to it.
These need a reason in checks.json there: an old check that no longer runs or whose call in selftest.py changed; every old function or
class there that is gone or differs, also only by a new check (but not run_all, if only calls of new tests were added to it); changed lines outside
them; a new one that holds an old check or uses an old name:
[{"names": [...], "reason": "..."}, ...], each name exactly as the gate's line shows it.

If trader/ changes, more than selftest.py, both versions then play the same made-up stories (compare.py, dev against what is staged): 300, then 5,000.
- No rule in RULES.md changes and no case is a bug: any difference is a problem, and after the first 300 it ends if there is one.
- Otherwise every group of differences must be in differences.json there, with the rule or case that explains it, the number of its stories and the user's yes:
  [{"group": "order more", "count": 38, "by": "S1" or "C1", "yes": "the user's words, with the date"}, ...]. A missing group is a problem.
With two versions not played yet the whole gate takes about 2 hours. What a version did is kept and used again. It ends without a result when compare.py may not run (15:30 to 16:05).

The locks, new since build lock-gate (2027-01-01), after the replays, both with the staged scripts on the staged files:
- lock_tests.py, the fixed tests of lead_check.py, folder.py, lock.py and release.py, in every build. One that fails is a problem.
- lock_stories.py, 5,000 made-up stories against lead_check.py, only if a file differs from dev that lies in ../lock or below .claude/, or folder.py, lock.py or release.py.
  The start number comes from the build's diff: the same diff always plays the same stories. Damage is a problem.
gate.json has the seconds of each part (null: it didn't run) and how many lock tests and lock stories ran.
"""
import ast, fnmatch, hashlib, io, json, os, re, subprocess, sys, tarfile, tempfile, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import records

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT.parent
FIRST, ALL = 300, 5000                            # the trader's stories
LOCK_STORIES = 5000                               # 5,000 against lead_check.py (user, 2027-01-01)
REPLAYS = ROOT / "tools/replays"
REPLAY_FILES = ("grid_timeout.py", "replay_timeout.py", "replay.py", "dec10.pkl")

RUNNER = """
import json, os, re, sys, tempfile
from pathlib import Path
os.environ.update(TRADER_HOME=tempfile.mkdtemp(prefix="trader_test_"), TRADER_MODE="paper", TRADER_QUIET="1")
sys.path.insert(0, os.getcwd())
import trader.selftest as T
seen, why, crashed, real, count, where = {}, {}, {}, T.check, {}, {}
def check(name, ok, detail=""):
    count[name] = count.get(name, 0) + 1
    key = name if count[name] == 1 else f"{name} (no. {count[name]})"
    seen[key], f, names = bool(ok), sys._getframe(1), []
    while f:                                       # the functions of selftest.py it is called from, the nearest first
        if f.f_code.co_filename.endswith("selftest.py"):
            names.append(f.f_code.co_qualname.split(".")[0])
        f = f.f_back
    where[key] = list(dict.fromkeys(names))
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
json.dump({"code": code, "checks": seen, "why": why, "crashed": crashed, "where": where}, open("suite.json", "w", encoding="utf-8"))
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
    """Names exactly this diff, with exactly these cases (or task), this commit message, these reasons for changed checks, these differences the
    user said yes to and these files the auditor doesn't get."""
    h, out = hashlib.sha256(f"{base} {tree}".encode()), folder()
    for n in ("cases.json", "message.txt", "task.md", "checks.json", "differences.json", "not_needed.json"):
        f = out / n
        h.update(f"{n} {hashlib.sha256(f.read_bytes()).hexdigest() if f.exists() else ''}\n".encode())
    return h.hexdigest()[:12]


def export(ref, to):
    with tarfile.open(fileobj=io.BytesIO(git("archive", ref, raw=True))) as t:
        t.extractall(to, filter="data")
    (Path(to) / "config.yaml").write_bytes((Path(to) / "config.example.yaml").read_bytes())
    return Path(to)


def suite(d, may_break=False):
    (d / "suite.json").unlink(missing_ok=True)
    r = subprocess.run([sys.executable, "-c", RUNNER], cwd=d, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900)
    if r.returncode or not (d / "suite.json").exists():
        if may_break:
            return {"code": 1, "checks": {}, "why": {}, "crashed": {}, "where": {}, "broke": (r.stderr or r.stdout).strip()[-300:]}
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
    gone = [n for n in REPLAY_FILES if not (REPLAYS / n).is_file()]
    if gone:
        return [f"not run, missing in tools/replays: {', '.join(gone)}" + (
            ". dec10.pkl, the prices of the replays, is not in git: copy it back from two_layer_trader_backup in OneDrive" if "dec10.pkl" in gone else "")]
    r = subprocess.run([sys.executable, str(REPLAYS / "grid_timeout.py"), str(d)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900)
    lines = r.stdout.splitlines()
    bad = [l[:200] for l in lines if f"| positions {1 if ' unknown' in l[:18] else 5} [" not in l]
    return bad if len(lines) == 16 else bad + [f"{len(lines)} of 16 replays ran {r.stderr[-300:]}"]


def compare(cases, before, old, new):
    """before: old code, old tests. old: old code, new tests. new: new code, new tests. (problems, the new checks, the type of each case)"""
    bad = failures(new) + [f"old suite, {x}" for x in failures(before)]
    gone = {n for c in cases for n in c.get("replaces", [])}
    bad += [f"check removed or renamed: {n}" for n in before["checks"] if n not in new["checks"] and n not in gone]
    bad += [f"cases.json: replaces names no old check: {n}" for n in sorted(gone) if n not in before["checks"]]
    by, rows = {c["id"]: c for c in cases}, []
    if len(by) != len(cases):
        bad.append("cases.json: every case needs its own id")
    for n, ok in new["checks"].items():
        if n in before["checks"]:
            continue
        c = by.get((re.findall(r"\[(\w+)\]", n) or [""])[0])
        was = old["checks"].get(n)                 # None: never reached on the old code, so nothing is proved
        rows.append({"check": n, "case": c and c["id"], "type": {True: "guard", False: "bug", None: None}[was], "old": was, "why_old": old["why"].get(n), "new": ok})
        if not c:
            bad.append(f"new check without a case: {n}")
        if was is None:
            bad.append(f"new check is never reached on the old code: {n}")
    bad += [f"case without a check: {i}" for i in by if i not in {r["case"] for r in rows}]
    types = {i: "bug" if "bug" in found else "guard" if found == {"guard"} else None
             for i in by for found in [{r["type"] for r in rows if r["case"] == i}]}
    return bad, rows, types


def reason_for(test, reasons, old, new):
    """The reason in checks.json why the old form of this test function (of selftest.py) no longer works, or "". If the function itself changed, its own;
    if not, those of the changed helpers it uses, directly or through other helpers: [name: reason]."""
    why = {n.split()[-1]: r["reason"] for r in reasons if str(r.get("reason") or "").strip() for n in r["names"] if re.match(r"(def|class) \w+$", n)}
    a, b = ({f.name: f for f in ast.parse(src).body if isinstance(f, (ast.FunctionDef, ast.ClassDef))} for src in (old, new))
    changed = {n for n in a if n not in b or ast.dump(a[n]) != ast.dump(b[n])}
    if test in changed or test not in a:
        return f"{test}: {why[test]}" if test in why else ""
    seen, todo = [test], [test]
    while todo:
        used = {x.id for x in ast.walk(a[todo.pop(0)]) if isinstance(x, ast.Name)} & a.keys() - {*seen, "run_all"}
        seen, todo = seen + sorted(used), todo + sorted(used)
    return "; ".join(f"{test} is unchanged, its helper {n}: {why[n]}" for n in seen if n in changed and n in why)


def old_checks(cases, reasons, before, new, kept, old_src, new_src):
    """kept: new code, old tests. An old check may only go if it is named and fails there, or isn't reached there because its test crashes before it.
    One that isn't named may fail there or not be reached if it passes in its new form and checks.json has a reason (reason_for).
    (problems, the checks that are named, go or don't pass, with that reason)"""
    named = {n for c in cases for n in c.get("replaces", [])} | {n for r in reasons for n in r["names"]}
    bad, rows, given_for = [], [], {}
    for n in before["checks"]:
        now, goes = kept["checks"].get(n), n not in new["checks"]
        if now and not goes and n not in named:
            continue
        word, given = {True: "passes", False: "fails", None: "is not reached"}[now], None
        if now:
            bad.append(f"old check {'is named' if n in named else 'is gone'}, but passes on the new code: {n}")
        elif n not in named and not new["checks"].get(n):
            bad.append(f"old check {word} on the new code, is not named, and {'is gone' if goes else 'fails'} in the new tests: {n}")
        elif n not in named:
            at = [f for f in before["where"].get(n, []) if f != "run_all"] or ["run_all"]
            test = ([f for f in at if f.endswith("_tests")] or at)[-1]                  # not a decorator around it
            if test not in given_for:
                given_for[test] = reason_for(test, reasons, old_src, new_src)
            given = given_for[test]
            if not given:
                bad.append(f"old check {word} on the new code and passes in its new form, but checks.json has no reason for {test} or a changed helper of it: {n}")
        rows.append({"check": n, "named": n in named, "still_runs": not goes, "old_test_on_new_code": word.replace("is ", ""), "new_form_passes": new["checks"].get(n),
                     "reason": given, "why": kept["why"].get(n)})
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


def only_calls_added(old, new, added):
    """run_all is the old one, plus calls of the functions in `added`, each a line of its own with nothing but names in it."""
    run = lambda src: next((f for f in ast.parse(src).body if isinstance(f, ast.FunctionDef) and f.name == "run_all"), None)
    a, b = run(old), run(new)
    if not a or not b:
        return False
    b.body = [s for s in b.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name)
              and s.value.func.id in added and not s.value.keywords and all(isinstance(x, ast.Name) for x in s.value.args))]
    return ast.dump(a) == ast.dump(b)


def changed_checks(old, new, ran_old, ran_new):
    """{name: what happened to it}. old, new: the two selftest.py; ran_old, ran_new: the names of the checks that ran."""
    (code, calls, places), (code2, calls2, places2) = read_tests(old), read_tests(new)
    if only_calls_added(old, new, {f[4:] for f in code2 if f.startswith("def ") and f.endswith("_tests") and f not in code}):
        code2["def run_all"] = code["def run_all"]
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


def named_files(text):
    """The files a text names: everything that ends like a file. A path broken after a / goes on in the next line. Web addresses don't count."""
    text = re.sub(r"/[ \t]*\r?\n[ \t>]*", "/", text)
    found = re.findall(r"(?<![\w./\\~*<>:-])([\w./\\~*<>:-]*[\w*>]\.(?:py|md|jsonl?|txt|patch|diff|csv|ya?ml|toml|pkl|html|sh|ps1|cfg|ini|log|out|xlsx|png|pdf))(?![\w/\\])", text)
    return sorted({n for n in found if "://" not in n})


def missing_files(text, tree, out, reasons):
    """The files named in the text that are not in the repo (tree), not in the report folder and not listed with a reason."""
    ours = {p.relative_to(out).as_posix(): p for p in out.rglob("*") if p.is_file()}
    known = git("ls-tree", "-r", "--name-only", tree).splitlines() + [f"../reports/{out.name}/{n}" for n in (*ours, "gate.json", "diff.patch")]
    listed = {n for r in reasons if str(r.get("reason") or "").strip() for n in r["names"]}
    names, gone = named_files(text), []
    for name in names:
        n = re.sub(r"<[^<>/]*>", "*", name.replace("\\", "/")).removeprefix("./")
        if name in listed or any(fnmatch.fnmatchcase(k, x) for k in known for x in (n, "*/" + n)):
            continue
        f = Path(os.path.expanduser(n)) if n.startswith("~") else ROOT / n
        secret = re.fullmatch(r"config\.yaml|\.robinhood_.*|\.env", f.name)               # never opened
        if "/" in n and "*" not in n and not secret and f.is_file() and any(p.stat().st_size == f.stat().st_size and p.read_bytes() == f.read_bytes() for p in ours.values()):
            continue
        gone.append(name)
    return [f"named in task.md, but not in the report folder, the repo or not_needed.json: {n}" for n in gone] + \
           [f"not_needed.json: not named in task.md: {n}" for n in sorted({n for r in reasons for n in r["names"]} - set(names))]


def moved_entries(old, new, out):
    """Entries of the old CHANGELOG.md that are not in the new one word for word. Their records are copied into the report folder."""
    entries = lambda t: [e.strip() for e in re.split(r"(?m)^(?=## )", t.replace("\r\n", "\n"))[1:]]
    bad, now = [], entries(new)
    for e in entries(old):
        if e in now:
            continue
        for f in sorted(records.RECORDS.glob("*/*.md")):
            if f.parent.name in records.GROUPS and f"\n{e}\n" in f"\n{records.text(f.read_bytes()).partition(chr(10) + '---' + chr(10))[2]}\n":
                (out / f.name).write_bytes(f.read_bytes())
                break
        else:
            bad.append(f"left CHANGELOG.md, but is in no record word for word: {e.splitlines()[0]}")
    return bad


def folder_faults(base, tree, out):
    """What the auditor needs and doesn't find."""
    read = lambda n: (out / n).read_text(encoding="utf-8-sig", errors="replace") if (out / n).is_file() else ""
    log = lambda ref: git("show", f"{ref}:CHANGELOG.md", ok=False)
    bad = [] if read("task.md").strip() or read("cases.json").strip() else ["the report folder has neither task.md nor cases.json"]
    bad += missing_files(read("task.md"), tree, out, json.loads(read("not_needed.json") or "[]")) + moved_entries(log(base), log(tree), out)
    opened = read("opened-files.md")
    if not named_files(opened) and "no tester and no builder worked" not in " ".join(opened.lower().split()):
        bad.append('opened-files.md: neither the list of files the tester and the builder opened, nor "No tester and no builder worked on this build."')
    return bad


def rule_texts(ref):
    """{ID: the text of the rule} of RULES.md, without the status."""
    rows = [line.split("|") for line in git("show", f"{ref}:RULES.md", ok=False).splitlines() if re.match(r"\|\s*[A-Z]+[0-9]+\s*\|", line)]
    return {r[1].strip(): "|".join(r[2:-2] or r[2:]).strip() for r in rows}


def trader_changes(base, tree):
    return [f for f in git("diff", "--name-only", "--no-renames", base, tree, "--", "trader/").splitlines() if f != "trader/selftest.py"]


def play(base, tree, n, out):
    """compare.py, dev against what is staged. Its summary."""
    content = [git("rev-parse", f"{x}:trader") for x in (base, tree)]
    name = f"{out.name}/stories_{content[0][:7]}_{content[1][:7]}"
    r = subprocess.run([sys.executable, str(ROOT / "tools/compare.py"), "run", "--old", "dev", "--new", "index", "--stories", f"1-{n}", "--name", name], cwd=ROOT)
    found = list((WORK / "reports" / name).glob(f"gen*_1-{n}/dev-index/summary.json"))
    if r.returncode not in (0, 3) or len(found) != 1:
        sys.exit(f"refused: compare.py did not get to its end with {n} stories, see above. No gate result; what was played is kept")
    s = json.loads(found[0].read_text(encoding="utf-8"))
    if s["trader"] != content or s["stories"] != n:
        sys.exit("refused: compare.py played something else than this build")
    return s, found[0].with_suffix(".txt")


def stories(base, tree, types, out):
    """(problems, what goes into gate.json). types: of the cases, measured."""
    a, b = rule_texts(base), rule_texts(tree)
    rules, bugs = sorted(i for i in a.keys() | b.keys() if a.get(i) != b.get(i)), sorted(i for i, t in types.items() if t == "bug")
    strict, bad, runs, s = not rules and not bugs, [], [], {}
    for n in (FIRST, ALL):
        s, where = play(base, tree, n, out)
        runs.append({"stories": n, "different": s["different"], "groups": {g["group"]: g["count"] for g in s["groups"]}, "seconds": s["seconds"], "summary": str(where)})
        if any(s["played_again_differently"].values()):
            bad.append(f"stories 1-{n}: not reliable, played again some gave another log: {s['played_again_differently']}")
        if strict and s["different"]:
            break
    if strict:
        bad += [f"stories 1-{runs[-1]['stories']}: no rule changes and no case is a bug, but {g['count']} stories differ: {g['group']}: {g['stories'][:10]}" for g in s["groups"]]
    else:
        f = out / "differences.json"
        given = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
        for g in s["groups"]:
            d = [x for x in given if x.get("group") == g["group"]]
            why = "is not in differences.json" if not d else "is there twice" if len(d) > 1 else \
                f"is there with another number of stories ({d[0].get('count')})" if d[0].get("count") != g["count"] else \
                f"is explained by {d[0].get('by')!r}, no rule in RULES.md and no case" if d[0].get("by") not in a.keys() | b.keys() | types.keys() else \
                "is there without the user's yes" if not str(d[0].get("yes") or "").strip() else ""
            bad += [f"stories 1-{ALL}: group {why}: {g['group']} ({g['count']} stories)"] if why else []
    return bad, {"rules_changed": rules, "bugs": bugs, "any_difference_is_a_problem": strict, "runs": runs}


def lock_part(d, script, *a):
    """One of the two lock scripts of the staged files in d: its result, or {"broke": why}."""
    f = d / f"{script}.json"
    r = subprocess.run([sys.executable, "-B", str(d / f"tools/{script}.py"), *a, f"real={WORK}", f"json={f}"], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=3600)
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"broke": (r.stderr or r.stdout).strip()[-600:] or f"exit code {r.returncode}"}


def lock_tests(d):
    """(problems, what goes into gate.json)"""
    r = lock_part(d, "lock_tests")
    if "broke" in r or not r["ran"]:
        return [f"lock tests: they broke off: {r.get('broke') or 'no test ran'}"], r
    return [f"lock test: {n}: {why[:200]}" for n, why in r["failed"]], {"ran": r["ran"], "failed": len(r["failed"])}


def lock_files(base, tree):
    """The files that differ from dev and belong to the locks."""
    return [f for f in git("diff", "--name-only", "--no-renames", base, tree).splitlines()
            if f in ("tools/folder.py", "tools/lock.py", "tools/release.py") or f.startswith(".claude/") or (WORK / "lock" / f).is_file()]


def lock_stories(d, base, tree):
    """(problems, what goes into gate.json)"""
    start = int(hashlib.sha256(f"{base} {tree}".encode()).hexdigest()[:8], 16)
    r = lock_part(d, "lock_stories", str(LOCK_STORIES), str(start))
    if "broke" in r:
        return [f"lock stories: they broke off: {r['broke']}"], r
    bad = [f"lock stories: damage in story {x['story']} of start number {start}: {x['damage'][0][1]}" for x in r["damage"]]
    bad += [f"lock stories: only {r['stories']} of {LOCK_STORIES} ran"] if r["stories"] != LOCK_STORIES else []
    bad += [] if r["real_places_the_same"] else ["lock stories: the real lock, clone or live folder changed meanwhile"]
    return bad, {"ran": r["stories"], "start": start, "with_damage": len(r["damage"]), "damage": r["damage"][:10]}


def result(out, this, bad, **more):
    res = {"id": this, "verdict": "FAIL" if bad else "PASS", "problems": bad, **more}
    (out / "gate.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    return res


def main():
    if not branch().startswith("build/"):
        sys.exit("refused: run it on a build branch")
    began, seconds = time.time(), dict.fromkeys(("suite", "replays", "lock tests", "lock stories", "the trader's stories", "all together"))
    def timed(part, do, *a):
        t = time.time()
        got = do(*a)
        seconds[part] = round(time.time() - t, 1)
        return got
    base, tree, out = base_commit(), staged_tree(), folder()
    out.mkdir(parents=True, exist_ok=True)
    f = out / "cases.json"
    cases, this = json.loads(f.read_text(encoding="utf-8")) if f.exists() else [], diff_id(base, tree)
    f = out / "checks.json"
    reasons = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    (out / "gate.json").unlink(missing_ok=True)
    (out / "diff.patch").write_bytes(git("diff", "--binary", base, tree, raw=True))
    bad = folder_faults(base, tree, out)
    if bad:
        result(out, this, bad, not_run="the report folder is not complete, so no suite, no replays, no stories")
        print(f"GATE FAIL {this}  the report folder is not complete, nothing else ran", f"{out / 'gate.json'}", *bad[:20], sep="\n")
        return 1
    folder_bad, size_bad, _ = records.check(drafts=drafts())
    with tempfile.TemporaryDirectory(prefix="gate_", ignore_cleanup_errors=True) as t:
        a, b, c, d = (export(ref, Path(t) / n) for ref, n in ((base, "before"), (base, "old"), (tree, "new"), (tree, "kept")))
        tests = [(x / "trader/selftest.py").read_bytes() for x in (a, c)]
        (b / "trader/selftest.py").write_bytes(tests[1])
        (d / "trader/selftest.py").write_bytes(tests[0])
        with ThreadPoolExecutor(4) as ex:
            runs = timed("suite", lambda: list(ex.map(suite, (a, b, c, d), (False, False, False, True))))
        odd = timed("replays", replays, c)
        lock_bad, locks_tested = timed("lock tests", lock_tests, c)
        changed, locks_played = lock_files(base, tree), "not played: no file of the locks differs from dev"
        if changed:
            more, locks_played = timed("lock stories", lock_stories, c, base, tree)
            lock_bad, locks_played = lock_bad + more, {**locks_played, "because_of": changed}
    bad, rows, types = compare(cases, *runs[:3])
    more, went = old_checks(cases, reasons, runs[0], runs[2], runs[3], *tests)
    bad += more + unexplained(changed_checks(*tests, runs[0]["checks"], runs[2]["checks"]), reasons)
    bad = [f"records: {x}" for x in folder_bad + size_bad] + [f"replay: {x}" for x in odd] + lock_bad + bad
    played = "not played: trader/ stays the same, or only selftest.py changes"
    if trader_changes(base, tree):
        more, played = timed("the trader's stories", stories, base, tree, types, out)
        bad += more
    seconds["all together"] = round(time.time() - began, 1)
    res = result(out, this, bad, cases=types, new_checks=rows, old_checks=went, checks={"before": len(runs[0]["checks"]), "new": len(runs[2]["checks"])},
                 replays=odd or "16 of 16 good", stories=played, lock_tests=locks_tested, lock_stories=locks_played, seconds=seconds, crashed_on_old_code=runs[1]["crashed"], old_tests_crashed_on_new_code=runs[3].get("broke") or runs[3]["crashed"])
    print(f"GATE {res['verdict']} {this}  {res['checks']}  new checks: {len(rows)}", "cases, measured on the old code: " + (", ".join(f"{i} {t}" for i, t in types.items()) or "none"),
          f"replays: {'BAD' if odd else '16 of 16 good'}  {out / 'gate.json'}",
          "stories: " + (played if isinstance(played, str) else ", ".join(f"{r['stories']}: {r['different']} different" for r in played["runs"])),
          f"lock tests: {locks_tested.get('ran', 0)} ran, {locks_tested.get('failed', 'broke off')} failed  lock stories: " + (locks_played if isinstance(locks_played, str) else
                                                                                       f"{locks_played.get('ran', 0)} ran, {locks_played.get('with_damage', 'broke off')} with damage"),
          "seconds: " + ", ".join(f"{k} {v if v is not None else 'not run'}" for k, v in seconds.items()), *bad[:20], sep="\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    what = {(): main, ("suite",): suite_here}.get(tuple(sys.argv[1:]))
    sys.exit(what() if what else __doc__)
