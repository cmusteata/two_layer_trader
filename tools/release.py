"""release.py: commits, merges and pushes a build (no AI). It never starts, stops or restarts the trader.

  python tools/release.py dev     on the build branch, everything staged, message in ../reports/<build>/message.txt
                                  needs: gate PASS and audit PASS (audit.py) for exactly this diff, the full suite, the replays,
                                  and no fault in the records and file sizes (records.py check; for a rollback only printed)
  python tools/release.py main    USER ONLY, in a terminal window: dev -> main, tag, push, live folder. Asks for a typed yes.

Without gate and audit go only: text (.md files, not RULES.md), and trader/ (with its RULES.md) exactly as in a released version.
The second is a rollback: a build branch with `git restore --source=rNN --staged --worktree trader RULES.md`, then dev, then main.
"""
import datetime as dt, json, os, re, subprocess, sys, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate as G
import records
from gate import git

LIVE, LOCK = G.WORK.parent / "two_layer_trader", G.WORK / "lock/tools/lock.py"
DONE = G.WORK / "reports/released_to_dev.txt"      # the merges into dev that this script made


def stop(why):
    sys.exit(f"refused: {why}")


def rev(x):
    return git("rev-parse", "--verify", "-q", x, ok=False)


def lock(ref):
    r = subprocess.run([sys.executable, "-I", str(LOCK), "check", ref, f"repo={G.ROOT}"], capture_output=True, text=True)
    if r.returncode:
        stop("the lock says no:\n" + r.stdout + r.stderr)


def version(ref):
    m = re.search(r"-(r\d+)\"", git("show", f"{ref}:trader/__init__.py"))
    return m[1] if m else stop("no version in trader/__init__.py")


def released_code(ref):
    """The tag of this version, if it is in main and trader/ is still exactly that code."""
    v = version(ref)
    same = rev(f"refs/tags/{v}") and rev(f"{v}:trader") == rev(f"{ref}:trader")
    return v if same and git("merge-base", v, "origin/main") == rev(f"{v}^{{commit}}") else ""


def new_version(ref):
    """Changed code needs its own version number."""
    v = version(ref)
    if rev(f"refs/tags/{v}") and not released_code(ref):
        stop(f"the tag {v} exists with other code: new version number needed (or, if {v} was never pushed: git tag -d {v})")


def changed(a, b, *how):
    return git("diff", "--name-only", "--no-renames", *how, a, b).splitlines()


def to_audit(base, tree):
    """The changed files that need gate and audit."""
    v = released_code(tree)
    def free(f):
        if f == "RULES.md" or f.startswith("trader/"):
            return v and rev(f"{v}:{f}") == rev(f"{tree}:{f}")
        return f.endswith(".md")
    return [f for f in changed(base, tree) if not free(f)]


def tests(ref, with_replays):
    with tempfile.TemporaryDirectory(prefix="release_", ignore_cleanup_errors=True) as t:
        d = G.export(ref, t)
        s = G.suite(d)
        bad = G.failures(s) + (G.replays(d) if with_replays else [])
    if bad:
        stop("tests:\n" + "\n".join(bad[:20]))
    print(f"suite: {len(s['checks'])} checks passed" + (", replays passed" if with_replays else ""))


def records_good(only_print):
    folder, sizes, _ = records.check()
    bad = "\n".join(folder + sizes)
    if bad and not only_print:
        stop("records.py check:\n" + bad)
    print(f"records.py check, not good, but a rollback goes on:\n{bad}" if bad else "records: ok")


def synced():
    git("fetch", "-q", "origin")
    if rev("dev") != rev("origin/dev"):
        stop("dev here and on GitHub differ")


def to_dev():
    b, tree, out = G.branch(), G.staged_tree(), G.folder()
    if not re.match(r"(build|docs)/", b):
        stop("not on a build/ or docs/ branch")
    synced()
    base, msg = G.base_commit(), out / "message.txt"
    if not changed(base, tree):
        stop("nothing changed")
    if not msg.exists():
        stop(f"no commit message in {msg}")
    lock(tree)
    new_version(tree)
    need = to_audit(base, tree)
    if need:
        this, f = G.diff_id(base, tree), out / "gate.json"
        g = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        if (g.get("id"), g.get("verdict")) != (this, "PASS"):
            stop(f"no gate PASS for this diff ({this})")
        said = {p.name: p.read_text(encoding="utf-8-sig", errors="replace").split("\n")[0].strip() for p in sorted(out.glob("audit*.md"))}
        odd = [n for n, x in said.items() if not re.fullmatch("(PASS|FAIL) [0-9a-f]{12}", x)]
        if odd:
            stop(f"unclear first line (not PASS or FAIL with an id) in {', '.join(odd)} in {out}. The user decides what happens with it")
        if f"FAIL {this}" in said.values() or f"PASS {this}" not in said.values():
            stop(f"no audit PASS for this diff ({this}), or a FAIL")
    else:
        print("no audit needed: text, or the code of a released version")
    back = any(f.startswith("trader/") for f in changed(base, tree)) and released_code(tree)
    records_good(back)
    tests(tree, not back)                          # an older version doesn't know the newer replays
    git("commit", "-q", "-F", str(msg))
    if rev("HEAD^{tree}") != tree:
        stop("the commit is not what was tested. Nothing merged")
    git("switch", "-q", "dev")
    git("merge", "-q", "--no-ff", "-m", f"Merge {b} into dev", b)
    if rev("dev^{tree}") != tree or rev("dev^1") != base:
        stop("dev is not what was tested. Nothing pushed")
    with DONE.open("a", encoding="utf-8") as f:
        f.write(rev("dev") + "\n")
    if subprocess.run(["git", "-C", str(G.ROOT), "push", "-q", "origin", "dev"]).returncode:
        sys.exit(f"NOT FINISHED: {b} is merged into dev here, but not pushed. Run: git push origin dev, then: git branch -d {b}")
    git("branch", "-q", "-d", b)
    print(f"{b} is in dev ({rev('dev')[:7]}) and pushed")


