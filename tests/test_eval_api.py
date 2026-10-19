"""API-level tests for the quality evaluation layer."""
import json
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import database as db


class _EvalLLMHandler(BaseHTTPRequestHandler):
    """Scripted OpenAI-compatible endpoint for eval runs."""

    responses: list[str] = []
    fail_indices: set[int] = set()
    calls = 0

    def do_POST(self):
        idx = _EvalLLMHandler.calls
        _EvalLLMHandler.calls += 1
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)

        if idx in _EvalLLMHandler.fail_indices:
            body = b'{"error": "boom"}'
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        text = (_EvalLLMHandler.responses[idx]
                if idx < len(_EvalLLMHandler.responses) else "OK")
        chunks = [
            {"choices": [{"delta": {"content": text}}]},
            {"choices": [{"delta": {}}],
             "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}},
        ]
        body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        payload = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        body = '{"data": [{"id": "fake-model"}]}'.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def eval_server():
    _EvalLLMHandler.responses = []
    _EvalLLMHandler.fail_indices = set()
    _EvalLLMHandler.calls = 0
    server = HTTPServer(("127.0.0.1", 0), _EvalLLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _make_suite(client, key=None, weights_profile="equal", weights=None):
    key = key or f"suite-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/eval/suites", json={
        "key": key, "name": "Test Suite", "description": "",
        "version": 1, "weights_profile": weights_profile, "weights": weights or {},
    })
    assert r.status_code == 200, r.text
    return r.json()


def _add_task(client, suite_id, name, grader, expected, prompt="Answer.", **kw):
    body = {
        "name": name, "prompt": prompt, "category": "reasoning",
        "grader": grader, "expected": expected,
    }
    body.update(kw)
    r = client.post(f"/api/eval/suites/{suite_id}/tasks", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _make_endpoint(client, base_url):
    r = client.post("/api/endpoints", json={"name": "Fake", "base_url": base_url})
    assert r.status_code == 200, r.text
    return r.json()


def _run(client, suite_id, endpoint_id, model="fake-model", repeats=1):
    return client.post("/api/eval/run", json={
        "suite_id": suite_id, "endpoint_id": endpoint_id, "model": model,
        "repeats": repeats, "temperature": 0.0, "max_tokens": 256,
        "weight_profile": "equal",
    })


# ── Seed & capabilities ────────────────────────────────────

def test_capabilities(client):
    r = client.get("/api/eval/capabilities")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["docker_available"], bool)
    assert set(body["graders"]) == {
        "exact_match", "contains_all", "regex", "numeric", "multiple_choice",
        "json_schema", "list_match", "keyword_f1", "refusal_check",
    }
    assert "equal" in body["weight_profiles"]
    assert body["judge_endpoints"] == []


def test_starter_suite_seeded_and_idempotent(client):
    suites = client.get("/api/eval/suites").json()
    starter = [s for s in suites if s["key"] == "starter-v1"]
    assert len(starter) == 1
    tasks = client.get(f"/api/eval/suites/{starter[0]['id']}/tasks").json()
    assert len(tasks) == 15
    categories = {t["category"] for t in tasks}
    assert categories == {
        "instruction_following", "knowledge", "reasoning", "structured_output",
        "multilingual", "long_context", "safety",
    }

    # Re-running init_db must not duplicate the seed.
    db.init_db()
    suites = client.get("/api/eval/suites").json()
    assert len([s for s in suites if s["key"] == "starter-v1"]) == 1
    tasks = client.get(f"/api/eval/suites/{starter[0]['id']}/tasks").json()
    assert len(tasks) == 15


# ── Suite CRUD ─────────────────────────────────────────────

def test_suite_crud_and_duplicate_key(client):
    suite = _make_suite(client, key="my-suite")
    assert suite["weights_profile"] == "equal"
    assert "equal" in suite["weights"]

    dup = client.post("/api/eval/suites", json={"key": "my-suite", "name": "Dup"})
    assert dup.status_code == 400

    r = client.put(f"/api/eval/suites/{suite['id']}", json={
        "id": suite["id"], "key": "my-suite", "name": "Renamed",
        "version": 2, "weights_profile": "equal", "weights": suite["weights"],
    })
    assert r.status_code == 200
    assert r.json()["name"] == "Renamed"

    assert client.delete(f"/api/eval/suites/{suite['id']}").status_code == 200
    assert client.get(f"/api/eval/suites/{suite['id']}/tasks").status_code == 404


def test_suite_invalid_weight_profile(client):
    r = client.post("/api/eval/suites", json={
        "key": "bad-profile", "name": "Bad", "weights_profile": "nope", "weights": {},
    })
    assert r.status_code == 400


# ── Task CRUD & validation ─────────────────────────────────

def test_task_crud_normalizes_prompt(client):
    suite = _make_suite(client)
    task = _add_task(client, suite["id"], "Exact", "exact_match",
                     {"value": "OK", "normalize": ["case"]})
    assert task["prompt"] == "Answer."
    assert task["steps"] == ["Answer."]

    r = client.put(f"/api/eval/tasks/{task['id']}", json={
        "id": task["id"], "name": "Exact v2", "prompt": "",
        "steps": ["first", "second"], "category": "instruction_following",
        "grader": "exact_match", "expected": {"value": "OK"},
    })
    assert r.status_code == 200
    assert r.json()["steps"] == ["first", "second"]
    assert r.json()["prompt"] == "first"

    tasks = client.get(f"/api/eval/suites/{suite['id']}/tasks").json()
    assert len(tasks) == 1
    assert client.delete(f"/api/eval/tasks/{task['id']}").status_code == 200
    assert client.get(f"/api/eval/suites/{suite['id']}/tasks").json() == []


def test_task_validation(client):
    suite = _make_suite(client)
    bad_grader = client.post(f"/api/eval/suites/{suite['id']}/tasks", json={
        "name": "Bad", "prompt": "x", "category": "c", "grader": "llm_judge",
    })
    assert bad_grader.status_code == 400

    no_prompt = client.post(f"/api/eval/suites/{suite['id']}/tasks", json={
        "name": "Empty", "prompt": "", "steps": [], "category": "c",
        "grader": "exact_match",
    })
    assert no_prompt.status_code == 400

    missing_suite = client.post("/api/eval/suites/nope/tasks", json={
        "name": "X", "prompt": "x", "category": "c", "grader": "exact_match",
    })
    assert missing_suite.status_code == 404


# ── Run validation ─────────────────────────────────────────

def test_run_validation(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})

    assert _run(client, "missing", ep["id"]).status_code == 404
    assert _run(client, suite["id"], "missing").status_code == 404

    bad_profile = client.post("/api/eval/run", json={
        "suite_id": suite["id"], "endpoint_id": ep["id"], "model": "m",
        "weight_profile": "nope",
    })
    assert bad_profile.status_code == 400

    empty_suite = _make_suite(client)
    assert _run(client, empty_suite["id"], ep["id"]).status_code == 400

    assert client.get("/api/eval/runs/nope").status_code == 404
    assert client.post("/api/eval/runs/nope/cancel").status_code == 409


