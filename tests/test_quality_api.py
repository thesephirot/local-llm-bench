"""Integration tests for quality grading over the API (Phase 1).

Exercises the real `_run_single_benchmark` path against a local fake
OpenAI-compatible server: automatic grading on /api/run and chain runs,
the retro-grade endpoint, and preset grading fields via the API.
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import database as db
from app.models import BenchmarkResult, ChainConfig, EndpointConfig


class _LLMHandler(BaseHTTPRequestHandler):
    """Fake OpenAI-compatible endpoint with a configurable response body.

    Strict about paths: anything but /v1/models and /v1/chat/completions
    returns 404, so a double-/v1 regression cannot pass silently."""

    response_text = "The farmer has 9 sheep left. The answer is 9."

    def _not_found(self):
        body = b'{"error": "not found: " + self.path}'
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
    _LLMHandler.response_text = "The farmer has 9 sheep left. The answer is 9."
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


# ── Automatic grading on /api/run ──────────────────────────

def _run(client, ep, preset):
    return client.post("/api/run", json={
        "endpoint_id": ep.id, "model": "fake-model", "preset": preset,
    })


def test_run_grades_when_preset_has_grader(client, wired_endpoint):
    """The seeded 'reasoning' preset has grader=answer, expected 9."""
    res = _run(client, wired_endpoint, "reasoning").json()
    assert res["success"] is True
    assert res["grader_type"] == "answer"
    assert res["quality_score"] == pytest.approx(1.0)
    assert res["quality_max"] == 1.0
    assert isinstance(res["quality_detail"], dict)
    assert res["quality_detail"].get("extracted") == "9"

    # The grade is persisted with the result.
    stored = client.get(f"/api/results/{res['id']}").json()
    assert stored["quality_score"] == pytest.approx(1.0)
    assert stored["quality_detail"]["extracted"] == "9"


def test_run_wrong_answer_scores_zero(client, wired_endpoint):
    _LLMHandler.response_text = "The farmer has 8 sheep left. The answer is 8."
    res = _run(client, wired_endpoint, "reasoning").json()
    assert res["success"] is True
    assert res["quality_score"] == 0.0
    assert res["quality_detail"]["extracted"] == "8"


def test_run_ungraded_preset_has_null_quality(client, wired_endpoint):
    from app.models import PromptPreset
    db.save_preset(PromptPreset(key="nograde", name="No Grader", prompt="Hi", steps=["Hi"]))

    res = _run(client, wired_endpoint, "nograde").json()
    assert res["success"] is True
    assert res["quality_score"] is None
    assert res["grader_type"] == ""
    assert res["quality_detail"] is None


# ── Chain runs grade too ───────────────────────────────────

def test_chain_run_grades_steps(client, wired_endpoint):
    cfg = db.save_chain_config(ChainConfig(
        name="GradedChain", endpoint_id=wired_endpoint.id,
        endpoint_name=wired_endpoint.name, models=["fake-model"],
        preset_key="reasoning",
    ))
    res = client.post("/api/run-chain", json={"config_ids": [cfg.id]}).json()
    assert res["completed_steps"] == 1
    br = res["steps"][0]["benchmark_result"]
    assert br["quality_score"] == pytest.approx(1.0)
    assert br["grader_type"] == "answer"

    # The underlying result is graded in history as well.
    stored = client.get(f"/api/results/{br['id']}").json()
    assert stored["quality_score"] == pytest.approx(1.0)


# ── Retro-grading endpoint ─────────────────────────────────

def _save_raw_result(preset_name: str, response: str) -> BenchmarkResult:
    r = BenchmarkResult(endpoint_id="ep", endpoint_name="Fake", model="m",
                        preset_name=preset_name, prompt="p", response=response,
                        created_at="2025-01-01T00:00:00")
    return db.save_result(r)


def test_grade_endpoint_regrades_stored_result(client):
    """POST /api/grade/{id} re-grades against the preset matched by name."""
    r = _save_raw_result("Logical Reasoning", "The answer is 9.")
    res = client.post(f"/api/grade/{r.id}")
    assert res.status_code == 200
    body = res.json()
    assert body["quality_score"] == pytest.approx(1.0)
    assert body["grader_type"] == "answer"

    r2 = _save_raw_result("Logical Reasoning", "The answer is 8.")
    assert client.post(f"/api/grade/{r2.id}").json()["quality_score"] == 0.0


def test_grade_endpoint_404s(client):
    assert client.post("/api/grade/missing-id").status_code == 404

    r = _save_raw_result("Preset That Does Not Exist", "hi")
    assert client.post(f"/api/grade/{r.id}").status_code == 404


def test_grade_endpoint_rejects_graderless_preset(client):
    from app.models import PromptPreset
    db.save_preset(PromptPreset(key="ng", name="No Grader", prompt="p", steps=["p"]))
    r = _save_raw_result("No Grader", "hi")
    assert client.post(f"/api/grade/{r.id}").status_code == 400


# ── Preset grading fields via the API ──────────────────────

def test_preset_crud_persists_grading_fields(client):
    body = {"key": "graded", "name": "Graded", "prompt": "p", "steps": ["p"],
            "grader": "contains", "expected_answer": "alpha, beta", "rubric": "min=5"}
    created = client.post("/api/presets", json=body).json()
    assert created["grader"] == "contains"

    listed = client.get("/api/presets").json()["graded"]
    assert listed["expected_answer"] == "alpha, beta"
    assert listed["rubric"] == "min=5"

    updated = dict(body, id=created["id"], grader="json", expected_answer="", rubric="")
    client.put(f"/api/presets/{created['id']}", json=updated)
    listed = client.get("/api/presets").json()["graded"]
    assert listed["grader"] == "json"


def test_summary_exposes_avg_quality(client):
    s = client.get("/api/summary").json()
    assert "avg_quality" in s


# ── Base-URL normalization (legacy /v1 suffix) ─────────────

def test_endpoint_saved_with_v1_suffix_works(client, llm_server):
    """Regression: base URLs pasted with a trailing /v1 must not double up
    into /v1/v1/models (which 404s on llama-swap and friends)."""
    from app.models import EndpointConfig

    # Via the API, the stored value is normalized...
    created = client.post("/api/endpoints", json={
        "name": "ViaAPI", "base_url": llm_server + "/v1",
    }).json()
    assert db.get_endpoint(created["id"]).base_url == llm_server

    # ...while a row saved verbatim (legacy DB state) keeps its /v1...
    legacy = db.save_endpoint(EndpointConfig(name="Legacy", base_url=llm_server + "/v1"))
    assert db.get_endpoint(legacy.id).base_url == llm_server + "/v1"

    # ...and both list models and run benchmarks correctly.
    for ep_id in (created["id"], legacy.id):
        models = client.get(f"/api/models?endpoint_id={ep_id}")
        assert models.status_code == 200, models.text
        assert [m["id"] for m in models.json()] == ["fake-model"]

    _LLMHandler.response_text = "The answer is 9."
    res = client.post("/api/run", json={
        "endpoint_id": legacy.id, "model": "fake-model", "preset": "reasoning",
    }).json()
    assert res["success"] is True, res.get("error")
    assert res["quality_score"] == pytest.approx(1.0)


def test_base_url_normalization_cases(client):
    from app.main import _normalize_base_url as n
    assert n("http://h:8888/v1") == "http://h:8888"
    assert n("http://h:8888/v1/") == "http://h:8888"
    assert n("http://h:8888/") == "http://h:8888"
    assert n("http://h:8888") == "http://h:8888"
    assert n(" http://h:8888/v1 ") == "http://h:8888"
    assert n("http://h/v1/v1") == "http://h/v1"  # single strip only
