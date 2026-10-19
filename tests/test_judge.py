"""Unit and integration tests for the LLM-as-judge grader."""
import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.judge import JudgeClient, JudgeError, parse_verdict
from app.models import EndpointConfig, EvalTask


class _JudgeHandler(BaseHTTPRequestHandler):
    verdicts: list[str] = []
    calls: list[dict] = []
    fail = False

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        idx = len(_JudgeHandler.calls)
        _JudgeHandler.calls.append(payload)

        if _JudgeHandler.fail:
            body = b'{"error": "judge down"}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        raw = (_JudgeHandler.verdicts[idx]
               if idx < len(_JudgeHandler.verdicts)
               else '{"score": 5, "criteria_met": [], "rationale": "ok"}')
        body = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": raw}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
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
    _JudgeHandler.verdicts = []
    _JudgeHandler.calls = []
    _JudgeHandler.fail = False
    server = HTTPServer(("127.0.0.1", 0), _JudgeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _task(**kw):
    defaults = dict(
        name="judge-task", prompt="What is the capital of Australia?",
        category="knowledge", grader="llm_judge",
        rubric="Must name Canberra.", expected={"reference": "Canberra", "scale": 5},
        max_score=1.0,
    )
    defaults.update(kw)
    return EvalTask(**defaults)


# ── parse_verdict ──────────────────────────────────────────

def test_parse_valid_verdict():
    verdict = parse_verdict(
        '{"score": 4, "criteria_met": ["names Canberra"], "rationale": "good"}'
    )
    assert verdict == {
        "score": 4.0,
        "criteria_met": ["names Canberra"],
        "rationale": "good",
    }


def test_parse_fenced_json():
    raw = '```json\n{"score": 5, "criteria_met": [], "rationale": "ok"}\n```'
    assert parse_verdict(raw)["score"] == 5.0


def test_parse_rejects_out_of_range_score():
    with pytest.raises(JudgeError):
        parse_verdict('{"score": 9, "rationale": "too high"}', scale=5)
    with pytest.raises(JudgeError):
        parse_verdict('{"score": 0, "rationale": "too low"}', scale=5)


def test_parse_rejects_missing_or_bool_score():
    with pytest.raises(JudgeError):
        parse_verdict('{"rationale": "no score"}')
    with pytest.raises(JudgeError):
        parse_verdict('{"score": true}')


def test_parse_coerces_criteria():
    verdict = parse_verdict('{"score": 3, "criteria_met": "one", "rationale": "x"}')
    assert verdict["criteria_met"] == ["one"]


# ── JudgeClient ────────────────────────────────────────────

def test_judge_client_maps_score_to_fraction(judge_server):
    ep = EndpointConfig(name="Judge", base_url=judge_server)
    client = JudgeClient(ep, "judge-model")
    _JudgeHandler.verdicts = [
        '{"score": 4, "criteria_met": ["names Canberra"], "rationale": "mostly right"}'
    ]
    result = asyncio.run(client.grade(_task(max_score=2.0), "Canberra"))
    assert result.max_score == 2.0
    assert result.score == pytest.approx(1.5)   # (4-1)/(5-1) * 2
    assert result.passed is True
    assert result.detail["judge_score"] == 4.0
    assert result.detail["rationale"] == "mostly right"
    assert result.detail["judge_model"] == "judge-model"


def test_judge_client_retries_once_on_invalid_json(judge_server):
    ep = EndpointConfig(name="Judge", base_url=judge_server)
    client = JudgeClient(ep, "judge-model")
    _JudgeHandler.verdicts = [
        "not json at all",
        '{"score": 3, "criteria_met": [], "rationale": "fixed"}',
    ]
    result = asyncio.run(client.grade(_task(), "Canberra"))
    assert result.detail["attempts"] == 2
    assert result.score == pytest.approx(0.5)   # (3-1)/(5-1)
    assert result.passed is True
    assert len(_JudgeHandler.calls) == 2


def test_judge_client_raises_after_two_invalid_verdicts(judge_server):
    ep = EndpointConfig(name="Judge", base_url=judge_server)
    client = JudgeClient(ep, "judge-model")
    _JudgeHandler.verdicts = ["nope", "still nope"]
    with pytest.raises(JudgeError):
        asyncio.run(client.grade(_task(), "Canberra"))
    assert len(_JudgeHandler.calls) == 2


def test_judge_client_http_error_is_not_retried(judge_server):
    ep = EndpointConfig(name="Judge", base_url=judge_server)
    client = JudgeClient(ep, "judge-model")
    _JudgeHandler.fail = True
    with pytest.raises(JudgeError, match="judge HTTP 503"):
        asyncio.run(client.grade(_task(), "Canberra"))
    assert len(_JudgeHandler.calls) == 1


def test_judge_prompt_includes_rubric_reference_and_response(judge_server):
    ep = EndpointConfig(name="Judge", base_url=judge_server)
    client = JudgeClient(ep, "judge-model")
    asyncio.run(client.grade(_task(), "Canberra is the capital."))
    messages = _JudgeHandler.calls[0]["messages"]
    assert messages[0]["role"] == "system"
    assert "JSON" in messages[0]["content"]
    user = messages[1]["content"]
    assert "Must name Canberra." in user
    assert "REFERENCE ANSWER" in user
    assert "Canberra is the capital." in user
    assert _JudgeHandler.calls[0]["temperature"] == 0.0


def test_judge_client_sends_auth_and_extra_headers(judge_server):
    ep = EndpointConfig(
        name="Judge", base_url=judge_server, api_key="secret",
        extra_headers='{"X-Custom": "value"}',
    )
    client = JudgeClient(ep, "judge-model")
    asyncio.run(client.grade(_task(), "Canberra"))
    # The fake handler does not expose headers, so assert via a direct helper.
    from app.judge import judge_headers
    headers = judge_headers(ep)
    assert headers["Authorization"] == "Bearer secret"
    assert headers["X-Custom"] == "value"
