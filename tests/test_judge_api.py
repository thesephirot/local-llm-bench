"""Integration tests for Phase 2 LLM-as-judge grading.

Uses two separate fake HTTP servers: one standing in for the benchmarked
model (streaming SSE) and one for the judge model (plain JSON verdict), so
the full /api/run -> judge-call -> graded-result path executes for real.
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

VERDICT = json.dumps({
    "scores": {"correctness": 10, "clarity": 8},
    "overall": 9,
    "rationale": "Solid, accurate answer.",
})


class _BenchHandler(BaseHTTPRequestHandler):
    """Fake benchmarked model: streams 'The answer is 9.' via SSE."""

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._404()
            return
        chunks = [
            {"choices": [{"delta": {"content": "The answer is 9."}}]},
            {"choices": [{"delta": {}}],
             "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9}},
        ]
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        self._send(body.encode(), "text/event-stream")

    def _404(self):
        self._send(b'{"error": "not found"}', "application/json", 404)

    def _send(self, payload, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class _JudgeHandler(BaseHTTPRequestHandler):
    """Fake judge model: returns a plain-JSON completion with a verdict."""

    verdict_text = VERDICT
    reasoning_mode = False  # True: empty content, verdict in reasoning_content

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._send(b'{"error": "not found"}', "application/json", 404)
            return
        msg = {"role": "assistant", "content": self.verdict_text}
        if self.reasoning_mode:
            msg = {"role": "assistant", "content": "", "reasoning_content": self.verdict_text}
        payload = json.dumps({"choices": [{"message": msg}]}).encode()
        self._send(payload, "application/json")

    def _send(self, payload, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def _run_server(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    return server, thread, url


@pytest.fixture
def servers():
    """One fake benchmark endpoint + one fake judge endpoint (fresh state)."""
    _JudgeHandler.verdict_text = VERDICT
    _JudgeHandler.reasoning_mode = False
    b_srv, b_thr, b_url = _run_server(_BenchHandler)
    j_srv, j_thr, j_url = _run_server(_JudgeHandler)
    yield {"bench": b_url, "judge": j_url}
    for srv, thr in ((b_srv, b_thr), (j_srv, j_thr)):
        srv.shutdown()
        thr.join(timeout=5)
        srv.server_close()


@pytest.fixture
def wired(servers):
    bench_ep = db.save_endpoint(EndpointConfig(name="Bench", base_url=servers["bench"]))
    judge_ep = db.save_endpoint(EndpointConfig(name="JudgeEp", base_url=servers["judge"]))
    return bench_ep, judge_ep


def _save_judge_preset(rubric="Grade helpfulness 1-10."):
    return db.save_preset(PromptPreset(
        key="jj", name="Judge Graded", prompt="Say something.", steps=["Say something."],
        grader="judge", rubric=rubric,
    ))


# ── Judge config CRUD ──────────────────────────────────────

def test_judge_config_roundtrip(client, wired):
    bench_ep, judge_ep = wired

    assert client.get("/api/judge").json() == {"endpoint_id": "", "model": "", "endpoint_name": ""}

    r = client.post("/api/judge", json={"endpoint_id": judge_ep.id, "model": "judge-model"})
    assert r.status_code == 200
    assert r.json()["configured"] is True
    assert r.json()["endpoint_name"] == "JudgeEp"

    cfg = client.get("/api/judge").json()
    assert cfg["endpoint_id"] == judge_ep.id
    assert cfg["model"] == "judge-model"
    assert cfg["endpoint_name"] == "JudgeEp"

    # Clearing
    client.post("/api/judge", json={"endpoint_id": "", "model": ""})
    assert client.get("/api/judge").json()["endpoint_id"] == ""


def test_judge_config_unknown_endpoint_404(client, wired):
    assert client.post("/api/judge", json={"endpoint_id": "nope", "model": "m"}).status_code == 404


# ── Grading on /api/run ────────────────────────────────────

def _run(client, ep, preset):
    return client.post("/api/run", json={
        "endpoint_id": ep.id, "model": "fake-model", "preset": preset,
    })


def test_run_graded_by_judge(client, wired, servers):
    bench_ep, judge_ep = wired
    _save_judge_preset()
    client.post("/api/judge", json={"endpoint_id": judge_ep.id, "model": "judge-model"})

    res = _run(client, bench_ep, "jj").json()
    assert res["success"] is True
    assert res["grader_type"] == "judge"
    assert res["quality_score"] == pytest.approx(0.9)
    assert res["judge_model"] == "judge-model"
    assert res["quality_detail"]["dimensions"] == {"correctness": 1.0, "clarity": 0.8}
    assert res["quality_detail"]["rationale"] == "Solid, accurate answer."
    assert res["quality_detail"]["judge_endpoint"] == "JudgeEp"

    stored = client.get(f"/api/results/{res['id']}").json()
    assert stored["quality_score"] == pytest.approx(0.9)
    assert stored["judge_model"] == "judge-model"


def test_run_judge_preset_without_judge_stays_ungraded(client, wired):
    bench_ep, _ = wired
    _save_judge_preset()

    res = _run(client, bench_ep, "jj").json()
    assert res["success"] is True
    assert res["quality_score"] is None
    assert res["grader_type"] == ""


def test_run_with_garbage_verdict_stays_ungraded(client, wired):
    bench_ep, judge_ep = wired
    _save_judge_preset()
    client.post("/api/judge", json={"endpoint_id": judge_ep.id, "model": "judge-model"})
    _JudgeHandler.verdict_text = "I am sorry, I cannot grade that."

    res = _run(client, bench_ep, "jj").json()
    assert res["success"] is True
    assert res["quality_score"] is None


def test_run_with_unreachable_judge_succeeds_ungraded(client, servers):
    """A dead judge must never fail the benchmark itself."""
    bench_ep = db.save_endpoint(EndpointConfig(name="Bench", base_url=servers["bench"]))
    dead_ep = db.save_endpoint(EndpointConfig(name="Dead", base_url="http://127.0.0.1:9"))
    _save_judge_preset()
    client.post("/api/judge", json={"endpoint_id": dead_ep.id, "model": "judge-model"})

    res = _run(client, bench_ep, "jj").json()
    assert res["success"] is True
    assert res["quality_score"] is None


# ── Retro-grading ──────────────────────────────────────────

def test_retrograde_with_judge(client, wired):
    bench_ep, judge_ep = wired
    _save_judge_preset()
    client.post("/api/judge", json={"endpoint_id": judge_ep.id, "model": "judge-model"})

    r = db.save_result(BenchmarkResult(
        endpoint_id=bench_ep.id, endpoint_name="Bench", model="m",
        preset_name="Judge Graded", prompt="Say something.",
        response="A thoughtful answer.", created_at="2025-01-01T00:00:00",
    ))
    res = client.post(f"/api/grade/{r.id}")
    assert res.status_code == 200
    body = res.json()
    assert body["quality_score"] == pytest.approx(0.9)
    assert body["grader_type"] == "judge"
    assert body["judge_model"] == "judge-model"


def test_retrograde_judge_unconfigured_502(client, wired):
    bench_ep, _ = wired
    _save_judge_preset()

    r = db.save_result(BenchmarkResult(
        endpoint_id=bench_ep.id, endpoint_name="Bench", model="m",
        preset_name="Judge Graded", prompt="Say something.",
        response="A thoughtful answer.", created_at="2025-01-01T00:00:00",
    ))
    res = client.post(f"/api/grade/{r.id}")
    assert res.status_code == 502


# ── Reasoning-model fallback + diagnostics ─────────────────

def test_judge_reasoning_content_fallback(client, wired, servers):
    """Thinking models may return empty content with the verdict inside
    reasoning_content — grading must still work."""
    bench_ep, judge_ep = wired
    _save_judge_preset()
    client.post("/api/judge", json={"endpoint_id": judge_ep.id, "model": "judge-model"})
    _JudgeHandler.reasoning_mode = True

    res = _run(client, bench_ep, "jj").json()
    assert res["success"] is True
    assert res["quality_score"] == pytest.approx(0.9)


def test_test_judge_endpoint_ok(client, wired):
    _, judge_ep = wired
    client.post("/api/judge", json={"endpoint_id": judge_ep.id, "model": "judge-model"})

    r = client.post("/api/test-judge").json()
    assert r["ok"] is True
    assert r["verdict"]["overall"] == pytest.approx(0.9)
    assert "Solid" in r["raw_excerpt"]


def test_test_judge_endpoint_unparseable(client, wired):
    _, judge_ep = wired
    client.post("/api/judge", json={"endpoint_id": judge_ep.id, "model": "judge-model"})
    _JudgeHandler.verdict_text = "Sorry, I cannot grade anything today."

    r = client.post("/api/test-judge").json()
    assert r["ok"] is False
    assert "Could not parse" in r["error"]
    assert "cannot grade" in r["raw_excerpt"]


def test_test_judge_endpoint_unreachable(client, servers):
    dead_ep = db.save_endpoint(EndpointConfig(name="Dead", base_url="http://127.0.0.1:9"))
    client.post("/api/judge", json={"endpoint_id": dead_ep.id, "model": "judge-model"})

    r = client.post("/api/test-judge").json()
    assert r["ok"] is False
    assert r["error"]


def test_test_judge_endpoint_requires_config(client):
    assert client.post("/api/test-judge").status_code == 400
