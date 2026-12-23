"""(r162, user 2026-12-22) Who asked for a start or stop, and which code is running. Records and texts only: nothing here can keep
the trader from starting or stopping, every error ends in "unknown"."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

# Words of the command line that are written down; anything else could be a secret and is recorded as (hidden).
WORDS = {"start", "restart", "stop", "run", "--live", "--paper", "--code", "--api", "--auto", "--learn", "--sessions"}


def _user() -> str:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        buf, n = ctypes.create_unicode_buffer(257), wintypes.DWORD(257)
        if ctypes.WinDLL("advapi32").GetUserNameW(buf, ctypes.byref(n)):      # from Windows, not from a variable anyone can set
            return buf.value
    import getpass
    return getpass.getuser()


def _processes() -> dict:
    """{pid: (parent pid, program name)} of all running processes (Windows)."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap, e, out = k.CreateToolhelp32Snapshot(2, 0), Entry(), {}
    e.dwSize = ctypes.sizeof(Entry)
    try:
        more = k.Process32FirstW(snap, ctypes.byref(e))
        while more:
            out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
            more = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


def parents(table: dict | None = None, pid: int | None = None) -> list[str]:
    """The programs above this one, nearest first, e.g. ['python.exe 812', 'powershell.exe 640', 'claude.exe 512']."""
    table = _processes() if table is None else table
    pid, out, seen = pid or os.getpid(), [], set()
    while pid in table and pid not in seen and len(out) < 8:
        seen.add(pid)
        pid = table[pid][0]
        if pid in table and pid not in seen:
            out.append(f"{table[pid][1]} {pid}")
    return out


def command(argv: list) -> str:
    return "python -m trader " + " ".join(x if x in WORDS else "(hidden)" for x in argv)


def asked(argv: list) -> dict:
    """Windows user, the program that asked (the first one above that is not Python itself), all programs above, command line."""
    out = {"action": argv[0], "user": "unknown", "parent": "unknown", "parents": [], "command": command(argv)}
    try:
        out["user"] = _user()
    except Exception:
        pass
    try:
        out["parents"] = parents()
        out["parent"] = next((p for p in out["parents"] if not p.lower().startswith(("python", "py.exe"))), "unknown")
    except Exception:
        pass
    return out


def record(argv: list) -> None:
    try:
        from .common import log
        log("asked", **asked(argv))
    except Exception as e:
        print(f"(who asked was not recorded: {repr(e)[:100]})")


def _git(folder, *args) -> str:
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    r = subprocess.run(["git", "--no-optional-locks", "-C", str(folder), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=10, stdin=subprocess.DEVNULL, **kw)
    if r.returncode:
        raise RuntimeError((r.stderr or "git failed").strip()[:120])
    return r.stdout.strip()


def code_state(folder=None, git=_git) -> dict:
    """{branch, commit, changed (files not committed), problem}: the code this folder runs. Reads only."""
    folder = folder or Path(__file__).resolve().parent.parent
    out = {"branch": "unknown", "commit": "unknown", "changed": None, "problem": None}
    try:
        out["commit"] = git(folder, "rev-parse", "--short", "HEAD")
        out["branch"] = git(folder, "branch", "--show-current") or "none (a single commit is checked out)"
        out["changed"] = len(git(folder, "status", "--porcelain").splitlines())
    except Exception as e:
        out["problem"] = (str(e) or repr(e))[:120]
    return out


def code_text(st: dict) -> str:
    lines = [f"Code: branch {st['branch']}, commit {st['commit']}"]
    if st["problem"]:
        lines.append(f"WARNING: branch and uncommitted changes could not be checked ({st['problem']})")
    if st["branch"] not in ("main", "unknown"):
        lines.append(f"WARNING: this folder is not on main (branch {st['branch']})")
    if st["changed"]:
        lines.append(f"WARNING: {st['changed']} file(s) with changes that are not committed")
    return "\n".join(lines)
