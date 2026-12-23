"""audit.py: starts the audit of a build as a separate session on the user's Pro login. The only way an audit, or any `claude -p`, is started.

  python tools/audit.py        on the build branch, everything staged, after a gate PASS

It takes nothing else: the auditor gets the build's name and the report folder. The session can read the clone and the report folder, and
write one file, its own audit file. No shell, no MCP servers, no memory notes. ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN are removed first;
if the session is not on the Pro login, it is refused or ended, and its PASS doesn't count.
"""
import json, os, re, shutil, subprocess, sys, threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate as G
import keep

CLAUDE, LIMIT_S = [shutil.which("claude") or "claude"], 3600
TOOLS = ["Read", "Grep", "Glob", "Write"]


def stop(why):
    sys.exit(f"refused: {why}")


def clean_env():
    """Without the keys, and without anything else that names another login or this chat. ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC", "CLAUDE"))}
    return {**env, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def check_login(env):
    r = subprocess.run([*CLAUDE, "auth", "status"], cwd=G.ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       stdin=subprocess.DEVNULL, timeout=60)
    try:
        s = json.loads(r.stdout)
        ok = s["authMethod"] == "claude.ai" and s["subscriptionType"] == "pro" and not s.get("apiKeySource")
    except (ValueError, KeyError, TypeError, AttributeError):
        ok = False
    if not ok:                                     # the answer holds the e-mail address: never printed
        stop("not the Pro login. Look with: claude auth status")


def rule(p):
    """A path the way a permission rule wants it: //c/Users/..."""
    p = Path(p).resolve().as_posix()
    return "//" + p[0].lower() + p[2:] if p[1:2] == ":" else "/" + p


def session(env, out, mine):
    """Runs the auditor. (its last record, why it doesn't count or "")"""
    hidden = [f"Read({rule(out / f)})" for f in ("builder.md", "tester.md")]
    cmd = [*CLAUDE, "-p", f"Build: {out.name}\nReport folder: {out}", "--agent", "auditor", "--permission-mode", "dontAsk",
           "--setting-sources", "project", "--strict-mcp-config", "--disable-slash-commands", "--tools", ",".join(TOOLS),
           "--allowedTools", f"Edit({rule(mine)})", "--disallowedTools", *hidden,
           "--add-dir", str(out), "--output-format", "stream-json", "--verbose"]
    p = subprocess.Popen(cmd, cwd=G.ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace")
    clock = threading.Timer(LIMIT_S, p.kill)
    clock.start()
    started, last, why = False, {}, ""
    try:
        for line in p.stdout:
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if not isinstance(x, dict):
                continue
            if x.get("type") == "system" and x.get("subtype") == "init":
                started = True
                if x.get("apiKeySource") != "none":
                    why = "the session is not on the Pro login"
                elif set(x.get("tools") or ["?"]) - set(TOOLS) or x.get("mcp_servers"):
                    why = "the session has other tools than " + ", ".join(TOOLS)
            elif not started and x.get("type") in ("assistant", "result"):
                why = "the session did not say which login it uses"
            if why:
                break
            if x.get("type") == "result":
                last = x
    finally:
        clock.cancel()
        if why or p.poll() is None and not last:
            p.kill()
        p.stdout.close()
        p.wait()
    if not why and (not last or last.get("is_error") or p.returncode):
        why = "the session broke off: " + re.sub(r"\S+@\S+", "(e-mail)", str(last.get("result") or f"exit code {p.returncode}"))[:300]
    return last, why


def main():
    if not G.branch().startswith("build/"):
        stop("run it on a build branch")
    out, f = G.folder(), G.folder() / "gate.json"
    this = G.diff_id(G.base_commit(), G.staged_tree())
    g = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    if (g.get("id"), g.get("verdict")) != (this, "PASS"):
        stop(f"no gate PASS for this diff ({this})")
    env = clean_env()
    check_login(env)
    n = 1
    while (mine := out / ("audit.md" if n == 1 else f"audit-{n}.md")).exists():
        n += 1
    files = lambda: {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    before = files()
    print(f"audit of {out.name} {this} started, on the Pro login. This takes some minutes.", flush=True)
    last, why = session(env, out, mine)
    after = files()
    first = after.get(mine, b"").decode("utf-8-sig", "replace").split("\n")[0].strip()
    other = [p.name for p in {**before, **after} if p != mine and before.get(p) != after.get(p)]
    if not why:
        why = ("no audit file was written" if mine not in after else f"other files changed during the audit: {', '.join(other)}" if other else
               "" if first in (f"PASS {this}", f"FAIL {this}") else f"the first line of {mine.name} is not PASS or FAIL with the id {this}")
    use = [u for u in (last.get("modelUsage") or {}).values() if isinstance(u, dict)]
    total = lambda *k: sum(int(u.get(x) or 0) for u in use for x in k)
    tokens = total("inputTokens", "outputTokens", "cacheCreationInputTokens", "cacheReadInputTokens")
    if why and first.startswith("PASS"):           # release.py must not find it. A FAIL stays and counts
        mine.replace(out / f"void-{mine.stem}-{this}.md")
    print(f"AUDIT DOES NOT COUNT: {why}" if why else f"AUDIT {first}  {mine}",
          f"tokens: {tokens}, {total('cacheReadInputTokens')} of them read again from the cache", sep="\n", flush=True)
    if tokens:
        keep.cost(out.name, "auditor", tokens, last.get("total_cost_usd"))
    return 1 if why or not first.startswith("PASS") else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if len(sys.argv) > 1:
        sys.exit(__doc__)
    sys.exit(main())
