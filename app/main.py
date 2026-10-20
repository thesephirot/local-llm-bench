from __future__ import annotations

import asyncio
import json
import os
import time
import datetime
import logging
from types import SimpleNamespace
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

from .models import EndpointConfig, PromptPreset, ChainConfig, BenchmarkResult, ChainRunRequest, ChainStepResult, ChainRunResult, ErrorCategory
from . import database as db
from . import code_runner
from . import graders
from . import judge

_db_sync = db._db_sync  # re-export for use in SSE generator
db.init_db()

# Benchmark request timeouts. Model loading (e.g. llama-swap swapping in a
# large model) can take several minutes before the first byte arrives, so
# the read timeout must cover load + prompt eval + generation. Override
# with LLM_BENCH_TIMEOUT_S if needed.
_READ_TIMEOUT_S = float(os.environ.get("LLM_BENCH_TIMEOUT_S", "900"))
BENCH_TIMEOUT = httpx.Timeout(connect=10.0, read=_READ_TIMEOUT_S, write=30.0, pool=10.0)

# Judge calls grade an already-finished response with a small completion
# budget, but a cold local judge model may still need to load first, so the
# read window is generous yet bounded well under the benchmark timeout.
# Judge calls get a generous read timeout: a cold local judge model may need
# to load first (llama-swap swap), and reasoning models can think for a while
# before the first token.
_JUDGE_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)

app = FastAPI(title="LLM Benchmark Dashboard")

# Serve static frontend
app.mount("/static", StaticFiles(directory="static"), name="static")

# ── Request/Response schemas ────────────────────────────────

class EndpointCreate(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    extra_headers: str = "{}"


class EndpointUpdate(BaseModel):
    id: str
    name: str
    base_url: str
    api_key: str = ""
    extra_headers: str = "{}"


class BenchmarkRun(BaseModel):
    endpoint_id: str
    model: str
    preset: str
    max_tokens: int = Field(default=2048, ge=1, le=131072)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)


class ModelItem(BaseModel):
    id: str
    name: str


class PresetCreate(BaseModel):
    key: str
    name: str
    prompt: str = ""
    description: str = ""
    steps: list[str] = []
    grader: str = ""
    expected_answer: str = ""
    rubric: str = ""
    test_cases: list[dict] = []


class PresetUpdate(BaseModel):
    id: str
    key: str
    name: str
    prompt: str = ""
    description: str = ""
    steps: list[str] = []
    grader: str = ""
    expected_answer: str = ""
    rubric: str = ""
    test_cases: list[dict] = []


class ChainConfigCreate(BaseModel):
    name: str
    endpoint_id: str
    models: list[str] = []
    preset_key: str = ""
    max_tokens: int = 2048
    temperature: float = 0.7
    notes: str = ""


class ChainConfigUpdate(BaseModel):
    id: str
    name: str
    endpoint_id: str
    models: list[str] = []
    preset_key: str = ""
    max_tokens: int = 2048
    temperature: float = 0.7
    notes: str = ""


class ComparisonRequest(BaseModel):
    result_ids: list[str]


class JudgeConfig(BaseModel):
    endpoint_id: str = ""
    model: str = ""


class RegradeRequest(BaseModel):
    """Filters for POST /api/regrade (batch re-grading of stored results)."""
    preset: str | None = None
    model: str | None = None
    only_ungraded: bool = False
    limit: int = Field(default=500, ge=1, le=5000)


# ── Shared Chain Execution ────────────────────────────────

def _step_to_dict(step: ChainStepResult) -> dict:
    """Serialize a chain step for API responses and SSE events."""
    data = {
        "step_index": step.step_index,
        "config_id": step.config_id,
        "config_name": step.config_name,
        "model": step.model,
        "success": step.success,
        "error": step.error,
        "error_category": step.error_category or None,
        "status_code": step.status_code,
        "benchmark_result": None,
    }
    if step.success and step.benchmark_result:
        br = step.benchmark_result
        data["benchmark_result"] = {
            "id": br.id,
            "tokens_per_second": br.tokens_per_second,
            "total_time_ms": br.total_time_ms,
            "completion_tokens": br.completion_tokens,
            "prompt_tokens": br.prompt_tokens,
            "quality_score": br.quality_score,
            "grader_type": br.grader_type,
        }
    return data


