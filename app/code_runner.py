"""Sandboxed execution of model-generated Python against preset test cases.

Public contract (see specs/5e8b2f47_quality-grading-phase-3-...md):

- extract_code(response) -> str | None
- run_test_cases(code, test_cases, timeout=10.0) -> dict, never raises:
  {"ran": bool, "pass_rate": float 0..1,
   "results": [{"name", "call", "ok", "got", "error"}], "error": str | None}

Isolation model: a fresh temp dir, an isolated interpreter
(`python -I`, minimal env, cwd = temp dir), POSIX rlimits (CPU / address
space / file size) and a hard subprocess timeout. NOTE: this is *not*
container-level isolation — model code can still attempt network access;
only run untrusted code on machines where that is acceptable.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

_FENCE_RE = re.compile(r"```(\w+)?\s*\n(.*?)```", re.DOTALL)

# The harness executed inside the sandbox. It imports solution.py from the
# cwd, evaluates each test call and prints exactly one JSON line.
_RUNNER = r'''
import importlib.util
import json
import sys
import traceback

with open("tests.json", encoding="utf-8") as f:
    cases = json.load(f)

try:
    spec = importlib.util.spec_from_file_location("solution", "solution.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
except BaseException as e:
    err = f"{type(e).__name__}: {e}"
    print(json.dumps({"results": [
        {"name": c.get("name") or c.get("call", ""), "call": c.get("call", ""),
         "ok": False, "got": None, "error": err}
        for c in cases
    ]}))
    sys.exit(0)

results = []
env = vars(mod)
for c in cases:
    name = c.get("name") or c.get("call", "")
    call = c.get("call", "")
    expected = str(c.get("expected", ""))
    match = (c.get("match") or "exact").lower()
    try:
        value = eval(call, dict(env))  # noqa: S307 - isolated subprocess
        got = str(value)
        ok = (got.strip() == expected.strip()) if match == "exact" else (expected in got)
        results.append({"name": name, "call": call, "ok": bool(ok), "got": got[:200], "error": None})
    except BaseException as e:
        results.append({"name": name, "call": call, "ok": False, "got": None,
                        "error": f"{type(e).__name__}: {e}"})
print(json.dumps({"results": results}))
'''


def _rlimits():  # pragma: no cover - runs in the forked child
    import resource

    for res, (soft, hard) in (
        (getattr(resource, "RLIMIT_CPU", None), (8, 8)),
        (getattr(resource, "RLIMIT_AS", None), (512 * 1024 * 1024,) * 2),
        (getattr(resource, "RLIMIT_FSIZE", None), (1024 * 1024,) * 2),
    ):
        if res is None:
            continue
        try:
            resource.setrlimit(res, (soft, hard))
        except (ValueError, OSError):
            pass  # unsupported or failed limit: skip rather than break the run


def extract_code(response: str) -> str | None:
    """Return the model's Python code: all fenced blocks joined, or the whole
    (stripped) response when it contains no fences; None when empty."""
    if not response or not response.strip():
        return None
    blocks = [m.group(2) for m in _FENCE_RE.finditer(response)]
    if blocks:
        return "\n\n".join(b.strip("\n") for b in blocks).strip()
    return response.strip()


def _limit_env(home: str) -> dict:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": home,
        "PYTHONIOENCODING": "utf-8",
    }
    return env


def run_test_cases(code: str, test_cases: list, timeout: float = 10.0) -> dict:
    """Execute *code* against *test_cases* in a sandboxed subprocess.

    Never raises. Returns {"ran", "pass_rate", "results", "error"}.
    """
    fail = {"ran": True, "pass_rate": 0.0, "results": [], "error": None}
    cases = [c for c in (test_cases or []) if isinstance(c, dict) and c.get("call")]
    if not cases:
        return {"ran": False, "pass_rate": 0.0, "results": [],
                "error": "no test cases configured"}
    if not (code or "").strip():
        return {"ran": False, "pass_rate": 0.0, "results": [], "error": "no code"}

    tmp = tempfile.mkdtemp(prefix="llmbench-code-")
    try:
        with open(os.path.join(tmp, "solution.py"), "w", encoding="utf-8") as f:
            f.write(code)
        with open(os.path.join(tmp, "tests.json"), "w", encoding="utf-8") as f:
            json.dump(cases, f)
        runner_path = os.path.join(tmp, "runner.py")
        with open(runner_path, "w", encoding="utf-8") as f:
            f.write(_RUNNER)

        kwargs = {}
        if os.name == "posix":
            kwargs["preexec_fn"] = _rlimits  # noqa: PLW1509 - deliberate isolation hook
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [sys.executable, "-I", runner_path],
                cwd=tmp, env=_limit_env(tmp), capture_output=True,
                text=True, timeout=timeout, **kwargs,
            )
        except subprocess.TimeoutExpired:
            fail["error"] = f"timed out after {timeout:g}s"
            return fail
        except OSError as e:
            fail["error"] = f"failed to start sandbox: {e}"
            return fail

        if proc.returncode != 0:
            fail["error"] = (proc.stderr or "").strip()[-400:] or "harness exited nonzero"
            return fail

        stdout = (proc.stdout or "").strip()
        line = stdout.splitlines()[-1] if stdout else ""
        try:
            parsed = json.loads(line)
            results = parsed["results"]
            if not isinstance(results, list):
                raise ValueError("results is not a list")
        except (json.JSONDecodeError, ValueError, KeyError, TypeError):
            fail["error"] = (proc.stderr or "").strip()[-400:] or "harness produced no output"
            return fail

        ok_count = sum(1 for r in results if r.get("ok"))
        pass_rate = (ok_count / len(results)) if results else 0.0
        return {"ran": True, "pass_rate": pass_rate, "results": results, "error": None}
    finally:
        try:
            for name in os.listdir(tmp):
                os.unlink(os.path.join(tmp, name))
            os.rmdir(tmp)
        except OSError:
            pass


def summarize(results: list) -> str:  # pragma: no cover - helper for logs
    """Human-readable one-line summary (used in log messages)."""
    ok = sum(1 for r in results if r.get("ok"))
    return f"{ok}/{len(results)} passed" if results else "no results"
