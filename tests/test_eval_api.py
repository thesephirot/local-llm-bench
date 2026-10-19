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


class _JudgeLLMHandler(BaseHTTPRequestHandler):
    """Scripted judge endpoint returning strict-JSON verdicts."""

    verdicts: list[str] = []
    calls: list[dict] = []
    fail = False

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        idx = len(_JudgeLLMHandler.calls)
        _JudgeLLMHandler.calls.append(payload)

        if _JudgeLLMHandler.fail:
            body = b'{"error": "judge down"}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        raw = (_JudgeLLMHandler.verdicts[idx]
               if idx < len(_JudgeLLMHandler.verdicts)
               else '{"score": 5, "criteria_met": [], "rationale": "ok"}')
        body = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": raw}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def judge_server():
    _JudgeLLMHandler.verdicts = []
    _JudgeLLMHandler.calls = []
    _JudgeLLMHandler.fail = False
    server = HTTPServer(("127.0.0.1", 0), _JudgeLLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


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


def _run(client, suite_id, endpoint_id, model="fake-model", repeats=1, **extra):
    body = {
        "suite_id": suite_id, "endpoint_id": endpoint_id, "model": model,
        "repeats": repeats, "temperature": 0.0, "max_tokens": 256,
        "weight_profile": "equal",
    }
    body.update(extra)
    return client.post("/api/eval/run", json=body)


# ── Seed & capabilities ────────────────────────────────────

def test_capabilities(client):
    r = client.get("/api/eval/capabilities")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["docker_available"], bool)
    assert set(body["graders"]) == {
        "exact_match", "contains_all", "regex", "numeric", "multiple_choice",
        "json_schema", "list_match", "keyword_f1", "refusal_check",
        "llm_judge", "code_tests",
    }
    assert "equal" in body["weight_profiles"]
    assert body["judge_endpoints"] == []
    assert body["phases"]["judge"] is True
    assert body["phases"]["code_execution"] is True
    assert body["docker_image"]
    assert isinstance(body["docker_image_available"], bool)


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
        "name": "Bad", "prompt": "x", "category": "c", "grader": "code_tests",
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


# ── Phase 2: LLM-as-judge ──────────────────────────────────

def _make_judge_endpoint(client, base_url, name="Judge"):
    r = client.post("/api/endpoints", json={
        "name": name, "base_url": base_url, "is_judge": True,
    })
    assert r.status_code == 200, r.text
    return r.json()


def _judge_suite(client):
    suite = _make_suite(client)
    _add_task(
        client, suite["id"], "Judge knowledge", "llm_judge",
        {"reference": "Canberra", "scale": 5},
        prompt="What is the capital of Australia?",
        category="knowledge",
        rubric="Must name Canberra.",
    )
    return suite


def test_endpoint_is_judge_flag_and_capabilities(client):
    ep = _make_judge_endpoint(client, "http://127.0.0.1:1")
    assert ep["is_judge"] is True

    listed = client.get("/api/endpoints").json()
    assert any(e["id"] == ep["id"] and e["is_judge"] for e in listed)
    caps = client.get("/api/eval/capabilities").json()
    assert any(j["id"] == ep["id"] for j in caps["judge_endpoints"])

    r = client.put(f"/api/endpoints/{ep['id']}", json={
        "id": ep["id"], "name": "Judge", "base_url": "http://127.0.0.1:1",
        "is_judge": False,
    })
    assert r.status_code == 200
    caps = client.get("/api/eval/capabilities").json()
    assert not any(j["id"] == ep["id"] for j in caps["judge_endpoints"])


