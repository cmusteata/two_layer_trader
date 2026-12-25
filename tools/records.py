"""records.py: finds, shows, adds and checks the records in ../records (no AI). Nothing is ever deleted there.

  python tools/records.py find WORDS...               records that hold all the words, in head or body
  python tools/records.py show ID
  python tools/records.py add GROUP "title" --from FILE [LINES] [--date D] [--id ID] [--result R] [--state S] [--rules X4,O6] [--links "[[ev-031]]"]
                                                      FILE LINES: a frozen file, such as CHANGELOG.md 234-237. FILE alone: the path of a text file
  python tools/records.py set ID KEY VALUE            title, result, state, rules, links or replaced_by. The body never changes
  python tools/records.py stays FILE LINES            these open lines stay in the new file
  python tools/records.py check                       gate.py, release.py dev and keep.py backup run it too

GROUP: changes, evidence, facts or old-rules. A record is <group>/<id>.md: head lines "key: value", a line ---, the body. The index has one line
per record. source/ holds the frozen files: each of their lines is in one record, in open.txt (not cut yet) or in stays.txt. Files with a number
in LIMITS are not split yet and may not grow. Text counts with LF line ends.
"""
import argparse, datetime as dt, hashlib, os, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT.parent
RECORDS, PLAN = WORK / "records", WORK / "PLAN.md"
GROUPS = {"changes": "chg-", "evidence": "ev-", "facts": "fact-", "old-rules": "old-"}
FROZEN = {"HANDOFF.md": ROOT / "HANDOFF.md", "CHANGELOG.md": ROOT / "CHANGELOG.md", "PLAN.md": PLAN}      # and where today's file is
KEYS = ("id", "group", "date", "title", "result", "state", "rules", "links", "replaced_by", "from")
NEEDED, SETTABLE = ("id", "group", "date", "title", "from"), KEYS[3:9]
LIMIT, NEAR, INDEX_LINES = 10_000, 8_500, 80
LIMITS = {"RULES.md": 46940, ".claude/agents/log-analyst.md": 12839}
DRAFTS = {}                                        # {repo path: new text}: the drafts of a build, which count in place of the repo's files
SKIP = {".git", ".venv", "data", "logs"}
ID = r"(?:chg|ev|fact|old)-[a-z0-9]+(?:-[a-z0-9]+)*"
SECRET = [re.compile(x) for x in (                 # 900000000 to 900000009 are the fake account numbers of the tests
    r"(?<![0-9a-fA-F])(?<!\d\.)(?!20\d{6}(?!\d))(?!90000000\d(?!\d))\d{8,}(?![0-9a-fA-F])",             # account number; not a date or a hash
    r"(?i)(?<![a-z])(password|passwd|passwort|passphrase|pwd)[\"'`*]*\s*[:=]\s*\S",
    r"(?i)(?<![a-z])(token|secret|api[ _-]?key|account( number| no\.?)?)[\"'`*]*\s*[:=]\s*[\"'`*]*(?!90000000\d(?![\w-]))(?=[^\s\"'`]*\d)[^\s\"'`]{6,}",
    r"(?i)\bbearer\s+[\w.~+/-]{16,}", r"\b(sk|pk|rk)-[\w-]{12,}", r"\b(gh[a-z]_|github_pat_|xox[a-z]-|AKIA|AIza|eyJ)[\w.-]{12,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY",
    r"(?<![\w/\\.-])(?=[\w+-]*\d)(?=[\w+-]*[a-z])(?=[\w+-]*[A-Z])[A-Za-z0-9_+-]{28,}(?![\w/\\.-])")]                      # a long random word


def hide(message):
    """Cut off where something secret begins: messages quote names and arguments."""
    at = [m.start() for m in (r.search(message) for r in SECRET) if m]
    return message[:min(at)] + "... (hidden)" if at else message


def stop(why):
    sys.exit(hide(f"refused: {why}"))


def text(raw):
    return raw.decode("utf-8").replace("\r\n", "\n")


def size(raw):
    return len(raw.replace(b"\r\n", b"\n"))