async def _execute_chain(config_ids: list[str]):
    """Shared chain execution core.

    Async generator yielding ("start", dict), ("step", ChainStepResult),
    and ("complete", dict) events. Used by both the SSE streaming endpoint
    and the synchronous endpoint so the execution logic lives in one place.
    """

    # Resolve configs and build ordered list of steps. Each config expands
    # to one step per model (in the config's model order), all sharing the
    # config's settings.
    steps: list[ChainStepResult] = []
    for cfg_id in config_ids:
        cfg = await _db_sync(db.get_chain_config, cfg_id)
        if not cfg:
            steps.append(ChainStepResult(step_index=len(steps), config_id=cfg_id,
                                         error=f"Config {cfg_id} not found", success=False,
                                         error_category=ErrorCategory.OTHER.value))
            continue
        if not cfg.models:
            steps.append(ChainStepResult(step_index=len(steps), config_id=cfg.id,
                                         config_name=cfg.name,
                                         error=f"Config '{cfg.name}' has no models", success=False,
                                         error_category=ErrorCategory.OTHER.value))
            continue
        for model in cfg.models:
            steps.append(ChainStepResult(step_index=len(steps), config_id=cfg.id,
                                         config_name=cfg.name, model=model))

    # Create and persist the chain run record
    chain_result = ChainRunResult(
        config_ids=config_ids,
        step_results=[],
        total_steps=len(steps),
        started_at=datetime.datetime.now().isoformat(),
    )
    await _db_sync(db.save_chain_run, chain_result)

    yield ("start", {"chain_id": chain_result.id, "started_at": chain_result.started_at,
                     "total_steps": len(steps)})
    _ACTIVE_CHAINS[chain_result.id] = {
        "chain_id": chain_result.id,
        "total_steps": len(steps),
        "started_at": chain_result.started_at,
        "current_step_index": None,
        "current_model": "",
        "steps_done": 0,
    }
    cancel_event = asyncio.Event()
    _CANCEL_EVENTS[chain_result.id] = cancel_event

    # Resolve presets once
    presets = await _db_sync(db.presets_as_dict)

    completed = 0
    failed = 0
    cancelled = False

    try:
      for step in steps:
        if cancel_event.is_set():
            cancelled = True
            break
        _ACTIVE_CHAINS[chain_result.id].update(
            current_step_index=step.step_index, current_model=step.model)
        await _db_sync(db.update_chain_progress, chain_result.id,
                       step.step_index, step.model, completed + failed)
        # Announce the step before it runs so clients can show live progress
        # even during multi-minute model loads.
        yield ("step_start", {"step_index": step.step_index, "config_id": step.config_id,
                              "config_name": step.config_name, "model": step.model,
                              "total_steps": len(steps)})
        cfg = await _db_sync(db.get_chain_config, step.config_id)
        if not cfg or not cfg.endpoint_id:
            step.error = step.error or f"Config {step.config_id} not found"
            step.success = False
            step.error_category = ErrorCategory.OTHER.value
        else:
            ep = await _db_sync(db.get_endpoint, cfg.endpoint_id)
            if not ep:
                step.error = "Endpoint not found"
                step.success = False
                step.error_category = ErrorCategory.OTHER.value
            else:
                preset_name = cfg.preset_key or "simple"
                preset = presets.get(preset_name, {})
                # Run the benchmark as a task raced against the cancel event:
                # a cancel request aborts the in-flight HTTP request
                # immediately instead of waiting for it to finish or time out.
                bench_task = asyncio.create_task(_run_single_benchmark(
                    endpoint=ep,
                    model=step.model,
                    preset_name=preset.get("name", preset_name),
                    preset_steps=preset.get("steps") or [preset.get("prompt", "Hello, how are you today?")],
                    max_tokens=cfg.max_tokens,
                    temperature=cfg.temperature,
                    preset_grading=_grading_from_preset(preset),
                ))
                cancel_task = asyncio.create_task(cancel_event.wait())
                done, _ = await asyncio.wait({bench_task, cancel_task},
                                             return_when=asyncio.FIRST_COMPLETED)
                if cancel_task in done and not bench_task.done():
                    # Immediate cancel: abort the in-flight request. The
                    # partial benchmark result is discarded; the chain step
                    # is still persisted below as cancelled.
                    bench_task.cancel()
                    try:
                        await bench_task
                    except asyncio.CancelledError:
                        pass
                    step.error = "Cancelled by user"
                    step.error_category = ErrorCategory.CANCELLED.value
                    step.success = False
                    cancelled = True
                else:
                    cancel_task.cancel()
                    try:
                        br = await bench_task
                        # _run_single_benchmark returns a discriminated result:
                        # failures (HTTP/timeout/network) come back with success=False.
                        step.benchmark_result = br
                        step.success = br.success
                        if not br.success:
                            step.error = br.error
                            step.error_category = br.error_category or ErrorCategory.OTHER.value
                            step.status_code = br.status_code
                    except httpx.TimeoutException as e:
                        step.error = str(e)
                        step.error_category = ErrorCategory.TIMEOUT.value
                        step.success = False
                    except (httpx.ConnectError, httpx.NetworkError) as e:
                        step.error = str(e)
                        step.error_category = ErrorCategory.NETWORK.value
                        step.success = False
                    except httpx.HTTPStatusError as e:
                        step.error = f"HTTP {e.response.status_code}: {e.response.text}"
                        step.error_category = ErrorCategory.HTTP_ERROR.value
                        step.status_code = e.response.status_code
                        step.success = False
                    except Exception as e:
                        step.error = str(e)
                        step.error_category = ErrorCategory.OTHER.value
                        step.success = False

        if step.success:
            completed += 1
        else:
            failed += 1
        await _db_sync(db.save_chain_step, step, chain_result.id)
        _ACTIVE_CHAINS[chain_result.id]["steps_done"] = completed + failed
        await _db_sync(db.update_chain_progress, chain_result.id,
                       step.step_index, step.model, completed + failed)
        yield ("step", step)

      chain_result.finished_at = datetime.datetime.now().isoformat()
      chain_result.completed_steps = completed
      chain_result.failed_steps = failed
      await _db_sync(db.save_chain_run, chain_result)

      yield ("complete", {"completed_steps": completed, "failed_steps": failed,
                          "cancelled": cancelled,
                          "finished_at": chain_result.finished_at})
    finally:
        _ACTIVE_CHAINS.pop(chain_result.id, None)
        _CANCEL_EVENTS.pop(chain_result.id, None)


# Background chain executions, kept referenced so the event loop doesn't
# garbage-collect them mid-run. A client disconnect must never abort a chain.
_BACKGROUND_TASKS: set[asyncio.Task] = set()

# Live progress of in-flight chains, keyed by chain id. Updated by
# _execute_chain; entries are removed when a chain finishes (or fails).
_ACTIVE_CHAINS: dict[str, dict] = {}

