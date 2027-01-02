"""lead_check.py: checks every tool call of the lead and its assistants (no AI, changes nothing). Claude Code starts it before a tool runs (PreToolUse,
.claude/agents/lead.md and assistant.md).

It works only as the approved copy, ../lock/.claude/lead_check.py, and reads the list of commands from the approved ../lock/.claude/agents/lead.md.
A new command or a new check counts from the moment the user approves it with the lock. The copy in the clone changes nothing.

The call comes as JSON on stdin. The answer: "allow" (runs without a question), "ask" (the user is asked), nothing (today's rules count), or exit code 2:
blocked, one line says why and what is allowed. The deny and ask rules of settings.json count for everything. Whatever is unclear and every error is
blocked; if this script can't start or takes too long, "onFailure: block" blocks.

"The current build" is the branch build/<name> in .git/HEAD of the clone. Its report folder is ../reports/<name>/, its agents' folders are in
../reports/<name>-agents/ and ../reports/<name>-agents-<number>/. Capital and small letters are the same in every path, as in Windows.

An assistant (agent_type "assistant") has the same list, the same tables and the same questions as the lead. The differences: its tools stand in the approved
../lock/.claude/agents/assistant.md; the lines of ONLY_LEAD are blocked; it can't make or change orders.md and state.md directly in a lead/ folder (Edit, Write,
cp, cp -r, mkdir); a question to the user begins with "assistant:"; SubagentHandback, its report to the lead, is allowed. No approved assistant.md or a broken
one: everything of it is blocked.

NOT SEEN HERE: what a script does while it runs. A script in tools/ runs without a question only if tools/ is exactly as in dev; the lead's own always asks.
"""
import hashlib, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.realpath(__file__))
STORE, WORK = os.path.dirname(HERE), os.path.dirname(os.path.dirname(HERE))
CLONE, REPORTS, LIVE = os.path.join(WORK, "repo"), os.path.join(WORK, "reports"), os.path.join(os.path.dirname(WORK), "two_layer_trader")
LEAD, ASSISTANT = os.path.join(HERE, "agents", "lead.md"), os.path.join(HERE, "agents", "assistant.md")
ONLY_LEAD = ("PY tools/audit.py", "PY tools/release.py", "git switch", "git restore")           # how the lines of the list begin that an assistant doesn't have
PYTHON = "../../two_layer_trader/.venv/Scripts/python.exe"
AGENTS, MODES = ("analyst", "tester", "builder", "quant", "reconciler"), ("default", "acceptEdits")
SILENT, READERS = ("Agent", "SendMessage", "AskUserQuestion"), ("Read", "Grep", "Glob")          # folder.py checks the first two
NAME = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
SIMPLE = {"name": NAME, "number": r"[0-9]+", "dollars": r"[0-9]+(\.[0-9]*)?", "branch": "dev|main", "group": "changes|evidence|facts|old-rules",
          "agent": "tester|builder", "title": r"[A-Za-z0-9 ,.:-]+"}
PLACES = ("file", "folder", "new", "work", "checks", "live", "live folder", "own row", "own script", "version", "path")
OPTIONS = ("--date", "--id", "--result", "--state", "--rules", "--links")                       # of records.py add
LIVE_FILES = {"heartbeat.json", "run_info.json",
              *("data/live/" + x for x in ("journal.jsonl", "learn_trades.jsonl", "lists.jsonl", "run_output.log", "learn_state.json", "guard.json", "money.json")),
              *("data/research/" + x for x in ("daily_raw.pkl", "daily_actions.json", "hourly_2y.pkl", "m5_60d.pkl", "m1_index.pkl"))}