# ── Run, leaderboard, model card, history filter ───────────

def test_eval_run_scores_and_leaderboard(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match",
              {"value": "OK", "normalize": ["case", "whitespace"]}, prompt="Say OK")
    _add_task(client, suite["id"], "Number", "numeric",
              {"value": 9}, prompt="How many sheep?")

    _EvalLLMHandler.responses = ["OK", "9"]
    r = _run(client, suite["id"], ep["id"], model="org/fake-model")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "complete"
    assert body["aggregate"]["quality_score"] == 100.0
    assert body["aggregate"]["tasks_graded"] == 2
    assert body["aggregate"]["tasks_skipped"] == 0
    assert body["aggregate"]["pass_at_k"] == 1.0
    assert len(body["results"]) == 2

    detail = client.get(f"/api/eval/runs/{body['run_id']}").json()
    assert detail["run"]["status"] == "complete"
    assert detail["run"]["aggregate"]["quality_score"] == 100.0
    assert len(detail["results"]) == 2
    assert all("task_name" in tr and "grader_detail" in tr for tr in detail["results"])

    lb = client.get(f"/api/eval/leaderboard?suite_id={suite['id']}").json()
    assert lb["weight_profile"] == "equal"
    assert len(lb["entries"]) == 1
    entry = lb["entries"][0]
    assert entry["model"] == "org/fake-model"
    assert entry["quality_score"] == 100.0
    assert entry["tasks_graded"] == 2
    assert entry["median_tps"] > 0

    card = client.get(f"/api/eval/models/org/fake-model?suite_id={suite['id']}").json()
    assert card["latest"]["run_id"] == body["run_id"]
    assert len(card["history"]) == 1

    runs = client.get("/api/eval/runs").json()
    assert any(run["id"] == body["run_id"] for run in runs)