# Per-chain cancellation events, keyed by chain id. Setting the event
# aborts the step currently in flight immediately (its HTTP request is
# cancelled) and skips all remaining steps.
_CANCEL_EVENTS: dict[str, asyncio.Event] = {}

# Unfinished chains whose last heartbeat is older than this are reported
# as "interrupted" rather than "running" by /api/chain-status. Must
# exceed the longest plausible silent period (model load before first
# heartbeat of the next step).
_STALE_AFTER_S = 300.0


async def _stream_chain_execution(config_ids: list[str]):
    """Format chain execution events as SSE frames.

    Execution runs in a background task: if the HTTP client disconnects
    (page reload, idle proxy kill during a long model load), only the
    relay stops — the chain itself runs to completion and persists every
    step. Keepalive comment frames keep the connection warm while the
    stream would otherwise be silent for minutes.
    """
    queue: asyncio.Queue = asyncio.Queue()

    async def produce():
        try:
            async for kind, payload in _execute_chain(config_ids):
                await queue.put((kind, payload))
        except Exception as e:
            logger.exception("Chain execution failed")
            await queue.put(("error", {"message": str(e)}))
        finally:
            await queue.put(None)  # sentinel: no more events

    task = asyncio.create_task(produce())
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    while True:
        try:
            item = await asyncio.wait_for(queue.get(), timeout=15)
        except asyncio.TimeoutError:
            yield ": ping\n\n"  # SSE comment keepalive
            continue
        if item is None:
            break
        kind, payload = item
        data = _step_to_dict(payload) if kind == "step" else payload
        yield f"event: {kind}\ndata: {json.dumps(data)}\n\n"


# ── Shared Benchmark Logic ─────────────────────────────────

def _normalize_base_url(url: str) -> str:
    """Strip trailing slashes and a trailing /v1 from an endpoint base URL.

    Users commonly paste the full API root (e.g. http://host:8888/v1), but the
    app appends /v1/... paths itself; a stored /v1 would produce
    /v1/v1/models and 404 on llama-swap and similar servers."""
    url = (url or "").strip().rstrip("/")
    if url.endswith("/v1"):
        url = url[: -len("/v1")]
    return url


def _api_url(base_url: str, path: str) -> str:
    """Build an OpenAI-style API URL: <normalized base>/v1/<path>."""
    return f"{_normalize_base_url(base_url)}/v1/{path}"

def _endpoint_headers(ep: EndpointConfig) -> dict:
    """Headers for an endpoint API call: JSON content type, an Authorization
    bearer when the endpoint has an API key, plus any stored extra headers.

    Local servers (llama.cpp/llama-swap) often have no key; sending
    "Bearer " with an empty token is an illegal HTTP header value."""
    headers = {"Content-Type": "application/json"}
    if ep.api_key:
        headers["Authorization"] = f"Bearer {ep.api_key}"
    try:
        extra = json.loads(ep.extra_headers)
        headers.update(extra)
    except json.JSONDecodeError:
        pass
    return headers

def _grading_from_preset(preset: dict) -> dict:
    """Extract grading config from a preset dict (presets_as_dict entry).

    Uses .get with ''/[] defaults so presets stored before the grading columns
    existed still benchmark cleanly (they simply stay ungraded).
    """
    return {
        "grader": preset.get("grader") or "",
        "expected_answer": preset.get("expected_answer") or "",
        "rubric": preset.get("rubric") or "",
        "test_cases": preset.get("test_cases") or [],
    }


def _grade_deterministic(response: str, grading: dict) -> dict | None:
    """Score *response* with a deterministic grader (sync; run via _db_sync).

    With the 'code' grader and preset test_cases, composes the grader's
    syntax-parse gate with sandboxed test execution: unparseable code keeps
    its 0 score, otherwise the score is the test pass rate; per-test results
    ride along as detail["tests"]. Code without test cases and all other
    graders behave exactly like graders.grade_response.
    """
    g = graders.grade_response(
        response,
        grader=grading.get("grader") or "",
        expected_answer=grading.get("expected_answer") or "",
        rubric=grading.get("rubric") or "",
    )
    if g is None:
        return None
    if (grading.get("grader") or "").strip().lower() == "code" and grading.get("test_cases"):
        # Code-test execution must never fail the benchmark run itself.
        try:
            code = code_runner.extract_code(response)
            if code is None:
                g["score"] = 0.0
                g["detail"]["tests"] = {
                    "ran": False, "pass_rate": 0.0, "results": [],
                    "error": "no code found in response",
                }
            else:
                tests = code_runner.run_test_cases(code, grading["test_cases"])
                if tests["ran"]:
                    # Syntax errors already gate the score to 0; otherwise
                    # the pass rate is the score.
                    g["score"] = g["score"] if g["score"] == 0 else tests["pass_rate"]
                g["detail"]["tests"] = tests
        except Exception:
            logger.exception("Code-test execution failed; keeping parse score")
    return g


