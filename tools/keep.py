"""keep.py: the cost file, and the backup of PLAN.md and the records to OneDrive (no AI). gate.py and release.py don't call it.

  python tools/keep.py cost <build> <agent> <tokens> [<calculated dollars>]     adds a line to ../agent_costs.csv
  python tools/keep.py backup      PLAN.md, a dated copy of it, agent_costs.csv and the records folder to two_layer_trader_backup in OneDrive

The backup stops if PLAN.md or the cost file seems to hold an account number, password, token or key. First it runs the check of records.py:
with a fault in the records folder no record is copied, so the good copy there stays, and the exit code is not 0. No record is ever deleted
there. It keeps the last 20 dated copies of PLAN.md, but deletes older ones only if the user has made a file delete_ok.txt in the backup folder.
"""
import datetime as dt, os, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate as G
import records
from records import SECRET

PLAN, COSTS = G.WORK / "PLAN.md", G.WORK / "agent_costs.csv"
HEAD, LINE = "date,build,agent,tokens,dollars", r"(\d{4}-\d\d-\d\d,[\w.-]+,[\w.-]+),\d{1,8},(\d+\.\d\d)?"
FOLDER, KEEP, DATED = "two_layer_trader_backup", 20, r"PLAN_(\d{4}-\d\d-\d\d)_r(\d+)(?:_(\d+))?\.md"


def stop(why):
    sys.exit(f"refused: {why}")


def cost(build, agent, tokens, dollars=None):
    line = f"{dt.date.today()},{build},{agent},{int(tokens)},{'' if dollars is None else format(float(dollars), '.2f')}"
    if not re.fullmatch(LINE, line):
        stop("cost needs: build, agent, tokens (a number), and maybe the calculated dollars")
    new = not COSTS.exists()
    with COSTS.open("a", encoding="utf-8", newline="\n") as f:
        f.write((HEAD + "\n" if new else "") + line + "\n")
    print(f"cost file: {line}")


def checked(f):
    """The bytes of the file, if it holds nothing that must stay on this PC."""
    if not f.is_file() or not f.stat().st_size:
        stop(f"{f} is missing or empty")
    raw = f.read_bytes()
    try:
        lines = raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        stop(f"{f.name} is not UTF-8 text, so it can't be checked")
    if f == COSTS:                                 # the numbers of tokens may be long, so the format is checked instead
        odd = [n for n, l in enumerate(lines, 1) if l != HEAD and not re.fullmatch(LINE, l)]
        if odd:
            stop(f"{f.name}, line {', '.join(map(str, odd))}: not a line of keep.py")
        lines = [re.sub(LINE, r"\1", l) for l in lines]
    bad = [str(n) for n, l in enumerate(lines, 1) if any(r.search(l) for r in SECRET)]
    if bad:
        stop(f"{f.name}, line {', '.join(bad)}: looks like an account number, password, token or key. Nothing copied")
    return raw


def backup():
    base = os.environ.get("OneDrive", "").strip()
    if not base or not Path(base).is_dir():
        stop("the environment variable OneDrive is not set, or its folder is not there. No backup made")
    to = Path(base).resolve() / FOLDER
    if to.resolve() != to:
        stop(f"{to} is a link to another place")
    v = re.search(r"-(r\d+)\"", (G.ROOT / "trader/__init__.py").read_text(encoding="utf-8"))
    if not v:
        stop("no version in trader/__init__.py")
    held = records.snapshot()                      # exactly what is checked is copied
    faults, sizes, _ = records.check(held)
    for x in sizes + faults:
        print(f"records.py check: {x}")
    files = {"PLAN.md": checked(PLAN), **({COSTS.name: checked(COSTS)} if COSTS.exists() else {})}
    to.mkdir(exist_ok=True)
    name, n = f"PLAN_{dt.date.today()}_{v[1]}", 1
    dated = f"{name}.md"
    while (to / dated).exists() and (to / dated).read_bytes() != files["PLAN.md"]:     # never over an earlier copy of the same day
        n += 1
        dated = f"{name}_{n}.md"
    files[dated] = files["PLAN.md"]
    names = ", ".join(files)
    if not faults:
        if (to / "records").resolve() != to / "records":
            stop(f"{to / 'records'} is a link to another place")
        files |= {f"records/{f}": raw for f, raw in held.items() if not f.endswith("/")}
        for f in held:
            (to / "records" / f).parent.mkdir(parents=True, exist_ok=True)
            if f.endswith("/"):
                (to / "records" / f).mkdir(exist_ok=True)
    for f, raw in files.items():
        (to / f).write_bytes(raw)
    bad = [f for f, raw in files.items() if (to / f).read_bytes() != raw]
    if bad:
        sys.exit(f"BACKUP NOT GOOD: the copy differs from the original: {', '.join(bad)}")
    print(f"backup: {names}{'' if faults else ' and the records'} in {to}, compared, all the same")
    old = {f: re.fullmatch(DATED, f.name) for f in to.iterdir() if f.is_file()}
    old = sorted((f for f in old if old[f]), key=lambda f: (old[f][1], int(old[f][2]), int(old[f][3] or 1)))[:-KEEP]
    if old and not (to / "delete_ok.txt").exists():
        print(f"{len(old)} dated copies more than {KEEP}. Nothing deleted: the user must first make the file {to / 'delete_ok.txt'}")
    elif old:
        for f in old:
            f.unlink()
        print(f"deleted, older than the last {KEEP}: {', '.join(f.name for f in old)}")
    if faults:
        sys.exit("BACKUP NOT COMPLETE: the records folder has faults (see above). No record copied, the older copy stays")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    a = sys.argv[1:]
    if a == ["backup"]:
        backup()
    elif a[:1] == ["cost"] and len(a) in (4, 5) and re.fullmatch(r"\d+", a[3]) and re.fullmatch(r"\d+(\.\d+)?", a[4] if len(a) == 5 else "0"):
        cost(*a[1:])
    else:
        sys.exit(__doc__)
