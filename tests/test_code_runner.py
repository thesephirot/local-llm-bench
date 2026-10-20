"""Unit tests for the sandboxed code-test runner in `app/code_runner.py`.

These tests spawn real subprocesses (kept short: timeout <= 3s per test).
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import code_runner


CASES = [
    {"name": "add", "call": "add(2, 3)", "expected": "5", "match": "exact"},
    {"name": "str", "call": "greet('x')", "expected": "hi x", "match": "exact"},
]

GOOD_CODE = "def add(a, b):\n    return a + b\n\ndef greet(name):\n    return f'hi {name}'\n"


# ── extract_code ───────────────────────────────────────────

def test_extract_code_from_fences():
    resp = "Sure!\n```python\ndef f():\n    return 1\n```\nDone."
    assert code_runner.extract_code(resp) == "def f():\n    return 1"


def test_extract_code_joins_multiple_fences():
    resp = "```python\ndef a():\n    pass\n```\ntext\n```python\ndef b():\n    pass\n```"
    out = code_runner.extract_code(resp)
    assert "def a():" in out and "def b():" in out


def test_extract_code_plain_response():
    assert code_runner.extract_code("x = 1") == "x = 1"
    assert code_runner.extract_code("   ") is None
    assert code_runner.extract_code("") is None


# ── run_test_cases ─────────────────────────────────────────

def test_passing_code_scores_full():
    out = code_runner.run_test_cases(GOOD_CODE, CASES)
    assert out["ran"] is True
    assert out["error"] is None
    assert out["pass_rate"] == pytest.approx(1.0)
    assert all(r["ok"] for r in out["results"])


def test_failing_tests_partial_rate():
    cases = [{"call": "add(2, 3)", "expected": "5"},
             {"call": "add(2, 3)", "expected": "6"}]
    out = code_runner.run_test_cases("def add(a, b):\n    return a + b\n", cases)
    assert out["ran"] is True
    assert out["pass_rate"] == pytest.approx(0.5)
    failed = [r for r in out["results"] if not r["ok"]]
    assert failed[0]["got"] == "5"


def test_contains_matching():
    cases = [{"call": "describe()", "expected": "fast", "match": "contains"}]
    out = code_runner.run_test_cases("def describe():\n    return 'a fast thing'\n", cases)
    assert out["results"][0]["ok"] is True


def test_syntax_error_reported():
    out = code_runner.run_test_cases("def broken(:\n    pass\n", CASES)
    assert out["ran"] is True
    assert out["pass_rate"] == 0.0
    assert out["results"] and all(r["ok"] is False for r in out["results"])
    assert out["results"][0]["error"]  # module-level error surfaced per case


def test_runtime_exception_per_case():
    cases = [{"call": "boom()", "expected": "1"}]
    out = code_runner.run_test_cases("def boom():\n    raise ValueError('nope')\n", cases)
    assert out["results"][0]["ok"] is False
    assert "ValueError" in out["results"][0]["error"]


def test_timeout_is_contained():
    out = code_runner.run_test_cases("while True:\n    pass\n",
                                     [{"call": "1", "expected": "1"}], timeout=2.0)
    assert out["ran"] is True
    assert out["pass_rate"] == 0.0
    assert "timed out" in out["error"]


def test_missing_name_falls_back_to_call():
    out = code_runner.run_test_cases("def add(a, b):\n    return a + b\n",
                                     [{"call": "add(1, 1)", "expected": "2"}])
    assert out["results"][0]["name"] == "add(1, 1)"


def test_no_test_cases():
    out = code_runner.run_test_cases(GOOD_CODE, [])
    assert out["ran"] is False
    assert "no test cases" in out["error"]


def test_never_raises_on_garbage_cases():
    out = code_runner.run_test_cases(GOOD_CODE, [{"nonsense": True}, "not-a-dict", None])
    assert out["ran"] is False
