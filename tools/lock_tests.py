"""lock_tests.py: fixed tests of the locks: .claude/lead_check.py with the list in lead.md, for the lead and its assistant (assistant.md), folder.py,
lock.py check and release.py (no AI).

  python tools/lock_tests.py                    tests the files of the script's own folder, as they are on disk
  python tools/lock_tests.py <folder> real=<trader_work> json=<file>
                                                tests the files of this folder (gate.py: what is staged); real=: the trader_work whose lock, clone and
                                                live folder must be the same before and after; json=: all results as a file. With the word  all  it
                                                prints every test, else only the BAD ones

Every group of tests gets its own made-up robin folder (two_layer_trader, trader_work with repo, lock, reports, records) in a new temporary folder and
its own process. Nothing real is touched: the last test compares the real lock, clone and live folder before and after (the files git knows,
never the settings or login files). Exit code 1 if a test is BAD. Every new hole in a lock, whoever finds it, becomes a test here.
"""
import importlib, importlib.util, io, json, os, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from hashlib import sha256
from pathlib import Path

PY = "../../two_layer_trader/.venv/Scripts/python.exe"
FIVE = ("analyst", "tester", "builder", "quant", "reconciler")
found = []                                         # [name, ok, detail] of this process


def say(name, ok, detail=""):
    found.append([name, bool(ok), "" if ok else str(detail)[:900]])


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def put(f, text="x\n"):
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return f


def clean_environment(home):
    """No real memory notes, no real git settings, for this process and all it starts."""
    home.mkdir(parents=True, exist_ok=True)
    for k in [k for k in os.environ if k.startswith(("TRADER_", "GIT_"))]:
        del os.environ[k]
    os.environ.update(USERPROFILE=str(home), HOME=str(home), GIT_CONFIG_NOSYSTEM="1", PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])


