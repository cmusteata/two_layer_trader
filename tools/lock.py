"""lock.py: protects the instructions. Compares them with the versions the user approved.

  python tools/lock.py check [commit]       exit 1 if a protected file differs from its approved version
  python tools/lock.py show                 what changed, and the code that approves exactly that version
  python tools/lock.py approve <file> <code> [<file> <code> ...]  USER ONLY (a deny rule blocks it for Claude)
  python tools/lock.py install              checks every commit, merge and push in this clone

Without a commit it reads both what is staged and the files on disk. Approved copies are kept outside the repo, in ../lock.
After the first approval, use the approved copy (../lock/tools/lock.py) for everything; repo=<folder> names the repo to check.
"""
import difflib, hashlib, os, re, subprocess, sys
from pathlib import Path


def git(*a, none=0):                               # none: the exit code that means "nothing found"
    r = subprocess.run(["git", *a], capture_output=True)
    if r.returncode not in (0, none):
        sys.exit("lock: git " + " ".join(a) + " failed: " + r.stderr.decode("utf-8", "replace").strip())
    return r.stdout if r.returncode == 0 else b""


HERE = Path(__file__).resolve().parents[1]         # a repo, or the store when this is the approved copy
REPO = [x[5:] for x in sys.argv[1:] if x.startswith("repo=")]
if REPO:
    os.chdir(REPO[0])
elif (HERE / ".git").exists():
    os.chdir(HERE)
ROOT = Path(git("rev-parse", "--show-toplevel").decode("utf-8").strip())
os.chdir(ROOT)
STORE = HERE.parent / "lock" if (HERE / ".git").exists() else HERE
SCRIPTS = (".py", ".ps1", ".psm1", ".sh", ".cmd", ".bat", ".json", ".yml", ".yaml", ".js", ".vbs")
NAMES = ("claude.md", "claude.local.md", "agents.md", "rules.md", ".mcp.json")


def protected(p):
    parts = p.lower().split("/")
    return parts[-1] in NAMES or ".claude" in parts[:-1] or p.lower() == "tools/lock.py"


def names(raw):
    return [p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p]


def files(ref):
    return names(git("ls-tree", "-r", "--name-only", "-z", ref) if ref else git("ls-files", "-z"))


def plain(b):
    utf16 = b[:2] in (b"\xff\xfe", b"\xfe\xff")
    return (b.decode("utf-16", "replace") if utf16 else b.decode("utf-8", "surrogateescape")).replace("\r\n", "\n")


def text(ref, p):
    return plain(git("show", f"{ref}:{p}"))


def notes():
    """Claude's memory notes about this project: outside the repo, so always read from disk."""
    base = Path.home() / ".claude" / "projects"
    return {"~memory/" + f.relative_to(base).as_posix(): plain(f.read_bytes())
            for d in ("*two-layer-trader", "*trader-work-repo") for f in base.glob(d + "/memory/**/*") if f.is_file()}


def approved():
    return {f.relative_to(STORE).as_posix(): plain(f.read_bytes())
            for f in STORE.rglob("*") if f.is_file()} if STORE.exists() else {}


def code(p, t):
    return hashlib.sha256(f"{p}\n{t}".encode("utf-8", "surrogateescape")).hexdigest()[:10]


def changes(ref):
    """{file: (approved text or None, new text or None)} for every protected file that differs."""
    old, new = approved(), {p: text(ref, p) for p in files(ref) if protected(p)}
    if ref:
        old = {p: t for p, t in old.items() if not p.startswith("~memory/")}
    else:
        new |= notes()
    return {p: (old.get(p), new.get(p)) for p in sorted(set(old) | set(new)) if old.get(p) != new.get(p)}


def on_disk():
    """Protected files whose text on disk is not approved: Claude reads those, staged or not."""
    old = {p: t for p, t in approved().items() if not p.startswith("~memory/")}
    seen = {p for p in names(git("ls-files", "-z", "-c", "-o", "--exclude-standard")) if protected(p)} | set(old)
    return sorted(p for p in seen if (plain((ROOT / p).read_bytes()) if (ROOT / p).is_file() else None) != old.get(p))