def test_judge_run_requires_judge_config(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _judge_suite(client)
    r = _run(client, suite["id"], ep["id"])
    assert r.status_code == 400
    assert "judge" in r.json()["detail"].lower()

    missing = _run(client, suite["id"], ep["id"],
                   judge_endpoint_id="does-not-exist", judge_model="j")
    assert missing.status_code == 404


def test_judge_run_scores_with_separate_endpoint(client, eval_server, judge_server):
    ep = _make_endpoint(client, eval_server)
    judge_ep = _make_judge_endpoint(client, judge_server)
    suite = _judge_suite(client)

    _EvalLLMHandler.responses = ["Canberra"]
    _JudgeLLMHandler.verdicts = [
        '{"score": 5, "criteria_met": ["names Canberra"], "rationale": "correct"}'
    ]
    r = _run(client, suite["id"], ep["id"],
             judge_endpoint_id=judge_ep["id"], judge_model="judge-model")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["aggregate"]["quality_score"] == 100.0
    assert body["aggregate"]["tasks_graded"] == 1

    detail = client.get(f"/api/eval/runs/{body['run_id']}").json()
    assert detail["run"]["judge_model"] == "judge-model"
    assert detail["run"]["judge_endpoint_id"] == judge_ep["id"]
    verdict = detail["results"][0]["grader_detail"]
    assert verdict["judge_score"] == 5.0
    assert verdict["rationale"] == "correct"
    assert verdict["criteria_met"] == ["names Canberra"]
    assert _JudgeLLMHandler.calls[0]["model"] == "judge-model"
    assert _JudgeLLMHandler.calls[0]["temperature"] == 0.0


def test_judge_invalid_verdict_is_retried(client, eval_server, judge_server):
    ep = _make_endpoint(client, eval_server)
    judge_ep = _make_judge_endpoint(client, judge_server)
    suite = _judge_suite(client)

    _EvalLLMHandler.responses = ["Canberra"]
    _JudgeLLMHandler.verdicts = [
        "not valid json",
        '{"score": 4, "criteria_met": [], "rationale": "fixed"}',
    ]
    body = _run(client, suite["id"], ep["id"],
                judge_endpoint_id=judge_ep["id"], judge_model="judge-model").json()
    assert body["aggregate"]["quality_score"] == 75.0   # (4-1)/(5-1)
    verdict = body["results"][0]["grader_detail"]
    assert verdict["attempts"] == 2
    assert len(_JudgeLLMHandler.calls) == 2


def test_judge_failure_excluded_from_scoring(client, eval_server, judge_server):
    ep = _make_endpoint(client, eval_server)
    judge_ep = _make_judge_endpoint(client, judge_server)
    suite = _judge_suite(client)

    _EvalLLMHandler.responses = ["Canberra"]
    _JudgeLLMHandler.fail = True
    body = _run(client, suite["id"], ep["id"],
                judge_endpoint_id=judge_ep["id"], judge_model="judge-model").json()
    assert body["status"] == "complete"
    assert body["results"][0]["error"].startswith("judge_error")
    assert body["aggregate"]["errors"] == 1
    assert body["aggregate"]["tasks_graded"] == 0
    assert body["aggregate"]["quality_score"] == 0.0


def test_leaderboard_can_filter_by_judge_model(client, eval_server, judge_server):
    ep = _make_endpoint(client, eval_server)
    judge_ep = _make_judge_endpoint(client, judge_server)
    suite = _judge_suite(client)
    _EvalLLMHandler.responses = ["Canberra"]
    _JudgeLLMHandler.verdicts = ['{"score": 5, "criteria_met": [], "rationale": "ok"}']
    _run(client, suite["id"], ep["id"], model="m1",
         judge_endpoint_id=judge_ep["id"], judge_model="judge-model")

    matching = client.get(
        f"/api/eval/leaderboard?suite_id={suite['id']}&judge_model=judge-model"
    ).json()
    assert len(matching["entries"]) == 1
    other = client.get(
        f"/api/eval/leaderboard?suite_id={suite['id']}&judge_model=other"
    ).json()
    assert other["entries"] == []


def test_runs_list_keeps_individual_runs(client, eval_server):
    """The API must expose every run, not only the leaderboard's latest per model."""
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})

    _EvalLLMHandler.responses = ["OK"]
    first = _run(client, suite["id"], ep["id"], model="same-model").json()
    _EvalLLMHandler.responses = ["wrong"]
    second = _run(client, suite["id"], ep["id"], model="same-model").json()

    runs = client.get(f"/api/eval/runs?suite_id={suite['id']}").json()
    assert len(runs) == 2
    assert {r["id"] for r in runs} == {first["run_id"], second["run_id"]}
    assert all("aggregate" in r and "judge_model" in r for r in runs)

    # Leaderboard still exposes only the latest run for that model.
    lb = client.get(f"/api/eval/leaderboard?suite_id={suite['id']}").json()
    assert len(lb["entries"]) == 1
    assert lb["entries"][0]["run_id"] == second["run_id"]