def snapshot():
    """Everything in the records folder: {path: bytes}. A folder ends with /, what can't be read is None."""
    files = {}
    for f in sorted(RECORDS.rglob("*")):
        name = f.relative_to(RECORDS).as_posix()
        try:
            files[name + "/" * f.is_dir()] = b"" if f.is_dir() else f.read_bytes()
        except OSError:
            files[name] = None
    return files


# ---- ranges of lines

def numbers(spec, end):
    """'1-33, 40' as a list of lines of a file with `end` lines."""
    out = []
    for part in spec.split(","):
        m = re.fullmatch(r"\s*([0-9]{1,6})(?:-([0-9]{1,6}))?\s*", part)
        a, b = (int(m[1]), int(m[2] or m[1])) if m else (0, 0)
        if not (out[-1] if out else 0) < a <= b:
            raise ValueError("not a rising list of lines such as 1-33, 40")
        if b > end:
            raise ValueError(f"outside the file ({end} lines)")
        out += range(a, b + 1)
    return out


def spec(lines):
    runs = []
    for n in sorted(lines):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(f"{a}-{b}" if b > a else f"{a}" for a, b in runs)


def frozen_lines(files):
    out = {}
    for name in FROZEN:
        try:
            out[name] = re.findall(r"[^\n]*\n|[^\n]+", text(files[f"source/{name}"]))
        except (KeyError, AttributeError, UnicodeDecodeError):
            pass
    return out


def ranges(files, name, frozen):
    """source/open.txt or stays.txt: [(file, line)], faults."""
    out, bad = [], []
    try:
        rows = text(files[f"source/{name}"]).split("\n")
    except (KeyError, AttributeError, UnicodeDecodeError):
        return out, [f"source/{name} is missing or can't be read"]
    for n, row in enumerate(rows, 1):
        f, _, lines = row.strip().partition(" ")
        if f in frozen:
            try:
                out += [(f, x) for x in numbers(lines, len(frozen[f]))]
            except ValueError as e:
                bad.append(f"source/{name} line {n}: {f} {lines.strip()}: {e}")
        elif f and f not in FROZEN:                # a frozen file that is missing is named once, not here
            bad.append(f"source/{name} line {n}: not a frozen file with lines")
    return out, bad


# ---- records and index

def parse(raw):
    """(head, body). ValueError: it can't be read as a record."""
    if raw is None:
        raise ValueError("can't be read")
    try:
        head, line, body = text(raw).partition("\n---\n")
    except UnicodeDecodeError:
        raise ValueError("not UTF-8 text") from None
    if not line:
        raise ValueError("no line --- after the head")
    out = {}
    for n, row in enumerate(head.split("\n"), 1):
        key, _, value = row.partition(": ")
        if key not in KEYS or key in out or not value.strip():
            raise ValueError(f"line {n}: unknown key, a key twice, or no value")
        out[key] = value
    missing = [k for k in NEEDED if k not in out]
    if missing:
        raise ValueError(f"without {', '.join(missing)}")
    return out, body


def build(head, body):
    return "".join(f"{k}: {head[k]}\n" for k in KEYS if k in head) + "---\n" + body


def index_line(head, raw):
    h = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
    return " | ".join((head["id"], head["date"], head.get("result") or head.get("state") or "-", head["title"], f"{h[:4]}-{h[4:8]}"))


def index_files(files, group):
    """Names of the index files of a group, in order."""
    found = [(int(m[1]), n) for n in files for m in [re.fullmatch(rf"index/{group}-([1-9][0-9]{{0,3}})\.md", n)] if m]
    return [n for _, n in sorted(found)]


def index_rows(files):
    """[(index file, line number, group, id or "", line)]"""
    out = []
    for g in GROUPS:
        for f in index_files(files, g):
            for n, line in enumerate((files[f] or b"").decode("utf-8", "replace").replace("\r\n", "\n").split("\n"), 1):
                if line:
                    m = re.match(rf"({ID}) \| ", line)
                    out.append((f, n, g, m[1] if m else "", line))
    return out


def record_files(files):
    """{path: group} of the files that should be records."""
    return {n: g for n in files for g in [n.split("/")[0]] if g in GROUPS and re.fullmatch(r"[^/]+/[^/]+\.md", n)}