def key_leaks(ref):
    """Files that seem to run `claude -p` without removing the API key from the environment first."""
    bad = []                                       # selftest.py only checks the call with a fake program, it runs nothing
    hits = names(git("grep", "-l", "-z", "-i", *([] if ref else ["--cached"]), "-e", "claude", *([ref] if ref else []), none=1))
    hits = {p.removeprefix(f"{ref}:") if ref else p for p in hits} | {p for p in files(ref) if p.endswith((".ps1", ".psm1"))}
    for p in sorted(hits):
        if (p.endswith(SCRIPTS) or "." not in Path(p).name) and p not in ("trader/selftest.py", "LICENSE"):
            t = text(ref, p)
            if ("claude" in t.lower() and re.search(r"""(?<![\w-])(?<!mkdir )(-p|--print)(?=["'\s,\]]|$)""", t, re.M)
                    and not ("ANTHROPIC_API_KEY" in t and "ANTHROPIC_AUTH_TOKEN" in t)):
                bad.append(p)
    return bad


def main(a):
    cmd = a[0] if a else ""
    if cmd == "check":
        ref = a[1] if len(a) > 1 else ""
        ch, bad = changes(ref), key_leaks(ref)
        disk = [] if ref else [p for p in on_disk() if p not in ch]
        for p in disk:
            print(f"LOCK: {p} on disk is not the approved version (not staged)")
        for p, (o, n) in ch.items():
            print(f"LOCK: {p} is {'new' if o is None else 'removed' if n is None else 'changed'} and not approved by the user")
        for p in bad:
            print(f"LOCK: {p} seems to run `claude -p` without removing ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN")
        print("LOCK: refused. Stage the change, then see `python tools/lock.py show`." if ch or bad or disk else "LOCK: ok")
        return 1 if ch or bad or disk else 0
    if cmd == "show":
        done = (STORE / "tools/lock.py").exists()
        me = f"{(STORE if done else ROOT).as_posix()}/tools/lock.py approve repo={ROOT.as_posix()}"
        for p, (o, n) in changes("").items():
            print("".join(l if l.endswith("\n") else l + "\n" for l in difflib.unified_diff(
                (o or "").splitlines(True), (n or "").splitlines(True), f"approved/{p}", f"new/{p}")))
            print(f"To approve {p}:  ! python -I {me} {p} {code(p, n)}\n")
        return 0
    if cmd == "approve" and len(a) >= 3 and len(a) % 2:
        ch, pairs = changes(""), list(zip(a[1::2], a[2::2]))
        for p, c in pairs:                         # check them all first: one wrong code approves nothing
            if p not in ch:
                sys.exit(f"lock: {p} has no staged change to approve. Nothing approved.")
            if c != code(p, ch[p][1]):
                sys.exit(f"lock: wrong code, {p} is not the version you were shown. Nothing approved.")
            if not p.startswith("~memory/") and ch[p][1] != (plain((ROOT / p).read_bytes()) if (ROOT / p).is_file() else None):
                sys.exit(f"lock: {p} on disk differs from the staged version. Nothing approved.")
        for p, _ in pairs:
            f, n = STORE / p, ch[p][1]
            if n is None:
                f.unlink()
            else:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(n.encode("utf-8", "surrogateescape"))
            print(f"approved: {p}")
        return 0
    if cmd == "install":
        d, me = Path(git("rev-parse", "--absolute-git-dir").decode("utf-8").strip()) / "hooks", (STORE / "tools/lock.py").as_posix()
        top = f'#!/bin/sh\n# tools/lock.py\n[ -f "{me}" ] || {{ echo "LOCK: lock.py is not approved yet"; exit 1; }}\n'
        run = f'python -I "{me}" check'
        push = f'while read -r l sha r old; do\n  case "$sha" in *[!0]*) {run} "$sha" || exit 1;; esac\ndone\n'
        d.mkdir(exist_ok=True)
        for n, body in (("pre-commit", f"exec {run}\n"), ("pre-merge-commit", f"exec {run}\n"), ("pre-push", push)):
            if (d / n).exists() and "tools/lock.py" not in (d / n).read_text(encoding="utf-8"):
                sys.exit(f"lock: {d / n} already exists, not changed")
            (d / n).write_bytes((top + body).encode("utf-8"))
        print(f"installed: commit, merge and push checks in {d}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main([x for x in sys.argv[1:] if not x.startswith("repo=")]))