# ── Judge blueprint suite ──────────────────────────────────

def test_judge_blueprint_suite_seeded_idempotently(client):
    suites = client.get("/api/eval/suites").json()
    blueprint = [s for s in suites if s["key"] == "judge-blueprint-v1"]
    assert len(blueprint) == 1

    tasks = client.get(f"/api/eval/suites/{blueprint[0]['id']}/tasks").json()
    assert len(tasks) == 1
    task = tasks[0]
    assert task["grader"] == "llm_judge"
    assert task["category"] == "knowledge"
    assert "Rayleigh" in task["rubric"]
    assert task["expected"]["scale"] == 5
    assert task["expected"]["reference"]

    db.init_db()
    suites = client.get("/api/eval/suites").json()
    assert len([s for s in suites if s["key"] == "judge-blueprint-v1"]) == 1
    assert len(client.get(f"/api/eval/suites/{blueprint[0]['id']}/tasks").json()) == 1


def test_judge_blueprint_run_with_same_model(client, eval_server, judge_server):
    """Blueprint usage: the candidate model also acts as its own judge."""
    blueprint = next(
        s for s in client.get("/api/eval/suites").json()
        if s["key"] == "judge-blueprint-v1"
    )
    ep = _make_endpoint(client, eval_server)
    judge_ep = _make_judge_endpoint(client, judge_server)
    model = "DeepSeek-V4.1-Flash-1017"

    _EvalLLMHandler.responses = [
        "Sunlight is scattered by air molecules. Rayleigh scattering is stronger "
        "for shorter wavelengths, so blue light dominates the sky."
    ]
    _JudgeLLMHandler.verdicts = [
        '{"score": 5, "criteria_met": ["Rayleigh scattering", "wavelength dependence"], '
        '"rationale": "Accurate and concise."}'
    ]

    body = _run(
        client, blueprint["id"], ep["id"], model=model,
        judge_endpoint_id=judge_ep["id"], judge_model=model,
    ).json()
    assert body["status"] == "complete"
    assert body["aggregate"]["quality_score"] == 100.0

    detail = client.get(f"/api/eval/runs/{body['run_id']}").json()
    assert detail["run"]["model"] == model
    assert detail["run"]["judge_model"] == model
    verdict = detail["results"][0]["grader_detail"]
    assert verdict["judge_model"] == model
    assert verdict["judge_score"] == 5.0
    assert verdict["rationale"] == "Accurate and concise."


# ── Phase 3: coding suite (Docker-only) ────────────────────

def test_coding_suite_seeded_idempotently(client):
    suites = client.get("/api/eval/suites").json()
    coding = [s for s in suites if s["key"] == "coding-v1"]
    assert len(coding) == 1

    tasks = client.get(f"/api/eval/suites/{coding[0]['id']}/tasks").json()
    assert len(tasks) == 5
    assert all(t["grader"] == "code_tests" for t in tasks)
    assert all(t["requires_docker"] for t in tasks)
    assert all(t["category"] == "coding" for t in tasks)
    assert all(t["expected"]["language"] == "python" for t in tasks)
    assert all(t["expected"]["tests"].strip() for t in tasks)

    db.init_db()
    suites = client.get("/api/eval/suites").json()
    assert len([s for s in suites if s["key"] == "coding-v1"]) == 1
    assert len(client.get(f"/api/eval/suites/{coding[0]['id']}/tasks").json()) == 5