def rule_ids():
    f = ROOT / "RULES.md"
    raw = DRAFTS["RULES.md"] if "RULES.md" in DRAFTS else f.read_bytes() if f.is_file() else b""
    return set(re.findall(r"^\|\s*([A-Z]+[0-9]+)\s*\|", raw.decode("utf-8", "replace"), re.M))


def state_fault(state):
    m = re.fullmatch(r"(?:paused|removed|replaced by (\S+))(?: \(.+\))?", state or "")
    if not m:
        return "state of an old rule must be paused, removed or replaced by <rule ID>, then maybe (why)"
    return f"replaced by {m[1]}, which RULES.md doesn't have" if m[1] and m[1] not in rule_ids() else ""


def head_faults(name, group, head, body, ids, frozen):
    bad, rid = [], Path(name).stem
    if head["id"] != rid or head["group"] != group or not re.fullmatch(ID, rid) or not rid.startswith(GROUPS[group]):
        bad.append("id, group, folder and file name don't belong together")
    try:
        if dt.date.fromisoformat(head["date"]).isoformat() != head["date"]:
            raise ValueError
    except ValueError:
        bad.append("date is not YYYY-MM-DD")
    for key, form in (("links", rf"\[\[{ID}\]\](?: \[\[{ID}\]\])*"), ("replaced_by", rf"\[\[{ID}\]\]")):
        if key in head and not re.fullmatch(form, head[key]):
            bad.append(f"{key} is not written as [[id]]")
        bad += [f"broken link: {key} names {x}, which doesn't exist" for x in re.findall(ID, head.get(key, "")) if x not in ids]
    why = group == "old-rules" and state_fault(head.get("state"))
    if why:
        bad.append(why)
    f, _, lines = head["from"].partition(" ")
    if head["from"] != "new" and f not in FROZEN:
        bad.append("from is neither new nor a frozen file with lines")
    return [f"{name}: {x}" for x in bad]


def folder_faults(files):
    """Faults of the records folder, and the lines of open.txt."""
    if not files:
        return [f"the records folder is missing or empty: {RECORDS}"], []
    here = {n for n in files if not n.endswith("/")}
    wanted = {f"source/{n}" for n in (*FROZEN, "SHA256SUMS", "open.txt", "stays.txt")}
    folders = {f"{g}/" for g in (*GROUPS, "index", "source")}
    bad = [f"folder {n[:-1]} is missing" for n in sorted(folders - set(files))]
    bad += [f"{n} is missing" for n in sorted(wanted - here) if n[7:] not in ("open.txt", "stays.txt")]
    # checksums
    sums = (files.get("source/SHA256SUMS") or b"").decode("utf-8", "replace").split("\n")
    found = [re.fullmatch(r"([0-9a-f]{64}) [ *](\S+)\r?", x) for x in sums]
    bad += [f"source/SHA256SUMS line {n}: not <sha256>  <frozen file>" for n, (x, m) in enumerate(zip(sums, found), 1) if x and not (m and m[2] in FROZEN)]
    sums = [m.groups() for m in found if m]
    for n in FROZEN:
        raw = files.get(f"source/{n}")
        if raw is not None and "source/SHA256SUMS" in here and [s for s, f in sums if f == n] != [hashlib.sha256(raw).hexdigest()]:
            bad.append(f"source/{n}: differs from its checksum in SHA256SUMS")
    # files that don't belong here, limits, secrets
    records = record_files(files)
    index = {f for g in GROUPS for f in index_files(files, g)}
    for n in files:
        if n not in folders | wanted | index and n not in records:
            bad.append(f"{n}: doesn't belong here")
        if files[n] is None:
            bad.append(f"{n}: can't be read")
            continue
        if n in index or n in records:
            bad += [f"{n}: {size(files[n])} bytes, over the limit of {LIMIT}"] if size(files[n]) > LIMIT else []
        for x, line in enumerate(files[n].decode("utf-8", "replace").split("\n"), 1):
            if any(r.search(line) for r in SECRET):
                bad.append(f"{n} line {x}: looks like an account number, password, token or key")
    # records
    frozen, ids = frozen_lines(files), {Path(n).stem for n in records}
    parsed, places = {}, []
    for n, g in records.items():
        try:
            parsed[n] = head, body = parse(files[n])
        except ValueError as e:
            bad.append(f"{n}: can't be read as a record: {e}")
            continue
        bad += head_faults(n, g, head, body, ids, frozen)
        f, _, lines = head["from"].partition(" ")
        if f in frozen:
            try:
                cut = numbers(lines, len(frozen[f]))
            except ValueError as e:
                bad.append(f"{n}: from {f} {lines}: {e}")
                continue
            places += [((f, x), n) for x in cut]
            if body != "".join(frozen[f][x - 1] for x in cut):
                bad.append(f"{n}: changed record: the body is not {f} {lines}")
    # index
    seen = {}
    for f, n, g, rid, line in index_rows(files):
        if not rid:
            bad.append(f"{f} line {n}: not an index line")
            continue
        if rid in seen:
            bad.append(f"{f} line {n}: {rid} is twice in the index")
        seen[rid], name = line, f"{g}/{rid}.md"
        if name not in records:
            bad.append(f"{f} line {n}: no record {name}")
        elif name in parsed:
            want = index_line(parsed[name][0], files[name])
            if line.split(" | ")[-1] != want.split(" | ")[-1]:
                bad.append(f"{name}: changed record: its sum differs from {f} line {n}")
            elif line != want:
                bad.append(f"{name}: date, result, state or title differs from {f} line {n}")
    bad += [f"{n}: no index line for {Path(n).stem}" for n in records if Path(n).stem not in seen]
    # every line of the frozen files in exactly one place
    left, odd = ranges(files, "open.txt", frozen)
    stay, odd2 = ranges(files, "stays.txt", frozen)
    bad += odd + odd2
    if {"source/open.txt", "source/stays.txt"} <= here:
        at = {}
        for x, where in [(x, "open.txt") for x in left] + [(x, "stays.txt") for x in stay] + places:
            at.setdefault(x, []).append(where)
        wrong = {}
        for f in frozen:
            for n, line in enumerate(frozen[f], 1):
                if line.strip() and len(at.get((f, n), [])) != 1:
                    wrong.setdefault((f, tuple(at.get((f, n), []))), []).append(n)
        bad += [f"{f} {spec(ns)}: " + (f"in more than one place: {', '.join(w)}" if w else "lost line: in no record, not in open.txt or stays.txt")
                for (f, w), ns in wrong.items()]
    return bad, left