TEXTS = ("changelog.md", "handoff.md", "problems.md", "readme.md")
RESULT = re.compile(r"gate\.json|audit.*\.md|check.*\.md|void-.*|diff\.patch|checks\.json|stories.*")     # in a report folder: what gate and audit write
ANSWERS = ("results.json", "instructions.json", "checks.json")                                  # what an agent or cases.py writes
LEADS_OUT = re.compile(r"\.\.|:|^[\s!]*[/\\~]|[{,]\s*[/\\~]")


class Blocked(Exception):
    pass


def block(why):
    raise Blocked(why)


# ---- what is there

def exists(path):
    return os.path.lexists(path)


def is_file(path):
    return os.path.isfile(path)


def is_folder(path):
    return os.path.isdir(path)


def is_link(path):
    return os.path.islink(path) or os.path.isjunction(path)


def git(*a):
    r = subprocess.run(["git", "-C", CLONE, *a], capture_output=True, timeout=8)
    return r.returncode, r.stdout.decode("utf-8", "surrogateescape")


def branch():
    with open(os.path.join(CLONE, ".git", "HEAD"), encoding="utf-8") as f:
        return f.read().strip().removeprefix("ref: refs/heads/")


def build():
    """The name of the current build in small letters, or "". A name like an agents' folder would mix the two up: no build."""
    m = re.fullmatch(f"build/({NAME})", branch())
    return m[1].lower() if m and not re.search(r"-agents(-[0-9]+)?$", m[1].lower()) else ""


def of_build(job):
    """Is ../reports/<job> a folder with the agents' folders of the current build?"""
    return bool(build()) and bool(re.fullmatch(re.escape(build()) + r"-agents(-[0-9]+)?", job))


# ---- paths

def resolve(raw, base=None):
    """The real full path: links and ".." are resolved. Names that Windows would read as another one are blocked."""
    p = raw.replace("\\", "/")
    rest = p[2:] if re.match(r"[A-Za-z]:/", p) else p
    if not p or not p.isascii() or not p.isprintable() or p[0] == "/" or ":" in rest or "~" in rest:
        block(f"not a plain path: {raw!r}")
    if any(x not in ("", ".", "..") and x[-1] in ". " for x in rest.split("/")):
        block(f"a part of the path ends with a dot or a space: {raw!r}")
    return os.path.realpath(p if rest != p else os.path.join(base or CLONE, p))


def below(path, top):
    """The parts of a path below top in small letters, [] for top itself, None if it is elsewhere."""
    a, b = (x.replace("\\", "/").lower().rstrip("/") for x in (path, top))
    return [] if a == b else a[len(b) + 1:].split("/") if a.startswith(b + "/") else None


def secret(parts):
    return any(x == "config.yaml" or x.startswith(".robinhood_") for x in parts)


def work_file(raw):
    """<file>"""
    path = resolve(raw)
    parts = below(path, WORK)
    if not parts or secret(parts) or ".git" in parts or not is_file(path):
        block(f"not a file below trader_work that may be used: {raw}")
    return path


def new_place(raw):
    """<new>: (the path, its parts below ../reports)"""
    path = resolve(raw)
    parts = below(path, REPORTS)
    if not parts or parts[0] == "stories-saved" or secret(parts) or ".git" in parts:
        block(f"a new place must be below ../reports, not in stories-saved: {raw}")
    if exists(path):
        block(f"it exists already, nothing is overwritten: {raw}")
    return path, parts


def look_into(folder):
    """A folder for cp -r: no link, no settings or login file, no folder named like an agent in it. The names of its files."""
    names, n = set(), 0
    def fail(e):
        raise e
    for d, dirs, files in os.walk(folder, onerror=fail):
        for x in dirs + files:
            n += 1
            if n > 20000 or is_link(os.path.join(d, x)) or secret([x.lower()]) or x.lower() == ".git":
                block(f"this folder can't be copied, it is too big or holds a link, settings or a login file: {x}")
        if any(x.lower() in (*AGENTS, "auditor") for x in dirs):
            block("cp -r would create a folder that contains a folder named like an agent")
        names |= {x.lower() for x in files}
    return names