def test_code_task_validation_and_docker_flag(client):
    suite = _make_suite(client)

    no_tests = client.post(f"/api/eval/suites/{suite['id']}/tasks", json={
        "name": "No tests", "prompt": "x", "category": "coding",
        "grader": "code_tests", "expected": {"language": "python", "tests": ""},
    })
    assert no_tests.status_code == 400

    js = client.post(f"/api/eval/suites/{suite['id']}/tasks", json={
        "name": "JS", "prompt": "x", "category": "coding",
        "grader": "code_tests",
        "expected": {"language": "javascript", "tests": "assert(true)"},
    })
    assert js.status_code == 400

    ok = client.post(f"/api/eval/suites/{suite['id']}/tasks", json={
        "name": "OK", "prompt": "x", "category": "coding",
        "grader": "code_tests",
        "expected": {"language": "python", "tests": "def test_a():\n    assert True"},
        "requires_docker": False,
    })
    assert ok.status_code == 200
    assert ok.json()["requires_docker"] is True


def test_coding_suite_skipped_when_docker_unavailable(client, eval_server, monkeypatch):
    from app import eval_runner

    coding = next(s for s in client.get("/api/eval/suites").json()
                  if s["key"] == "coding-v1")
    ep = _make_endpoint(client, eval_server)
    monkeypatch.setattr(eval_runner, "docker_available", lambda: False)

    body = _run(client, coding["id"], ep["id"]).json()
    assert body["status"] == "complete"
    assert body["aggregate"]["tasks_graded"] == 0
    assert body["aggregate"]["tasks_skipped"] == 5
    assert body["aggregate"]["quality_score"] == 0.0
    assert all(r["error"] == "docker_unavailable" for r in body["results"])
    assert all(r["execution_backend"] == "docker" for r in body["results"])


def test_code_task_run_with_mocked_docker(client, eval_server, monkeypatch):
    from app import code_runner, eval_runner
    from app.graders import GradeResult

    monkeypatch.setattr(eval_runner, "docker_available", lambda: True)
    monkeypatch.setattr(eval_runner, "docker_image_available", lambda image=None: True)
    monkeypatch.setattr(code_runner, "docker_image_available", lambda image=None: True)

    def fake_run_tests(task, response, image=None):
        return GradeResult(
            score=1.0, max_score=1.0, passed=True,
            detail={"reason": "all tests passed", "tests_total": 2,
                    "tests_passed": 2, "tests_failed": 0, "failures": [],
                    "isolation": "docker"},
        )

    monkeypatch.setattr(code_runner, "run_tests", fake_run_tests)

    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Fib", "code_tests",
              {"language": "python", "tests": "def test_a():\n    assert True"},
              prompt="Write fibonacci", category="coding")
    _EvalLLMHandler.responses = ["def fibonacci(n): return n"]

    body = _run(client, suite["id"], ep["id"]).json()
    assert body["aggregate"]["quality_score"] == 100.0
    assert body["results"][0]["execution_backend"] == "docker"
    assert body["results"][0]["grader_detail"]["tests_total"] == 2


# ── Phase 4: overrides, regressions, export, trends ────────

def test_human_override_recomputes_aggregate(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})

    _EvalLLMHandler.responses = ["wrong"]
    body = _run(client, suite["id"], ep["id"]).json()
    assert body["aggregate"]["quality_score"] == 0.0
    tr_id = body["results"][0]["id"]

    r = client.post(f"/api/eval/task-results/{tr_id}/override", json={
        "score": 1.0, "note": "human review: acceptable",
    })
    assert r.status_code == 200, r.text
    assert r.json()["task_result"]["override_score"] == 1.0
    assert r.json()["run"]["aggregate"]["quality_score"] == 100.0

    detail = client.get(f"/api/eval/runs/{body['run_id']}").json()
    assert detail["run"]["aggregate"]["quality_score"] == 100.0
    assert detail["results"][0]["override_score"] == 1.0
    assert detail["results"][0]["override_note"] == "human review: acceptable"

    lb = client.get(f"/api/eval/leaderboard?suite_id={suite['id']}").json()
    assert lb["entries"][0]["quality_score"] == 100.0

    cleared = client.delete(f"/api/eval/task-results/{tr_id}/override")
    assert cleared.status_code == 200
    detail = client.get(f"/api/eval/runs/{body['run_id']}").json()
    assert detail["run"]["aggregate"]["quality_score"] == 0.0
    assert detail["results"][0]["override_score"] is None