# ---- check

def check(files=None, drafts=None):
    """(faults of the records folder, faults of the other files' sizes, notes). drafts: from gate.py and release.py."""
    DRAFTS.clear()
    DRAFTS.update(drafts or {})
    files = snapshot() if files is None else files
    folder, left = folder_faults(files)
    sizes, notes = [], []
    frozen = frozen_lines(files)
    near = {f"records/{n}": size(raw) for n, raw in files.items() if raw and not n.startswith("source/")}
    texts = {}
    for d, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(x for x in dirs if x not in SKIP)
        texts |= {f.relative_to(ROOT).as_posix(): f for f in (Path(d) / x for x in sorted(names)) if f.name.lower().endswith(".md")}
    for name, f in {**texts, **DRAFTS}.items():
        try:
            near[name] = n = size(f if name in DRAFTS else f.read_bytes())
        except OSError:
            sizes.append(f"{name}: can't be read")
            continue
        most = LIMITS.get(name, LIMIT)
        if n > most:
            sizes.append(f"{name}: {n} bytes, over its limit of {most}")
    try:
        near["../PLAN.md"] = n = size(PLAN.read_bytes())
        if n > LIMIT:                              # a fault only when all its old lines are cut (user, 2026-12-23)
            uncut = re.search(rb"(?m)^\s*PLAN\.md\s", files.get("source/open.txt") or b"")
            (notes if uncut else sizes).append(f"../PLAN.md: {n} bytes, over the limit of {LIMIT}" + (", not split yet" if uncut else ""))
    except OSError:
        sizes.append("../PLAN.md is missing or can't be read")
    notes += [f"{name}: {n} bytes, near the limit of {LIMIT}" for name, n in near.items() if NEAR <= n <= LIMIT]
    for f, lines in frozen.items():
        n = sum(1 for x in set(left) if x[0] == f and lines[x[1] - 1].strip())
        if n:
            notes.append(f"{f}: {n} frozen lines still open")
        try:
            old, now = {x.rstrip("\n") for x in lines}, FROZEN[f].read_bytes().decode("utf-8", "replace").replace("\r\n", "\n").split("\n")
        except OSError:
            continue
        n = sum(1 for x in now if x.strip() and x not in old)
        if n:
            notes.append(f"{f}: {n} lines of today are not in the frozen file; carry them along when it is split")
    return [hide(x) for x in folder], [hide(x) for x in sizes], [hide(x) for x in notes]


