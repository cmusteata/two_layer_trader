"""release.py: commits, merges and pushes a build (no AI). It never starts, stops or restarts the trader: only the user does.

  python tools/release.py dev     on the build branch, everything staged, message in ../reports/<build>/message.txt
                                  needs: gate PASS and audit PASS (audit.py) for exactly this diff, the full suite, the replays,
                                  and no fault in the records and file sizes (records.py check; for a rollback only printed).
                                  Refuses a build with drafts (gate.py): that one needs the user's yes
  python tools/release.py main    USER ONLY, in a terminal window. Asks for one typed yes; before it nothing is changed.
                                  trader/ changes: "Trading changes: r173 -> r174. The running trader keeps the old version until you
                                  restart it", the answer is  yes r174
                                  else: "Trading stays r173, no restart", the answer is  yes
                                  Capitals and extra spaces don't matter. "no" or nothing ends it. Anything else is a typo: it asks
                                  again, without new tests, and ends after the third
                                  on dev: dev -> main, tag, push, live folder
                                  on a build branch: the whole way. Checks what `dev` checks, gate and audit always; shows the changed
                                  sentences of the drafts; after the yes: drafts into the clone, approved in the lock, dev, main, live

It ends when the new files are in the live folder. If trader/ changed there, it shows the command to restart, for the user to type: until then
the running trader has the old version. A failure after the yes: it stops, and says what is done, what isn't, and how to go on.
Without gate and audit go only, with `dev`: text (.md files, not RULES.md), and trader/ (with its RULES.md) exactly as in a released version.
The second is a rollback: a build branch with `git restore --source=rNN --staged --worktree trader RULES.md` (from r174 on also the
agents' files, `*/RULES.md`, from the same version; for r173 and older they stay as they are, those versions don't have them), then dev, then main.
"""
import datetime as dt, difflib, hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate as G
import records
from gate import git

LIVE, LOCK = G.WORK.parent / "two_layer_trader", G.WORK / "lock/tools/lock.py"
DONE = G.WORK / "reports/released_to_dev.txt"      # the merges into dev that this script made
TRADER = [str(LIVE / ".venv/Scripts/python.exe"), "-m", "trader"]


def stop(why):
    sys.exit(f"refused: {why}")


def rev(x):
    return git("rev-parse", "--verify", "-q", x, ok=False)


def ask_lock(*a):
    return subprocess.run([sys.executable, "-I", str(LOCK), *a, f"repo={G.ROOT}"], capture_output=True, text=True, encoding="utf-8", errors="replace")


def lock(ref, may=()):
    """Which files in `may` (drafts) the user has not approved yet in this form. Anything else that is not approved stops.
    ref "": what is staged, on disk and in the memory notes, as the commit hook sees it."""
    r = ask_lock("check", ref)
    names = re.findall(r"^LOCK: (.+) is (?:new|changed) and not approved by the user$", r.stdout, re.M)
    if r.returncode and (not names or set(names) - set(may) or len(r.stdout.strip().split("\n")) != len(names) + 1):
        stop("the lock says no:\n" + r.stdout + r.stderr)
    return names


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


def records_good(only_print, drafts=None):
    folder, sizes, _ = records.check(drafts=drafts)
    bad = "\n".join(folder + sizes)
    if bad and not only_print:
        stop("records.py check:\n" + bad)
    print(f"records.py check, not good, but a rollback goes on:\n{bad}" if bad else "records: ok")


def synced():
    git("fetch", "-q", "origin")
    if rev("dev") != rev("origin/dev"):
        stop("dev here and on GitHub differ")


def a_build(base, tree):
    """The file with the commit message, if there is something to release."""
    msg = G.folder() / "message.txt"
    if not changed(base, tree):
        stop("nothing changed")
    if not msg.exists():
        stop(f"no commit message in {msg}")
    return msg


def passed(base, tree):
    """Gate PASS and audit PASS for exactly this diff."""
    out, this = G.folder(), G.diff_id(base, tree)
    f = out / "gate.json"
    g = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    if (g.get("id"), g.get("verdict")) != (this, "PASS"):
        stop(f"no gate PASS for this diff ({this})")
    said = {p.name: p.read_text(encoding="utf-8-sig", errors="replace").split("\n")[0].strip() for p in sorted(out.glob("audit*.md"))}
    odd = [n for n, x in said.items() if not re.fullmatch("(PASS|FAIL|NOT FINISHED) [0-9a-f]{12}", x)]
    if odd:
        stop(f"unclear first line (not PASS, FAIL or NOT FINISHED with an id) in {', '.join(odd)} in {out}. The user decides what happens with it")
    if f"FAIL {this}" in said.values() or f"PASS {this}" not in said.values():
        stop(f"no audit PASS for this diff ({this}), or a FAIL")