def test_eval_results_excluded_from_history_by_default(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})
    _EvalLLMHandler.responses = ["OK"]
    assert _run(client, suite["id"], ep["id"]).status_code == 200

    assert client.get("/api/history").json() == []
    assert client.get("/api/results").json() == []
    assert len(client.get("/api/history?include_eval=true").json()) == 1
    assert len(client.get("/api/results?include_eval=true").json()) == 1
    assert client.get("/api/summary").json()["total_runs"] == 0


def test_leaderboard_latest_run_per_model(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})

    _EvalLLMHandler.responses = ["wrong"]
    first = _run(client, suite["id"], ep["id"], model="model-a").json()
    _EvalLLMHandler.responses = ["OK"]
    second = _run(client, suite["id"], ep["id"], model="model-a").json()
    _EvalLLMHandler.responses = ["OK"]
    third = _run(client, suite["id"], ep["id"], model="model-b").json()

    lb = client.get(f"/api/eval/leaderboard?suite_id={suite['id']}").json()
    entries = {e["model"]: e for e in lb["entries"]}
    assert set(entries) == {"model-a", "model-b"}
    assert entries["model-a"]["run_id"] == second["run_id"]  # latest run wins
    assert entries["model-a"]["quality_score"] == 100.0
    assert entries["model-b"]["run_id"] == third["run_id"]
    assert first["aggregate"]["quality_score"] == 0.0


def test_repeats_consistency_and_pass_at_k(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match",
              {"value": "OK", "normalize": ["case"]})

    _EvalLLMHandler.responses = ["OK", "wrong"]
    body = _run(client, suite["id"], ep["id"], repeats=2).json()
    agg = body["aggregate"]
    assert agg["tasks_graded"] == 1
    assert agg["quality_score"] == 50.0       # mean of 1.0 and 0.0
    assert agg["pass_at_k"] == 1.0            # any repeat passes
    assert agg["consistency"] == 0.5          # 1 - pstdev([1, 0])
    assert len(body["results"]) == 2


def test_partial_generation_failure_excluded_from_scoring(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})
    _add_task(client, suite["id"], "Number", "numeric", {"value": 9})

    _EvalLLMHandler.responses = ["OK", "9"]
    _EvalLLMHandler.fail_indices = {1}
    body = _run(client, suite["id"], ep["id"]).json()
    agg = body["aggregate"]
    assert agg["tasks_graded"] == 1
    assert agg["tasks_skipped"] == 1
    assert agg["errors"] == 1
    assert agg["quality_score"] == 100.0      # only the successful task counts


def test_docker_task_skipped_when_unavailable(client, eval_server, monkeypatch):
    from app import eval_runner

    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Code", "exact_match", {"value": "OK"},
              requires_docker=True)
    monkeypatch.setattr(eval_runner, "docker_available", lambda: False)

    body = _run(client, suite["id"], ep["id"]).json()
    assert body["results"][0]["error"] == "docker_unavailable"
    assert body["aggregate"]["tasks_graded"] == 0
    assert body["aggregate"]["tasks_skipped"] == 1
    assert body["aggregate"]["quality_score"] == 0.0


def test_delete_eval_run_clears_leaderboard(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})
    _EvalLLMHandler.responses = ["OK"]
    body = _run(client, suite["id"], ep["id"]).json()

    assert client.delete(f"/api/eval/runs/{body['run_id']}").status_code == 200
    assert client.get(f"/api/eval/runs/{body['run_id']}").status_code == 404
    assert client.get(f"/api/eval/leaderboard?suite_id={suite['id']}").json()["entries"] == []