# ---- commands

def save(files, new):
    """Writes the new texts, if they bring no fault that wasn't there before."""
    new = {n: s.encode("utf-8") for n, s in new.items()}
    before = folder_faults(files)[0]
    bad = [x for x in folder_faults({**files, **new})[0] if x not in before]
    if bad:
        sys.exit("refused, nothing written:\n" + "\n".join(hide(x) for x in bad[:10]))
    if any(n.split("/")[0] + "/" not in files for n in new):
        stop("a folder is missing, run check")
    try:
        for n, raw in new.items():
            (RECORDS / f"{n}.tmp").write_bytes(raw)
    except OSError as e:
        for n in new:
            (RECORDS / f"{n}.tmp").unlink(missing_ok=True)
        stop(f"can't write: {e}")
    try:
        for n in new:
            os.replace(RECORDS / f"{n}.tmp", RECORDS / n)
    except OSError as e:
        sys.exit(f"NOT FINISHED, run check: {e}")


def good_values(head):
    for key, value in head.items():
        if not value.strip() or value != value.strip() or not value.isprintable():
            stop(f"{key} must be one line of text")
    if len(head["title"]) > 80:
        stop("the title is longer than 80 characters")
    if any("|" in head.get(k, "") for k in ("title", "result", "state")):
        stop("no | in title, result or state")
    odd = [x for x in map(str.strip, head.get("rules", "").split(",")) if x not in rule_ids()] if "rules" in head else []
    if odd:
        stop(f"RULES.md doesn't have the rule {', '.join(odd)}")


def take(files, name, lines):
    """Takes lines out of open.txt: (their numbers, the frozen lines, the new open.txt)."""
    frozen = frozen_lines(files)
    if name not in frozen:
        stop(f"{name} is not a frozen file. With LINES only {', '.join(FROZEN)}")
    left, bad = ranges(files, "open.txt", frozen)
    if bad or len(set(left)) != len(left):
        stop("open.txt is not in order, run check")
    try:
        cut = numbers(lines, len(frozen[name]))
    except ValueError as e:
        stop(f"{name} {lines}: {e}")
    odd = [n for n in cut if (name, n) not in set(left)]
    if odd:
        stop(f"not open: {name} {spec(odd)}")
    return cut, frozen[name], written(set(left) - {(name, n) for n in cut})


def written(lines):
    by = {f: [n for g, n in lines if g == f] for f in FROZEN}
    return "".join(f"{f} {spec(ns)}\n" for f, ns in by.items() if ns)


def add(a):
    files, new = snapshot(), {}
    if len(a.source) == 2:
        cut, lines, new_open = take(files, *a.source)
        origin, body = f"{a.source[0]} {spec(cut)}", "".join(lines[n - 1] for n in cut)
    elif len(a.source) > 2 or a.source[0] in FROZEN:
        stop("--from needs a frozen file and LINES (such as 1-33,40), or the path of a text file")
    else:
        try:
            origin, body, new_open = "new", text(Path(a.source[0]).read_bytes()), None
        except (OSError, UnicodeDecodeError):
            stop(f"{a.source[0]} is not a text file that can be read")
    if not body.strip():
        stop("there is no text in it")
    used = {Path(n).stem for n in record_files(files)} | {r[3] for r in index_rows(files)}
    rid = a.id or next((x for x in (f"{GROUPS[a.group]}{n:03}" for n in range(1, 1000)) if x not in used), "")
    if not re.fullmatch(ID, rid) or not rid.startswith(GROUPS[a.group]):
        stop(f"an id of {a.group} is {GROUPS[a.group]} and small letters or digits")
    if rid in used:
        stop(f"the id {rid} is in use")
    head = {"id": rid, "group": a.group, "date": a.date or str(dt.date.today()), "title": a.title, "from": origin,
            **{k: getattr(a, k) for k in ("result", "state", "rules", "links") if getattr(a, k) is not None}}
    good_values(head)
    record = build(head, body)
    line = index_line(head, record.encode("utf-8")) + "\n"
    last = (index_files(files, a.group) or [f"index/{a.group}-1.md"])[-1]
    old = text(files.get(last) or b"")
    old += "\n" if old and not old.endswith("\n") else ""
    if len(old.splitlines()) >= INDEX_LINES or len((old + line).encode("utf-8")) > NEAR:
        last, old = f"index/{a.group}-{int(re.findall('[0-9]+', last)[-1]) + 1}.md", ""
    new = {f"{a.group}/{rid}.md": record, last: old + line, **({} if new_open is None else {"source/open.txt": new_open})}
    save(files, new)
    print(f"[[{rid}]]")


