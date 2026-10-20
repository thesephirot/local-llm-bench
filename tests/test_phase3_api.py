"""Integration tests for Phase 3: code-test execution and chrF grading.

Exercises the real /api/run path against a fake streaming LLM whose response
body is configurable, so code execution (subprocess sandbox) and chrF scoring
run for real end-to-end.
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import database as db
from app.models import EndpointConfig, PromptPreset

GOOD_CODE = ("```python\n"
             "def is_palindrome(s):\n"
             "    t = ''.join(c.lower() for c in s if c.isalnum())\n"
             "    return t == t[::-1]\n"
             "```")
BAD_CODE = "```python\ndef is_palindrome(s):\n    return False\n```"   # 1 of 3 passes
SYNTAX_ERROR = "```python\ndef is_palindrome(s)\n    return True\n```"

TEST_CASES = [
    {"name": "abba", "call": "is_palindrome('Abba')", "expected": "True", "match": "exact"},
    {"name": "plain", "call": "is_palindrome('hello')", "expected": "False", "match": "exact"},
    {"name": "sentence", "call": "is_palindrome('A man, a plan, a canal: Panama')",
     "expected": "True", "match": "exact"},
]

FRENCH_REF = "Le rapide renard brun saute par-dessus le chien paresseux."
GERMAN_REF = "Der schnelle braune Fuchs springt über den faulen Hund."


class _LLMHandler(BaseHTTPRequestHandler):
    """Fake OpenAI-compatible endpoint; strict about paths."""

    response_text = GOOD_CODE

    def do_GET(self):
        if self.path != "/v1/models":
            self._send(b'{"error": "not found"}', "application/json", 404)
            return
        self._send(json.dumps({"data": [{"id": "fake-model"}]}).encode(), "application/json")

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._send(b'{"error": "not found"}', "application/json", 404)
            return
        content = self.response_text
        chunks = [
            {"choices": [{"delta": {"content": content[: len(content) // 2]}}]},
            {"choices": [{"delta": {"content": content[len(content) // 2:]}}]},
            {"choices": [{"delta": {}}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}},
        ]
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        self._send(body.encode(), "text/event-stream")

    def _send(self, payload, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def llm_server():
    _LLMHandler.response_text = GOOD_CODE
    server = HTTPServer(("127.0.0.1", 0), _LLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@pytest.fixture
def wired(client, llm_server):
    return db.save_endpoint(EndpointConfig(name="Fake", base_url=llm_server))


def _save_presets():
    db.save_preset(PromptPreset(key="ct", name="Code Tests", prompt="p", steps=["p"],
                                grader="code", test_cases=TEST_CASES))
    db.save_preset(PromptPreset(key="fr", name="Translation FR", prompt="p", steps=["p"],
                                grader="chrf", expected_answer=FRENCH_REF))


def _run(client, ep, preset):
    return client.post("/api/run", json={
        "endpoint_id": ep.id, "model": "fake-model", "preset": preset,
    })


# ── Preset test_cases via the API ──────────────────────────

def test_preset_test_cases_roundtrip(client, wired):
    body = {"key": "tc", "name": "TC", "prompt": "p", "steps": ["p"],
            "grader": "code", "test_cases": TEST_CASES}
    created = client.post("/api/presets", json=body).json()
    assert created["test_cases"] == TEST_CASES

    listed = client.get("/api/presets").json()["tc"]
    assert listed["test_cases"] == TEST_CASES


# ── Code execution grading ─────────────────────────────────

def test_run_code_tests_all_pass(client, wired):
    _save_presets()
    res = _run(client, wired, "ct").json()
    assert res["success"] is True
    assert res["grader_type"] == "code"
    assert res["quality_score"] == pytest.approx(1.0)
    tests = res["quality_detail"]["tests"]
    assert tests["ran"] is True
    assert tests["pass_rate"] == pytest.approx(1.0)
    assert all(t["ok"] for t in tests["results"])


def test_run_code_tests_partial_fail(client, wired):
    _save_presets()
    _LLMHandler.response_text = BAD_CODE
    res = _run(client, wired, "ct").json()
    assert res["success"] is True
    assert res["quality_score"] == pytest.approx(1 / 3)
    tests = res["quality_detail"]["tests"]
    failed = [t for t in tests["results"] if not t["ok"]]
    assert len(failed) == 2
    assert all(t["got"] == "False" for t in failed)


def test_run_code_tests_syntax_error_gates_to_zero(client, wired):
    _save_presets()
    _LLMHandler.response_text = SYNTAX_ERROR
    res = _run(client, wired, "ct").json()
    assert res["success"] is True
    assert res["quality_score"] == 0.0
    assert res["quality_detail"]["tests"]["ran"] is True


# ── chrF grading ───────────────────────────────────────────

def test_run_chrf_exact_reference(client, wired):
    _save_presets()
    _LLMHandler.response_text = FRENCH_REF
    res = _run(client, wired, "fr").json()
    assert res["success"] is True
    assert res["grader_type"] == "chrf"
    assert res["quality_score"] == pytest.approx(1.0)
    assert res["quality_detail"]["chrf"] == pytest.approx(1.0)


def test_run_chrf_near_match_partial(client, wired):
    _save_presets()
    _LLMHandler.response_text = "Le rapide renard brun saute par dessus le chien paresseux."
    res = _run(client, wired, "fr").json()
    assert res["success"] is True
    assert 0.5 < res["quality_score"] < 1.0


def test_run_chrf_garbage_low(client, wired):
    _save_presets()
    _LLMHandler.response_text = "Je ne sais pas traduire, désolé."
    res = _run(client, wired, "fr").json()
    assert res["success"] is True
    assert res["quality_score"] < 0.5


# ── Retro-grading with code tests ──────────────────────────

def test_retrograde_with_code_tests(client, wired):
    _save_presets()
    from app.models import BenchmarkResult
    r = db.save_result(BenchmarkResult(
        endpoint_id=wired.id, endpoint_name="Fake", model="m",
        preset_name="Code Tests", prompt="p", response=BAD_CODE,
        created_at="2025-01-01T00:00:00",
    ))
    res = client.post(f"/api/grade/{r.id}")
    assert res.status_code == 200
    body = res.json()
    assert body["grader_type"] == "code"
    assert body["quality_score"] == pytest.approx(1 / 3)
    assert body["quality_detail"]["tests"]["ran"] is True
