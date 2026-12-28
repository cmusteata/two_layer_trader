"""folder.py: keeps each agent in its own folder (no AI, changes nothing). Claude Code starts it before a tool runs (PreToolUse).

  folder.py <agent>    from .claude/agents/<agent>.md, before every tool of that agent: only ../reports/<job>/<agent>/ and what is below it.
                       The quant may also run one of its own scripts: the trader's Python, -I -B and the script's full path, nothing else
  folder.py lead       from .claude/settings.json, before an agent is started (Agent) or continued (SendMessage): the message to one of the
                       six is only the path of its folder, or REREAD. The folder and its task.md must exist, and the permission mode
                       must be one of MODES: in auto mode Claude Code copies the user's messages to the agents

The call comes as JSON on stdin. Exit code 0: for an agent the call is also approved (permissionDecision "allow"), so the user isn't asked; for
the lead only no objection. The deny and ask rules of settings.json still count for both. Exit code 2: blocked, one line says what is allowed.
Whatever is unclear and every error is blocked. If this script can't start or takes too long, "onFailure: block" blocks.
What a script of the quant opens while it runs is not seen here.
"""
import json, os, re, sys

AGENTS = ("keeper", "analyst", "tester", "builder", "quant", "reconciler")
REREAD = "task.md has changed, read it again."
MODES = ("default", "acceptEdits")
WRONG_MODE = "wrong mode"
WORK = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
REPORTS = os.path.join(WORK, "reports")
PYTHON = os.path.join(os.path.dirname(WORK), "two_layer_trader", ".venv", "Scripts", "python.exe").replace("\\", "/")
PATHS = {"Read": "file_path", "Edit": "file_path", "Write": "file_path", "Grep": "path", "Glob": "path"}
# "..", a start at a root or home, a drive, and { } or [ ] that could become one of these
LEADS_OUT = re.compile(r"\.\\*\.|:|^[\s!]*[/\\~]|[{,]\s*[/\\~]|[{,]\s*\.*\s*[/\\,}]|\.[,}]|\[[^\]]*\.[^\]]*\]")


def inside(path, agent):
    """The parts of a path below REPORTS, <job> first, or None if it is not in the agent's folder. Links and ".." are resolved."""
    top, real = os.path.realpath(REPORTS), os.path.realpath(path)
    if not os.path.normcase(real).startswith(os.path.normcase(top) + os.sep):
        return None
    parts = real[len(top) + 1:].split(os.sep)
    return parts if len(parts) > 1 and parts[1].lower() == agent else None


def path_ok(path, agent, cwd):
    full = re.match(r"[A-Za-z]:[/\\]", path)
    if not path or path != path.strip() or path[0] in "/\\~" or ":" in path[2 if full else 0:]:
        return False
    return inside(path if full else os.path.join(cwd, path), agent) is not None


def command_ok(command, agent):
    m = re.fullmatch(r'("?)([A-Za-z0-9_./:-]+)\1 -I -B ("?)([A-Za-z]:/[A-Za-z0-9_./-]+\.py)\3', command)
    return bool(m) and m[2].lower() == PYTHON.lower() and path_ok(m[4], agent, "") and os.path.isfile(m[4])


def agent_ok(call, agent):
    tool, given = call["tool_name"], call["tool_input"]
    if tool == "SubagentHandback":                 # its report to the lead
        return True
    if tool == "Bash":
        return agent == "quant" and command_ok(given["command"], agent)
    if tool not in PATHS or not path_ok(given[PATHS[tool]], agent, call["cwd"]):
        return False
    pattern = given["pattern"] if tool == "Glob" else given.get("glob") or ""      # the pattern of Grep is searched text, not a path
    return not LEADS_OUT.search(pattern)


def own_folder(text, agent):
    """The folder a message names, or "" if it is anything else than the plain path of an agent's folder with a task.md."""
    said = text.replace("\\", "/").removesuffix("/")
    real = os.path.realpath(said)
    plain = said.lower() == real.replace("\\", "/").lower()
    return real.lower() if plain and len(inside(real, agent) or "") == 2 and os.path.isfile(os.path.join(real, "task.md")) else ""


def lead_ok(call):
    tool, given = call["tool_name"], call["tool_input"]
    if tool == "Agent":
        agent = (given.get("subagent_type") or "").strip().lower()
        if agent not in AGENTS:
            return True
        return bool(own_folder(given["prompt"], agent)) if call.get("permission_mode") in MODES else WRONG_MODE
    if tool != "SendMessage":
        return False
    if given["to"] == "main":                      # an agent's message to the lead
        return True
    if not re.fullmatch(r"[A-Za-z0-9_-]+", given["to"]):
        return False
    log = os.path.join(call["transcript_path"].removesuffix(".jsonl"), "subagents", f"agent-{given['to']}")
    with open(log + ".meta.json", encoding="utf-8") as f:                          # no such agent: an error, so blocked
        agent = json.load(f)["agentType"].strip().lower()
    if agent not in AGENTS:
        return True
    if call.get("permission_mode") not in MODES:
        return WRONG_MODE
    with open(log + ".jsonl", encoding="utf-8") as f:
        first = json.loads(f.readline())["message"]["content"]                     # the message it was started with
    folder = own_folder(first if isinstance(first, str) else first[0]["text"], agent)
    return bool(folder) and (given["message"] == REREAD or own_folder(given["message"], agent) == folder)


def main():
    who, ok = sys.argv[1] if len(sys.argv) == 2 else "", False
    try:
        call = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        ok = lead_ok(call) if who == "lead" else who in AGENTS and agent_ok(call, who)
    except Exception:                              # unclear is blocked
        pass
    if ok is True:
        if who != "lead":
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                                     "permissionDecisionReason": "tools/folder.py: in its own folder"}}))
        return 0
    if ok == WRONG_MODE:
        print(f"Blocked by tools/folder.py. Allowed: to start or continue {', '.join(AGENTS)} only in the permission mode {' or '.join(MODES)}. "
              "The user switches with Shift+Tab to accept edits.", file=sys.stderr)
        return 2
    below = REPORTS.replace("\\", "/") + "/<job>/"
    print("Blocked by tools/folder.py. Allowed: " + (
        f"the message to {', '.join(AGENTS)} is only the full path of its folder, {below}<agent>, with a task.md in it, or to continue it "
        f"\"{REREAD}\" SendMessage needs the agentId, not a name." if who == "lead" else
        f"Read, Edit, Write, Grep and Glob in {below}{who}/, with the full path" + (
            f", and as the whole Bash command: {PYTHON} -I -B <full path of your own .py file there>" if who == "quant" else "") + "."), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