def copy(kind, src, dst):
    """cp <file>, <live> or cp -r <folder>, <live folder> to <new>."""
    s, names = resolve(src), set()
    if kind == "file":
        work_file(src)
    elif kind == "folder":
        if s.lower() != os.path.join(CLONE, "trader").lower() and not below(s, REPORTS) or not is_folder(s) or secret(below(s, WORK) or []):
            block(f"cp -r takes only the clone's trader/ or a folder below ../reports: {src}")
        names = look_into(s)
    elif kind == "live":
        if "/".join(below(s, LIVE) or []) not in LIVE_FILES or not is_file(s):
            block(f"not one of the live records or price files: {src}")
    else:
        if below(s, LIVE) != ["data", "research", "review"] or not is_folder(s):
            block(f"of the live folder cp -r takes only data/research/review: {src}")
        names = look_into(s)
    to = new_place(dst)[1]
    if len(to) < 3 or to[1] != "lead" and to[1] not in AGENTS:
        block(f"a copy goes only into ../reports/<job>/lead/ or ../reports/<job>/<agent>/: {dst}")
    if to[1] == "lead":
        return
    at = below(s, REPORTS) or []
    own = len(at) > 1 and at[1] == to[1] and of_build(at[0]) and at[0] != to[0]                   # the same agent in another round of this build
    code = below(s, os.path.join(CLONE, "trader")) is not None
    if not (own or kind.startswith("live") or below(s, CLONE) is not None or below(s, os.path.join(WORK, "records"))):
        block(f"into an agent's folder only from the clone, ../records, the live records, or the same agent's folder in another round of this build: {src}")
    if to[1] in ("tester", "builder") and to[2] == "trader" and not (code or own and at[2:3] == ["trader"]):
        block(f"into {to[1]}/trader/ only from the clone's trader/ or the same agent's trader/ in another round: {src}")
    if to[-1] in ANSWERS and not (own and at[-1] == to[-1]) or not own and names & set(ANSWERS):
        block(f"{', '.join(ANSWERS)} only from the file of the same name of the same agent: {src}")


def work(src, name):
    """cp <work> trader/<name>"""
    path = resolve(src)
    at = below(path, REPORTS) or []
    if len(at) != 4 or not of_build(at[0]) or at[1] not in ("tester", "builder") or at[2] != "trader" or not at[3].endswith(".py") or not is_file(path):
        block(f"into trader/ only a .py file directly in tester/trader/ or builder/trader/ of the current build: {src}")
    if os.path.basename(path) != name:
        block(f"a file keeps its name in trader/: {name}")


def from_agent(src, agents, file):
    """<checks>, <own row>: this file directly in the folder of one of these agents, in the current build."""
    path = resolve(src)
    at = below(path, REPORTS) or []
    if len(at) != 3 or not of_build(at[0]) or at[1] not in agents or at[2] != file.lower() or not is_file(path):
        block(f"only {file} directly in the folder of {' or '.join(agents)} in the current build: {src}")


def own_script(raw):
    path = resolve(raw)
    at = below(path, REPORTS) or []
    if not path.lower().endswith(".py") or not is_file(path) or len(at) < 2 or not (len(at) > 2 and at[1] == "lead" or at[0] == build()):
        block(f"an own script is a .py file in ../reports/<job>/lead/ or in the report folder of the current build: {raw}")
    return "its own script " + path.replace("\\", "/")


def old_file(version, path):
    """git show <version>:<path>"""
    known = version in ("", "dev", "main") or re.fullmatch(r"[0-9a-f]{7,40}", version) or \
        re.fullmatch(NAME, version) and git("show-ref", "--verify", "--quiet", f"refs/tags/{version}")[0] == 0
    if not known:
        block(f"not a tag, a commit, dev or main: {version}")
    if not re.fullmatch(r"[A-Za-z0-9_.][A-Za-z0-9_./ -]*", path) or secret(path.lower().split("/")) or git("cat-file", "-t", f"{version}:{path}")[1].strip() != "blob":
        block(f"not a file of the repo in this version: {path}")