def to_dev():
    b = G.branch()
    if not re.match(r"(build|docs)/", b):
        stop("not on a build/ or docs/ branch")
    if G.drafts():
        stop("this build has drafts, which need the user's yes: only the user releases it, on this branch, with `main`")
    tree = G.staged_tree()
    synced()
    base = G.base_commit()
    msg = a_build(base, tree)
    lock(tree)
    new_version(tree)
    if to_audit(base, tree):
        passed(base, tree)
    else:
        print("no audit needed: text, or the code of a released version")
    back = any(f.startswith("trader/") for f in changed(base, tree)) and released_code(tree)
    records_good(back)
    tests(tree, not back)                          # an older version doesn't know the newer replays
    merge(b, base, tree, msg)
    push_dev(b)


def merge(b, base, tree, msg):
    git("commit", "-q", "-F", str(msg))
    if rev("HEAD^{tree}") != tree:
        stop("the commit is not what was tested. Nothing merged")
    git("switch", "-q", "dev")
    git("merge", "-q", "--no-ff", "-m", f"Merge {b} into dev", b)
    if rev("dev^{tree}") != tree or rev("dev^1") != base:
        stop("dev is not what was tested. Nothing pushed")
    with DONE.open("a", encoding="utf-8") as f:
        f.write(rev("dev") + "\n")


def push_dev(b):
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


MARK = re.compile(r"\s*([-*+]\s|[>#|]|---|```|\d+[.)]\s|[a-z]+: )")                 # a line that begins something new
SENTENCE = re.compile(r""".+?(?:[.!?][)"'*`]*\s+(?=["'(`*\[]*[A-Z0-9])|(?<=\s)\|\s+|\Z)""", re.S)     # or a cell of a table


def sentences(t):
    """[(where, the sentence on one line, its exact text)]. The exact texts together are the whole file."""
    blocks, fresh, head, out = [], True, "", []
    for line in re.findall(r"[^\n]*\n|[^\n]+", t):
        if not blocks or line.strip() and (fresh or MARK.match(line)):
            blocks.append("")
        blocks[-1] += line
        fresh = not line.strip() or line.lstrip()[0] in "#|"
    for b in blocks:
        head = b.strip() if b.startswith("#") else head
        row = re.match(r"\|\s*([^|]*?)\s*\|", b)
        out += [(row[1] if row else head, " ".join(x.split()), x) for x in SENTENCE.findall(b)]
    return out


def show(name, old, new):
    """The changed sentences, old next to new. Nothing that is unchanged, but it says when something can't be seen here."""
    a, b, spaces = sentences(old), sentences(new), 0
    line = lambda us: "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in " ".join(u[1] for u in us)) or "(nothing)"
    print(f"\n=== {name}{'' if old else '  (new file)'}")
    for op, i, j, k, m in difflib.SequenceMatcher(None, [u[1] for u in a], [u[1] for u in b], autojunk=False).get_opcodes():
        if op == "equal":
            spaces += sum(x[2] != y[2] for x, y in zip(a[i:j], b[k:m]))
        else:
            at = line([(0, (b[k:m] or a[i:j])[0][0] or "at the top")])
            print(f"[{at}]\n  OLD: {line(a[i:j])}\n  NEW: {line(b[k:m])}")
    if spaces:
        print(f"Only line breaks or spaces differ at {spaces} other places.")


