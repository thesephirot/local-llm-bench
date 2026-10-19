"""Execution-level tests for the eval runner: repeats, multi-step context,
SSE framing, cancellation and per-task timeouts."""
import asyncio
import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import database as db
from app.models import EndpointConfig


class _RunnerLLMHandler(BaseHTTPRequestHandler):
    responses: list[str] = []
    calls: list[dict] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        idx = len(_RunnerLLMHandler.calls)
        _RunnerLLMHandler.calls.append(payload)
        text = (_RunnerLLMHandler.responses[idx]
                if idx < len(_RunnerLLMHandler.responses) else "OK")
        chunks = [
            {"choices": [{"delta": {"content": text}}]},
            {"choices": [{"delta": {}}],
             "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}},
        ]
        body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        body = b'{"data": [{"id": "fake-model"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def runner_server():
    _RunnerLLMHandler.responses = []
    _RunnerLLMHandler.calls = []
    server = HTTPServer(("127.0.0.1", 0), _RunnerLLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _setup(client, base_url, tasks, repeats=1, timeout_s=120):
    ep = EndpointConfig(name="RunnerFake", base_url=base_url)
    db.save_endpoint(ep)
    key = f"runner-{uuid.uuid4().hex[:8]}"
    suite = client.post("/api/eval/suites", json={
        "key": key, "name": "Runner Suite", "weights_profile": "equal",
    }).json()
    for spec in tasks:
        body = {
            "name": spec["name"], "prompt": spec.get("prompt", "Answer."),
            "steps": spec.get("steps", []), "category": "reasoning",
            "grader": spec["grader"], "expected": spec["expected"],
            "timeout_s": timeout_s,
        }
        r = client.post(f"/api/eval/suites/{suite['id']}/tasks", json=body)
        assert r.status_code == 200, r.text
    return ep, suite


def _run(client, suite, ep, repeats=1, stream=False):
    return client.post(f"/api/eval/run?stream={str(stream).lower()}", json={
        "suite_id": suite["id"], "endpoint_id": ep.id, "model": "fake-model",
        "repeats": repeats, "temperature": 0.0, "max_tokens": 128,
        "weight_profile": "equal",
    })


def _parse_sse(text):
    events = []
    for part in text.split("\n\n"):
        part = part.strip()
        if not part or part.startswith(":"):
            continue
        lines = part.split("\n")
        kind = [l[7:] for l in lines if l.startswith("event: ")][0]
        data = [l[6:] for l in lines if l.startswith("data: ")][0]
        events.append((kind, json.loads(data)))
    return events


# ── Multi-step context ─────────────────────────────────────

def test_multistep_task_threads_conversation(client, runner_server):
    ep, suite = _setup(client, runner_server, [{
        "name": "TwoStep", "steps": ["first", "second"],
        "grader": "exact_match", "expected": {"value": "B", "normalize": ["case"]},
    }])
    _RunnerLLMHandler.responses = ["A", "B"]

    body = _run(client, suite, ep).json()
    assert body["aggregate"]["quality_score"] == 100.0
    assert len(_RunnerLLMHandler.calls) == 2
    assert _RunnerLLMHandler.calls[0]["messages"] == [{"role": "user", "content": "first"}]
    assert _RunnerLLMHandler.calls[1]["messages"] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "A"},
        {"role": "user", "content": "second"},
    ]


# ── Repeats & persistence ──────────────────────────────────

def test_repeats_execute_in_order_and_persist(client, runner_server):
    ep, suite = _setup(client, runner_server, [{
        "name": "Exact", "grader": "exact_match",
        "expected": {"value": "OK", "normalize": ["case"]},
    }])
    _RunnerLLMHandler.responses = ["OK", "wrong"]

    body = _run(client, suite, ep, repeats=2).json()
    assert len(_RunnerLLMHandler.calls) == 2
    assert len(body["results"]) == 2
    assert [r["repeat_index"] for r in body["results"]] == [0, 1]
    assert body["aggregate"]["consistency"] == 0.5

    detail = client.get(f"/api/eval/runs/{body['run_id']}").json()
    assert detail["run"]["repeats"] == 2
    # Eval generations are persisted with source='eval'
    rows = db.list_results(limit=10)
    assert rows and all(r.source == "eval" for r in rows)


