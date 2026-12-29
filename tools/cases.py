"""cases.py: tester and builder get the cases without the solution; then the three results are laid side by side (no AI, decides nothing).

  python tools/cases.py hide JOB       writes ../reports/JOB/tester/instructions.json and ../reports/JOB/builder/instructions.json: the analyst's
                                       instructions.json without expected, calculation and result. Both folders must exist
  python tools/cases.py compare JOB    the results of analyst, tester and builder, case by case, same or different

JOB is the folder with the agents' folders. The analyst's file is ../reports/JOB/analyst/instructions.json:
  {"answer": ..., "reason": ..., "rule": ..., "names": ..., "cases": [{"id", "rule", "inputs", "calculation", "expected", "result"}, ...]}
Tester and builder each write results.json next to their instructions.json:
  {"answer": "ACCEPT" or "REJECT", "reason": ..., "cases": [{"id": "C1", "result": [...]}, ...]}, the tester also "old_tests": [...]
A result is a list of plain facts, [] if nothing happens; what they mean stands in analyst.md, tester.md and builder.md:
  {"day": "2026-12-10", "what": "buy", "sell", "cancel", "position" or "told", "stock": "L1", "shares": 4}
The order of the facts doesn't count, a fact that is there twice does.

Refused, so neither same nor different: anything in another form; an unknown field, it could hold the solution; a copy that is not what hide would
write now; results older than their instructions. Exit code: 0 whenever the comparison was made, also with differences; else 1.
"""
import datetime as dt, json, re, sys
from collections import Counter
from pathlib import Path

REPORTS = Path(__file__).resolve().parents[2] / "reports"
SOLUTION = ("calculation", "expected", "result")
TOP, CASE = {"answer", "reason", "rule", "names", "cases"}, {"id", "rule", "inputs", *SOLUTION}
WHAT, FACT = ("buy", "sell", "cancel", "position", "told"), {"day", "what", "stock", "shares"}
OTHERS = ("tester", "builder")


def stop(why):
    sys.exit(f"refused: {why}")


def read(f):
    try:
        x = json.loads(f.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        stop(f"{f} can't be read: {e}")
    return x if isinstance(x, dict) else stop(f"{f} is not {{...}}")


def facts(result, where):
    """The result as something that can be compared."""
    if not isinstance(result, list):
        stop(f"{where}: the result is not a list of facts")
    out = Counter()
    for x in result:
        if not isinstance(x, dict) or set(x) != FACT:
            stop(f"{where}: a fact has exactly {', '.join(sorted(FACT))}, not: {x}")
        try:
            day = isinstance(x["day"], str) and dt.date.fromisoformat(x["day"]).isoformat() == x["day"]
        except ValueError:
            day = False
        told, n = x["what"] == "told", x["shares"]
        if not day:
            stop(f"{where}: day is not YYYY-MM-DD: {x}")
        if x["what"] not in WHAT:
            stop(f"{where}: what is not one of {', '.join(WHAT)}: {x}")
        if not isinstance(x["stock"], str) or x["stock"] != x["stock"].strip() or not (x["stock"] or told):
            stop(f"{where}: no stock: {x}")
        if type(n) not in (int, float) or not 0 <= n < 1e9 or told and n:
            stop(f"{where}: shares is not a number from 0 on, or not 0 for told: {x}")
        out[x["day"], x["what"], x["stock"], n] += 1
    return out


def by_id(cases, where, fields):
    """{id: case}, each with exactly these fields and its own id."""
    if not isinstance(cases, list):
        stop(f"{where}: cases is not a list")
    out = {}
    for c in cases:
        if not isinstance(c, dict) or set(c) != fields:
            stop(f"{where}: a case has exactly {', '.join(sorted(fields))}, not: {', '.join(sorted(c)) if isinstance(c, dict) else c}")
        if not isinstance(c["id"], str) or not re.fullmatch(r"\w+", c["id"]) or c["id"] in out:
            stop(f"{where}: every case needs its own id of letters and digits: {c['id']!r}")
        facts(c["result"], f"{where}, {c['id']}")
        out[c["id"]] = c
    return out


def analyst(job):
    """(his cases, the text without the solution)"""
    f = job / "analyst/instructions.json"
    x = read(f)
    if x.get("answer") != "ACCEPT":
        stop(f"the analyst's answer is {x.get('answer')!r}, not ACCEPT")
    if set(x) != TOP:
        stop(f"{f} has exactly {', '.join(sorted(TOP))}, not: {', '.join(sorted(x))}")
    cases = by_id(x["cases"], "analyst", CASE)
    if not cases:
        stop("the analyst has no case")
    bare = {**x, "cases": [{k: v for k, v in c.items() if k not in SOLUTION} for c in x["cases"]]}
    return cases, json.dumps(bare, indent=1, ensure_ascii=False) + "\n"


def hide(job):
    cases, bare = analyst(job)
    files = [job / who / "instructions.json" for who in OTHERS]
    gone = [str(f.parent) for f in files if not f.parent.is_dir()]
    if gone:
        stop(f"no folder {', '.join(gone)}. Nothing written")
    for f in files:
        same = f.is_file() and f.read_bytes() == bare.encode("utf-8")
        if not same:                                   # an unchanged file keeps its time: results for it stay good
            f.write_bytes(bare.encode("utf-8"))
        print(f"{'unchanged' if same else 'written'}: {f}  {len(cases)} cases without {', '.join(SOLUTION)}")


def compare(job):
    cases, bare = analyst(job)
    results, answers = {"analyst": {i: c["result"] for i, c in cases.items()}}, {}
    for who in OTHERS:
        given, own = job / who / "instructions.json", job / who / "results.json"
        if not given.is_file() or given.read_bytes() != bare.encode("utf-8"):
            stop(f"{given} is not what hide would write now: {who} worked with another text")
        x = read(own)
        if own.stat().st_mtime_ns < given.stat().st_mtime_ns:
            stop(f"{own} is older than the instructions: {who} must answer again")
        if x.get("answer") not in ("ACCEPT", "REJECT") or not str(x.get("reason") or "").strip():
            stop(f"{own} needs the answer ACCEPT or REJECT, and a reason")
        found = by_id(x.get("cases"), who, {"id", "result"})
        if found.keys() - cases.keys():
            stop(f"{who}: cases that the analyst doesn't have: {', '.join(sorted(found.keys() - cases.keys()))}")
        results[who], answers[who] = {i: c["result"] for i, c in found.items()}, f"{who}: {x['answer']}: {x['reason']}"
    print(*answers.values(), sep="\n")
    differ = 0
    for i in cases:
        said = {who: facts(r[i], who) if i in r else None for who, r in results.items()}
        same = said["analyst"] == said["tester"] == said["builder"]
        differ += not same
        print(f"{i}  {'same' if same else 'different'}")
        if not same:
            for who, c in said.items():
                text = "no result" if c is None else "; ".join(f"{d} {w} {s} {n:g}".replace("  ", " ") for d, w, s, n in sorted(c.elements())) or "nothing happens"
                print(f"    {who + ':':9} {text}")
    print(f"{len(cases)} cases: {len(cases) - differ} same, {differ} different")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    a = sys.argv[1:]
    if len(a) != 2 or a[0] not in ("hide", "compare"):
        sys.exit(__doc__)
    if not re.fullmatch(r"\w[\w.-]*", a[1]) or not (REPORTS / a[1]).is_dir():
        stop(f"no folder {a[1]} in {REPORTS}")
    {"hide": hide, "compare": compare}[a[0]](REPORTS / a[1])
