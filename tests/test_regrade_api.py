"""Integration tests for batch re-grading via POST /api/regrade (Phase 4).

Exercises the batch endpoint against seeded results and a real /api/run
against a local fake OpenAI-compatible server, following the same pattern as
tests/test_quality_api.py: automatic grading machinery is reused, only the
presets' current grader config decides the outcome.
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import database as db
from app.models import BenchmarkResult, EndpointConfig, PromptPreset


class _LLMHandler(BaseHTTPRequestHandler):
    """Fake OpenAI-compatible endpoint with a configurable response body.

    Strict about paths: anything but /v1/models and /v1/chat/completions
    returns 404, so a double-/v1 regression cannot pass silently."""

    response_text = "The answer is 12."

    def _not_found(self):
        body = json.dumps({"error": f"not found: {self.path}"}).encode()
        self.send_response(404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/v1/models":
            self._not_found()
            return
        body = json.dumps({"data": [{"id": "fake-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._not_found()
            return
        content = self.response_text
        chunks = [
            {"choices": [{"delta": {"content": content[: len(content) // 2]}}]},
            {"choices": [{"delta": {"content": content[len(content) // 2:]}}]},
            {"choices": [{"delta": {}}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18}},
        ]
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        payload = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def llm_server():
    _LLMHandler.response_text = "The answer is 12."
    server = HTTPServer(("127.0.0.1", 0), _LLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@pytest.fixture
def wired_endpoint(client, llm_server):
    ep = EndpointConfig(name="Fake", base_url=llm_server)
    return db.save_endpoint(ep)


def _save_raw_result(preset_name: str, response: str, success: bool = True) -> BenchmarkResult:
    r = BenchmarkResult(endpoint_id="ep", endpoint_name="Fake", model="m",
                        preset_name=preset_name, prompt="p", response=response,
                        created_at="2025-01-01T00:00:00", success=success)
    return db.save_result(r)


def _history_row(client, result_id: str) -> dict:
    return next(h for h in client.get("/api/history").json() if h["id"] == result_id)


# ── Batch re-grading ───────────────────────────────────────

def test_regrade_updates_old_ungraded_result(client):
    """Seeded 'Math Word Problem' expects 12; the stored answer grades to 1.0."""
    r = _save_raw_result("Math Word Problem", "The answer is 12.")
    res = client.post("/api/regrade", json={}).json()
    assert res["total"] == 1
    assert res["updated"] == 1
    assert res["skipped"] == 0
    assert res["failed"] == 0
    assert res["errors"] == []

    row = _history_row(client, r.id)
    assert row["quality_score"] == pytest.approx(1.0)
    assert row["grader_type"] == "answer"
    stored = client.get(f"/api/results/{r.id}").json()
    assert stored["judge_model"] == ""


def test_regrade_skips_results_without_a_grader(client):
    """Missing presets and presets without a grader are skipped, not failed."""
    db.save_preset(PromptPreset(key="ng", name="No Grader", prompt="p", steps=["p"]))
    a = _save_raw_result("No Grader", "hello")
    b = _save_raw_result("Preset That Does Not Exist", "hello")
    res = client.post("/api/regrade", json={}).json()
    assert res["total"] == 2
    assert res["updated"] == 0
    assert res["skipped"] == 2
    assert res["failed"] == 0
    assert _history_row(client, a.id)["quality_score"] is None
    assert _history_row(client, b.id)["quality_score"] is None


def test_regrade_skips_unsuccessful_results(client):
    _save_raw_result("Math Word Problem", "The answer is 12.", success=False)
    res = client.post("/api/regrade", json={}).json()
    assert res["total"] == 1
    assert res["skipped"] == 1
    assert res["updated"] == 0


def test_regrade_only_ungraded_skips_already_graded(client):
    r = _save_raw_result("Math Word Problem", "The answer is 12.")
    db.update_result_quality(r.id, 0.5, {"old": True}, "answer")

    res = client.post("/api/regrade", json={"only_ungraded": True}).json()
    assert res["skipped"] == 1
    assert res["updated"] == 0
    assert _history_row(client, r.id)["quality_score"] == pytest.approx(0.5)

    # Without the flag the same result is regraded to the preset's score.
    assert client.post("/api/regrade", json={}).json()["updated"] == 1
    assert _history_row(client, r.id)["quality_score"] == pytest.approx(1.0)


def test_regrade_wrong_answer_scores_zero_not_failed(client):
    """A matchable-but-wrong response still updates (score 0.0), never failed."""
    r = _save_raw_result("Math Word Problem", "The answer is 8.")
    res = client.post("/api/regrade", json={}).json()
    assert res["updated"] == 1
    assert res["failed"] == 0
    row = _history_row(client, r.id)
    assert row["quality_score"] == 0.0
    assert row["grader_type"] == "answer"


def test_regrade_judge_without_config_counts_failed(client):
    """Judge presets need a configured judge; without one the result counts
    as failed and is reported in errors (not skipped)."""
    r = _save_raw_result("Open Question (Judge)", "TCP is reliable, UDP is not.")
    res = client.post("/api/regrade", json={}).json()
    assert res["total"] == 1
    assert res["failed"] == 1
    assert res["updated"] == 0
    assert res["skipped"] == 0
    assert res["errors"] == [{"result_id": r.id, "preset": "Open Question (Judge)",
                              "error": "grading returned None"}]


def test_regrade_result_from_real_run_after_preset_gains_grader(client, wired_endpoint):
    """End to end: a result created while its preset had no grader is graded
    by regrade once the preset defines one (real /api/run + fake server)."""
    _LLMHandler.response_text = "The answer is 12."
    db.save_preset(PromptPreset(key="evolving", name="Evolving", prompt="p", steps=["p"]))
    run = client.post("/api/run", json={
        "endpoint_id": wired_endpoint.id, "model": "fake-model", "preset": "evolving",
    }).json()
    assert run["success"] is True
    assert run["quality_score"] is None

    # The preset later gains an answer grader expecting 12.
    preset = client.get("/api/presets").json()["evolving"]
    client.put(f"/api/presets/{preset['id']}", json={
        "id": preset["id"], "key": "evolving", "name": "Evolving",
        "prompt": "p", "description": "", "steps": ["p"],
        "grader": "answer", "expected_answer": "12", "rubric": "", "test_cases": [],
    })

    res = client.post("/api/regrade", json={"only_ungraded": True}).json()
    assert res["updated"] == 1
    row = _history_row(client, run["id"])
    assert row["quality_score"] == pytest.approx(1.0)
    assert row["grader_type"] == "answer"