async def _judge_grade(result: BenchmarkResult, grading: dict) -> dict | None:
    """Grade a completed result with the configured LLM judge.

    Builds a USER:/ASSISTANT: transcript from the result's steps (or its
    single prompt/response), asks the judge model for a strict-JSON verdict,
    and returns {"score", "detail"} on success. Returns None when no judge
    is configured, the judge endpoint is missing, or anything goes wrong —
    a judge failure must never fail the benchmark run itself. *result* only
    needs .steps/.prompt/.response, so the retro-grade path can pass an
    equivalent attribute namespace instead of a full BenchmarkResult.
    """
    try:
        cfg = await _db_sync(db.get_judge_config)
        if not cfg:
            return None
        ep = await _db_sync(db.get_endpoint, cfg["endpoint_id"])
        if not ep:
            logger.warning("Judge endpoint %r not found; skipping judge grading",
                           cfg["endpoint_id"])
            return None
        if result.steps:
            transcript = "\n\n".join(
                f"USER: {s.get('prompt', '')}\n\nASSISTANT: {s.get('response', '')}"
                for s in result.steps
            )
        else:
            transcript = f"USER: {result.prompt}\n\nASSISTANT: {result.response}"
        prompt_text = judge.build_judge_prompt(transcript, grading.get("rubric") or "")
        payload = {
            "model": cfg["model"],
            "messages": [{"role": "user", "content": prompt_text}],
            "temperature": 0,
            # Generous headroom: thinking models spend tokens reasoning before
            # emitting the JSON verdict; a small cap yields empty content.
            "max_tokens": 2048,
            "stream": False,
        }
        async with httpx.AsyncClient(timeout=_JUDGE_TIMEOUT) as client:
            resp = await client.post(_api_url(ep.base_url, "chat/completions"),
                                     json=payload, headers=_endpoint_headers(ep))
        resp.raise_for_status()
        msg = (resp.json().get("choices") or [{}])[0].get("message") or {}
        content = msg.get("content") or ""
        if not content.strip():
            # Thinking models may put the whole reply into reasoning_content.
            content = msg.get("reasoning_content") or ""
        verdict = judge.parse_verdict(content)
        if verdict is None:
            logger.warning("Judge returned an unparseable verdict (first 300 chars): %r",
                           content[:300])
            return None
        return {
            "score": verdict["overall"],
            "detail": {
                "dimensions": verdict["dimensions"],
                "rationale": verdict["rationale"],
                "judge_model": cfg["model"],
                "judge_endpoint": ep.name,
            },
        }
    except Exception:
        logger.warning("Judge grading failed; result stays ungraded", exc_info=True)
        return None


