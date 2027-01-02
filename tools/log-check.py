"""log-check.py: what one agent, or the lead, did and used, from Claude Code's session logs (no AI). It only reads and prints.

  python tools/log-check.py <job> <agent> <agentId>    tokens and every tool call of one agent; calls outside its folder ../reports/<job>/<agent>/,
                                                       errors and results that were too long are listed at the end. For Bash it shows the command
  python tools/log-check.py lead <build>               the lead's tokens, answers and questions to the user in all its sessions since the line
                                                       "Start: <date> <time>" in ../reports/<build>-agents/lead/state.md (this PC's time), the same for
                                                       each of its assistants, and the sum of the lead and all assistants

Tokens: input + cache written + cache read + output, each answer of the model once. A question: the log says for each call who decided
(permissionDecision); "user_temporary" or "user_permanent" means the user was asked. "most read by one answer" (input + cache written + cache read):
how full the session got.
Not the lead's: a session with the line "agent-setting: auditor", which Claude Code writes when audit.py starts one. Every other session of this
project since the start counts as the lead's, also one in which the user did something else; each is shown on its own line.
An assistant: a log in the subagents folder of a session of the lead with the agent type "assistant". If the same one is in two sessions, it counts once.
The five agents are not in the sum.
Ends with an error if there is not exactly one log of the agent, no line "Start:", no session, or no log of an assistant.
"""
import datetime as dt, json, re, sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT.parent / "reports"
LOGS = Path.home() / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(ROOT))
KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def stop(why):
    sys.exit(f"refused: {why}")


def rows(f):
    with f.open(encoding="utf-8") as lines:
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:                     # the last line of a session that is still running
                continue
            if isinstance(r, dict):
                yield r


def blocks(r):
    c = (r.get("message") or {}).get("content")
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def total(usage):
    s = {k: sum(u.get(k) or 0 for u in usage.values()) for k in KEYS}
    return sum(s.values()), s


def agent(job, name, aid):
    found = list(LOGS.glob(f"*/subagents/*{aid}.jsonl"))
    if len(found) != 1:
        stop(f"{len(found)} logs for the agentId {aid}, not exactly one")
    home = (REPORTS / job / name).as_posix().lower()
    usage, seen, places, commands, odd = {}, set(), {}, [], []
    for r in rows(found[0]):
        m = r.get("message") or {}
        if m.get("usage"):
            usage[m.get("id")] = m["usage"]
        for b in blocks(r):
            if b.get("type") == "tool_use" and b["id"] not in seen:
                seen.add(b["id"])
                if b["name"] == "Bash":
                    commands.append(str(b["input"].get("command")))
                    continue
                p = str(b["input"].get("file_path") or b["input"].get("path") or "(no path)").replace("\\", "/")
                ok = p.lower() == home or p.lower().startswith(home + "/") and ".." not in p
                places.setdefault(p[len(home) + 1:] or "(its folder)" if ok else "OUTSIDE " + p, Counter())[b["name"]] += 1
                odd += [] if ok else [f"{b['name']} {p}"]
            if b.get("type") == "tool_result" and (b.get("is_error") or "persisted-output" in str(b.get("content"))):
                odd.append("RESULT " + str(b.get("content"))[:300])
    n, parts = total(usage)
    print(f"tokens {n} {parts}", *(f"  {p} {dict(c)}" for p, c in sorted(places.items())), *(f"  Bash: {c}" for c in commands),
          "outside, errors, results that were too long:" + ("" if odd else " none"), *(f"  {x}" for x in odd), sep="\n")


def since(f, start):
    """(the usage of each answer, the calls the user was asked about, a session of the auditor?, the first time) in one log since the start"""
    own, calls, auditor, first = {}, set(), False, ""
    for r in rows(f):
        auditor = auditor or r.get("agentSetting") == "auditor"
        if not r.get("timestamp") or dt.datetime.fromisoformat(r["timestamp"]) < start:
            continue
        first, m = first or r["timestamp"], r.get("message") or {}
        if r.get("type") == "assistant" and m.get("usage"):
            own[m.get("id")] = m["usage"]
        if str((r.get("permissionDecision") or {}).get("source")).startswith("user"):
            calls |= {b["tool_use_id"] for b in blocks(r) if b.get("type") == "tool_result"}
    return own, calls, auditor, first


def line(who, first, own, calls):
    at, full = dt.datetime.fromisoformat(first).astimezone(), max(sum(u.get(k) or 0 for k in KEYS[:3]) for u in own.values())
    return f"  {who} from {at:%Y-%m-%d %H:%M}: {total(own)[0]} tokens, {len(own)} answers, {len(calls)} questions, most read by one answer {full}"


def lead(name):
    f = REPORTS / f"{name}-agents/lead/state.md"
    m = re.search(r"(?m)^Start: (\d{4}-\d\d-\d\d \d\d:\d\d)\s*$", f.read_text(encoding="utf-8-sig")) if f.is_file() else None
    if not m:
        stop(f'no line "Start: <date> <time>" in {f}')
    start, usage, asked, lines, audits, helpers = dt.datetime.fromisoformat(m[1]).astimezone(), {}, 0, [], 0, {}
    for f in sorted(LOGS.glob("*.jsonl"), key=lambda f: f.stat().st_mtime):
        if f.stat().st_mtime < start.timestamp():
            continue
        own, calls, auditor, first = since(f, start)
        if auditor:
            audits += 1
        elif own:
            usage |= own
            asked += len(calls)
            lines.append(line(f.stem[:8], first, own, calls))
            for meta in (LOGS / f.stem / "subagents").glob("*.meta.json"):
                if json.loads(meta.read_text(encoding="utf-8")).get("agentType") != "assistant":
                    continue
                log = meta.with_name(meta.name.replace(".meta.json", ".jsonl"))
                if not log.is_file():
                    stop(f"no log of the assistant {log}")
                its, asks, _, at = since(log, start)
                if its:
                    old = helpers.get(log.stem, (at, {}, set()))
                    helpers[log.stem] = min(old[0], at), old[1] | its, old[2] | asks
    if not lines:
        stop(f"no session of the lead since {start:%Y-%m-%d %H:%M} in {LOGS}")
    n, parts = total(usage)
    everything, questions = dict(usage), asked
    for _, its, asks in helpers.values():
        everything |= its
        questions += len(asks)
    print(f"lead of {name} since {start:%Y-%m-%d %H:%M}: tokens {n} {parts}", f"answers {len(usage)}, questions to the user {asked}, sessions {len(lines)}",
          *lines, f"assistants {len(helpers)}", *(line(who.removeprefix("agent-")[:9], *h) for who, h in sorted(helpers.items(), key=lambda x: x[1][0])),
          f"sum of the lead and all assistants: tokens {total(everything)[0]}, answers {len(everything)}, questions {questions}",
          f"left out: {audits} sessions of the auditor", sep="\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    a = sys.argv[1:]
    if not all(re.fullmatch(r"\w[\w.-]*", x) for x in a) or len(a) not in (2, 3) or len(a) == 2 and a[0] != "lead":
        sys.exit(__doc__)
    lead(a[1]) if len(a) == 2 else agent(*a)