def found(files, rid):
    name = next((n for n in record_files(files) if Path(n).stem == rid), None)
    return name or stop(f"no record {rid}")


def change(a):
    files = snapshot()
    name = found(files, a.id)
    if a.key not in SETTABLE:
        stop(f"only {', '.join(SETTABLE)} can be set")
    try:
        head, body = parse(files[name])
    except ValueError as e:
        stop(f"{name}: {e}")
    rows = [r for r in index_rows(files) if r[3] == a.id]
    if [r[4] for r in rows] != [index_line(head, files[name])]:      # a new sum would hide the damage
        stop(f"{a.id} and its index line don't fit together, run check")
    head[a.key] = a.value
    good_values(head)
    record, (f, n, *_) = build(head, body), rows[0]
    lines = text(files[f]).split("\n")
    lines[n - 1] = index_line(head, record.encode("utf-8"))
    save(files, {name: record, f: "\n".join(lines)})
    print(f"[[{a.id}]] {a.key}: {a.value}")


def stays(a):
    files = snapshot()
    cut, _, new_open = take(files, a.file, a.lines)
    old, bad = ranges(files, "stays.txt", frozen_lines(files))
    if bad:
        stop("stays.txt is not in order, run check")
    save(files, {"source/stays.txt": written(set(old) | {(a.file, n) for n in cut}), "source/open.txt": new_open})
    print(f"stays: {a.file} {spec(cut)}")


def find(a):
    files, hits = snapshot(), []
    for n in record_files(files):
        s = (files[n] or b"").decode("utf-8", "replace").lower()
        if all(w.lower() in s for w in a.words):
            try:
                head = parse(files[n])[0]
                hits.append(f"{head['id']}  {head['date']}  {head['title']}")
            except ValueError:
                hits.append(f"{Path(n).stem}  can't be read as a record")
    print(*hits[:20], *([f"and {len(hits) - 20} more"] if len(hits) > 20 else [] if hits else ["nothing found"]), sep="\n")


def show(a):
    files = snapshot()
    print((files[found(files, a.id)] or b"").decode("utf-8", "replace").replace("\r\n", "\n"), end="")


def run_check(a):
    folder, sizes, notes = check()
    bad = folder + sizes
    print(*bad, *(f"note: {x}" for x in notes), f"RECORDS: {'FAIL' if bad else 'ok'}", sep="\n")
    return 1 if bad else 0


class Parser(argparse.ArgumentParser):
    def error(self, message):
        stop(message)


def main():
    p = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    sub = p.add_subparsers(required=True, metavar="COMMAND")

    def command(name, run, *args):
        c = sub.add_parser(name, allow_abbrev=False)
        c.set_defaults(run=run)
        for x in args:
            c.add_argument(x)
        return c
    command("find", find).add_argument("words", nargs="+")
    command("show", show, "id")
    c = command("add", add)
    c.add_argument("group", choices=GROUPS)
    c.add_argument("title")
    c.add_argument("--from", dest="source", nargs="+", required=True)
    for x in ("date", "id", "result", "state", "rules", "links"):
        c.add_argument(f"--{x}")
    command("set", change, "id", "key", "value")
    command("stays", stays, "file", "lines")
    command("check", run_check)
    a = p.parse_args()
    try:
        return a.run(a)
    except UnicodeDecodeError:
        stop("a file in the records folder is not UTF-8 text, run check")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