# ── SSE framing ────────────────────────────────────────────

def test_sse_events_are_valid_json_and_ordered(client, runner_server):
    ep, suite = _setup(client, runner_server, [{
        "name": "Exact", "grader": "exact_match", "expected": {"value": "OK"},
    }])
    _RunnerLLMHandler.responses = ["OK", "OK"]

    r = _run(client, suite, ep, repeats=2, stream=True)
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    events = _parse_sse(r.text)
    kinds = [k for k, _ in events]
    assert kinds == ["start", "task_start", "task_result", "task_result", "complete"]
    start = events[0][1]
    assert start["run_id"] and start["total_tasks"] == 1
    complete = events[-1][1]
    assert complete["status"] == "complete"
    assert complete["aggregate"]["tasks_graded"] == 1


# ── Timeouts ───────────────────────────────────────────────

def test_task_timeout_is_recorded_not_fatal(client, runner_server, monkeypatch):
    ep, suite = _setup(client, runner_server, [{
        "name": "Slow", "grader": "exact_match", "expected": {"value": "OK"},
    }], timeout_s=1)

    async def slow_benchmark(*args, **kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr("app.main._run_single_benchmark", slow_benchmark)

    started = time.monotonic()
    body = _run(client, suite, ep).json()
    elapsed = time.monotonic() - started
    assert elapsed < 5
    assert body["results"][0]["error"] == "task_timeout"
    assert body["aggregate"]["errors"] == 1
    assert body["aggregate"]["tasks_graded"] == 0


# ── Cancellation ───────────────────────────────────────────

def test_cancel_aborts_inflight_task_and_finalizes_run(client, runner_server, monkeypatch):
    ep, suite = _setup(client, runner_server, [
        {"name": "One", "grader": "exact_match", "expected": {"value": "OK"}},
        {"name": "Two", "grader": "exact_match", "expected": {"value": "OK"}},
    ])

    async def hang_forever(*args, **kwargs):
        await asyncio.sleep(3600)

    monkeypatch.setattr("app.main._run_single_benchmark", hang_forever)

    holder = {}

    def run():
        holder["resp"] = _run(client, suite, ep)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    run_id = None
    for _ in range(100):
        time.sleep(0.05)
        active = client.get("/api/eval/status").json()
        if active:
            run_id = active[0]["run_id"]
            break
    assert run_id, "eval run never registered as active"

    started = time.monotonic()
    assert client.post(f"/api/eval/runs/{run_id}/cancel").status_code == 200
    thread.join(timeout=10)
    elapsed = time.monotonic() - started
    assert not thread.is_alive(), "eval did not finish after cancel"
    assert elapsed < 5

    body = holder["resp"].json()
    assert body["status"] == "cancelled"
    assert body["cancelled"] is True
    assert len(body["results"]) < 2  # second task never started

    detail = client.get(f"/api/eval/runs/{run_id}").json()
    assert detail["run"]["status"] == "cancelled"
    assert client.get("/api/eval/status").json() == []


# ── Judge gating ───────────────────────────────────────────

def test_judge_task_skipped_when_no_judge_configured(client, runner_server):
    from app import eval_runner

    ep, suite = _setup(client, runner_server, [{
        "name": "JudgeTask", "grader": "llm_judge",
        "expected": {"reference": "x", "scale": 5}, "rubric": "r",
    }])

    events = []

    async def run():
        async for kind, payload in eval_runner._execute_eval(
            suite_id=suite["id"], endpoint=ep, model="fake-model",
            repeats=1, temperature=0.0, max_tokens=64,
            weight_profile="equal", judge_endpoint=None, judge_model="",
        ):
            events.append((kind, payload))

    asyncio.run(run())
    results = [p for k, p in events if k == "task_result"]
    assert results[0]["error"] == "judge_unavailable"
    complete = [p for k, p in events if k == "complete"][0]
    assert complete["aggregate"]["tasks_skipped"] == 1
    assert complete["aggregate"]["tasks_graded"] == 0