def freeze():
    """No change in the live folder 15:15-16:00 ET on a trading day, 3 hours earlier on an early close."""
    os.environ["TRADER_HOME"] = tempfile.gettempdir()
    sys.path.insert(0, str(G.ROOT))
    from trader.common import close_clock, close_hm
    now = dt.datetime.now(ZoneInfo("America/New_York"))
    if close_hm(now.date()) and 15 * 60 + 15 <= close_clock(now) < 16 * 60:
        stop("no changes in the live folder from 15:15 to 16:00 (early close: 12:15 to 13:00)")


def live(*a):
    r = subprocess.run(["git", "-C", str(LIVE), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout.strip() if r.returncode == 0 else sys.exit(f"LIVE FOLDER: git {' '.join(a)} failed: {r.stderr.strip()}")


def to_main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        stop("only the user runs this, in a terminal window")
    if G.branch() != "dev" or G.staged_tree() != rev("HEAD^{tree}"):
        stop("the clone must be on dev without changes")
    synced()
    new, old = rev("dev"), rev("origin/main")
    here = live("rev-parse", "HEAD")               # older than main if an earlier release broke off before the live folder
    if new == old == here:
        stop("main and the live folder already are dev")
    if git("merge-base", new, old) != old:
        stop("main has something that dev doesn't have")
    known = DONE.read_text(encoding="utf-8").split() if DONE.exists() else []
    odd = [c[:7] for c in git("rev-list", "--first-parent", f"{old}..{new}").split() if c not in known]
    if odd:
        stop(f"dev has commits that did not go through this script: {', '.join(odd)}")
    lock(new)
    v, same = version(new), released_code(new)
    new_version(new)
    if live("branch", "--show-current") != "main" or live("status", "--porcelain", "--untracked-files=no") or git("merge-base", here, old) != here:
        stop("the live folder is not on main, or has changes")
    in_the_way = [f for f in changed(here, new, "--diff-filter=A") if (LIVE / f).exists()]
    if in_the_way:
        stop(f"the live folder has its own files with the names of new ones: {', '.join(in_the_way)}")
    freeze()
    tests(new, False)
    code = rev(f"{here}:trader") != rev(f"{new}:trader")
    down = int(v[1:]) < int(version(here)[1:])
    print(git("log", "--no-merges", "--format=  %h %s", f"{here}..{new}"), "\n  files: " + ", ".join(changed(here, new)))
    print("\n" + ("GitHub has it already, only the live folder is missing. " if new == old else "ROLLBACK. " if down else "") + f"{v}: dev {new[:7]} to main, GitHub and the live folder.")
    try:
        said = input(f"Type  yes {v}  to release: ").strip().lower()
    except EOFError:                               # Windows calls an empty input a terminal too
        said = ""
    if said != f"yes {v}":
        stop("no yes. Nothing changed")
    freeze()
    if not same:
        git("tag", v, new)
    r = subprocess.run(["git", "-C", str(G.ROOT), "push", "--atomic", "origin", f"{new}:refs/heads/main",
                        *([] if same else [f"refs/tags/{v}"])], capture_output=True, text=True)
    if r.returncode:
        if not same:
            git("tag", "-d", v)
        stop("push failed, nothing released: " + r.stderr.strip())
    print(f"{v} is on main and on GitHub. If the next step fails, the live folder still has the old version: run this command again.")
    live("fetch", "-q", "origin")
    live("merge", "-q", "--ff-only", new)
    git("branch", "-f", "main", new)
    print(f"{v} is on main, on GitHub and in the live folder ({new[:7]}).")
    if code:
        print("The running trader still has the old version. RESTART IT NOW:  python -m trader restart")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    what = {"dev": to_dev, "main": to_main}.get(sys.argv[1] if len(sys.argv) == 2 else "")
    if not what:
        sys.exit(__doc__)
    what()
