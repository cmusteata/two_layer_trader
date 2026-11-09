"""Loading, checking and safely running strategy code (the default or an evolved version).

Evolved code is untrusted: it is checked (only `import math`, no file/system/dunder access) and
always runs in a separate Python process with restricted builtins and a time limit, so it can't
touch files, the network, your account, or the trader itself.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

from .common import DATA

DEFAULT_FILE = Path(__file__).with_name("strategy_default.py")
ACTIVE_FILE = DATA / "strategy_active.py"
BANNED_CALLS = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "getattr",
                "setattr", "delattr", "input", "breakpoint", "help", "memoryview", "exit", "quit"}
SAFE_BUILTINS = ["abs", "all", "any", "bool", "dict", "enumerate", "float", "int", "len", "list", "max",
                 "min", "range", "reversed", "round", "sorted", "sum", "tuple", "zip", "isinstance",
                 "set", "map", "filter", "pow", "divmod", "ValueError", "ZeroDivisionError", "Exception"]


def validate(src: str) -> str | None:
    """None if the code is acceptable, otherwise the reason it's rejected."""
    if len(src) > 20000:
        return "too long"
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return f"syntax error: {e}"
    has_signals = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if any(n != "math" for n in names):
                return f"import not allowed: {names}"
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return f"private attribute not allowed: {node.attr}"
        elif isinstance(node, ast.Name) and (node.id.startswith("__") or node.id in BANNED_CALLS):
            return f"name not allowed: {node.id}"
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            return "global/nonlocal not allowed"
        elif isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.With, ast.AsyncWith)):
            return "async/with not allowed"
        elif isinstance(node, ast.FunctionDef) and node.name == "signals":
            has_signals = True
    return None if has_signals else "missing signals(bars)"


def active_source() -> str:
    if ACTIVE_FILE.exists():
        src = ACTIVE_FILE.read_text(encoding="utf-8")
        if validate(src) is None:
            return src
    return DEFAULT_FILE.read_text(encoding="utf-8")


def run_signals(src: str, series: dict, timeout: int = 180) -> dict:
    """{name: [(i, stop_distance, target_r), ...]} computed in an isolated process."""
    why = validate(src)
    if why:
        raise ValueError(f"strategy rejected: {why}")
    payload = json.dumps({"src": src, "series": series})
    r = subprocess.run([sys.executable, "-I", "-c", _RUNNER], input=payload, capture_output=True,
                       text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"strategy failed: {(r.stderr or r.stdout).strip()[-300:]}")
    out = json.loads(r.stdout)
    clean = {}
    for name, sigs in out.items():
        n = len(series.get(name, []))
        clean[name] = [(int(i), float(sd), float(tr)) for i, sd, tr in sigs
                       if 0 <= int(i) < n and float(sd) > 0 and 0.5 <= float(tr) <= 10]
    return clean


# Runs in a separate, isolated interpreter (-I): restricted builtins, only `math` importable.
_RUNNER = r'''
import json, sys, math
data = json.loads(sys.stdin.read())
import builtins as _b
safe = {k: getattr(_b, k) for k in %s}
def _imp(name, *a, **k):
    if name != "math":
        raise ImportError("only math")
    return math
safe["__import__"] = _imp
g = {"__builtins__": safe, "__name__": "strategy"}
exec(compile(data["src"], "strategy", "exec"), g)
out = {}
for name, bars in data["series"].items():
    out[name] = [list(x) for x in g["signals"]([tuple(b) for b in bars])]
sys.stdout.write(json.dumps(out))
''' % json.dumps(SAFE_BUILTINS)
