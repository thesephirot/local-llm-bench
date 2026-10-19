"""Tests for the Docker-only code_tests runner.

Docker itself is mocked so the suite runs anywhere; one optional integration
test executes a real container when Docker and the runner image are present.
"""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import code_runner
from app.code_runner import CodeRunnerError, extract_code, run_tests
from app.models import EvalTask

FIB_TESTS = (
    "def test_zero():\n"
    "    assert fibonacci(0) == 0\n\n"
    "def test_ten():\n"
    "    assert fibonacci(10) == 55\n"
)


def _task(expected=None, max_score=1.0):
    return EvalTask(
        name="code", prompt="Write fibonacci", category="coding",
        grader="code_tests", requires_docker=True,
        expected=expected or {
            "language": "python", "entrypoint": "fibonacci",
            "timeout_s": 20, "tests": FIB_TESTS,
        },
        max_score=max_score,
    )


def _ok(stdout, returncode=0, stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


# ── Code extraction ────────────────────────────────────────

def test_extract_code_prefers_python_fence():
    response = (
        "Here is the code:\n```python\n"
        "def fibonacci(n):\n    return n\n"
        "```\nAnd some explanation."
    )
    assert extract_code(response) == "def fibonacci(n):\n    return n"


def test_extract_code_accepts_unlabelled_fence():
    assert extract_code("```\nx = 1\n```") == "x = 1"


def test_extract_code_falls_back_to_raw_text():
    assert extract_code("def f():\n    return 1") == "def f():\n    return 1"


def test_extract_code_ignores_non_python_fence_when_python_exists():
    response = (
        "```json\n{\"a\": 1}\n```\n"
        "```python\ndef f():\n    return 1\n```"
    )
    assert extract_code(response) == "def f():\n    return 1"


# ── Mocked Docker execution ────────────────────────────────

@pytest.fixture
def docker_ready(monkeypatch):
    monkeypatch.setattr(code_runner, "docker_available", lambda: True)
    monkeypatch.setattr(code_runner, "docker_image_available", lambda image=None: True)


def test_run_tests_all_pass(docker_ready, monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return _ok('{"tests": [{"name": "test_zero", "passed": true, "error": ""}, '
                   '{"name": "test_ten", "passed": true, "error": ""}], '
                   '"passed": 2, "failed": 0}')

    monkeypatch.setattr(code_runner.subprocess, "run", fake_run)
    result = run_tests(_task(), "def fibonacci(n):\n    return n")

    assert result.passed is True
    assert result.score == 1.0
    assert result.detail["tests_total"] == 2
    assert result.detail["tests_passed"] == 2
    assert result.detail["tests_failed"] == 0
    assert result.detail["isolation"] == "docker"

    cmd = captured["cmd"]
    for flag in ("--network", "none", "--read-only", "--cap-drop", "ALL",
                 "--security-opt", "no-new-privileges", "--user", "65534:65534",
                 "--memory", "512m", "--pids-limit", "128", "--cpus", "1",
                 "--pull", "never"):
        assert flag in cmd
    assert "-v" in cmd and cmd[cmd.index("-v") + 1].endswith(":/src:ro")


def test_run_tests_partial_credit(docker_ready, monkeypatch):
    monkeypatch.setattr(code_runner.subprocess, "run", lambda cmd, **kw: _ok(
        '{"tests": [{"name": "test_a", "passed": true, "error": ""}, '
        '{"name": "test_b", "passed": false, "error": "AssertionError: boom"}], '
        '"passed": 1, "failed": 1}'
    ))
    result = run_tests(_task(), "def fibonacci(n): return n")
    assert result.score == 0.5
    assert result.passed is False
    assert result.detail["failures"] == [{"name": "test_b", "error": "AssertionError: boom"}]


def test_run_tests_respects_max_score(docker_ready, monkeypatch):
    monkeypatch.setattr(code_runner.subprocess, "run", lambda cmd, **kw: _ok(
        '{"tests": [{"name": "t", "passed": true, "error": ""}], "passed": 1, "failed": 0}'
    ))
    result = run_tests(_task(max_score=4.0), "x")
    assert result.score == 4.0
    assert result.max_score == 4.0


def test_run_tests_harness_load_error_is_zero_score(docker_ready, monkeypatch):
    monkeypatch.setattr(code_runner.subprocess, "run", lambda cmd, **kw: _ok(
        '{"error": "failed to load tests: SyntaxError: invalid syntax"}', returncode=1
    ))
    result = run_tests(_task(), "def fibonacci(:" )
    assert result.score == 0.0
    assert result.passed is False
    assert "could not load" in result.detail["reason"]


def test_run_tests_no_code_found(docker_ready):
    result = run_tests(_task(), "   ")
    assert result.score == 0.0
    assert result.detail["reason"] == "no code found in response"


def test_run_tests_timeout(docker_ready, monkeypatch):
    killed = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 0))
        killed.append(cmd)
        return _ok("")

    monkeypatch.setattr(code_runner.subprocess, "run", fake_run)
    result = run_tests(_task(), "while True: pass")
    assert result.score == 0.0
    assert result.passed is False
    assert result.detail["reason"] == "code execution timed out"
    assert any(cmd[:2] == ["docker", "kill"] for cmd in killed)