def diff_words(words):
    """The words after git diff: versions and paths. With a path outside the clone git compares the files of the disk, in two folders also the
    ignored ones, such as the settings. So as soon as one word leads outside, has ".." as a part or is a full path, every path must be a file."""
    paths, away = [], False
    for w in words:
        full = bool(re.match(r"[A-Za-z]:/", w))
        if w[0] == "/" or ":/" in (w[2:] if full else w) or secret(re.split(r"[/:\\]", w.lower())):
            block(f"git diff: not a version or a path below trader_work: {w}")
        away = away or full or ".." in w.split("/")
        if os.path.lexists(os.path.join(CLONE, w)):
            path = resolve(w)
            parts = below(path, WORK)
            if not parts or secret(parts):
                block(f"git diff: not below trader_work: {w}")
            away = away or below(path, CLONE) is None
            paths.append((w, path))
    for w, path in paths:
        if away and not os.path.isfile(path):
            block(f"git diff: with a path outside the clone, a full path or .. only files, never a folder: {w}")


def used_before(name):
    """Traces of a build that had this name: its old work would count as work of the current build."""
    out = [f"{name}/{f}" for f in ("gate.json", "diff.patch", "audit.md") if exists(os.path.join(REPORTS, name, f))]
    jobs = [j for j in os.listdir(REPORTS) if re.fullmatch(re.escape(name.lower()) + r"-agents(-[0-9]+)?", j.lower())] if is_folder(REPORTS) else []
    return out + [f"{j}/{a}/trader" for j in jobs for a in ("tester", "builder") if exists(os.path.join(REPORTS, j, a, "trader"))]


def tools_differ():
    """The files of tools/ that are not exactly as in dev: changed, new or missing, staged or not, also ignored ones."""
    top = os.path.join(CLONE, "tools")
    (code, tree), (code2, staged) = git("ls-tree", "-r", "-z", "refs/heads/dev", "tools/"), \
        git("diff", "--cached", "--no-ext-diff", "--name-only", "--no-renames", "-z", "refs/heads/dev", "--", "tools/")
    want = {x.split("\t", 1)[1]: x.split("\t", 1)[0].split()[2] for x in tree.split("\0") if x}
    if code or code2 or not want or is_link(top):
        block("tools/ can't be compared with dev")
    bad, seen = {x for x in staged.split("\0") if x}, set()
    def fail(e):
        raise e
    for d, dirs, files in os.walk(top, onerror=fail):
        here = os.path.relpath(d, CLONE).replace("\\", "/")
        for x in list(dirs):
            p = f"{here}/{x}"
            if is_link(os.path.join(d, x)) or p != "tools/__pycache__" and not any(w.startswith(p + "/") for w in want):
                bad.add(p + "/")
                dirs.remove(x)
            elif p == "tools/__pycache__":
                dirs.remove(x)
        for x in files:
            p = f"{here}/{x}"
            if p == "tools/replays/dec10.pkl":
                continue
            seen.add(p)
            with open(os.path.join(d, x), "rb") as f:
                raw = f.read()
            sums = {hashlib.sha1(b"blob %d\0" % len(t) + t).hexdigest() for t in (raw, raw.replace(b"\r\n", b"\n"))}      # git may write CRLF to the disk
            if is_link(os.path.join(d, x)) or want.get(p) not in sums:
                bad.add(p)
    return sorted(bad | (want.keys() - seen))


# ---- the list

def read_tools(text, name):
    """The tools in the one line "tools:" at the top of an approved agent file."""
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    tools = re.findall(r"^tools: (.+)$", head[1] if head else "", re.M)
    if len(tools) != 1:
        block(f"the approved {name} has no list of tools")
    return [x.strip() for x in re.sub(r"\([^()]*\)", "", tools[0]).split(",")]


