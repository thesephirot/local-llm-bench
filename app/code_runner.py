"""Docker-only code execution for the `code_tests` grader.

Model-generated code is never executed on the host. It runs inside a
short-lived container with no network, a read-only root filesystem, dropped
capabilities, a non-root user, and CPU/memory/PID limits. Docker is the
security boundary; if Docker or the configured image is unavailable, code
tasks are skipped rather than executed in-process.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass

from .graders import GradeResult
from .models import EvalTask

logger = logging.getLogger(__name__)

DEFAULT_IMAGE = os.environ.get("LLM_BENCH_DOCKER_IMAGE", "python:3.11-slim")
DEFAULT_TIMEOUT_S = 20
MAX_OUTPUT_CHARS = 8192

_DOCKER_CACHE: dict[str, float | bool | None] = {"value": None, "checked_at": 0.0}
_IMAGE_CACHE: dict[str, tuple[bool, float]] = {}
_CACHE_TTL_S = 30.0


class CodeRunnerError(Exception):
    """Raised when Docker itself fails (as opposed to the candidate's code)."""


def docker_available() -> bool:
    """Probe the Docker daemon once per TTL."""
    now = time.monotonic()
    cached = _DOCKER_CACHE["value"]
    if cached is not None and now - float(_DOCKER_CACHE["checked_at"]) < _CACHE_TTL_S:
        return bool(cached)
    value = False
    if shutil.which("docker"):
        try:
            proc = subprocess.run(
                ["docker", "info"], capture_output=True, timeout=5, check=False
            )
            value = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            value = False
    _DOCKER_CACHE["value"] = value
    _DOCKER_CACHE["checked_at"] = now
    return value


def docker_image_available(image: str = DEFAULT_IMAGE) -> bool:
    """Check that the runner image is present locally (no implicit pull)."""
    now = time.monotonic()
    cached = _IMAGE_CACHE.get(image)
    if cached is not None and now - cached[1] < _CACHE_TTL_S:
        return cached[0]
    value = False
    if docker_available():
        try:
            proc = subprocess.run(
                ["docker", "image", "inspect", image],
                capture_output=True, timeout=5, check=False,
            )
            value = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            value = False
    _IMAGE_CACHE[image] = (value, now)
    return value


# ── Code extraction ────────────────────────────────────────

_FENCE_RE = re.compile(r"```([A-Za-z0-9_+.-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)


def extract_code(response: str) -> str:
    """Return Python code from a fenced block, falling back to raw text."""
    text = response or ""
    blocks = _FENCE_RE.findall(text)
    python_blocks = [
        body.strip() for lang, body in blocks
        if lang.lower() in ("", "python", "py")
    ]
    if python_blocks:
        return python_blocks[0]
    if blocks:
        return blocks[0][1].strip()
    return text.strip()


# ── Harness ────────────────────────────────────────────────

_HARNESS = r'''
import importlib.util
import json
import sys
import traceback


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    try:
        tests = _load("/src/tests.py", "llm_bench_tests")
    except Exception as e:
        print(json.dumps({"error": "failed to load tests: %s: %s" % (type(e).__name__, e)}))
        return

    names = sorted(
        n for n in dir(tests)
        if n.startswith("test_") and callable(getattr(tests, n))
    )
    results = []
    for name in names:
        try:
            getattr(tests, name)()
            results.append({"name": name, "passed": True, "error": ""})
        except Exception as e:
            results.append({
                "name": name,
                "passed": False,
                "error": "%s: %s" % (type(e).__name__, e),
            })
    passed = sum(1 for r in results if r["passed"])
    print(json.dumps({
        "tests": results,
        "passed": passed,
        "failed": len(results) - passed,
    }))


if __name__ == "__main__":
    main()
'''


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + "\n…[truncated]"


def _parse_harness_output(stdout: str) -> dict | None:
    """Harness prints one JSON line; candidate code may print before it."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and ("tests" in data or "error" in data):
            return data
    return None


def _docker_command(tmpdir: str, container_name: str, image: str) -> list[str]:
    return [
        "docker", "run", "--rm", "--pull", "never",
        "--name", container_name,
        "--network", "none",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pids-limit", "128",
        "--memory", "512m",
        "--memory-swap", "512m",
        "--cpus", "1",
        "--user", "65534:65534",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--workdir", "/tmp",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-e", "PYTHONPATH=/src",
        "-v", f"{tmpdir}:/src:ro",
        image, "python", "/src/harness.py",
    ]


def _kill_container(container_name: str) -> None:
    for cmd in (["docker", "kill", container_name],
                ["docker", "rm", "-f", container_name]):
        try:
            subprocess.run(cmd, capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def _zero(task: EvalTask, reason: str, detail: dict | None = None) -> GradeResult:
    max_score = float(task.max_score or 1.0)
    d = {"reason": reason, "tests_total": 0, "tests_passed": 0,
         "tests_failed": 0, "failures": [], "isolation": "docker"}
    if detail:
        d.update(detail)
    return GradeResult(score=0.0, max_score=max_score, passed=False, detail=d)


def run_tests(task: EvalTask, response: str, image: str = DEFAULT_IMAGE) -> GradeResult:
    """Run the task's hidden tests against the candidate's code in Docker."""
    expected = task.expected or {}
    language = str(expected.get("language", "python")).lower()
    if language not in ("python", "py"):
        raise CodeRunnerError(f"unsupported code language: {language}")

    tests_source = expected.get("tests") or ""
    if not tests_source.strip():
        raise CodeRunnerError("task has no tests configured")

    if not docker_available():
        raise CodeRunnerError("docker_unavailable")
    if not docker_image_available(image):
        raise CodeRunnerError(f"docker_image_missing: {image}")

    code = extract_code(response)
    if not code:
        return _zero(task, "no code found in response")

    timeout_s = float(expected.get("timeout_s", DEFAULT_TIMEOUT_S) or DEFAULT_TIMEOUT_S)
    timeout_s = max(1.0, min(120.0, timeout_s))
    container_name = f"llm-bench-{uuid.uuid4().hex[:12]}"
    tmpdir = tempfile.mkdtemp(prefix="llm-bench-code-")
    started = time.monotonic()

    try:
        os.chmod(tmpdir, 0o755)
        for filename, content in (
            ("solution.py", code),
            ("tests.py", "from solution import *\n\n" + tests_source),
            ("harness.py", _HARNESS),
        ):
            path = os.path.join(tmpdir, filename)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.chmod(path, 0o644)

        command = _docker_command(tmpdir, container_name, image)
        try:
            proc = subprocess.run(
                command, capture_output=True, text=True,
                timeout=timeout_s + 5,
            )
        except subprocess.TimeoutExpired:
            _kill_container(container_name)
            duration_ms = int((time.monotonic() - started) * 1000)
            return _zero(task, "code execution timed out", {
                "timeout_s": timeout_s,
                "duration_ms": duration_ms,
                "image": image,
                "container": container_name,
            })

        duration_ms = int((time.monotonic() - started) * 1000)
        stdout = _truncate(proc.stdout)
        stderr = _truncate(proc.stderr)
        parsed = _parse_harness_output(proc.stdout)

        base_detail = {
            "stdout": stdout,
            "stderr": stderr,
            "duration_ms": duration_ms,
            "image": image,
            "container": container_name,
            "exit_code": proc.returncode,
            "isolation": "docker",
        }

        if parsed is None:
            # 125/126/127 are Docker CLI failures, not candidate behavior.
            if proc.returncode in (125, 126, 127):
                raise CodeRunnerError(
                    f"docker exited {proc.returncode} without harness output: "
                    f"{_truncate(proc.stderr, 300)}"
                )
            return _zero(
                task,
                f"code execution produced no result (exit {proc.returncode})",
                base_detail,
            )

        if parsed.get("error"):
            return _zero(task, f"tests could not load: {parsed['error']}", base_detail)

        test_results = parsed.get("tests") or []
        total = len(test_results)
        passed_count = sum(1 for r in test_results if r.get("passed"))
        failed = total - passed_count
        failures = [
            {"name": r.get("name", ""), "error": r.get("error", "")}
            for r in test_results if not r.get("passed")
        ]
        if total == 0:
            return _zero(task, "no tests discovered", {
                **base_detail, "tests_total": 0,
            })

        fraction = passed_count / total
        max_score = float(task.max_score or 1.0)
        passed = failed == 0
        reason = "all tests passed" if passed else f"{failed}/{total} tests failed"
        return GradeResult(
            score=fraction * max_score,
            max_score=max_score,
            passed=passed,
            detail={
                **base_detail,
                "reason": reason,
                "tests_total": total,
                "tests_passed": passed_count,
                "tests_failed": failed,
                "failures": failures,
            },
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