def test_run_tests_no_harness_output_is_runner_error(docker_ready, monkeypatch):
    monkeypatch.setattr(code_runner.subprocess, "run", lambda cmd, **kw: _ok("", returncode=125, stderr="boom"))
    with pytest.raises(CodeRunnerError, match="without harness output"):
        run_tests(_task(), "x = 1")


def test_run_tests_docker_unavailable(monkeypatch):
    monkeypatch.setattr(code_runner, "docker_available", lambda: False)
    with pytest.raises(CodeRunnerError, match="docker_unavailable"):
        run_tests(_task(), "x = 1")


def test_run_tests_image_missing(monkeypatch):
    monkeypatch.setattr(code_runner, "docker_available", lambda: True)
    monkeypatch.setattr(code_runner, "docker_image_available", lambda image=None: False)
    with pytest.raises(CodeRunnerError, match="docker_image_missing"):
        run_tests(_task(), "x = 1")


def test_run_tests_unsupported_language(docker_ready):
    with pytest.raises(CodeRunnerError, match="unsupported code language"):
        run_tests(_task({"language": "javascript", "tests": "x"}), "x")


def test_run_tests_requires_tests(docker_ready):
    with pytest.raises(CodeRunnerError, match="no tests configured"):
        run_tests(_task({"language": "python", "tests": ""}), "x")


def test_run_tests_truncates_output(docker_ready, monkeypatch):
    monkeypatch.setattr(code_runner.subprocess, "run", lambda cmd, **kw: _ok(
        '{"tests": [{"name": "t", "passed": true, "error": ""}], "passed": 1, "failed": 0}',
        stderr="x" * 20000,
    ))
    result = run_tests(_task(), "x = 1")
    assert len(result.detail["stderr"]) <= code_runner.MAX_OUTPUT_CHARS + 20
    assert result.detail["stderr"].endswith("[truncated]")


# ── Optional real-Docker integration ──────────────────────

@pytest.mark.skipif(
    not code_runner.docker_available() or not code_runner.docker_image_available(),
    reason="Docker or the configured runner image is unavailable",
)
def test_real_docker_fibonacci():
    code = (
        "def fibonacci(n: int) -> int:\n"
        "    if n < 0:\n"
        "        raise ValueError('negative')\n"
        "    a, b = 0, 1\n"
        "    for _ in range(n):\n"
        "        a, b = b, a + b\n"
        "    return a\n"
    )
    result = run_tests(_task(), code)
    assert result.passed is True
    assert result.score == 1.0
    assert result.detail["tests_total"] == 2


def test_run_tests_writes_solution_and_imports_it(docker_ready, monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        src = cmd[cmd.index("-v") + 1].split(":")[0]
        seen["solution"] = open(os.path.join(src, "solution.py")).read()
        seen["tests"] = open(os.path.join(src, "tests.py")).read()
        return _ok('{"tests": [{"name": "t", "passed": true, "error": ""}], '
                   '"passed": 1, "failed": 0}')

    monkeypatch.setattr(code_runner.subprocess, "run", fake_run)
    run_tests(_task(), "def fibonacci(n):\n    return n")
    assert "def fibonacci" in seen["solution"]
    assert seen["tests"].startswith("from solution import *")


def test_run_tests_candidate_crash_without_output_is_zero(docker_ready, monkeypatch):
    monkeypatch.setattr(code_runner.subprocess, "run", lambda cmd, **kw: _ok(
        "", returncode=1, stderr="Traceback: boom"
    ))
    result = run_tests(_task(), "raise SystemExit(1)")
    assert result.score == 0.0
    assert result.passed is False
    assert "no result" in result.detail["reason"]