def read_assistant():
    """The tools of the approved assistant.md."""
    with open(ASSISTANT, encoding="utf-8") as f:
        tools = read_tools(f.read(), "assistant.md")
    if not all(tools):
        block("the list of tools in the approved assistant.md is broken")
    return tools


def read_lead():
    """(the tools, [(allow or ask, line)]) of the approved lead.md. A line with a placeholder that isn't known breaks the whole list."""
    with open(LEAD, encoding="utf-8") as f:
        text = f.read()
    tools, blocks = read_tools(text, "lead.md"), re.findall(r"^```commands\n(.*?)^```$", text, re.S | re.M)
    if len(blocks) != 1:
        block("the approved lead.md has no list of commands")
    how, lines, heads = "", [], {"runs:": "allow", "asks:": "ask"}
    for line in filter(str.strip, blocks[0].split("\n")):
        if line in heads:
            how = heads.pop(line)
        elif not how or any(x not in SIMPLE and x not in PLACES for x in re.findall(r"<([^<>]*)>", line)) or re.search(r"[<>]", re.sub(r"<[^<>]*>", "", line)):
            block(f"the list in the approved lead.md is broken: {line}")
        else:
            lines.append((how, line))
    if heads or not lines:
        block("the list in the approved lead.md is broken")
    return tools, lines


def words_of(command):
    """[(the word as it is typed, the word without quotes)]"""
    one = r"""(?:[^ '"]|'[^']*'|"[^"]*")+"""
    if re.search(r"[;&|<>`$(){}*?~\\]|[^\x20-\x7e]", command) or re.sub(one, "", command).strip():
        block("no joined commands, redirects, variables, wildcards, line breaks or open quotes")
    raw = re.findall(one, command)
    if any(re.match("#", x) or re.search(r"[\[\]]", re.sub(r"""'[^']*'|"[^"]*\"""", "", x)) for x in raw):
        block("no # and no [ ] outside quotes")
    return [(x, re.sub(r"""'([^']*)'|"([^"]*)\"""", lambda m: m[1] or m[2] or "", x)) for x in raw]


def match(line, words):
    """([(placeholder, value)], the words for "...") if the command has the form of this line, else None."""
    tokens = re.findall(r"(?:<[^<>]*>|[^\s<])+", line)
    more = tokens[-1] == "..."
    tokens = tokens[:-1] if more else tokens
    if len(words) < len(tokens) or not more and len(words) > len(tokens):
        return None
    found = []
    for t, (raw, plain) in zip(tokens, words):
        kinds = re.findall(r"<([^<>]*)>", t)
        m = re.fullmatch("".join("(.*)" if i % 2 else re.escape(x) for i, x in enumerate(re.split(r"<([^<>]*)>", t))), raw if kinds == ["title"] else plain)
        if not m:
            return None
        found += zip(kinds, m.groups())
    return found, [plain for _, plain in words[len(tokens):]]


def not_leads(path):
    """An assistant: orders.md and state.md directly in a lead/ folder are the lead's, also as a folder or as a part of a longer path."""
    w = below(path, WORK) or []
    if w[:1] == ["reports"] and w[2:4] in (["lead", "orders.md"], ["lead", "state.md"]):
        block("only the lead makes or changes orders.md and state.md")