def state():
    """Only reads: the trader command without a word after it, in the live folder, with its own Python. freeze() points this process to an empty
    folder: that must not get there."""
    try:
        r = subprocess.run(TRADER, cwd=LIVE, env={k: x for k, x in os.environ.items() if not k.upper().startswith("TRADER_")}, capture_output=True,
                           stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", timeout=60)
        m = re.search(r"^Trader:\s+(RUNNING|STARTING|NOT RESPONDING|STOPPED)\b", r.stdout, re.M)
    except (OSError, subprocess.TimeoutExpired):
        m = None
    return f"The trader is {m[1]} now." if m else "It is NOT KNOWN whether the trader is running now."


def put(texts, tree):
    """The drafts into the clone, staged: exactly what was tested."""
    for n in texts:
        git("update-index", "--add", "--cacheinfo", f"100644,{rev(f'{tree}:{n}')},{n}")
    git("checkout-index", "-f", "-u", "--", *texts)
    if git("write-tree") != tree or G.staged_tree(again=True) != tree:
        stop("the clone is not what was tested")


def approve(names, texts, tree):
    """With the lock's own command. The codes come from the texts that were shown, so it takes no other ones."""
    code = lambda n: hashlib.sha256(f"{n}\n{texts[n].decode('utf-8')}".encode("utf-8")).hexdigest()[:10]
    r = ask_lock("approve", *(x for n in names for x in (n, code(n))))
    if r.returncode:
        stop("the lock did not approve:\n" + r.stdout + r.stderr)
    lock(tree), lock("")


def merge_or_undo(b, base, tree, msg):
    try:
        merge(b, base, tree, msg)
    except BaseException:
        if rev("dev") == base:                     # nothing is merged: back to the staged build, so that a new run can go on
            for a in (("merge", "--abort"), ("switch", "-q", b), ("reset", "-q", "--soft", base)):
                git(*a, ok=False)
            good = (G.branch(), rev("HEAD"), git("write-tree", ok=False)) == (b, base, tree)
            print(f"The clone is {'back' if good else 'NOT back'} on {b}, everything staged, without a commit.")
        raise


def push_main(v, new, same):
    if not same:
        git("tag", v, new)
    r = subprocess.run(["git", "-C", str(G.ROOT), "push", "--atomic", "origin", f"{new}:refs/heads/main",
                        *([] if same else [f"refs/tags/{v}"])], capture_output=True, text=True)
    if r.returncode:
        if not same:
            git("tag", "-d", v)
        stop("push failed, main is unchanged: " + r.stderr.strip())


def to_live(new):
    live("fetch", "-q", "origin")
    freeze()
    live("merge", "-q", "--ff-only", new)
    if live("rev-parse", "HEAD") != new:
        stop("the live folder is not what was released")
    git("branch", "-f", "main", new)


def go(steps):
    """[(what is true afterwards, how, what to do if it fails: a text, or a function that gives it)]"""
    for i, (what, do, then) in enumerate(steps):
        try:
            do()
        except BaseException as e:                 # also Ctrl+C
            print(f"\nSTOPPED: {str(e) or repr(e)}",
                  *(f"  done:      {w}" for w, _, _ in steps[:i]), f"  FAILED:    {what}", *(f"  not done:  {w}" for w, _, _ in steps[i + 1:]),
                  f"How to go on: {then() if callable(then) else then}", sep="\n")
            sys.exit(1)
        print(f"done: {what}", flush=True)


def ask(code, was, v):
    """The user's typed yes. A typo costs nothing: it asks again, three typos end it."""
    want = f"yes {v}" if code else "yes"
    print(f"Trading changes: {was} -> {v}. The running trader keeps the old version until you restart it" if code else f"Trading stays {v}, no restart")
    for _ in range(3):
        try:
            said = " ".join(input(f"Type  {want}  to release, or  no : ").lower().split())
        except EOFError:                           # Windows calls an empty input a terminal too
            said = ""
        if said == want:
            return
        if said in ("", "no"):
            stop("no yes. Nothing changed")
        print(f"Not understood: {said!r}. Expected:  {want}")
    stop("three typos, no yes. Nothing changed")


def to_main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        stop("only the user runs this, in a terminal window")
    b = G.branch()
    build = b.startswith("build/")
    if not build and (b != "dev" or G.staged_tree() != rev("HEAD^{tree}")):
        stop("the clone must be on dev without changes, or on the branch of a build that waits for the user's yes")
    synced()
    base, old = G.base_commit() if build else rev("dev"), rev("origin/main")
    new, texts = (G.staged_tree(again=True), G.drafts()) if build else (base, {})       # a build has no commit yet, only its tree
    here = live("rev-parse", "HEAD")               # older than main if an earlier release broke off before the live folder
    by_hand = f"in {LIVE}:  python -m trader restart"
    if new == old == here:
        stop(f"main and the live folder already are dev. If the running trader still has an older version, {by_hand}")
    if git("merge-base", base, old) != old:
        stop("main has something that dev doesn't have")
    known = DONE.read_text(encoding="utf-8").split() if DONE.exists() else []
    odd = [c[:7] for c in git("rev-list", "--first-parent", f"{old}..{base}").split() if c not in known]
    if odd:
        stop(f"dev has commits that did not go through this script: {', '.join(odd)}")
    if build:
        msg, this = a_build(base, new), G.diff_id(base, new)
        passed(base, new)
        records_good(False, texts)
        lock("", texts)                            # else the commit would be refused after the yes
    waiting = lock(new, texts)
    v, same = version(new), released_code(new)
    new_version(new)
    if live("branch", "--show-current") != "main" or live("status", "--porcelain", "--untracked-files=no") or git("merge-base", here, old) != here:
        stop("the live folder is not on main, or has changes")
    in_the_way = [f for f in changed(here, new, "--diff-filter=A") if (LIVE / f).exists()]
    if in_the_way:
        stop(f"the live folder has its own files with the names of new ones: {', '.join(in_the_way)}")
    freeze()
    tests(new, build)
    code = rev(f"{here}:trader") != rev(f"{new}:trader")
    was = version(here)
    down = int(v[1:]) < int(was[1:])
    for n in texts:
        show(n, git("show", f"{base}:{n}", raw=True).decode("utf-8", "replace") if rev(f"{base}:{n}") else "", texts[n].decode("utf-8"))
    print("\n" + git("log", "--no-merges", "--format=  %h %s", f"{here}..{base}"), *([f"  {b}: {msg.read_text(encoding='utf-8').splitlines()[0]}"] if build else []),
          "  files: " + ", ".join(f for f in changed(here, new) if f not in texts), sep="\n")
    print("\n" + ("GitHub has it already, only the live folder is missing. " if new == old else "ROLLBACK. " if down else "")
          + f"{v} (live now: {was}): {f'{b} to dev,' if build else f'dev {new[:7]} to'} main, GitHub and the live folder."
          + (f" Your yes also approves the texts above in the lock: {', '.join(waiting)}." if waiting else ""))
    if code:
        print(state())
    ask(code, was, v)
    freeze()
    if (G.base_commit(), G.staged_tree(again=True), G.diff_id(base, new)) != (base, new, this) if build else (G.branch(), rev("dev")) != ("dev", new):
        stop("something changed in the clone or the report folder meanwhile. Nothing changed by this script")
    if build:
        passed(base, new)
    again, steps = "run the same command again, it goes on from here and asks for the yes again.", []
    if texts:
        undo = f"git restore --source=HEAD --staged --worktree -- {' '.join(texts)}"
        steps.append((f"the new texts are in the clone, staged: {', '.join(texts)}", lambda: put(texts, new), f"{again} If it says 'not staged', first: {undo}"))
    if waiting:
        steps.append((f"approved in the lock: {', '.join(waiting)}", lambda: approve(waiting, texts, new), again))
    if build:
        steps += [(f"{b} is merged into dev here", lambda: merge_or_undo(b, base, new, msg), f"when the clone is on {b}, {again}"),
                  ("dev is on GitHub", lambda: push_dev(b), f"git push origin dev, then git branch -d {b}, then {again}")]
    released = "everything is released." + (f" The running trader still has the old version. To restart it, type {by_hand}\n"
                                            "A restart also STARTS a trader that is stopped." if code else "")

    def live_failed():
        """The new files can be there all the same: then only the restart is missing."""
        r = subprocess.run(["git", "-C", str(LIVE), "rev-parse", "HEAD"], capture_output=True, text=True)
        return released if r.returncode == 0 and r.stdout.strip() == rev("dev") else again

    steps += [(f"{v} is on main and on GitHub", lambda: push_main(v, rev("dev"), same), again),
              ("the live folder has it", lambda: to_live(rev("dev")), live_failed)]
    go(steps)
    print(f"{v} is on main, on GitHub and in the live folder ({rev('dev')[:7]}): {released}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    what = {"dev": to_dev, "main": to_main}.get(sys.argv[1] if len(sys.argv) == 2 else "")
    if not what:
        sys.exit(__doc__)
    what()