def test_override_validation(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})
    _EvalLLMHandler.responses = ["OK"]
    body = _run(client, suite["id"], ep["id"]).json()
    tr_id = body["results"][0]["id"]

    assert client.post(f"/api/eval/task-results/{tr_id}/override",
                       json={"score": 1.5}).status_code == 422
    assert client.post("/api/eval/task-results/nope/override",
                       json={"score": 0.5}).status_code == 404
    assert client.delete("/api/eval/task-results/nope/override").status_code == 404


def test_compare_previous_run(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match",
              {"value": "OK", "normalize": ["case"]})

    _EvalLLMHandler.responses = ["OK"]
    first = _run(client, suite["id"], ep["id"], model="m").json()
    _EvalLLMHandler.calls = 0
    _EvalLLMHandler.responses = ["wrong"]
    second = _run(client, suite["id"], ep["id"], model="m").json()

    no_prev = client.get(f"/api/eval/runs/{first['run_id']}/compare-previous").json()
    assert no_prev["previous"] is None
    assert no_prev["delta"] is None

    cmp = client.get(f"/api/eval/runs/{second['run_id']}/compare-previous").json()
    assert cmp["previous"]["id"] == first["run_id"]
    assert cmp["delta"]["quality_score"] == -100.0
    assert cmp["judge_model_changed"] is False
    assert len(cmp["regressions"]) == 1
    reg = cmp["regressions"][0]
    assert reg["task_name"] == "Exact"
    assert reg["previous_score"] == 1.0
    assert reg["current_score"] == 0.0
    assert reg["previous_passed"] is True
    assert reg["current_passed"] is False


def test_export_json_and_csv(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})
    _EvalLLMHandler.responses = ["OK"]
    body = _run(client, suite["id"], ep["id"]).json()
    run_id = body["run_id"]

    js = client.get(f"/api/eval/runs/{run_id}/export?format=json")
    assert js.status_code == 200
    assert "application/json" in js.headers["content-type"]
    assert "attachment" in js.headers["content-disposition"]
    payload = js.json()
    assert payload["run"]["id"] == run_id
    assert len(payload["results"]) == 1

    csv_resp = client.get(f"/api/eval/runs/{run_id}/export?format=csv")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "attachment" in csv_resp.headers["content-disposition"]
    lines = csv_resp.text.strip().splitlines()
    assert lines[0].startswith("run_id,model,suite_key")
    assert len(lines) == 2  # header + one repeat

    assert client.get("/api/eval/runs/nope/export").status_code == 404


def test_eval_trends(client, eval_server):
    ep = _make_endpoint(client, eval_server)
    suite = _make_suite(client)
    _add_task(client, suite["id"], "Exact", "exact_match", {"value": "OK"})

    _EvalLLMHandler.responses = ["OK"]
    first = _run(client, suite["id"], ep["id"], model="model-a").json()
    _EvalLLMHandler.responses = ["wrong"]
    second = _run(client, suite["id"], ep["id"], model="model-a").json()
    _EvalLLMHandler.responses = ["OK"]
    third = _run(client, suite["id"], ep["id"], model="model-b").json()

    body = client.get(f"/api/eval/trends?suite_id={suite['id']}").json()
    assert body["suite_version"] == 1
    assert len(body["points"]) == 3
    assert {p["run_id"] for p in body["points"]} == {
        first["run_id"], second["run_id"], third["run_id"],
    }
    assert all("quality_score" in p and "pass_at_k" in p for p in body["points"])

    filtered = client.get(
        f"/api/eval/trends?suite_id={suite['id']}&model=model-b"
    ).json()
    assert len(filtered["points"]) == 1
    assert filtered["points"][0]["model"] == "model-b"
    assert client.get("/api/eval/trends?suite_id=nope").status_code == 404