def check_line(line, found, more, own):
    """Blocked if a value is not what the line wants. Else what the user must know if he is asked, or "". own: an assistant's tools, None for the lead."""
    for kind, v in found:
        if kind in SIMPLE and not re.fullmatch(SIMPLE[kind], v):
            block(f"not a {kind}: {v!r}")
    record = "--from <file>" in line               # records.py add: its options are checked below
    if any(not w or w[0] == "-" for w in more) and not record:
        block("no further options")
    kinds, v = tuple(k for k, _ in found), [x for _, x in found]
    at = [k for k in kinds if k in PLACES]
    if own and "new" in kinds:                     # every cp and mkdir to a new place, <new> is always the last word
        not_leads(resolve(v[-1]))
    if line.startswith("git diff"):
        diff_words(more)
    elif record:
        work_file(v[-1])
        if len(more) % 2 or any(o not in OPTIONS for o in more[::2]) or any(not x or x[0] == "-" for x in more[1::2]):
            block(f"after the file only {', '.join(OPTIONS)}, each with a value")
    elif line.startswith("git switch -c"):
        old = used_before(v[0])
        return f"a build had the name {v[0]} before, its old files would count as work of this build: {', '.join(old)}" if old else ""
    elif kinds == ("version", "path"):
        old_file(*v)
    elif kinds == ("new",):
        new_place(v[0])
    elif kinds == ("file", "file"):
        work_file(v[0]), work_file(v[1])
    elif len(kinds) == 2 and kinds[1] == "new" and kinds[0] in ("file", "folder", "live", "live folder"):
        copy(kinds[0], *v)
    elif kinds == ("work", "name"):
        work(*v)
    elif kinds == ("checks", "name"):
        from_agent(v[0], ("tester",), "checks.json")
        if v[1].lower() != build():
            block(f"checks.json goes only into the report folder of the current build: {v[1]}")
    elif kinds == ("own row", "agent"):
        from_agent(v[0], (v[1],), "RULES.md")
    elif kinds == ("own script",):
        return own_script(v[0])
    elif at:
        block(f"the list is broken, nothing checks this line: {line}")
    return ""


def bash(command, cwd, lines, own):
    """("allow" or "ask", why)"""
    if below(os.path.realpath(cwd), CLONE) != []:
        block(f"the commands count from the clone, the shell is in {cwd}")
    for how, line in lines:                        # the only ones with &&, word for word
        if line.startswith("cd ") and command == line:
            return how, "on the list"
    words, why, asks = words_of(command), [], None
    for how, line in lines:
        fits = None if line.startswith("cd ") else match(re.sub(r"^PY ", PYTHON + " ", line), words)
        if not fits:
            continue
        try:
            note = check_line(line, *fits, own)
        except Blocked as e:
            why.append(str(e))
            continue
        if line.startswith("PY tools/"):
            bad = tools_differ()
            note = f"tools/ is not as in dev: {', '.join(bad[:10])}{' and more' if len(bad) > 10 else ''}" if bad else note
        if how == "allow" and not note:
            return "allow", "on the list"
        asks = asks or ("ask", note or "the list says: ask the user")
    if asks:
        return asks
    first = " ".join(w for _, w in words[:2])
    near = [x for _, x in lines if re.sub(r"^PY ", PYTHON + " ", x).startswith(first)] or [x for _, x in lines if words and x.split()[0] == words[0][1]]
    block("; ".join(dict.fromkeys(why)) or ("allowed of this kind: " + " | ".join(near[:6]) if near else "not on the list"))


# ---- files