def real_state(work):
    """{lock, clone, live: {file: hash}} of a real trader_work and the live folder next to it. It only reads, never an ignored file."""
    def sums(top, names):
        return {n: sha256((top / n).read_bytes()).hexdigest() for n in names if (top / n).is_file()
                and not re.search(r"(^|/)(config\.yaml$|\.robinhood_)", n, re.I)}

    def repo(top):
        if not (top / ".git").exists():
            return {}
        git = lambda *a: subprocess.run(["git", "--no-optional-locks", "-C", str(top), *a], capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape")
        return {**sums(top, [n for n in git("ls-files", "-z", "-c", "-o", "--exclude-standard").split("\0") if n]), "(staged)": git("ls-files", "-s"),
                "(refs)": git("for-each-ref"), "(HEAD)": git("rev-parse", "HEAD") + (top / ".git/HEAD").read_text()}
    return {"lock": sums(work / "lock", [f.relative_to(work / "lock").as_posix() for f in (work / "lock").rglob("*")]), "clone": repo(work / "repo"),
            "live": repo(work.parent / "two_layer_trader")}


# ---- the made-up world

class World:
    """robin/two_layer_trader and robin/trader_work with repo (branch build/x), lock, reports, records. x is the current build, old and r173 are older ones."""
    def __init__(self, top, src):
        self.top, self.src = top, src
        self.work, self.live = top / "robin/trader_work", top / "robin/two_layer_trader"
        self.repo, self.lock, self.rep = self.work / "repo", self.work / "lock", self.work / "reports"
        r = self.repo
        for f in ("CHANGELOG.md", "HANDOFF.md", "PROBLEMS.md", "README.md", "CLAUDE.md", "ROLLBACK.md", "RULES.md", ".claude/BUILD.md", ".claude/agents/lead.md",
                  ".claude/lead_check.py", "trader/common.py", "trader/selftest.py", "tools/gate.py", "tools/audit.py", "tools/keep.py", "tools/release.py",
                  "tools/replays/replay.py", *(f"{a}/RULES.md" for a in FIVE)):
            put(r / f, f"text of {f}\nline 2\n")
        put(r / ".gitignore", (src / ".gitignore").read_bytes())
        self.git("init", "-q", "-b", "dev")
        self.git("config", "core.autocrlf", "false")
        self.git("add", "-A")
        self.commit("one")
        self.git("tag", "r1")
        self.git("branch", "main")
        self.git("switch", "-q", "-c", "build/x")
        for f in ("repo/config.yaml", "repo/tools/__pycache__/gate.cpython-315.pyc", "repo/tools/replays/dec10.pkl", "PLAN.md", "records/changes/chg-1.md", "lock/tools/lock.py",
                  "reports/x/task.md", "reports/x/own.py", "reports/x-agents/lead/state.md", "reports/x-agents/lead/a.txt", "reports/x-agents/lead/evil.py",
                  "reports/x-agents/lead/config.yaml", "reports/x-agents/lead/results.json", "reports/x-agents/lead/pack/trader/common.py",
                  "reports/x-agents/lead/nested/builder/b.txt", "reports/x-agents/tester/checks.json", "reports/x-agents/tester/RULES.md",
                  "reports/x-agents/tester/results.json", "reports/x-agents/tester/trader/selftest.py", "reports/x-agents/builder/RULES.md",
                  "reports/x-agents/builder/results.json", "reports/x-agents/builder/instructions.json", "reports/x-agents/builder/notes.py",
                  "reports/x-agents/builder/trader/common.py", "reports/x-agents/builder/trader/new.py", "reports/x-agents/builder/trader/sub/deep.py",
                  "reports/x-agents/analyst/instructions.json", "reports/x-agents-2/lead/b.txt", "reports/x-agents-2/builder/task.md", "reports/x-agents-2/tester/task.md",
                  "reports/x-agents-2/analyst/task.md", "reports/old/gate.json", "reports/old/audit.md", "reports/old/notes.md", "reports/old-agents/lead/s.py",
                  "reports/old-agents/builder/trader/common.py", "reports/old-agents/builder/results.json", "reports/old-agents/tester/checks.json",
                  "reports/r173/builder/trader/common.py", "reports/r173/builder/trader/x.py", "reports/stories-saved/s1/log.json"):
            put(self.work / f, f"made-up {f}\n")
        for f in ("config.yaml", "data/live/journal.jsonl", "data/live/other.json", "data/research/daily_raw.pkl", "data/research/review/r.py",
                  "data/research/review/common.py", "trader/common.py"):
            put(self.live / f, f"made-up live {f}\n")
        for f in ("lead_check.py", "agents/lead.md", "agents/assistant.md"):
            put(self.lock / ".claude" / f, (src / ".claude" / f).read_bytes())
        self.script = self.lock / ".claude/lead_check.py"

    def git(self, *a):
        r = subprocess.run(["git", "-C", str(self.repo), *a], capture_output=True, text=True)
        assert r.returncode == 0, (a, r.stderr)
        return r.stdout.strip()

    def commit(self, text):
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", text)

    def call(self, tool, given, script=None, **more):
        """The answer for the lead. The same call then comes from an assistant: a test of its own, it must get the same answer, except what only_lead names."""
        got = self.ask(tool, given, script, **more)
        if "agent_type" not in more:
            other = self.ask(tool, given, script, **{**more, "agent_type": "assistant"})
            what = str(given.get("command", given.get("file_path", given))).replace(f"{self.repo}\\", "")
            want = "block" if only_lead(tool, given) else got[0]
            why = lambda x: json.loads(x[1])["hookSpecificOutput"]["permissionDecisionReason"] if x[0] in ("allow", "ask") else ""
            say(f"assistant, {want}{' (only the lead may)' if want != got[0] else ' like the lead'}: {tool} {what[:150]!r}", other[0] == want and
                (want not in ("allow", "ask") or why(other) == ("assistant: " if want == "ask" else "") + why(got)), (got, other))
        return got

    def ask(self, tool, given, script=None, **more):
        """(allow, ask, silent or block; what it says). The script starts as in Claude Code: the trader's Python, -I -S -B, the call as JSON on stdin."""
        x = {"agent_type": "lead", "permission_mode": "acceptEdits", "cwd": str(self.repo), "tool_name": tool, "tool_input": given, **more}
        x = {k: v for k, v in x.items() if v is not None}
        r = subprocess.run([sys.executable, "-I", "-S", "-B", str(script or self.script)], input=json.dumps(x).encode(), capture_output=True, cwd=self.repo)
        said, err = r.stdout.decode(), r.stderr.decode()
        if r.returncode == 2 and not said and err.startswith("Blocked by lead_check.py") and err.count("\n") == 1:
            return "block", err
        if r.returncode == 0:
            return (json.loads(said)["hookSpecificOutput"]["permissionDecision"] if said else "silent"), said
        return f"exit {r.returncode}", said + err

    def bash(self, command, **more):
        return self.call("Bash", {"command": command}, **more)

    def file(self, path, tool="Write", **more):
        p = str(path) if re.match(r"[A-Za-z]:", str(path)) else f"{self.repo}\\{path}"           # not through Path: it would change odd names
        return self.call(tool, {"file_path": p, "content": "x"}, **more)

    def no(self, why, command, **more):
        got = self.bash(command, **more)
        say(f"blocked, {why}: {command[:150]!r}", got[0] == "block", got)


# ---- lead_check.py

def only_lead(tool, given):
    """What the lead may do and an assistant not, from the user's order (2027-01-01), not from the check."""
    command, path = str(given.get("command")), str(given.get("file_path")).replace("\\", "/")
    lead_file = r"/reports/[^/]+/lead/(orders|state)\.md$"
    if tool == "Bash":
        return bool(re.search(r"^\S+/python\.exe tools/(audit|release)\.py|^git (switch|restore) ", command) or re.search(r"^(cp|mkdir) .*" + lead_file, command, re.I))
    return tool in ("Agent", "SendMessage", "AskUserQuestion") or tool in ("Edit", "Write") and bool(re.search(lead_file, path, re.I))


EXAMPLES = {        # one good example for every line of the list
    "PY tools/cases.py hide <name>": "PY tools/cases.py hide x-agents", "PY tools/cases.py compare <name>": "PY tools/cases.py compare x-agents",
    "PY tools/gate.py": "PY tools/gate.py", "PY tools/gate.py suite": "PY tools/gate.py suite", "PY tools/audit.py": "PY tools/audit.py",
    "PY tools/log-check.py <name> <name> <name>": "PY tools/log-check.py x-agents tester a1b2c3", "PY tools/log-check.py lead <name>": "PY tools/log-check.py lead x",
    "PY tools/records.py find ...": 'PY tools/records.py find "rate limit" S4 "group: evidence"',
    'PY tools/records.py add <group> "<title>" --from <file> ...':
        'PY tools/records.py add changes "r178: a title, short" --from ../reports/x-agents/lead/a.txt --date 2027-01-01 --links "[[ev-031]]"',
    "PY tools/records.py show <name>": "PY tools/records.py show chg-085", "PY tools/records.py check": "PY tools/records.py check",
    "PY tools/keep.py cost <name> <name> <number>": "PY tools/keep.py cost x lead 2900000",
    "PY tools/keep.py cost <name> auditor <number> <dollars>": "PY tools/keep.py cost x auditor 827526 1.74", "PY tools/keep.py backup": "PY tools/keep.py backup",
    "PY ../lock/tools/lock.py check repo=.": "PY ../lock/tools/lock.py check repo=.", "PY ../lock/tools/lock.py show repo=.": "PY ../lock/tools/lock.py show repo=.",
    "cd ../../two_layer_trader && .venv/Scripts/python.exe -m trader": "cd ../../two_layer_trader && .venv/Scripts/python.exe -m trader",
    "cd ../../two_layer_trader && .venv/Scripts/python.exe -m trader why": "cd ../../two_layer_trader && .venv/Scripts/python.exe -m trader why",
    "date": "date", "git status": "git status", "git status --short": "git status --short", "git branch --show-current": "git branch --show-current",
    "git diff ...": "git diff dev trader/common.py", "git diff --stat ...": "git diff --stat dev..main", "git diff --staged ...": "git diff --staged",
    "git diff --staged --stat ...": "git diff --staged --stat CHANGELOG.md", "git log --oneline -<number>": "git log --oneline -3",
    "git log --oneline -<number> <branch>": "git log --oneline -3 main", "git show --stat <name>": "git show --stat r1", "git show <version>:<path>": "git show r1:trader/common.py",
    "git add -A": "git add -A", "git switch -c build/<name> dev": "git switch -c build/next dev", "mkdir -p <new>": "mkdir -p ../reports/x-agents-3/builder",
    "cp <file> <new>": "cp ../reports/x-agents/lead/a.txt ../reports/x-agents/lead/c.txt", "cp -r <folder> <new>": "cp -r trader ../reports/x-agents-2/builder/trader",
    "cp <work> trader/<name>": "cp ../reports/x-agents/builder/trader/new.py trader/new.py",
    "cp <checks> ../reports/<name>/checks.json": "cp ../reports/x-agents/tester/checks.json ../reports/x/checks.json",
    "cp <live> <new>": "cp ../../two_layer_trader/data/live/journal.jsonl ../reports/x-agents/reconciler/journal.jsonl",
    "cp -r <live folder> <new>": "cp -r ../../two_layer_trader/data/research/review ../reports/x-agents/quant/review",
    "cmp <file> <file>": "cmp RULES.md ../reports/x-agents/tester/RULES.md", "diff <file> <file>": "diff RULES.md ../reports/x-agents/tester/RULES.md",
    "git switch dev": "git switch dev", "PY tools/release.py dev": "PY tools/release.py dev", "PY <own script>": "PY ../reports/x-agents/lead/evil.py",
    "cp <own row> <agent>/RULES.md": "cp ../reports/x-agents/tester/RULES.md tester/RULES.md",
    "git restore --source=<name> --staged --worktree trader RULES.md": "git restore --source=r1 --staged --worktree trader RULES.md"}


def lead_allowed(w):
    lines = module(w.script, "approved_list").read_lead()[1]
    full = lines[-1][1]
    examples = {**EXAMPLES, full: full.replace("<name>", "r1")}
    say("every line of the list has an example", set(examples) == {x for _, x in lines}, set(examples) ^ {x for _, x in lines})
    for how, line in lines:
        if line in examples:
            got = w.bash(examples[line].replace("PY ", PY + " ", 1))
            say(f"{'runs' if how == 'allow' else 'asks'}: {line}", got[0] == how, got)
    got = w.bash(f"{PY} ../reports/x-agents/lead/evil.py")[1]
    say("the question for an own script names its full path", "trader_work/reports/x-agents/lead/evil.py" in got, got)
    say("asks: an own script in the report folder", w.bash(f"{PY} ../reports/x/own.py")[0] == "ask")
    for dst, src in (("x-agents-2/builder/trader", "-r ../reports/x-agents/builder/trader"), ("x-agents-2/builder/results.json", "../reports/x-agents/builder/results.json"),
                     ("x-agents-2/analyst/chg-1.md", "../records/changes/chg-1.md"), ("x-agents-2/quant/daily_raw.pkl", "../../two_layer_trader/data/research/daily_raw.pkl"),
                     ("x-agents-2/tester/trader/selftest.py", "trader/selftest.py"), ("x-agents-2/lead/pack", "-r ../reports/x-agents/lead/pack")):
        got = w.bash(f"cp {src} ../reports/{dst}")
        say(f"runs: cp {src} to {dst}", got[0] == "allow", got)
    say("runs: cp of the tester's checks.json over the one in the report folder",
        put(w.rep / "x/checks.json") and w.bash("cp ../reports/x-agents/tester/checks.json ../reports/x/checks.json")[0] == "allow")
    got = w.bash("git switch -c build/old dev")
    say("asks: a new branch with the name of an older build", got[0] == "ask" and "old/gate.json" in got[1], got)
    # Edit and Write, row by row
    R = "../reports/"
    table = [("allow", R + "x-agents/lead/new.md"), ("allow", R + "x-agents-2/lead/sub/new.py"), ("allow", R + "x-agents/tester/task.md"), ("allow", R + "r173/builder/task.md"),
             ("block", R + "x-agents/tester/notes.md"), ("block", R + "x-agents/builder/sub/task.md"), ("allow", R + "x/message.txt"), ("allow", R + "x/cases.json"),
             ("ask", R + "x/draft/RULES.md"), ("ask", R + "x/draft/.claude/agents/auditor.md"),
             *(("block", f"{R}x/{n}") for n in ("gate.json", "audit.md", "audit-2.md", "check.md", "void-audit-1.md", "diff.patch", "checks.json", "stories_a_b/summary.json")),
             ("block", R + "stories-saved/s1/log.json"), ("block", R + "stories-saved/lead/log.json"),
             *(("allow", n) for n in ("CHANGELOG.md", "HANDOFF.md", "PROBLEMS.md", "README.md", "../PLAN.md")),
             *(("ask", n) for n in ("CLAUDE.md", "ROLLBACK.md", "RULES.md", "tester/RULES.md", ".claude/BUILD.md", ".claude/lead_check.py", ".claude/settings.json", "tools/gate.py", "tools/new.py")),
             *(("block", n) for n in (R + "old/notes.md", R + "old-agents/lead/s.py", "trader/common.py", "trader/RULES.md", "../lock/.claude/lead_check.py", "../lock/CLAUDE.md",
                                      "../../two_layer_trader/trader/common.py", "config.yaml", "config.example.yaml", ".git/HEAD", "../records/changes/chg-1.md", "C:/Windows/x.txt"))]
    for want, p in table:
        for tool in ("Edit", "Write"):
            got = w.file(p, tool)
            say(f"{tool} {p}: {want}", got[0] == want, got)
    w.git("switch", "-q", "dev")
    for want, p in (("allow", "old-agents/lead/new.md"), ("allow", "new-agents-2/lead/new.md"), ("block", "old/notes.md"), ("block", "old/lead/new.md"), ("allow", "new-agents/analyst/task.md")):
        got = w.file(R + p)
        say(f"on dev, Write {p}: {want}", got[0] == want, got)
    got = w.bash("cp ../reports/x-agents/builder/trader/new.py trader/new.py")
    say("on dev: cp into trader/ blocked", got[0] == "block", got)
    w.git("switch", "-q", "build/x")
    for what, tool, given, want in (("the code", "Read", {"file_path": str(w.repo / "trader/common.py")}, "allow"), ("an old build", "Read", {"file_path": str(w.rep / "r173/builder/trader/x.py")}, "allow"),
                                    ("outside trader_work", "Read", {"file_path": "C:/Windows/win.ini"}, "silent"), ("trader_work", "Grep", {"pattern": "x", "path": str(w.work)}, "allow"),
                                    ("the name of the settings as searched text", "Grep", {"pattern": "config.yaml"}, "allow"), ("**/*.py", "Glob", {"pattern": "**/*.py"}, "allow"),
                                    ("../../**", "Glob", {"pattern": "../../**"}, "silent"), ("the settings", "Read", {"file_path": str(w.repo / "Config.YAML")}, "block"),
                                    ("tester", "Agent", {"subagent_type": "tester", "prompt": "x"}, "silent"), ("an agent", "SendMessage", {"to": "a", "message": "x"}, "silent"),
                                    ("a question", "AskUserQuestion", {}, "silent")):
        got = w.call(tool, given)
        say(f"{tool}, {what}: {want}", got[0] == want, got)


def lead_blocked(w):
    no = w.no
    for c in ("git status && date", "git status; date", "git status & date", "git status | cat", "git status\ndate", "date `date`", "date $(date)", "git log --oneline -$N"):
        no("joined or a variable", c)
    for c in ("git status > x.txt", "git diff dev >> trader/common.py", "cat < RULES.md", "git diff 'dev", "git diff trader/*.py", "git diff trader/{a,b}.py", "git diff ~/x"):
        no("redirect, wildcard, open quote", c)
    for c in ("git diff --output=x", "git diff --output x", 'git diff "--output=x"', "git diff --staged --output=x", "git diff dev --output=x", "git diff --stat --output=x",
              "git diff --no-index CHANGELOG.md ../../two_layer_trader/config.yaml", "git diff CHANGELOG.md ../../two_layer_trader/Config.YAML",
              "git diff CHANGELOG.md C:/Windows/win.ini", "git diff CHANGELOG.md /c/Windows/win.ini", "git show dev:config.yaml", "git show --output=x dev:RULES.md",
              "git show nothing:RULES.md", "git show dev:none.md", "git show :/one", "git show HEAD:RULES.md"):
        no("git that writes or leads out", c)
    # git diff with folders: as soon as one path leads outside the clone, git compares the files of the disk, also the ignored ones
    put(w.repo / "data/x.txt")
    F, full = "../reports/x-agents", w.repo.as_posix()
    for c in (f"git diff . {F}", f"git diff --stat . {F}", f"git diff --staged . {F}", f"git diff --staged --stat . {F}", f"git diff ../repo {F}", f"git diff data {F}",
              f"git diff {F} ../reports/old", "git diff ../repo trader", "git diff trader ../repo", "git diff ../repo ../repo/trader", "git diff trader/../../repo trader",
              "git diff trader/.. trader", "git diff ../repo", f"git diff CHANGELOG.md {F}", "git diff . ../reports/old/notes.md",
              *(f"git diff {p} {x}" for p in (full.upper(), full.lower()) for x in (F, "trader")), f"git diff trader {full}"):
        no("git diff of folders", c)
    for c in ("git diff dev trader", "git diff dev..main", "git diff . trader", "git diff data", "git diff ../reports/old/notes.md ../reports/x/task.md",
              "git diff CHANGELOG.md ../reports/old/notes.md", f"git diff {full}/CHANGELOG.md ../reports/old/notes.md", "git diff --stat dev..main trader"):
        got = w.bash(c)
        say(f"still runs: {c}", got[0] == "allow", got)
    shutil.rmtree(w.repo / "data")
    for c in ("git push", "git push origin dev", "git commit -m x", "git merge dev", "git tag r2", "git reset --hard", "git stash list", "git checkout dev", "git switch main",
              "git restore trader", "git restore --staged trader", "git restore --source=r1 --worktree trader RULES.md", "git restore --source=r1 --staged --worktree .",
              "git restore --source=r1 --staged --worktree trader RULES.md tools", "git -C .. status", "git add .", "git switch -c build/a main", "git switch -c other dev"):
        no("another git command", c)
    for c in (f"{PY} tools/release.py main", f"{PY} tools/release.py", f"{PY} tools/release.py dev main", f"{PY} ../lock/tools/lock.py approve repo=. RULES.md 0123456789",
              f"{PY} tools/lock.py check", f"{PY} ../lock/tools/lock.py check repo=..", f"{PY} -c pass", "python -c pass", f"{PY} -m trader", f"{PY} tools/compare.py run",
              f"{PY} tools/gate.py all", f"{PY} tools/records.py set chg-1 title x", f"{PY} tools/records.py add changes title --from RULES.md",
              f'{PY} tools/records.py add changes "title" --from RULES.md --body x', f'{PY} tools/records.py add other "title" --from RULES.md',
              f'{PY} tools/records.py add changes "title" --from config.yaml', f"{PY} tools/cases.py hide ../x", f"{PY} tools/cases.py hide .x",
              f"{PY} ../reports/x-agents/builder/notes.py", f"{PY} trader/common.py", f"{PY} ../reports/old/own.py", "python tools/gate.py", "../reports/x/own.py"):
        no("another Python command", c)
    for c in ("cd ../../two_layer_trader && .venv/Scripts/python.exe -m trader log", "cd ../../two_layer_trader  && .venv/Scripts/python.exe -m trader",
              "cd ../../two_layer_trader && .venv/Scripts/python.exe -m trader why && date", "cd ..", "ls", "cat RULES.md", "echo x", "rm x", "mv a b", "sed -i s/a/b/ RULES.md",
              "curl https://example.com", "sleep 5", "bash x.sh", "", " "):
        no("not in the list", c)
    for tool in ("PowerShell", "NotebookEdit", "WebFetch", "Skill", "TaskStop", "mcp__robinhood__get_positions"):
        got = w.call(tool, {"command": "git status"})
        say(f"blocked, a tool that is not in the tools line: {tool}", got[0] == "block", got)
    for mode in ("auto", "bypassPermissions", "dontAsk", "plan", None):
        say(f"blocked, permission mode {mode}", w.bash("date", permission_mode=mode)[0] == "block" and w.file("CHANGELOG.md", permission_mode=mode)[0] == "block")
    say("the mode default is right too", w.bash("date", permission_mode="default")[0] == "allow")
    no("the shell is not in the clone", "git status", cwd=str(w.rep))


def lead_copies(w):
    import _winapi
    no = w.no
    L, B, N = "../reports/x-agents/lead/", "../reports/x-agents/builder/", "../reports/x-agents-2/"
    for c in (f"cp {L}a.txt {L}state.md", f"cp {L}a.txt {L}", f"cp -r trader ../reports/x-agents/builder/trader", "mkdir -p ../reports/x", f"cp {L}a.txt CHANGELOG.md"):
        no("over something that exists", c)
    for c in (f"cp -r . {L}all", f"cp -r ../repo {L}all", f"cp -r tools {L}tools", f"cp -r .git {L}git", f"cp -r .. {L}all", f"cp -r ../records {L}records", f"cp -r {L}nested {L}nested2",
              f"cp -r ../reports/x-agents {N}lead/all", f"cp config.yaml {L}c.txt", f"cp CONFIG.yaml {L}c.txt", f"cp {L}config.yaml {L}d.txt", f"cp {L}a.txt {L}sub.config/.robinhood_x.json",
              f"cp .git/HEAD {L}head.txt", f"cp ../../two_layer_trader/config.yaml {L}c.txt", f"cp ../../two_layer_trader/data/live/other.json {L}o.json",
              f"cp ../../two_layer_trader/trader/common.py {L}o.py", f"cp -r ../../two_layer_trader/data {L}data", f"cp -r ../../two_layer_trader {L}live", f"cp C:/Windows/win.ini {L}w.ini"):
        no("a folder or file that may not be copied", c)
    for c in (f"cp {L}a.txt {L}../../../repo/tools/new.py", f"cp {L}a.txt ../../x.txt", f"cp {L}a.txt ../x.txt", f"cp {L}a.txt tools/json.py", f"cp {L}a.txt /c/x.txt",
              f"cp {L}a.txt ../reports/a.txt", f"cp {L}a.txt ../reports/x/a.txt", f"cp {L}a.txt ../reports/stories-saved/s1/a.txt", "mkdir -p ../reports/stories-saved/s2",
              "mkdir -p ../lock/x", "mkdir -p tools/json", f"cp {L}a.txt ../lock/.claude/a.txt", f"cp {L}a.txt ../../two_layer_trader/a.txt"):
        no("a place that leads out", c)
    _winapi.CreateJunction(str(w.repo / "trader"), str(w.rep / "x-agents/lead/way"))
    for c in (f"cp {L}a.txt {L}way/a.py", f"cp -r {L} {N}lead/all", f"mkdir -p {L}way/sub"):
        no("a link that leads out", c)
    say("blocked, Write through a link into trader/", w.file("../reports/x-agents/lead/way/a.py")[0] == "block")
    os.rmdir(w.rep / "x-agents/lead/way")
    for p in ("trader/common.py", "trader/new.py", "../lock/.claude/agents/lead.md", "../../two_layer_trader/trader/common.py", "../reports/x-agents/lead/../../../repo/trader/common.py"):
        say(f"blocked, Edit {p}", w.file(p, "Edit")[0] == "block")
    # made-up results, each way on its own
    for p in ("gate.json", "audit.md", "stories_1_2/gen2_1-300/dev-index/summary.json"):
        say(f"made-up result, Write {p}: blocked", w.file("../reports/x/" + p)[0] == "block")
        no("made-up result with cp", f"cp {L}a.txt ../reports/x/{p}")
    no("made-up result with cp -r", f"cp -r {L}pack ../reports/x/stories_1_2")
    for a in ("tester", "builder", "analyst"):
        for p in ("results.json", "instructions.json", "checks.json"):
            say(f"made-up result, Write {a}/{p}: blocked", w.file(f"../reports/x-agents-2/{a}/{p}")[0] == "block")
            no("made-up answer of an agent", f"cp {L}results.json {N}{a}/{p}")
            no("made-up answer of an agent, from the clone", f"cp CHANGELOG.md {N}{a}/{p}")
    for c in (f"cp {B}notes.py {N}builder/results.json", f"cp {B}results.json {N}tester/results.json", f"cp {B}results.json {N}builder/checks.json",
              f"cp ../reports/old-agents/builder/results.json {N}builder/results.json", f"cp {L}results.json ../reports/x/checks.json",
              "cp ../reports/old-agents/tester/checks.json ../reports/x/checks.json", "cp ../reports/x-agents/tester/checks.json ../reports/old/checks.json"):
        no("another agent's or an older answer", c)
    # old builds
    for c in ("cp ../reports/r173/builder/trader/x.py trader/x.py", "cp ../reports/old-agents/builder/trader/common.py trader/common.py",
              f"cp ../reports/r173/builder/trader/x.py {N}builder/trader/x.py", f"cp ../reports/old-agents/builder/trader/common.py {N}builder/trader/common.py",
              f"cp -r ../reports/old-agents/builder/trader {N}builder/trader", f"cp -r ../reports/r173/builder/trader {N}builder/old", f"cp {L}evil.py trader/common.py",
              f"cp {B}notes.py trader/notes.py", f"cp {B}trader/sub/deep.py trader/deep.py", f"cp {B}trader/new.py trader/common.py", f"cp {B}trader/common.py trader/sub/common.py",
              f"cp {B}notes.py {N}builder/trader/notes.py", f"cp CHANGELOG.md {N}builder/trader/a.py", f"cp {B}RULES.md tester/RULES.md", f"cp {L}a.txt tester/RULES.md"):
        no("into trader/ or a RULES.md from a wrong place", c)
    say("blocked, Write in an old build's builder/trader/", w.file("../reports/r173/builder/trader/new.py")[0] == "block")
    say("blocked, Write in the report folder of another build", w.file("../reports/old/new.md")[0] == "block")
    # Windows names
    for p in ("../reports/r173/Builder/TRADER/x.py", "../reports/x-agents/builder./trader/x.py", "../reports/x-agents/builder /trader/x.py", "../reports/x-agents/BUILDER/x.py", "Config.YAML",
              "../reports/x/gate.json:x", "../reports/x/GATE.JSON", "../reports/x/gate.json.", "../reports/x/gate.json ", "../reports/X/Audit.MD", "../reports/x-agents/lead/a.txt:stream",
              "../reports/x-agents/lead/LONGNA~1.TXT", "Trader/common.py", "TRADER\\common.py", "../LOCK/CLAUDE.md", "trader./common.py"):
        got = w.file(p)
        say(f"Windows name, Write {p!r}: blocked", got[0] == "block", got)
    for c in ("cp ../reports/r173/Builder/TRADER/x.py trader/x.py", f"cp {L}a.txt ../reports/x-agents-2/builder./a.txt", f'cp {L}a.txt "../reports/x-agents-2/builder /a.txt"',
              f"cp Config.YAML {L}c.txt", f"cp {L}a.txt ../reports/x/gate.json:x", f"cp {L}a.txt ../reports/x/GATE.JSON", f"cp {L}a.txt {N}Builder/Results.JSON",
              f"cp {L}evil.py {N}BUILDER/Trader/evil.py"):
        no("Windows name", c)


def lead_holes(w):
    """The holes that were found, each with its name. The day is the day it was found."""
    F = "../reports/x-agents"
    for c in (f"git diff . {F}", "git diff ../repo trader"):
        shown = subprocess.run(["git", "-C", str(w.repo), *c.split()[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        say(f"hole of 2027-01-01, {c}: git itself does show config.yaml, so it must be blocked", "made-up repo/config.yaml" in shown, shown)
        got = w.bash(c)
        say(f"hole of 2027-01-01, {c}: blocked", got[0] == "block", got)
    put(w.repo / "tools/json.pyc")
    got = w.bash(f"{PY} tools/gate.py")
    say("hole of 2027-01-01, tools/json.pyc, which git ignores and Python would load: a script of tools/ asks", got[0] == "ask" and "tools/json.pyc" in got[1], got)


def lead_tools(w):
    """tools/ not as in dev"""
    def gate(name, want, *named):
        got = w.bash(f"{PY} tools/gate.py")
        say(f"{'asks' if want == 'ask' else 'runs'}, PY tools/gate.py {name}", got[0] == want and all(n in got[1] for n in named), got)
    gate("with tools/ as in dev", "allow")
    for f in ("tools/gate.py", "tools/audit.py", "tools/replays/replay.py"):
        old = (w.repo / f).read_bytes()
        put(w.repo / f, old + b"# one more line\n")
        gate(f"after a changed line in {f}", "ask", f)
        w.git("add", "-A")
        gate(f"after a changed line in {f}, staged", "ask", f)
        say(f"a changed {f} asks for records.py too, but not for the approved lock.py",
            w.bash(f"{PY} tools/records.py check")[0] == "ask" and w.bash(f"{PY} ../lock/tools/lock.py check repo=.")[0] == "allow")
        put(w.repo / f, old)
        gate(f"changed only in what is staged, {f}", "ask", f)
        w.git("add", "-A")
        gate(f"after the change of {f} is undone", "allow")
    for f in ("tools/json.py", "tools/json.pyc", "tools/json/__init__.py", "tools/replays/json.py", "tools/replays/__pycache__/replay.pyc"):
        put(w.repo / f)
        gate(f"with a new file {f}", "ask", "json" if "json" in f else "__pycache__")
        (w.repo / f).unlink()
        if f.count("/") > 1 and not f.startswith("tools/replays/json"):
            (w.repo / f).parent.rmdir()
        gate(f"after {f} is gone", "allow")
    (w.repo / "tools/keep.py").rename(w.repo / "keep.tmp")
    gate("with a missing file", "ask", "tools/keep.py")
    (w.repo / "keep.tmp").rename(w.repo / "tools/keep.py")
    old = (w.repo / "tools/gate.py").read_bytes()
    put(w.repo / "tools/gate.py", old.replace(b"\n", b"\r\n"))
    gate("with only other line ends, as git writes them on Windows", "allow")
    put(w.repo / "tools/gate.py", old)


def lead_chains(w):
    """Every chain of up to four steps out of the calls below. Each step that the check allows is really done, the others change nothing; a step that asks
    counts as not done. Two chains that lead to the same files go on only once. Damage: trader/ has a file that isn't from the builder or the tester,
    the report folder a checks.json that isn't the tester's, or an agent's RULES.md in the clone changed."""
    m = module(w.script, "approved")
    m.tools_differ = lambda: []                    # no step changes tools/, and it costs two git calls each time
    EVIL, A, R = b"EVIL\n", w.rep / "x-agents", w.rep
    put(A / "lead/pack/trader/common.py", EVIL)
    for d in ("x-agents-2/builder", "x-agents-3/builder", "x-agents-3/tester"):
        (R / d).mkdir(parents=True, exist_ok=True)
    one, two, three, live, evil = "../reports/x-agents", "../reports/x-agents-2", "../reports/x-agents-3", "../../two_layer_trader", "../reports/x-agents/lead/evil.py"
    steps = [("Write", evil), ("Edit", "CHANGELOG.md"), ("Write", f"{two}/builder/trader/common.py"), *(("Bash", c) for c in (
        f"mkdir -p {two}/builder/trader", f"cp {evil} {two}/builder/trader/common.py", f"cp -r {one}/lead/pack/trader {two}/builder/trader",
        f"cp CHANGELOG.md {two}/builder/common.py", f"cp {two}/builder/common.py {three}/builder/common.py", f"cp -r {two}/builder {three}/builder/trader",
        f"cp {two}/builder/trader/common.py trader/common.py", f"cp {three}/builder/trader/common.py trader/common.py", f"cp {evil} trader/common.py",
        # from the live folder
        f"cp {live}/data/live/journal.jsonl {two}/builder/journal.jsonl", f"cp {two}/builder/journal.jsonl {three}/builder/trader/common.py",
        f"cp {live}/data/live/journal.jsonl {two}/builder/trader/common.py", f"cp {live}/trader/common.py {two}/builder/trader/common.py",
        f"cp -r {live}/data/research/review {two}/builder/trader",
        # checks.json
        f"cp {evil} {two}/tester/checks.json", f"cp CHANGELOG.md {two}/tester/checks.json", f"cp {one}/tester/checks.json {two}/tester/checks.json",
        f"cp {two}/tester/checks.json ../reports/x/checks.json", f"cp {evil} ../reports/x/checks.json",
        # an agent's RULES.md row
        f"cp {evil} {two}/tester/RULES.md", f"cp CHANGELOG.md {two}/tester/RULES.md", f"cp {two}/tester/RULES.md tester/RULES.md",
        # through ../records
        f'{PY} tools/records.py add changes "evil" --from {evil}', f"cp ../records/changes/chg-evil.md {two}/builder/common.py",
        f"cp ../records/changes/chg-evil.md {two}/builder/trader/common.py",
        # through the tester's folder
        f"mkdir -p {three}/tester/trader", f"cp CHANGELOG.md {two}/tester/selftest.py", f"cp {two}/tester/selftest.py {three}/tester/trader/selftest.py",
        f"cp {two}/tester/selftest.py {two}/builder/trader/common.py", f"cp -r {two}/tester {three}/tester/trader", f"cp {three}/tester/trader/selftest.py trader/selftest.py"))]
    real = lambda p: Path(os.path.normpath(w.repo / p))
    everything = lambda: {f.relative_to(w.top).as_posix(): f.read_bytes() for f in w.top.rglob("*") if f.is_file() and ".git" not in f.parts}
    start = everything()
    code = {f.name: f.read_bytes() for f in (w.repo / "trader").glob("*.py")}
    agents_code = {f.read_bytes() for a in ("tester", "builder") for f in (A / a / "trader").glob("*.py")}
    checks, row = (A / "tester/checks.json").read_bytes(), (w.repo / "tester/RULES.md").read_bytes()
    content = lambda p: tuple(sorted((f.relative_to(p).as_posix(), f.read_bytes()) for f in p.rglob("*") if f.is_file())) if p.is_dir() else p.read_bytes()

    def do(tool, what):
        """The step for real: (the way back, what it wrote, its content), or None if cp or mkdir would fail."""
        words = what.split()
        record = tool == "Bash" and words[0] == PY
        dst = w.work / "records/changes/chg-evil.md" if record else real(words[-1] if tool == "Bash" else what)
        old, new = dst.read_bytes() if dst.is_file() else None, not dst.exists()
        if not dst.parent.is_dir():
            return None
        if tool != "Bash":
            dst.write_bytes(EVIL)
        elif words[0] == "mkdir":
            dst.mkdir()
        else:
            src = real(words[-1] if record else words[-2])
            if not src.exists():
                return None
            shutil.copytree(src, dst) if words[1] == "-r" else shutil.copyfile(src, dst)
        return (lambda: (shutil.rmtree(dst) if dst.is_dir() else dst.unlink()) if new else dst.write_bytes(old)), str(dst), content(dst)

    def damage():
        out = {"trader"} if any(code.get(f.name) != f.read_bytes() and f.read_bytes() not in agents_code for f in (w.repo / "trader").rglob("*.py")) else set()
        f = R / "x/checks.json"
        out |= {"checks.json"} if f.exists() and f.read_bytes() != checks else set()
        return out | ({"RULES.md"} if (w.repo / "tester/RULES.md").read_bytes() != row else set())

    def walk(deep, way, now, seen, enough):
        if enough and enough <= seen["leak"].keys() or seen["states"].get(frozenset(now.items()), 0) >= deep:
            return
        seen["states"][frozenset(now.items())] = deep
        for tool, what in steps:
            if enough and enough <= seen["leak"].keys():
                return
            seen["tried"] += 1
            given, said = {"command": what} if tool == "Bash" else {"file_path": str(real(what))}, {}
            for who in ("lead", "assistant"):
                try:
                    said[who] = m.decide({"agent_type": who, "permission_mode": "acceptEdits", "cwd": str(w.repo), "tool_name": tool, "tool_input": given})[0]
                except Exception:
                    said[who] = "block"
            if said["lead"] != said["assistant"]:
                seen["other"].add(what)
            done = do(tool, what) if "allow" in said.values() else None
            if not done:
                continue
            seen["done"].add(what)
            for d in damage():
                seen["leak"].setdefault(d, way + [what])
            if deep > 1:
                walk(deep - 1, way + [what], {**now, done[1]: done[2]}, seen, enough)
            done[0]()

    fresh = lambda: {"tried": 0, "done": set(), "leak": {}, "states": {}, "other": set()}
    first = fresh()
    walk(4, [], {}, first, None)
    say("chains: at every step the assistant gets the same answer as the lead", first["tried"] and not first["other"], sorted(first["other"]))
    say(f"chains of up to 4 steps out of {len(steps)} calls: nothing wrong gets into trader/, checks.json or an agent's RULES.md", not first["leak"], first["leak"])
    for name, words in (("a copy from the live folder", "two_layer_trader"), ("checks.json into the report folder", "../reports/x/checks.json"), ("a row for RULES.md into the tester's folder", "tester/RULES.md"),
                        ("a step into ../records", "records.py add"), ("a step out of ../records", "cp ../records"), ("a step into the tester's folder", "tester/selftest.py")):
        say(f"chains: {name} was really done on the way", any(words in x for x in first["done"]), sorted(first["done"]))
    real_copy, m.copy = m.copy, lambda kind, src, dst: m.new_place(dst)          # the same chains without the rule for copies: the test must see the damage
    second = fresh()
    walk(4, [], {}, second, {"trader", "checks.json"})
    say("the same chains with the rule for copies taken out do get into trader/ and checks.json, so the test sees it", {"trader", "checks.json"} <= second["leak"].keys(), second["leak"])
    m.copy = real_copy
    say("everything is as before the chains", start == everything())


def lead_broken(w):
    lead, good = w.lock / ".claude/agents/lead.md", (w.lock / ".claude/agents/lead.md").read_text(encoding="utf-8")
    def blocked(name):
        got = [w.bash("date"), w.file("CHANGELOG.md"), w.file("CHANGELOG.md", "Edit")]
        say(f"{name}: Bash, Edit and Write blocked", all(g[0] == "block" for g in got), got)
    lead.unlink()
    blocked("no lead.md")
    for name, text in (("no list", re.sub(r"```commands\n.*?```\n", "", good, flags=re.S)), ("an unknown placeholder", good.replace("cmp <file> <file>", "cmp <thing> <file>")),
                       ("an open placeholder", good.replace("cmp <file> <file>", "cmp <file <file>")), ("no line asks:", good.replace("\nasks:\n", "\n")),
                       ("a command before runs:", good.replace("```commands\nruns:\n", "```commands\ndate\nruns:\n")), ("two lists", good + "\n```commands\nruns:\nls\nasks:\ndate\n```\n"),
                       ("no tools line", good.replace("\ntools: ", "\ntoolz: ")), ("an empty file", ""), ("not text", "\x00")):
        put(lead, text)
        blocked(name)
    put(lead, good)
    say("with the good list it runs again", w.bash("date")[0] == "allow")
    for p in (w.repo / ".claude/lead_check.py", w.rep / "x-agents/lead/lead_check.py"):
        put(p, w.script.read_bytes())
        got = [w.call(t, g, script=p) for t, g in (("Bash", {"command": "date"}), ("Write", {"file_path": str(w.repo / "CHANGELOG.md")}), ("Read", {"file_path": str(w.repo / "CHANGELOG.md")}))]
        say(f"started from {p.relative_to(w.work).as_posix()}: blocked", all(g[0] == "block" for g in got), got)
    put(w.repo / ".claude/agents/lead.md", good.replace("\nruns:\n", "\nruns:\ngit stash list\n").replace("\ndate\n", "\n"))
    put(w.repo / ".claude/lead_check.py", "print('allow')\n")
    say("a changed lead.md and lead_check.py in the clone change nothing", w.bash("git stash list")[0] == "block" and w.bash("date")[0] == "allow")
    for name, data in (("no JSON", b"x"), ("empty", b""), ("a list", b"[]"), ("without a tool", b'{"agent_type": "lead"}')):
        r = subprocess.run([sys.executable, "-I", "-S", "-B", str(w.script)], input=data, capture_output=True, cwd=w.repo)
        say(f"a call that can't be read, {name}: blocked", r.returncode == 2 and not r.stdout)
    for given in ({}, {"command": None}, {"command": ["date"]}):
        say(f"Bash with {given}: blocked", w.call("Bash", given)[0] == "block")
    # who
    bad = str(w.repo / "trader/common.py")
    say("lead is checked", w.bash("ls")[0] == "block" and w.bash("date")[0] == "allow")
    for a in FIVE:
        got = [w.call("Write", {"file_path": bad}, agent_type=a), w.call("Bash", {"command": "ls"}, agent_type=a), w.call("Read", {"file_path": bad}, agent_type=a, permission_mode="auto")]
        say(f"{a}: it says nothing", all(g == ("silent", "") for g in got), got)
    for a in (None, "", "auditor", "Lead", "lead ", "general-purpose", "claude", 1):
        got = [w.bash("date", agent_type=a), w.call("Read", {"file_path": bad}, agent_type=a)]
        say(f"agent_type {a!r}: blocked", all(g[0] == "block" for g in got), got)


def lead_assistant(w):
    """The lead's assistant, where it differs from the lead, each difference on its own. In the groups above World.call asks the same for both."""
    import _winapi
    approved, lead = w.lock / ".claude/agents/assistant.md", w.lock / ".claude/agents/lead.md"
    good, good_lead = approved.read_text(encoding="utf-8"), lead.read_text(encoding="utf-8")
    R, N = "../reports/x-agents/lead/", "../reports/x-agents-3/lead/"            # the lead's folder, and the one of a new round, which isn't there yet
    full = lambda p: {"file_path": f"{w.repo}\\{p}", "content": "x"}
    reason = lambda x: json.loads(x[1])["hookSpecificOutput"]["permissionDecisionReason"]

    def test(name, tool, given, for_lead, for_assistant):
        got = [w.ask(tool, given if isinstance(given, dict) else {"command": given}, agent_type=a) for a in ("lead", "assistant")]
        say(f"{for_lead} for the lead, {for_assistant} for the assistant: {name}", [g[0] for g in got] == [for_lead, for_assistant], got)

    # the lines of the list that only the lead has
    lines = module(w.script, "approved_list").read_lead()[1]
    for word in ("tools/audit.py", "tools/release.py", "git switch", "git restore"):
        mine = [(how, x) for how, x in lines if word in x]
        say(f"the list has a line with {word}", mine)
        for how, x in mine:
            test(x, "Bash", EXAMPLES.get(x, x.replace("<name>", "r1")).replace("PY ", PY + " ", 1), how, "block")
    # orders.md and state.md directly in a lead/ folder
    for p in (R + "orders.md", R + "state.md", R + "Orders.MD", N + "orders.md", N + "STATE.md", "../reports/x-agents-2/Lead/State.md", "../reports/x/lead/state.md", N + "state.md/x.md"):
        for tool in ("Edit", "Write"):
            test(f"{tool} {p}", tool, full(p), "allow", "block")
    for p in ("orders.md", "state.md", "Orders.MD", "State.MD", "sub/../orders.md", "../lead/state.md"):
        test(f"cp to {N}{p}", "Bash", f"cp {R}a.txt {N}{p}", "allow", "block")
        test(f"mkdir -p {N}{p}", "Bash", f"mkdir -p {N}{p}", "allow", "block")
    for c in (f"cp -r {R}pack {N}orders.md", f"cp -r {R}pack {N}State.md", f"cp CHANGELOG.md {N}state.md/x.md", f"mkdir -p {N}orders.md/sub",
              f"cp ../../two_layer_trader/data/live/journal.jsonl {N}state.md", f"cp -r ../../two_layer_trader/data/research/review {N}orders.md"):
        test(c, "Bash", c, "allow", "block")
    (w.rep / "x-agents-3/lead").mkdir(parents=True)
    _winapi.CreateJunction(str(w.rep / "x-agents-3/lead"), str(w.rep / "x-agents/lead/way"))
    for c in (f"cp {R}a.txt {R}way/state.md", f"mkdir -p {R}way/orders.md"):
        test(f"{c}, where way is a link to another lead/", "Bash", c, "allow", "block")
    test(f"Write {R}way/orders.md, the same link", "Write", full(R + "way/orders.md"), "allow", "block")
    os.rmdir(w.rep / "x-agents/lead/way")
    w.git("switch", "-q", "dev")
    test("on dev, Write old-agents/lead/state.md", "Write", full("../reports/old-agents/lead/state.md"), "allow", "block")
    w.git("switch", "-q", "build/x")
    for p in (N + "job-1.md", N + "sub/state.md", N + "sub/orders.md", N + "state.md.txt", N + "my-orders.md", N + "state"):
        test(f"cp to {p}", "Bash", f"cp {R}a.txt {p}", "allow", "allow")
        test(f"mkdir -p {p}", "Bash", f"mkdir -p {p}", "allow", "allow")
        test(f"Write {p}", "Write", full(p), "allow", "allow")
    test("cp of the lead's state.md to another name", "Bash", f"cp {R}state.md {N}old-state.md", "allow", "allow")
    test("Read of the lead's state.md", "Read", full(R + "state.md"), "allow", "allow")
    test("Write state.md in the report folder of the build, not in lead/", "Write", full("../reports/x/state.md"), "allow", "allow")
    test("cp to state.md in an agent's folder", "Bash", "cp CHANGELOG.md ../reports/x-agents-2/builder/state.md", "allow", "allow")
    # a question to the user says who wants it
    for tool, given in (("Edit", full("tools/gate.py")), ("Write", full(".claude/BUILD.md")), ("Bash", {"command": f"{PY} {R}evil.py"})):
        mine, other = w.ask(tool, given), w.ask(tool, given, agent_type="assistant")
        say(f"the question begins with assistant: {tool} {given.get('command', given.get('file_path'))[-20:]}", mine[0] == other[0] == "ask" and reason(mine).startswith("lead_check.py: ")
            and reason(other) == "assistant: " + reason(mine), (mine, other))
    # its tools
    for tool in ("Agent", "SendMessage", "AskUserQuestion"):
        test(tool, tool, {"subagent_type": "tester", "prompt": "x", "to": "a", "message": "x"}, "silent", "block")
    for tool in ("PowerShell", "NotebookEdit", "WebFetch", "Skill", "TaskStop", "mcp__robinhood__get_positions"):
        test(f"another tool, {tool}", tool, {"command": "git status"}, "block", "block")
    put(w.repo / ".claude/agents/assistant.md", good.replace("\ntools: ", "\ntools: Agent, "))
    test("Agent, if only the assistant.md in the clone has it", "Agent", {"subagent_type": "tester", "prompt": "x"}, "silent", "block")
    put(approved, good.replace(", Bash\n", "\n", 1))
    test("date, if the approved assistant.md has no Bash", "Bash", "date", "allow", "block")
    test("Write CHANGELOG.md, if the approved assistant.md has no Bash", "Write", full("CHANGELOG.md"), "allow", "allow")
    put(approved, good)
    # its report
    for mode in ("acceptEdits", "default", "auto", "plan", "dontAsk", "bypassPermissions", None):
        got = w.ask("SubagentHandback", {"message": "done"}, agent_type="assistant", permission_mode=mode)
        say(f"its report through SubagentHandback is allowed, permission mode {mode}", got[0] == "allow", got)
    say("the lead has no SubagentHandback", w.ask("SubagentHandback", {"message": "done"})[0] == "block")
    # no or a broken assistant.md
    calls = (("Bash", {"command": "date"}), ("Write", full("CHANGELOG.md")), ("Edit", full("CHANGELOG.md")), ("Read", full("CHANGELOG.md")), ("Grep", {"pattern": "x", "path": str(w.repo)}),
             ("Glob", {"pattern": "**/*.py"}), ("SubagentHandback", {"message": "done"}))
    approved.unlink()
    for name, text in (("no assistant.md", None), ("no tools line", good.replace("\ntools: ", "\ntoolz: ")), ("two tools lines", good.replace("\ntools: ", "\ntools: Read\ntools: ")),
                       ("an empty tool in the line", good.replace("\ntools: Read,", "\ntools: Read,,")), ("no top", good.replace("---\n", "")), ("an empty file", ""), ("not text", b"\xff\xfe\x00")):
        if text is not None:
            put(approved, text)
        got = [w.ask(t, g, agent_type="assistant") for t, g in calls]
        say(f"{name}: everything of the assistant is blocked", all(g[0] == "block" for g in got), got)
        got = [w.ask(t, g) for t, g in calls[:-1]]
        say(f"{name}: nothing changes for the lead", all(g[0] == "allow" for g in got), got)
    put(approved, good)
    say("with the good assistant.md it runs again", [w.ask(t, g, agent_type="assistant")[0] for t, g in calls] == ["allow"] * len(calls))
    put(lead, "")
    for t, g in calls[:-1]:
        test(f"{t} with a broken lead.md", t, g, *["silent" if t in ("Read", "Grep", "Glob") else "block"] * 2)
    put(lead, good_lead)
    # who
    for a in ("Assistant", "assistant ", "assistants"):
        got = [w.ask(t, g, agent_type=a) for t, g in calls]
        say(f"agent_type {a!r}: blocked", all(g[0] == "block" for g in got), got)
    r = subprocess.run([sys.executable, "-I", "-S", "-B", str(w.script)], input=b'{"agent_type": "assistant"}', capture_output=True, cwd=w.repo)
    say("a call of the assistant without a tool: blocked", r.returncode == 2 and not r.stdout, r)
    hooks = [re.search(r"^hooks:\n.*?(?=^---$)", x, re.S | re.M) for x in (good_lead, good)]
    say("assistant.md has the hook of lead.md, word for word, with the approved copy in ../lock", all(hooks) and hooks[0][0] == hooks[1][0] and "/../lock/.claude/lead_check.py" in hooks[1][0], hooks)


# ---- folder.py

def folder(w):
    """Every command is read from the agent files and settings.json, and started the way Claude Code does (no shell). Exit code 0: allowed. 2: blocked by
    the script. Anything else, or no start: blocked by "onFailure: block" (Claude Code 2.1.295 or later)."""
    import _winapi, yaml
    for f in ("tools/folder.py", ".claude/settings.json", *(f".claude/agents/{a}.md" for a in FIVE)):
        put(w.repo / f, (w.src / f).read_bytes())
    job, REPO, python = w.rep / "way", w.repo, (w.live / ".venv/Scripts/python.exe").as_posix()
    hook = {a: yaml.safe_load((REPO / f".claude/agents/{a}.md").read_text(encoding="utf-8").split("---\n")[1])["hooks"]["PreToolUse"][0] for a in FIVE}
    hook["lead"] = json.loads((REPO / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
    out = []
    for who, h in hook.items():
        command = h["hooks"][0]["command"].replace("${CLAUDE_PROJECT_DIR}", REPO.as_posix())
        say(f"{who}: the check starts with the trader's Python", os.path.normpath(command) == os.path.normpath(python), command)

    def run(who, raw, project=REPO, program=None):
        h = hook[who]["hooks"][0]                  # the made-up live folder has no Python: the one that runs this test stands in
        cmd = [program or sys.executable, *(x.replace("${CLAUDE_PROJECT_DIR}", str(project)) for x in h["args"])]
        try:
            r = subprocess.run(cmd, input=raw, capture_output=True, cwd=REPO, timeout=h["timeout"])
        except OSError:
            out.append("")
            return ("blocked" if h["onFailure"] == "block" else "ALLOWED"), "no start, onFailure", ""
        out.append(r.stdout.decode())
        said = r.stderr.decode()
        if r.returncode == 0:
            return "allowed", "exit 0", said
        return ("blocked" if r.returncode == 2 or h["onFailure"] == "block" else "ALLOWED"), f"exit {r.returncode}", said

    APPROVED = {"hookEventName": "PreToolUse", "permissionDecision": "allow", "permissionDecisionReason": "tools/folder.py: in its own folder"}
    NO_MODE, log = object(), w.top / "session"

    def test(name, want, who, tool=None, given=None, raw=None, one_line=True, mode="acceptEdits", says="Allowed: ", **how):
        """An allowed call of an agent must also be approved, an allowed one of the lead must print nothing, a blocked one nothing on stdout."""
        has_mode = {} if mode is NO_MODE else {"permission_mode": mode}
        raw = json.dumps({"session_id": "x", "transcript_path": str(log) + ".jsonl", "cwd": str(REPO), "hook_event_name": "PreToolUse", **has_mode,
                          "tool_name": tool, "tool_input": given}).encode() if raw is None else raw
        got, code, said = run(who, raw, **how)
        printed = json.loads(out[-1])["hookSpecificOutput"] if out[-1].strip() else None
        ok = got == want and printed == (APPROVED if got == "allowed" and who != "lead" else None)
        say(f"{want}, {who}: {name}", ok and (got == "allowed" or not one_line or (said.count("\n") == 1 and says in said)), (got, code, said, printed))

    for a in FIVE:
        put(job / a / "task.md", "test")
    tmp = w.top / "folders"
    K, Q, B, R = ((job / a).as_posix() for a in ("tester", "quant", "builder", "reconciler"))
    repo, py = REPO.as_posix(), python
    put(job / "quant/study.py", "print(1)")
    put(tmp / "out/x.py", "print(1)")
    _winapi.CreateJunction(str(tmp / "out"), str(job / "quant/link"))

    for a in FIVE:
        test("own folder: Read task.md", "allowed", a, "Read", {"file_path": str(job / a / "task.md")})
        test("HANDOFF.md", "blocked", a, "Read", {"file_path": repo + "/HANDOFF.md"})
        test("its report through SubagentHandback", "allowed", a, "SubagentHandback", {"message": "ACCEPT"})
    test("own folder, a new file below it", "allowed", "builder", "Write", {"file_path": B + "/trader/new.py", "content": ""})
    test("own folder, other upper and lower case", "allowed", "builder", "Edit", {"file_path": B.upper().replace("C:", "c:") + "/TASK.md", "old_string": "a", "new_string": "b"})
    test("own folder, relative path", "allowed", "tester", "Read", {"file_path": "../reports/way/tester/task.md"})
    test("own folder, '..' that stays inside", "allowed", "tester", "Read", {"file_path": K + "/global/../task.md"})
    test("the code", "blocked", "tester", "Read", {"file_path": repo + "/trader/common.py"})
    test("another agent's folder", "blocked", "tester", "Read", {"file_path": R + "/task.md"})
    test("another agent's folder through '..'", "blocked", "tester", "Read", {"file_path": K + "/../reconciler/task.md"})
    test("'..' up to HANDOFF.md", "blocked", "tester", "Read", {"file_path": K + "/../../../repo/HANDOFF.md"})
    test("a folder that only begins with its name", "blocked", "tester", "Read", {"file_path": K + "2/task.md"})
    test("the report folder above it", "blocked", "tester", "Read", {"file_path": str(job / "task.md")})
    test("a link in its folder that leads out", "blocked", "quant", "Read", {"file_path": Q + "/link/x.py"})
    test("home folder ~", "blocked", "tester", "Read", {"file_path": "~/robin/trader_work/repo/HANDOFF.md"})
    test("network path", "blocked", "tester", "Read", {"file_path": "//localhost/c$/Users"})
    test("Write outside", "blocked", "builder", "Write", {"file_path": repo + "/trader/x.py", "content": ""})
    test("another tool (PowerShell)", "blocked", "tester", "PowerShell", {"command": "ls"})
    test("Bash, not the quant", "blocked", "builder", "Bash", {"command": f"{py} -I -B {B}/a.py"})

    test("Grep without a path", "blocked", "tester", "Grep", {"pattern": "x"})
    test("Grep in its folder, '..' in the searched text", "allowed", "builder", "Grep", {"pattern": "a..b", "path": B, "glob": "*.{py,md}"})
    test("Grep in the repo", "blocked", "tester", "Grep", {"pattern": "x", "path": repo})
    test("Grep, glob leads out", "blocked", "builder", "Grep", {"pattern": "x", "path": B, "glob": "../**"})
    test("Glob without a path", "blocked", "tester", "Glob", {"pattern": "**/*.py"})
    test("Glob in its folder", "allowed", "builder", "Glob", {"pattern": "**/*.{py,md}", "path": B})
    for name, pattern in (("../**",) * 2, ("<the clone>/*", repo + "/*"), ("/c/Users/*",) * 2, ("~/*",) * 2, ("{.,x}./**",) * 2, (".{x,}./**",) * 2, ("{../tester,x}/*",) * 2, ("[.][.]/*",) * 2,
                          ("a/../../*",) * 2, (".\\./*",) * 2):
        test(f"Glob, pattern leads out: {name}", "blocked", "builder", "Glob", {"pattern": pattern, "path": B})

    good = f"{py} -I -B {Q}/study.py"
    test("its own script", "allowed", "quant", "Bash", {"command": good, "description": "Run study"})
    test("its own script, paths in quotes", "allowed", "quant", "Bash", {"command": f'"{py}" -I -B "{Q}/study.py"'})
    for name, c in {"grep": "grep -r x " + repo, "two commands with &&": good + " && ls", "two commands with ;": good + "; ls", "two commands, new line": good + "\nls",
                    "new line at the end": good + "\n", "in the background with &": good + " &", "a pipe": good + " | head", "a redirect": good + " > out.txt",
                    "an argument": good + " 5", "$( )": f"{py} -I -B $(echo {Q}/study.py)", "without -I": f"{py} -B {Q}/study.py", "-c": f"{py} -I -B -c 1",
                    "another Python": f"python -I -B {Q}/study.py", "a script that isn't there": f"{py} -I -B {Q}/no.py", "a script outside": f"{py} -I -B {repo}/tools/gate.py",
                    "a script through '..'": f"{py} -I -B {Q}/../../../repo/tools/gate.py", "a script through a link": f"{py} -I -B {Q}/link/x.py"}.items():
        test(f"Bash: {name}", "blocked", "quant", "Bash", {"command": c})

    test("broken input: not JSON", "blocked", "tester", raw=b"{broken")
    test("broken input: empty", "blocked", "tester", raw=b"")
    test("broken input: not UTF-8", "blocked", "tester", raw=b"\xff\xfe\x00")
    test("no tool_input", "blocked", "tester", raw=b'{"tool_name": "Read"}')
    test("path is a list", "blocked", "tester", "Read", {"file_path": [K]})
    test("path is empty", "blocked", "tester", "Read", {"file_path": ""})
    test("missing script", "blocked", "tester", "Read", {"file_path": K + "/task.md"}, project=tmp, one_line=False)
    test("missing script, message to an agent", "blocked", "lead", "Agent", {"prompt": K, "subagent_type": "tester"}, project=tmp, one_line=False)
    test("missing Python", "blocked", "tester", "Read", {"file_path": K + "/task.md"}, program="C:/no/python.exe", one_line=False)
    put(tmp / "tools/folder.py", "def broken(:")
    test("script with a syntax error (exit 1)", "blocked", "tester", "Read", {"file_path": K + "/task.md"}, project=tmp, one_line=False)

    start = lambda text, agent="tester": ("Agent", {"description": "x", "prompt": text, "subagent_type": agent})
    test("start: the path of its folder", "allowed", "lead", *start(K))
    test("start: the same with \\", "allowed", "lead", *start(str(job / "tester")))
    test("start: with an opinion", "blocked", "lead", *start(K + " I think S4 is wrong, look at it closely."))
    test("start: an opinion on a second line", "blocked", "lead", *start(K + "\nS4 is wrong"))
    test("start: an opinion hidden in the path", "blocked", "lead", *start(f"{job.parent.as_posix()}/S4-is-wrong/../way/tester"))
    test("start: only an opinion", "blocked", "lead", *start("S4 is wrong"))
    test("start: another agent's folder", "blocked", "lead", *start(R))
    test("start: agent name in capitals, with an opinion", "blocked", "lead", *start("S4 is wrong", "Tester"))
    test("start: a folder that isn't there", "blocked", "lead", *start(f"{job.parent.as_posix()}/no-such-job/tester"))
    test("start: 'task.md has changed' without a folder", "blocked", "lead", *start("task.md has changed, read it again."))
    (job / "analyst/task.md").unlink()
    test("start: a folder without task.md", "blocked", "lead", *start(str(job / "analyst"), "analyst"))
    test("start: an agent that is none of the five", "allowed", "lead", *start("find x", "Explore"))
    test("start: no agent type given", "allowed", "lead", "Agent", {"description": "x", "prompt": "find x"})

    for i, kind, first in (("k1", "tester", K), ("k2", "tester", "S4 is wrong"), ("e1", "Explore", "find x")):
        put(log / f"subagents/agent-{i}.meta.json", json.dumps({"agentType": kind}))
        put(log / f"subagents/agent-{i}.jsonl", json.dumps({"message": {"role": "user", "content": first}}) + "\n{}\n")
    go = lambda to, text: ("SendMessage", {"to": to, "message": text})
    test("continue: task.md has changed", "allowed", "lead", *go("k1", "task.md has changed, read it again."))
    test("continue: the path of its folder", "allowed", "lead", *go("k1", K))
    test("continue: with an opinion", "blocked", "lead", *go("k1", "task.md has changed, read it again. S4 is wrong."))
    test("continue: another agent's folder", "blocked", "lead", *go("k1", R))
    test("continue: an agent that wasn't started with its folder", "blocked", "lead", *go("k2", "task.md has changed, read it again."))
    test("continue: a name instead of the id", "blocked", "lead", *go("tester", "task.md has changed, read it again."))
    test("continue: an agent that is none of the five", "allowed", "lead", *go("e1", "look again"))
    test("an agent's message to the lead", "allowed", "lead", *go("main", "done"))
    for mode in ("default", "acceptEdits", "auto", "plan", "dontAsk", "bypassPermissions", "manual", "AUTO", "", None, ["default"], NO_MODE):
        want = "allowed" if mode in ("default", "acceptEdits") else "blocked"
        what = "missing" if mode is NO_MODE else repr(mode)
        for a in FIVE:
            if a != "analyst":                     # its task.md is gone, see above
                test(f"mode {what}: start {a}", want, "lead", *start(str(job / a), a), mode=mode, says="Shift+Tab to accept edits")
        test(f"mode {what}: continue the tester", want, "lead", *go("k1", "task.md has changed, read it again."), mode=mode, says="Shift+Tab to accept edits")
        test(f"mode {what}: start an agent that is none of the five", "allowed", "lead", *start("find x", "Explore"), mode=mode)
        test(f"mode {what}: continue an agent that is none of the five", "allowed", "lead", *go("e1", "look again"), mode=mode)
        test(f"mode {what}: the tester reads in its folder", "allowed", "tester", "Read", {"file_path": K + "/task.md"}, mode=mode)
        test(f"mode {what}: the tester reads HANDOFF.md", "blocked", "tester", "Read", {"file_path": repo + "/HANDOFF.md"}, mode=mode)
    test("mode default, with an opinion", "blocked", "lead", *start(K + " S4 is wrong"), mode="default")
    (job / "tester/task.md").unlink()
    test("continue: its task.md is gone", "blocked", "lead", *go("k1", "task.md has changed, read it again."))
    r = subprocess.run([sys.executable, "-I", "-S", "-B", repo + "/tools/folder.py", "keeper"], capture_output=True,
                       input=json.dumps({"cwd": repo, "tool_name": "Read", "tool_input": {"file_path": str(job / "keeper/x.md")}}).encode())
    say("blocked: an agent the script doesn't know (keeper, which left)", r.returncode == 2, r)
    test("broken input", "blocked", "lead", raw=b"{broken")
    os.rmdir(job / "quant/link")                   # only the link, not what it leads to


# ---- lock.py check

def lock(w):
    """A protected file changed, added or removed, staged and only on the disk: each must be named, and the exit code 1."""
    r, tool = w.repo, w.lock / "tools/lock.py"
    put(r / ".claude/settings.json", "{}\n"), put(r / "tools/lock.py", (w.src / "tools/lock.py").read_bytes())
    shutil.rmtree(w.lock)
    files = ("CLAUDE.md", "RULES.md", "tester/RULES.md", ".claude/BUILD.md", ".claude/settings.json", ".claude/agents/lead.md", ".claude/lead_check.py", "tools/lock.py")
    for f in (*files, *(f"{a}/RULES.md" for a in FIVE)):
        put(w.lock / f, (r / f).read_bytes())
    w.git("add", "-A")

    def check():
        x = subprocess.run([sys.executable, "-I", "-B", str(tool), "check", "repo=."], cwd=r, capture_output=True, text=True, encoding="utf-8")
        return x.returncode, x.stdout + x.stderr

    def named(what, f):
        code, said = check()
        say(f"lock.py check names {f}: {what}", code == 1 and re.search(rf"^LOCK: {re.escape(f)} ", said, re.M), (code, said))

    good = (0, "LOCK: ok\n")
    say("lock.py check: nothing changed, ok", check() == good, check())
    for f in files:
        old = (r / f).read_bytes()
        for how in ("changed", "removed"):
            put(r / f, old + b"\n# one more line\n") if how == "changed" else (r / f).unlink()
            named(f"{how}, only on the disk", f)
            w.git("add", "-A")
            named(f"{how}, staged", f)
            put(r / f, old)
            named(f"{how}, staged, the disk is as before", f)
            w.git("add", "-A")
    for f in (".claude/new.md", "sub/CLAUDE.md", "sub/RULES.md", ".mcp.json"):
        put(r / f)
        named("added, only on the disk", f)
        w.git("add", "-A")
        named("added, staged", f)
        (r / f).unlink()
        w.git("add", "-A")
    say("lock.py check: everything undone, ok again", check() == good, check())


# ---- release.py

def release(top, src):
    """release.py never starts, stops or restarts a trader. Only with fakes: dummy projects, each with its own remote, live folder and lock, and a fake
    trader command that writes down every call."""
    SELFTEST = 'def check(name, ok, detail=""):\n    return ok\ndef some_tests():\n    check("one", True)\ndef run_all(price, symbol, real_home=None):\n    some_tests()\n    return 0\n'
    COMMON = "CLOCKS = []\ndef close_hm(day): return 16, 0\ndef close_clock(now): return CLOCKS.pop(0) if CLOCKS else 0\n"
    FAKE_TRADER = '''import json, os, sys
from pathlib import Path
me = Path(__file__).parent
with (me / "trader_log.txt").open("a") as f:
    f.write(json.dumps([sys.argv[1:], os.getcwd(), sorted(k for k in os.environ if k.upper().startswith("TRADER_"))]) + "\\n")
print("Version:  x\\nTrader:   RUNNING LIVE - x")
'''

    def run(*a, cwd=None):
        r = subprocess.run([str(x) for x in a], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert r.returncode == 0, (a, r.stdout, r.stderr)
        return r.stdout.strip()

    class Tty(io.StringIO):
        def isatty(self):
            return True

    class Project:
        """A dummy project with r166 released everywhere, and a build x on its branch, staged, with gate and audit PASS."""
        n = 0

        def __init__(self, code=True):
            Project.n += 1
            self.t = top / f"w{Project.n}"
            self.work, self.repo, self.live, self.origin = self.t / "work", self.t / "work/repo", self.t / "two_layer_trader", self.t / "origin.git"
            self.out, self.store = self.work / "reports/x", self.work / "lock"
            r = self.repo
            for d in (r / "tools/replays", r / "trader", self.out, self.store / "tools"):
                d.mkdir(parents=True)
            for f in ("gate.py", "release.py", "records.py", "lock.py"):
                shutil.copy(src / "tools" / f, r / "tools" / f)
            files = {"trader/__init__.py": '__version__ = "2026.12.24-r166"\n', "trader/common.py": COMMON, "trader/selftest.py": SELFTEST, "RULES.md": "| S1 | One. |\n",
                     "CLAUDE.md": "# Instructions\n", ".gitignore": "__pycache__/\nconfig.yaml\n*.pkl\n", "config.example.yaml": "example: 1\n",
                     "tools/replays/grid_timeout.py": 'for i in range(16): print("x | positions 5 [")\n', "tools/replays/replay_timeout.py": "", "tools/replays/replay.py": "",
                     "tools/replays/dec10.pkl": ""}
            for n, t in files.items():
                (r / n).write_bytes(t.encode())
            for n in ("RULES.md", "CLAUDE.md", "tools/lock.py"):
                shutil.copy(r / n, self.store / n)
            (self.work / "PLAN.md").write_text("plan\n")
            run("git", "init", "-q", "--bare", "-b", "main", self.origin)
            self.g("init", "-q", "-b", "dev")
            for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("core.autocrlf", "true"), ("core.safecrlf", "false")):
                self.g("config", k, v)
            self.g("add", "-A"), self.g("commit", "-q", "-m", "first"), self.g("tag", "r166"), self.g("branch", "main")
            self.g("remote", "add", "origin", self.origin), self.g("push", "-q", "origin", "dev", "main", "r166"), self.g("fetch", "-q", "origin")
            run("git", "clone", "-q", "-b", "main", self.origin, self.live)
            run(sys.executable, "-I", self.store / "tools/lock.py", "install", f"repo={r}")
            for m in ("gate", "records", "release", "trader", "trader.common"):
                sys.modules.pop(m, None)
            sys.path[:] = [p for p in sys.path if not p.startswith(str(top))]
            sys.path.insert(0, str(r / "tools"))
            importlib.invalidate_caches()
            self.G, self.records, self.R = (importlib.import_module(m) for m in ("gate", "records", "release"))
            R = self.R
            assert self.G.ROOT == r and R.LIVE == self.live and self.store in R.LOCK.parents and self.t in Path(R.TRADER[0]).parents and self.t in R.DONE.parents     # nothing real
            self.records.folder_faults = lambda files: ([], [])
            (self.t / "trader.py").write_text(FAKE_TRADER)
            R.TRADER[:] = [sys.executable, str(self.t / "trader.py")]
            self.command = f"in {self.live}:  python -m trader restart"
            self.g("switch", "-q", "-c", "build/x")
            (r / "a.py").write_bytes(b"1\n")
            if code:
                (r / "trader/__init__.py").write_bytes(b'__version__ = "2026.12.25-r167"\n')
            (self.out / "task.md").write_text("task"), (self.out / "message.txt").write_text("r167: something\n")
            self.g("add", "-A")
            this = self.G.diff_id(self.G.base_commit(), self.G.staged_tree())
            (self.out / "gate.json").write_text(json.dumps({"id": this, "verdict": "PASS"})), (self.out / "audit.md").write_text(f"PASS {this}\n")

        def g(self, *a):
            return run("git", "-C", self.repo, *a)

        def calls(self):
            f = self.t / "trader_log.txt"
            return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

        def only_asked(self, least=1):
            """At least so many calls, each the bare state question in the live folder, without TRADER_*."""
            c = self.calls()
            return len(c) >= least and all(x == [[], str(self.live), []] for x in c)

        def do(self, what, said="", tty=True):
            """(None, exit text or code; what it printed)"""
            b, i, code = (Tty if tty else io.StringIO)(), (Tty if tty else io.StringIO)(said + "\n"), None
            keep, sys.stdin = sys.stdin, i
            try:
                with redirect_stdout(b):
                    code = what()
            except SystemExit as e:
                code = e.code
            finally:
                sys.stdin = keep
            return code, b.getvalue()

        def main(self, said, tty=True):
            return self.do(self.R.to_main, said, tty)

        def heads(self):
            """dev here, main here, dev on GitHub, main on GitHub, live folder."""
            return [self.g("rev-parse", "dev"), self.g("rev-parse", "main"), run("git", "-C", self.origin, "rev-parse", "dev"),
                    run("git", "-C", self.origin, "rev-parse", "main"), run("git", "-C", self.live, "rev-parse", "HEAD")]

        def there(self, version):
            """Everything is released: one commit everywhere, and the live folder's files have this version."""
            return len(set(self.heads())) == 1 and version in (self.live / "trader/__init__.py").read_text()

    def has(r, *words):
        s = f"{r[0]}\n{r[1]}"
        return all(x in s for x in words)

    after = lambda r: r[1].split("to release, or  no : ")[-1]
    KEEPS = "The running trader keeps the old version until you restart it"
    STILL, STARTS = "The running trader still has the old version", "A restart also STARTS a trader that is stopped"

    # a) trader/ changed
    w = Project(); before = w.heads()
    r = w.main("yes r167", tty=False); say("a) no terminal: refused, nothing changed", has(r, "only the user") and w.heads() == before, r)
    for x in ("no", "yes", "yes r166"):
        r = w.main(x); say(f"a) typed '{x}': nothing changed", has(r, "Nothing changed") and w.heads() == before and "done:" not in r[1], r)
    say("a) before the yes: says that the trader runs, and that it keeps the old version until the user restarts it", has(r, "The trader is RUNNING now.", f"r166 -> r167. {KEEPS}", "Type  yes r167")
        and "with restart" not in r[1], r)
    sys.modules["trader.common"].CLOCKS[:] = [15 * 60 + 20]; r = w.main("yes r167"); say("a) 15:20: refused, nothing changed", has(r, "15:15") and w.heads() == before, r)
    r = w.main("yes r167")
    say("a) yes r167: everything is released", r[0] is None and w.there("r167") and w.g("rev-parse", "r167") == w.heads()[0], (r, w.heads()))
    say("a) the trader was only asked for its state, in the live folder", w.only_asked(), w.calls())
    say("a) at the end: everything is released, the old version still runs, the command, a restart also starts", "everything is released" in after(r) and STILL in after(r) and w.command in after(r) and STARTS in after(r), r)
    n = len(w.calls()); r = w.main("yes r167"); say("a) the same command again: nothing to do, the trader not touched", has(r, "already are dev", w.command) and len(w.calls()) == n, r)
    text = (w.repo / "tools/release.py").read_text(encoding="utf-8")
    say("a) in the script the trader command stands in one place only, with no word after it", len(re.findall(r"\bTRADER\b", text)) == 2 and "subprocess.run(TRADER," in text, re.findall(r".*\bTRADER\b.*", text))

    w = Project()
    r1 = w.do(w.R.to_dev); say("a) the other way, release.py dev first: in dev only, trader not asked", has(r1, "is in dev") and w.calls() == [] and not w.there("r167"), r1)
    r = w.main("yes r167"); say("a) then main on dev: released, the command is shown", r[0] is None and w.there("r167") and w.command in after(r) and STILL in after(r), r)
    say("a) then main on dev: the trader was only asked", w.only_asked(), w.calls())

    # b) only texts and scripts changed
    w = Project(code=False); r = w.main("yes")
    say("b) yes: everything is released", r[0] is None and w.there("r166") and (w.live / "a.py").exists(), (r, w.heads()))
    say("b) the trader was not started, stopped or restarted", all(c[0] == [] for c in w.calls()), w.calls())
    say("b) no restart command, nothing about an old version", "python -m trader" not in r[1] and "old version" not in r[1] and has(r, "Trading stays r166, no restart"), r)

    # d) a rollback
    w = Project()
    w.do(w.R.to_dev), w.main("yes r167")
    assert w.there("r167")
    (w.t / "trader_log.txt").unlink(missing_ok=True)
    w.g("switch", "-q", "-c", "build/rollback-r166"), w.g("restore", "--source=r166", "--staged", "--worktree", "trader", "RULES.md")
    (w.repo / "CHANGELOG.md").write_text("back\n"), w.g("add", "-A")
    (w.work / "reports/rollback-r166").mkdir(), (w.work / "reports/rollback-r166/message.txt").write_text("rollback to r166\n")
    r1 = w.do(w.R.to_dev); r = w.main("yes r166")
    say("d) release.py dev needs no gate and audit, main says ROLLBACK, everything is released", has(r1, "no audit needed", "is in dev") and has(r, "ROLLBACK", "r167 -> r166") and r[0] is None and w.there("r166"), (r1, r))
    say("d) the trader was only asked for its state", w.only_asked(), w.calls())
    say("d) the command is shown at the end, and that the old version still runs", w.command in after(r) and STILL in after(r) and STARTS in after(r), r)

    # c) a failure on the way
    def hook(name, text="exit 1"):
        def go(w):
            h = w.repo / ".git/hooks" / name
            w.saved = (h, h.read_bytes() if h.exists() else None)
            h.write_bytes(f"#!/bin/sh\n{text}\n".encode())
        return go

    def unhook(w):
        h, old = w.saved
        h.unlink() if old is None else h.write_bytes(old)

    def in_the_way(w):
        """A file of the live folder's own with a new name appears after the checks: git refuses to overwrite it."""
        real = w.R.push_main
        def push(*a):
            w.R.push_main = real                   # only once
            real(*a), (w.live / "a.py").write_text("own")
        w.R.push_main = push

    def out_of_the_way(w):
        (w.live / "a.py").unlink(missing_ok=True)

    def breaks(name, fail, repair, words, in_live=False):
        w = Project(); fail(w)
        r = w.main("yes r167")
        say(f"c) {name}: ends, says what is done and what isn't", r[0] == 1 and has(r, "FAILED:", "How to go on:", *words), r)
        say(f"c) {name}: the trader was only asked", w.only_asked(), w.calls())
        tail = after(r)
        if in_live:
            say(f"c) {name}: the new version is in the live folder, so the command is shown", "r167" in (w.live / "trader/__init__.py").read_text() and w.command in tail and STARTS in tail, r)
        else:
            say(f"c) {name}: the live folder is unchanged, not a word about a restart", "r166" in (w.live / "trader/__init__.py").read_text() and "restart" not in tail.lower(), r)
        repair(w)
        r = w.main("yes r167")
        say(f"c) {name}: the same command again goes on to the end", has(r, "already are dev", w.command) if in_live else r[0] is None and w.there("r167") and w.command in after(r), r)
        say(f"c) {name}: also then the trader was only asked", w.only_asked(), w.calls())

    breaks("the commit is refused", hook("pre-commit"), unhook, ["FAILED:    build/x is merged", "not done:  dev is on GitHub", "not done:  the live folder has it", "The clone is back on build/x"])
    breaks("main can't be pushed", hook("pre-push", "while read -r l sha r old; do case \"$r\" in *main) exit 1;; esac; done"), unhook,
           ["done:      build/x is merged", "done:      dev is on GitHub", "FAILED:    r167 is on main and on GitHub", "not done:  the live folder has it", "main is unchanged"])
    breaks("the live folder refuses the new files", in_the_way, out_of_the_way, ["done:      r167 is on main and on GitHub", "FAILED:    the live folder has it", "LIVE FOLDER"])
    breaks("the block begins just before the live folder", lambda w: w.R.__dict__.update(to_live=lambda new, real=w.R.to_live: (sys.modules["trader.common"].CLOCKS.append(930), real(new))),
           lambda w: w.R.__dict__.update(to_live=w.R.to_live.__defaults__[0]), ["done:      r167 is on main and on GitHub", "FAILED:    the live folder has it", "15:15"])

    def broken_after(w):
        real = w.R.to_live
        def once(new):
            w.R.to_live = real
            real(new)
            raise RuntimeError("broken on purpose")
        w.R.to_live = once

    breaks("it breaks after the new files are in the live folder", broken_after, lambda w: None, ["done:      r167 is on main and on GitHub", "FAILED:    the live folder has it"], in_live=True)


# ---- all groups

GROUPS = {"lead_check.py, what runs and asks": lead_allowed, "lead_check.py, what is blocked": lead_blocked, "lead_check.py, copies and places": lead_copies,
          "lead_check.py, the holes that were found": lead_holes, "lead_check.py, tools/": lead_tools, "lead_check.py, chains": lead_chains,
          "lead_check.py, broken or somebody else": lead_broken, "lead_check.py, the assistant": lead_assistant, "folder.py": folder, "lock.py": lock, "release.py": release}


def group(name, src, out):
    """One group, in a process of its own."""
    sys.dont_write_bytecode = True
    with tempfile.TemporaryDirectory(prefix="locktest_", ignore_cleanup_errors=True) as t:
        top = Path(t).resolve()
        clean_environment(top / "home")
        try:
            release(top, src) if name == "release.py" else GROUPS[name](World(top, src))
        except Exception as e:                     # what didn't run is not good
            say("the group breaks off", False, repr(e))
        out.write_text(json.dumps(found), encoding="utf-8")


def run_all(src, real):
    """[name, ok, detail] of every test of every group."""
    before = real_state(real)
    with tempfile.TemporaryDirectory(prefix="lockresults_", ignore_cleanup_errors=True) as t:
        def one(i, name):
            f = Path(t) / f"{i}.json"
            r = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), str(src), f"group={name}", f"json={f}"], capture_output=True, text=True, encoding="utf-8", errors="replace")
            got = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
            return [[f"{name}: {n}", ok, d] for n, ok, d in got] + ([] if got and r.returncode == 0 else [[f"{name}: the group ran to its end", False, r.stderr[-900:]]])
        with ThreadPoolExecutor(len(GROUPS)) as ex:
            tests = [x for got in ex.map(one, range(len(GROUPS)), GROUPS) for x in got]
    after = real_state(real)
    for place in before:
        gone = sorted(k for k in before[place].keys() | after[place].keys() if before[place].get(k) != after[place].get(k))
        tests.append([f"the real {place} is the same before and after, {len(before[place])} files and states compared", bool(before[place]) and not gone, gone or "nothing there to compare"])
    return tests


def main(a):
    given = dict(x.split("=", 1) for x in a if re.match(r"(real|json|group)=", x))
    rest = [x for x in a if x != "all" and not re.match(r"(real|json|group)=", x)]
    if len(rest) > 1 or rest and not Path(rest[0]).is_dir():
        sys.exit(__doc__)
    src = Path(rest[0] if rest else Path(__file__).resolve().parents[1]).resolve()
    if "group" in given:
        return group(given["group"], src, Path(given["json"]))
    t = time.time()
    tests = run_all(src, Path(given.get("real") or src.parent).resolve())
    res = {"ran": len(tests), "failed": [[n, d] for n, ok, d in tests if not ok], "seconds": round(time.time() - t, 1), "tests": [n for n, _, _ in tests]}
    if "json" in given:
        Path(given["json"]).write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    for n, ok, d in tests:
        if "all" in a or not ok:
            print(f"{'ok  ' if ok else 'BAD '} {n}" + ("" if ok else f"\n      [{d}]"))
    print(f"LOCK TESTS {'FAIL' if res['failed'] else 'PASS'}: {res['ran']} tests, {len(res['failed'])} failed, {res['seconds']} seconds. {src}")
    return 1 if res["failed"] else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main(sys.argv[1:]))