async def _run_single_benchmark(
    endpoint: EndpointConfig,
    model: str,
    preset_name: str,
    preset_steps: list[str] | None = None,
    preset_prompt: str | None = None,
    max_tokens: int = 2048,
    temperature: float = 0.7,
    preset_grading: dict | None = None,
) -> BenchmarkResult:
    """Run a streaming benchmark (one or more prompt steps) and return the result.

    Steps are executed sequentially as a multi-turn conversation: each step's
    prompt and response are threaded through the messages array. Aggregate
    metrics are stored on the top-level result; per-step detail is in result.steps.

    This is the shared core logic used by both /api/run and /api/run-chain.
    """
    # Backward compat: accept preset_prompt as single-step alias
    if preset_steps is None:
        preset_steps = [preset_prompt] if preset_prompt else [""]

    headers = _endpoint_headers(endpoint)

    result = BenchmarkResult(
        endpoint_id=endpoint.id,
        endpoint_name=endpoint.name,
        model=model,
        preset_name=preset_name,
        prompt=preset_steps[0],
    )

    async def _fail(error: str, category: ErrorCategory, status_code: int | None = None,
                    start: float | None = None) -> BenchmarkResult:
        """Persist and return a failed result so failures are visible in history."""
        result.success = False
        result.error = error
        result.error_category = category.value
        result.status_code = status_code
        if start is not None:
            result.total_time_ms = (time.monotonic() - start) * 1000
        result.created_at = datetime.datetime.now().isoformat()
        await _db_sync(db.save_result, result)
        return result

    start = time.monotonic()
    messages: list[dict] = []
    step_results: list[dict] = []
    first_token_time: float | None = None
    total_completion_tokens = 0
    total_prompt_tokens = 0
    any_usage_seen = False
    any_estimated = False

    async def _stream_one_step(client, messages_list) -> tuple:
        """Stream one step and return (response_text, prompt_tokens, completion_tokens,
        first_token_ms, usage_seen, step_time_ms)."""
        payload = {
            "model": model,
            "messages": messages_list,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        step_start = time.monotonic()
        step_first_token = None
        full_response = []
        reasoning_response = []
        usage_seen = False
        step_prompt_tokens = 0
        step_completion_tokens = 0
        done = False
        sse_buffer = ""
        async with client.stream("POST", _api_url(endpoint.base_url, "chat/completions"),
                                 json=payload, headers=headers) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                resp.raise_for_status()
            async for chunk_bytes in resp.aiter_bytes():
                if done:
                    break
                sse_buffer += chunk_bytes.decode("utf-8", errors="replace")
                lines = sse_buffer.split("\n")
                sse_buffer = lines.pop()
                for line in lines:
                    line = line.strip()
                    if not line.startswith("data: "):
                        continue
                    json_str = line[6:]
                    if json_str == "[DONE]":
                        done = True
                        break
                    try:
                        chunk = json.loads(json_str)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices") or []
                    delta = choices[0].get("delta", {}) if choices else {}
                    content = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or ""
                    if content or reasoning:
                        if step_first_token is None:
                            step_first_token = (time.monotonic() - step_start) * 1000
                        if content:
                            full_response.append(content)
                        if reasoning:
                            reasoning_response.append(reasoning)
                    usage = chunk.get("usage")
                    if usage:
                        usage_seen = True
                        step_prompt_tokens = usage.get("prompt_tokens", 0)
                        step_completion_tokens = usage.get("completion_tokens", 0)
        response_text = "".join(full_response) or "".join(reasoning_response)
        step_time_ms = (time.monotonic() - step_start) * 1000
        return response_text, step_prompt_tokens, step_completion_tokens, step_first_token, usage_seen, step_time_ms

    try:
        async with httpx.AsyncClient(timeout=BENCH_TIMEOUT) as client:
            for step_idx, step_prompt in enumerate(preset_steps):
                messages.append({"role": "user", "content": step_prompt})
                step_start_offset = (time.monotonic() - start) * 1000
                try:
                    resp_text, s_pt, s_ct, s_ttft, s_usage, s_time = await _stream_one_step(client, messages)
                except httpx.HTTPStatusError as e:
                    result.steps = step_results  # attach completed steps before persisting
                    return await _fail(f"HTTP {e.response.status_code}: {e.response.text} (step {step_idx+1})",
                                       ErrorCategory.HTTP_ERROR, e.response.status_code, start)
                except httpx.TimeoutException as e:
                    result.steps = step_results
                    return await _fail(str(e), ErrorCategory.TIMEOUT, start=start)
                except (httpx.ConnectError, httpx.NetworkError) as e:
                    result.steps = step_results
                    return await _fail(str(e), ErrorCategory.NETWORK, start=start)

                messages.append({"role": "assistant", "content": resp_text})
                step_results.append({
                    "prompt": step_prompt,
                    "response": resp_text,
                    "prompt_tokens": s_pt,
                    "completion_tokens": s_ct,
                    "total_time_ms": s_time,
                })
                if s_ttft is not None and first_token_time is None:
                    first_token_time = step_start_offset + s_ttft
                total_completion_tokens += s_ct
                if s_usage:
                    total_prompt_tokens = s_pt  # last step's usage reflects full context
                    any_usage_seen = True
                else:
                    total_prompt_tokens += max(1, len(step_prompt) // 4)
                    any_estimated = True

    except httpx.HTTPStatusError as e:
        return await _fail(f"HTTP {e.response.status_code}: {e.response.text}",
                           ErrorCategory.HTTP_ERROR, e.response.status_code, start)
    except httpx.TimeoutException as e:
        return await _fail(str(e), ErrorCategory.TIMEOUT, start=start)
    except (httpx.ConnectError, httpx.NetworkError) as e:
        return await _fail(str(e), ErrorCategory.NETWORK, start=start)

    result.steps = step_results
    result.response = step_results[-1]["response"] if step_results else ""
    result.output_length = len(result.response)
    result.total_time_ms = (time.monotonic() - start) * 1000
    result.time_to_first_token_ms = first_token_time or 0
    result.completion_tokens = total_completion_tokens
    result.prompt_tokens = total_prompt_tokens

    # Fallback token estimation when the API doesn't return usage.
    if not any_usage_seen:
        result.tokens_estimated = True
        if result.completion_tokens == 0:
            result.completion_tokens = max(1, len(result.response) // 4)
        if result.prompt_tokens == 0:
            result.prompt_tokens = max(1, len(preset_steps[0]) // 4)
        any_estimated = True
    result.tokens_estimated = any_estimated
    result.total_tokens = result.prompt_tokens + result.completion_tokens

    generation_ms = result.total_time_ms - (result.time_to_first_token_ms or 0)
    if generation_ms > 0:
        result.tokens_per_second = result.completion_tokens / (generation_ms / 1000)
    elif result.total_time_ms > 0:
        result.tokens_per_second = result.completion_tokens / (result.total_time_ms / 1000)
    result.created_at = datetime.datetime.now().isoformat()

    # Quality-grade the final response when the preset defines a grader.
    # Grading must never fail the benchmark run itself, so guard defensively
    # even though grade_response() already swallows grader exceptions.
    grading = preset_grading or {}
    grader_name = (grading.get("grader") or "").strip().lower()
    if grader_name not in ("", "none"):
        if grader_name == "judge":
            g = await _judge_grade(result, grading)
        else:
            try:
                g = await _db_sync(_grade_deterministic, result.response, grading)
            except Exception:
                logger.exception("Quality grading failed for result %s", result.id)
                g = None
        if g is not None:
            result.quality_score = g["score"]
            # The judge verdict carries no "grader" key; use the config name.
            result.grader_type = grader_name if grader_name == "judge" else g["grader"]
            result.quality_detail = g["detail"]
            result.quality_max = 1.0
            if grader_name == "judge":
                result.judge_model = g["detail"]["judge_model"]

    await _db_sync(db.save_result, result)
    return result


# ── API Routes ──────────────────────────────────────────────

@app.get("/favicon.ico")
async def favicon():
    from fastapi.responses import Response
    return Response(status_code=204)


@app.get("/")
async def index():
    return FileResponse("static/index.html")


# ── Presets ─────────────────────────────────────────────────

@app.get("/api/presets")
async def get_presets():
    return db.presets_as_dict()


@app.post("/api/presets")
async def create_preset(data: PresetCreate):
    steps = [s.strip() for s in data.steps if s.strip()]
    if not steps and data.prompt.strip():
        steps = [data.prompt.strip()]
    if not steps:
        raise HTTPException(400, "Preset must have at least one prompt step")
    prompt = steps[0]
    p = PromptPreset(key=data.key, name=data.name, prompt=prompt, description=data.description, steps=steps,
                     grader=data.grader, expected_answer=data.expected_answer, rubric=data.rubric,
                     test_cases=data.test_cases)
    return db.save_preset(p)


@app.put("/api/presets/{preset_id}")
async def update_preset(preset_id: str, data: PresetUpdate):
    steps = [s.strip() for s in data.steps if s.strip()]
    if not steps and data.prompt.strip():
        steps = [data.prompt.strip()]
    if not steps:
        raise HTTPException(400, "Preset must have at least one prompt step")
    prompt = steps[0]
    p = PromptPreset(id=data.id, key=data.key, name=data.name, prompt=prompt, description=data.description, steps=steps,
                     grader=data.grader, expected_answer=data.expected_answer, rubric=data.rubric,
                     test_cases=data.test_cases)
    return db.save_preset(p)


@app.delete("/api/presets/{preset_id}")
async def delete_preset(preset_id: str):
    db.delete_preset(preset_id)
    return {"ok": True}


# ── Endpoints ───────────────────────────────────────────────

@app.get("/api/endpoints")
async def get_endpoints():
    return db.list_endpoints()


@app.post("/api/endpoints")
async def create_endpoint(data: EndpointCreate):
    ep = EndpointConfig(name=data.name, base_url=_normalize_base_url(data.base_url),
                        api_key=data.api_key, extra_headers=data.extra_headers)
    return db.save_endpoint(ep)


@app.put("/api/endpoints/{ep_id}")
async def update_endpoint(ep_id: str, data: EndpointUpdate):
    ep = EndpointConfig(id=data.id, name=data.name, base_url=_normalize_base_url(data.base_url),
                        api_key=data.api_key, extra_headers=data.extra_headers)
    return db.save_endpoint(ep)


@app.delete("/api/endpoints/{ep_id}")
async def delete_endpoint(ep_id: str):
    db.delete_endpoint(ep_id)
    return {"ok": True}


@app.get("/api/models")
async def get_models(endpoint_id: str):
    ep = db.get_endpoint(endpoint_id)
    if not ep:
        raise HTTPException(404, "Endpoint not found")

    headers = _endpoint_headers(ep)

    async with httpx.AsyncClient(timeout=15) as client:
        try:
            r = await client.get(_api_url(ep.base_url, "models"), headers=headers)
            r.raise_for_status()
            data = r.json()
            models = data.get("data", [])
            return [ModelItem(id=m.get("id", ""), name=m.get("id", "")) for m in models]
        except httpx.HTTPStatusError as e:
            raise HTTPException(e.response.status_code, f"API error: {e.response.text}")
        except Exception as e:
            raise HTTPException(502, f"Failed to reach endpoint: {e}")


# ── Chain Configs ───────────────────────────────────────────

@app.get("/api/chain-configs")
async def get_chain_configs():
    return db.list_chain_configs()


@app.post("/api/chain-configs")
async def create_chain_config(data: ChainConfigCreate):
    ep = db.get_endpoint(data.endpoint_id)
    if not ep:
        raise HTTPException(404, "Endpoint not found")
    if not data.models:
        raise HTTPException(400, "Config must contain at least one model")
    presets = db.presets_as_dict()
    preset = presets.get(data.preset_key, {})
    cfg = ChainConfig(
        name=data.name,
        endpoint_id=data.endpoint_id,
        endpoint_name=ep.name,
        models=data.models,
        preset_key=data.preset_key,
        preset_name=preset.get("name", data.preset_key),
        max_tokens=data.max_tokens,
        temperature=data.temperature,
        notes=data.notes,
        created_at=datetime.datetime.now().isoformat(),
    )
    return db.save_chain_config(cfg)


@app.put("/api/chain-configs/{cfg_id}")
async def update_chain_config(cfg_id: str, data: ChainConfigUpdate):
    ep = db.get_endpoint(data.endpoint_id)
    if not data.models:
        raise HTTPException(400, "Config must contain at least one model")
    presets = db.presets_as_dict()
    preset = presets.get(data.preset_key, {})
    cfg = ChainConfig(
        id=data.id,
        name=data.name,
        endpoint_id=data.endpoint_id,
        endpoint_name=ep.name if ep else "",
        models=data.models,
        preset_key=data.preset_key,
        preset_name=preset.get("name", data.preset_key),
        max_tokens=data.max_tokens,
        temperature=data.temperature,
        notes=data.notes,
        created_at=datetime.datetime.now().isoformat(),
    )
    return db.save_chain_config(cfg)


@app.delete("/api/chain-configs/{cfg_id}")
async def delete_chain_config(cfg_id: str):
    db.delete_chain_config(cfg_id)
    return {"ok": True}


# ── Benchmark Run ───────────────────────────────────────────

@app.post("/api/run")
async def run_benchmark(data: BenchmarkRun):
    ep = db.get_endpoint(data.endpoint_id)
    if not ep:
        raise HTTPException(404, "Endpoint not found")

    presets = db.presets_as_dict()
    preset = presets.get(data.preset)
    if not preset:
        raise HTTPException(400, f"Unknown preset: {data.preset}")

    result = await _run_single_benchmark(
        endpoint=ep,
        model=data.model,
        preset_name=preset["name"],
        preset_steps=preset.get("steps") or [preset["prompt"]],
        max_tokens=data.max_tokens,
        temperature=data.temperature,
        preset_grading=_grading_from_preset(preset),
    )
    return result


# ── Results ─────────────────────────────────────────────────

@app.get("/api/results")
async def get_results(
    limit: int = 200,
    model: str | None = None,
    preset: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
):
    return db.list_results_filter(limit, model, preset, from_date, to_date)


@app.get("/api/history")
async def get_history(
    limit: int = 200,
    model: str | None = None,
    preset: str | None = None,
    endpoint: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
):
    return db.list_results_history(limit, model, preset, endpoint, from_date, to_date)


@app.get("/api/results/{result_id}")
async def get_result(result_id: str):
    result = db.get_result(result_id)
    if not result:
        raise HTTPException(404, "Result not found")
    return result


@app.delete("/api/results/{result_id}")
async def delete_result(result_id: str):
    db.delete_result(result_id)
    return {"ok": True}


@app.delete("/api/results")
async def delete_all_results():
    db.delete_all_results()
    return {"ok": True}


# ── Quality Grading ─────────────────────────────────────────

@app.post("/api/grade/{result_id}")
async def grade_result(result_id: str):
    """Re-grade a stored result against its preset's grader configuration.

    The preset is matched by display name; the grader runs on the stored
    response and score + detail are persisted on the result.
    """
    r = db.get_result(result_id)
    if not r:
        raise HTTPException(404, "Result not found")
    matches = [p for p in db.list_presets() if p.name == r.get("preset_name", "")]
    if not matches:
        raise HTTPException(404, "No preset matches this result")
    preset = matches[0]
    if (preset.grader or "").strip().lower() in ("", "none"):
        raise HTTPException(400, "Preset has no grader configured")
    if (preset.grader or "").strip().lower() == "judge":
        # LLM-as-judge: grade against the stored steps/response. A missing or
        # unreachable judge surfaces as 502 so the UI can show a real error
        # (inline benchmark runs just stay ungraded instead).
        result_like = SimpleNamespace(
            steps=r.get("steps") or [],
            prompt=r.get("prompt", ""),
            response=r.get("response", ""),
        )
        g = await _judge_grade(result_like, {"rubric": preset.rubric, "grader": "judge"})
        if g is None:
            raise HTTPException(502, "Judge grading failed (is a judge model configured and reachable?)")
        db.update_result_quality(result_id, g["score"], g["detail"], "judge",
                                 judge_model=g["detail"].get("judge_model", ""))
        return db.get_result(result_id)
    grading = {
        "grader": preset.grader,
        "expected_answer": preset.expected_answer,
        "rubric": preset.rubric,
        "test_cases": preset.test_cases or [],
    }
    g = await _db_sync(_grade_deterministic, r.get("response", ""), grading)
    if g is None:
        raise HTTPException(400, "Unknown grader")
    db.update_result_quality(result_id, g["score"], g["detail"], g["grader"])
    return db.get_result(result_id)


@app.post("/api/regrade")
async def regrade_results(data: RegradeRequest):
    """Batch re-grade stored results against their presets' current grader config.

    Only successful results with a matching grader-configured preset are
    graded; everything else is counted as skipped. Judge presets re-run the
    judge per result; deterministic presets grade via the thread pool. A
    grading that returns None (unknown grader, judge not configured/failed)
    counts as failed and is reported in `errors` (capped at 20).
    """
    results = await _db_sync(db.list_results_filter, data.limit, data.model,
                             data.preset, None, None)
    presets_by_name = {p.name: p for p in db.list_presets()}
    total = updated = skipped = failed = 0
    errors = []
    for r in results:
        total += 1
        if not r.success:
            skipped += 1
            continue
        if data.only_ungraded and r.quality_score is not None:
            skipped += 1
            continue
        preset = presets_by_name.get(r.preset_name)
        if preset is None or (preset.grader or "").strip() in ("", "none"):
            skipped += 1
            continue
        grading = {
            "grader": preset.grader,
            "expected_answer": preset.expected_answer,
            "rubric": preset.rubric,
            "test_cases": preset.test_cases or [],
        }
        if (preset.grader or "").strip().lower() == "judge":
            g = await _judge_grade(r, grading)
            grader_out = "judge"
            judge_model = (g or {}).get("detail", {}).get("judge_model", "") if g else ""
        else:
            g = await _db_sync(_grade_deterministic, r.response, grading)
            grader_out = (g or {}).get("grader", "")
            judge_model = ""
        if g is None:
            failed += 1
            if len(errors) < 20:
                errors.append({"result_id": r.id, "preset": r.preset_name,
                               "error": "grading returned None"})
            continue
        db.update_result_quality(r.id, g["score"], g["detail"], grader_out,
                                 judge_model=judge_model)
        updated += 1
    return {"total": total, "updated": updated, "skipped": skipped,
            "failed": failed, "errors": errors}


# ── Judge Configuration ───────────────────────────────────────

@app.get("/api/judge")
async def get_judge():
    cfg = db.get_judge_config()
    if not cfg:
        return {"endpoint_id": "", "model": "", "endpoint_name": ""}
    ep = db.get_endpoint(cfg["endpoint_id"])
    return {
        "endpoint_id": cfg["endpoint_id"],
        "model": cfg["model"],
        "endpoint_name": ep.name if ep else "",
    }


@app.post("/api/judge")
async def set_judge(data: JudgeConfig):
    if not data.endpoint_id or not data.model:
        db.clear_judge_config()
        return {"ok": True, "configured": False}
    ep = db.get_endpoint(data.endpoint_id)
    if not ep:
        raise HTTPException(404, "Endpoint not found")
    db.save_judge_config(data.endpoint_id, data.model)
    return {"ok": True, "configured": True, "endpoint_name": ep.name, "model": data.model}


@app.post("/api/test-judge")
async def test_judge():
    """Diagnostic probe: send a tiny grading request to the configured judge
    and return the raw reply so verdict problems are visible in the UI
    instead of silently leaving results ungraded."""
    cfg = db.get_judge_config()
    if not cfg:
        raise HTTPException(400, "No judge configured")
    ep = db.get_endpoint(cfg["endpoint_id"])
    if not ep:
        raise HTTPException(404, "Judge endpoint not found")
    base = {"model": cfg["model"], "endpoint": ep.name}
    prompt_text = judge.build_judge_prompt(
        "USER: What is 2 + 2?\n\nASSISTANT: 2 + 2 = 4.",
        "Test rubric: score correctness on a 1-10 scale.",
    )
    try:
        payload = {
            "model": cfg["model"],
            "messages": [{"role": "user", "content": prompt_text}],
            "temperature": 0,
            "max_tokens": 2048,
            "stream": False,
        }
        async with httpx.AsyncClient(timeout=_JUDGE_TIMEOUT) as client:
            resp = await client.post(_api_url(ep.base_url, "chat/completions"),
                                     json=payload, headers=_endpoint_headers(ep))
        resp.raise_for_status()
        msg = (resp.json().get("choices") or [{}])[0].get("message") or {}
        raw = msg.get("content") or msg.get("reasoning_content") or ""
        verdict = judge.parse_verdict(raw)
        return {**base, "ok": verdict is not None, "verdict": verdict,
                "raw_excerpt": raw[:800],
                "error": None if verdict is not None else
                "Could not parse a verdict from the judge reply (see raw excerpt)"}
    except Exception as e:
        return {**base, "ok": False, "verdict": None, "raw_excerpt": "", "error": str(e)}


# ── Comparison ──────────────────────────────────────────────

@app.post("/api/compare")
async def compare(data: ComparisonRequest):
    if len(data.result_ids) < 2:
        raise HTTPException(400, "Need at least 2 results to compare")
    results = db.compare_results(data.result_ids)
    if len(results) < 2:
        raise HTTPException(400, "Not enough valid results found")
    return results


# ── Chain Benchmark Run ─────────────────────────────────────

@app.post("/api/run-chain")
async def run_chain(data: ChainRunRequest, stream: bool = Query(default=False)):
    """Execute a sequential chain of benchmark runs, one LLM after another."""
    if not data.config_ids:
        raise HTTPException(400, "Chain must contain at least one config")

    if stream:
        return StreamingResponse(
            _stream_chain_execution(data.config_ids),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    # Non-streaming: drain the shared execution generator and return the final result.
    steps: list[ChainStepResult] = []
    info: dict = {}
    async for kind, payload in _execute_chain(data.config_ids):
        if kind == "step":
            steps.append(payload)
        elif kind != "step_start":
            info[kind] = payload

    return {
        "id": info["start"]["chain_id"],
        "total_steps": len(steps),
        "completed_steps": info["complete"]["completed_steps"],
        "failed_steps": info["complete"]["failed_steps"],
        "cancelled": info["complete"].get("cancelled", False),
        "started_at": info["start"]["started_at"],
        "finished_at": info["complete"]["finished_at"],
        "steps": [_step_to_dict(s) for s in steps],
    }


# ── Chain Run Management ────────────────────────────────────

@app.get("/api/chain-status")
async def chain_status():
    """Live progress of unfinished chains. State is "running" when the
    chain executes on this server or another live process is heartbeating,
    and "interrupted" when the heartbeat has gone stale (crash/restart)."""
    out = []
    now = datetime.datetime.now()
    for r in db.list_unfinished_chains():
        if r["id"] in _ACTIVE_CHAINS:
            state = "running"
        else:
            try:
                age = (now - datetime.datetime.fromisoformat(r["heartbeat"])).total_seconds() \
                    if r["heartbeat"] else float("inf")
            except ValueError:
                age = float("inf")
            state = "running" if age < _STALE_AFTER_S else "interrupted"
        out.append({
            "chain_id": r["id"],
            "started_at": r["started_at"],
            "total_steps": r["total_steps"],
            "current_step_index": r["current_step_index"],
            "current_model": r["current_model"],
            "steps_done": r["steps_done"],
            "state": state,
        })
    return out


@app.post("/api/chains/{chain_id}/cancel")
async def cancel_chain(chain_id: str):
    """Cancel a running chain immediately: the step currently in flight
    is aborted (its HTTP request is cancelled and the partial result
    discarded), remaining steps are skipped, and the chain record is
    finalized as cancelled."""
    ev = _CANCEL_EVENTS.get(chain_id)
    if ev is None:
        raise HTTPException(409, "Chain is not running on this server")
    ev.set()
    return {"ok": True}


@app.get("/api/chains")
async def list_chains(limit: int = 100):
    return db.list_chain_runs(limit)


@app.get("/api/chains/{chain_id}")
async def get_chain(chain_id: str):
    cr = db.get_chain_run(chain_id)
    if not cr:
        raise HTTPException(404, "Chain run not found")
    return cr


@app.delete("/api/chains/{chain_id}")
async def delete_chain(chain_id: str):
    db.delete_chain_run(chain_id)
    return {"ok": True}


# ── Summary / Trends ────────────────────────────────────────

@app.get("/api/summary")
async def get_summary():
    return db.get_summary()


@app.get("/api/latest")
async def get_latest():
    return db.list_results_compact(20)


@app.get("/api/trends")
async def get_trends(
    model: str | None = None,
    preset: str | None = None,
    endpoint: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    group_by: str = "day",
):
    return db.get_trends(model, preset, endpoint, from_date, to_date, group_by)


@app.get("/api/best-worst")
async def get_best_worst():
    return db.get_best_worst()


def main():
    import uvicorn
    # Bind localhost by default: the app has no auth and serves stored API
    # keys, so it must not be exposed to the network unintentionally.
    uvicorn.run("app.main:app", host="127.0.0.1", port=9090)