def edit(path):
    """Edit and Write: ("allow" or "ask", why)"""
    w, name = below(path, WORK) or [], build()
    if secret(w) or ".git" in w:
        block("never settings, login files or .git")
    if w == ["plan.md"]:
        return "allow", "PLAN.md"
    if w[:1] == ["reports"] and len(w) > 3 and w[1] != "stories-saved" and w[2] in AGENTS:
        if w[3:] == ["task.md"]:
            return "allow", "task.md of an agent"
        block("in an agent's folder only its task.md")
    if w[:1] == ["reports"] and len(w) > 2 and w[1] != "stories-saved" and w[2] not in AGENTS:
        if len(w) > 3 and w[2] == "lead" and (of_build(w[1]) or branch() == "dev" and re.search(r"-agents(-[0-9]+)?$", w[1])):
            return "allow", "the lead's folder"
        if name and w[1] == name:
            if w[2] == "draft":
                return "ask", "a draft of a protected file"
            if any(RESULT.fullmatch(x) for x in w[2:]):
                block("only gate.py, audit.py and the tester make this file")
            return "allow", "the report folder of the build"
    if w[:1] == ["repo"] and len(w) > 1:
        r = w[1:]
        if len(r) == 1 and r[0] in TEXTS:
            return "allow", "a text of the lead"
        if r[0] != "trader" and (r in (["claude.md"], ["rollback.md"]) or r[-1] == "rules.md" or len(r) > 1 and r[0] in (".claude", "tools")):
            return "ask", "a protected text or a script"
    block("Edit and Write only in your own folder, the report folder of the current build, task.md of an agent, "
          "CHANGELOG.md, HANDOFF.md, PROBLEMS.md, README.md and PLAN.md; protected texts and tools/ ask the user")


def look(tool, given, cwd):
    """Read, Grep, Glob: below trader_work allowed, elsewhere nothing is said."""
    raw = given["file_path"] if tool == "Read" else given.get("path") or cwd
    if below(os.path.realpath(os.path.join(cwd, raw)), WORK) is None:
        return None
    parts, pattern = below(resolve(raw, cwd), WORK), given.get("pattern") if tool == "Glob" else given.get("glob")
    if secret(parts) or re.search(r"config\.yaml|\.robinhood_", pattern or "", re.I):
        block("never settings or login files")
    return None if LEADS_OUT.search(pattern or "") else ("allow", "below trader_work")


def decide(call):
    who, tool, given = call.get("agent_type"), call["tool_name"], call["tool_input"]
    if who in AGENTS:                              # folder.py checks them
        return None
    if who not in ("lead", "assistant"):
        block("this check is only for the lead, its assistants and the five agents")
    own = read_assistant() if who == "assistant" else None                                         # first of all: without it everything is blocked
    if own and tool == "SubagentHandback":         # its report to the lead
        return "allow", "its report to the lead"
    if call.get("permission_mode") not in MODES:
        block(f"only in the permission mode {' or '.join(MODES)}. The user switches with Shift+Tab to accept edits")
    if own and tool not in own:
        block(f"an assistant has only the tools {', '.join(own)}")
    try:
        tools, lines = read_lead()
    except Exception:
        if tool in READERS:                        # without a list: today's rules for reading, everything else is blocked
            return None
        raise
    if own:
        tools, lines = own, [x for x in lines if not x[1].startswith(ONLY_LEAD)]
    if tool not in tools:
        block(f"the lead has only the tools {', '.join(tools)}")
    if tool in SILENT:
        return None
    if tool in READERS:
        return look(tool, given, call["cwd"])
    if tool in ("Edit", "Write"):
        path = resolve(given["file_path"], call["cwd"])
        if own:
            not_leads(path)
        return edit(path)
    return bash(given["command"], call["cwd"], lines, own) if tool == "Bash" else block(f"nothing checks the tool {tool}")


def main():
    try:
        if [x.lower() for x in (os.path.basename(STORE), os.path.basename(HERE))] != ["lock", ".claude"] or not is_folder(os.path.join(CLONE, ".git")):
            block("it works only as the approved copy in ../lock/.claude")
        call = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        said = decide(call)
    except Exception as e:                         # unclear is blocked
        why = str(e) if isinstance(e, Blocked) else f"error: {e!r}"
        print("Blocked by lead_check.py: " + " ".join(why.split()) + ". Allowed is only what the list in .claude/agents/lead.md says, each command as its own call.",
              file=sys.stderr)
        return 2
    if said:
        who = "assistant: " if said[0] == "ask" and call["agent_type"] == "assistant" else ""      # the user sees who wants it
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": said[0],
                                                 "permissionDecisionReason": f"{who}lead_check.py: {said[1]}"}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
