from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import time
import datetime
import logging
from dataclasses import asdict
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

from .models import (
    EndpointConfig, PromptPreset, ChainConfig, BenchmarkResult, ChainRunRequest,
    ChainStepResult, ChainRunResult, ErrorCategory,
    EvalSuite, EvalTask,
)
from . import database as db
from . import code_runner
from . import eval_runner
from .graders import SUPPORTED_GRADERS

_db_sync = db._db_sync  # re-export for use in SSE generator
db.init_db()

# Benchmark request timeouts. Model loading (e.g. llama-swap swapping in a
# large model) can take several minutes before the first byte arrives, so
# the read timeout must cover load + prompt eval + generation. Override
# with LLM_BENCH_TIMEOUT_S if needed.
_READ_TIMEOUT_S = float(os.environ.get("LLM_BENCH_TIMEOUT_S", "900"))
BENCH_TIMEOUT = httpx.Timeout(connect=10.0, read=_READ_TIMEOUT_S, write=30.0, pool=10.0)

app = FastAPI(title="LLM Benchmark Dashboard")

# Serve static frontend
app.mount("/static", StaticFiles(directory="static"), name="static")

# ── Request/Response schemas ────────────────────────────────

class EndpointCreate(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    extra_headers: str = "{}"
    is_judge: bool = False


class EndpointUpdate(BaseModel):
    id: str
    name: str
    base_url: str
    api_key: str = ""
    extra_headers: str = "{}"
    is_judge: bool = False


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


class PresetUpdate(BaseModel):
    id: str
    key: str
    name: str
    prompt: str = ""
    description: str = ""
    steps: list[str] = []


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


# ── Quality evaluation schemas ──────────────────────────────

class EvalSuiteCreate(BaseModel):
    key: str
    name: str
    description: str = ""
    version: int = Field(default=1, ge=1)
    weights_profile: str = "equal"
    weights: dict = {}


class EvalSuiteUpdate(BaseModel):
    id: str
    key: str
    name: str
    description: str = ""
    version: int = Field(default=1, ge=1)
    weights_profile: str = "equal"
    weights: dict = {}


class EvalTaskCreate(BaseModel):
    name: str
    prompt: str = ""
    steps: list[str] = []
    category: str
    grader: str
    expected: dict = {}
    rubric: str = ""
    weight: float = Field(default=1.0, gt=0)
    max_score: float = Field(default=1.0, gt=0)
    timeout_s: int = Field(default=120, ge=1, le=3600)
    requires_docker: bool = False
    enabled: bool = True


class EvalTaskUpdate(EvalTaskCreate):
    id: str


class EvalOverrideRequest(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    note: str = ""


class EvalRunRequest(BaseModel):
    suite_id: str
    endpoint_id: str
    model: str
    repeats: int = Field(default=3, ge=1, le=20)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2048, ge=1, le=131072)
    weight_profile: str = "equal"
    judge_endpoint_id: str = ""
    judge_model: str = ""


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
                    source="chain",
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

async def _run_single_benchmark(
    endpoint: EndpointConfig,
    model: str,
    preset_name: str,
    preset_steps: list[str] | None = None,
    preset_prompt: str | None = None,
    max_tokens: int = 2048,
    temperature: float = 0.7,
    source: str = "manual",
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

    headers = {"Content-Type": "application/json"}
    if endpoint.api_key:
        # Local servers (llama.cpp/llama-swap) often have no key; sending
        # "Bearer " with an empty token is an illegal HTTP header value.
        headers["Authorization"] = f"Bearer {endpoint.api_key}"
    try:
        extra = json.loads(endpoint.extra_headers)
        headers.update(extra)
    except json.JSONDecodeError:
        pass

    result = BenchmarkResult(
        endpoint_id=endpoint.id,
        endpoint_name=endpoint.name,
        model=model,
        preset_name=preset_name,
        prompt=preset_steps[0],
        source=source,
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
        async with client.stream("POST", f"{endpoint.base_url}/v1/chat/completions",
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
    p = PromptPreset(key=data.key, name=data.name, prompt=prompt, description=data.description, steps=steps)
    return db.save_preset(p)


@app.put("/api/presets/{preset_id}")
async def update_preset(preset_id: str, data: PresetUpdate):
    steps = [s.strip() for s in data.steps if s.strip()]
    if not steps and data.prompt.strip():
        steps = [data.prompt.strip()]
    if not steps:
        raise HTTPException(400, "Preset must have at least one prompt step")
    prompt = steps[0]
    p = PromptPreset(id=data.id, key=data.key, name=data.name, prompt=prompt, description=data.description, steps=steps)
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
    ep = EndpointConfig(name=data.name, base_url=data.base_url.rstrip("/"),
                        api_key=data.api_key, extra_headers=data.extra_headers,
                        is_judge=data.is_judge)
    return db.save_endpoint(ep)


@app.put("/api/endpoints/{ep_id}")
async def update_endpoint(ep_id: str, data: EndpointUpdate):
    ep = EndpointConfig(id=data.id, name=data.name, base_url=data.base_url.rstrip("/"),
                        api_key=data.api_key, extra_headers=data.extra_headers,
                        is_judge=data.is_judge)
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

    headers = {}
    if ep.api_key:
        headers["Authorization"] = f"Bearer {ep.api_key}"
    try:
        extra = json.loads(ep.extra_headers)
        headers.update(extra)
    except json.JSONDecodeError:
        pass

    async with httpx.AsyncClient(timeout=15) as client:
        try:
            r = await client.get(f"{ep.base_url}/v1/models", headers=headers)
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
    include_eval: bool = False,
):
    return db.list_results_filter(limit, model, preset, from_date, to_date,
                                  include_eval=include_eval)


@app.get("/api/history")
async def get_history(
    limit: int = 200,
    model: str | None = None,
    preset: str | None = None,
    endpoint: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    include_eval: bool = False,
):
    return db.list_results_history(limit, model, preset, endpoint, from_date, to_date,
                                   include_eval=include_eval)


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


# ── Quality Evaluation ──────────────────────────────────────

def _normalize_task_payload(data) -> tuple[list[str], str]:
    steps = [s.strip() for s in data.steps if s.strip()]
    if not steps and data.prompt.strip():
        steps = [data.prompt.strip()]
    if not steps:
        raise HTTPException(400, "Task must have at least one prompt step")
    if data.grader not in SUPPORTED_GRADERS:
        raise HTTPException(400, f"Unknown or unimplemented grader: {data.grader}")
    if data.grader == "code_tests":
        expected = data.expected or {}
        if not str(expected.get("tests") or "").strip():
            raise HTTPException(400, "code_tests tasks require expected.tests")
        language = str(expected.get("language", "python")).lower()
        if language not in ("python", "py"):
            raise HTTPException(400, "Only Python code tasks are supported")
    return steps, steps[0]


def _validated_weights(weights: dict, profile: str) -> dict:
    weights = weights or db.DEFAULT_WEIGHTS
    if profile not in weights:
        raise HTTPException(400, f"Unknown weight profile: {profile}")
    return weights


@app.get("/api/eval/capabilities")
async def eval_capabilities():
    docker_ok = await asyncio.to_thread(eval_runner.docker_available)
    image = code_runner.DEFAULT_IMAGE
    image_ok = await asyncio.to_thread(code_runner.docker_image_available, image)
    return {
        "docker_available": docker_ok,
        "docker_image": image,
        "docker_image_available": image_ok,
        "graders": sorted(SUPPORTED_GRADERS),
        "weight_profiles": list(db.DEFAULT_WEIGHTS.keys()),
        "judge_endpoints": [
            {"id": ep.id, "name": ep.name, "base_url": ep.base_url}
            for ep in db.list_judge_endpoints()
        ],
        "phases": {"judge": True, "code_execution": True},
    }


# ── Eval suites ─────────────────────────────────────────────

@app.get("/api/eval/suites")
async def get_eval_suites():
    return db.list_eval_suites()


@app.post("/api/eval/suites")
async def create_eval_suite(data: EvalSuiteCreate):
    if not data.key.strip():
        raise HTTPException(400, "Suite key is required")
    if db.get_eval_suite_by_key(data.key.strip()):
        raise HTTPException(400, f"Suite key already exists: {data.key}")
    weights = _validated_weights(data.weights, data.weights_profile)
    suite = EvalSuite(
        key=data.key.strip(),
        name=data.name,
        description=data.description,
        version=data.version,
        weights_profile=data.weights_profile,
        weights=weights,
        created_at=datetime.datetime.now().isoformat(),
    )
    return db.save_eval_suite(suite)


@app.put("/api/eval/suites/{suite_id}")
async def update_eval_suite(suite_id: str, data: EvalSuiteUpdate):
    existing = db.get_eval_suite(suite_id)
    if not existing:
        raise HTTPException(404, "Suite not found")
    if data.key != existing.key and db.get_eval_suite_by_key(data.key):
        raise HTTPException(400, f"Suite key already exists: {data.key}")
    weights = _validated_weights(data.weights or existing.weights, data.weights_profile)
    suite = EvalSuite(
        id=suite_id,
        key=data.key,
        name=data.name,
        description=data.description,
        version=data.version,
        weights_profile=data.weights_profile,
        weights=weights,
        created_at=existing.created_at,
    )
    return db.save_eval_suite(suite)


@app.delete("/api/eval/suites/{suite_id}")
async def delete_eval_suite(suite_id: str):
    db.delete_eval_suite(suite_id)
    return {"ok": True}


# ── Eval tasks ──────────────────────────────────────────────

@app.get("/api/eval/suites/{suite_id}/tasks")
async def get_eval_tasks(suite_id: str):
    if not db.get_eval_suite(suite_id):
        raise HTTPException(404, "Suite not found")
    return db.list_eval_tasks(suite_id)


@app.post("/api/eval/suites/{suite_id}/tasks")
async def create_eval_task(suite_id: str, data: EvalTaskCreate):
    if not db.get_eval_suite(suite_id):
        raise HTTPException(404, "Suite not found")
    steps, prompt = _normalize_task_payload(data)
    task = EvalTask(
        suite_id=suite_id,
        name=data.name,
        prompt=prompt,
        steps=steps,
        category=data.category,
        grader=data.grader,
        expected=data.expected,
        rubric=data.rubric,
        weight=data.weight,
        max_score=data.max_score,
        timeout_s=data.timeout_s,
        requires_docker=True if data.grader == "code_tests" else data.requires_docker,
        enabled=data.enabled,
    )
    return db.save_eval_task(task)


@app.put("/api/eval/tasks/{task_id}")
async def update_eval_task(task_id: str, data: EvalTaskUpdate):
    existing = db.get_eval_task(task_id)
    if not existing:
        raise HTTPException(404, "Task not found")
    steps, prompt = _normalize_task_payload(data)
    task = EvalTask(
        id=task_id,
        suite_id=existing.suite_id,
        name=data.name,
        prompt=prompt,
        steps=steps,
        category=data.category,
        grader=data.grader,
        expected=data.expected,
        rubric=data.rubric,
        weight=data.weight,
        max_score=data.max_score,
        timeout_s=data.timeout_s,
        requires_docker=True if data.grader == "code_tests" else data.requires_docker,
        enabled=data.enabled,
    )
    return db.save_eval_task(task)


@app.delete("/api/eval/tasks/{task_id}")
async def delete_eval_task(task_id: str):
    db.delete_eval_task(task_id)
    return {"ok": True}


# ── Eval runs ──────────────────────────────────────────────

@app.post("/api/eval/run")
async def run_eval(data: EvalRunRequest, stream: bool = Query(default=False)):
    suite = db.get_eval_suite(data.suite_id)
    if not suite:
        raise HTTPException(404, "Suite not found")
    endpoint = db.get_endpoint(data.endpoint_id)
    if not endpoint:
        raise HTTPException(404, "Endpoint not found")
    tasks = [t for t in db.list_eval_tasks(suite.id) if t.enabled]
    if not tasks:
        raise HTTPException(400, "Suite has no enabled tasks")
    profiles = suite.weights or db.DEFAULT_WEIGHTS
    if data.weight_profile not in profiles:
        raise HTTPException(400, f"Unknown weight profile: {data.weight_profile}")

    needs_judge = any(t.grader == "llm_judge" for t in tasks)
    judge_endpoint = None
    if needs_judge:
        if not data.judge_endpoint_id or not data.judge_model:
            raise HTTPException(
                400,
                "Judge endpoint and judge model are required for llm_judge tasks",
            )
        judge_endpoint = db.get_endpoint(data.judge_endpoint_id)
        if not judge_endpoint:
            raise HTTPException(404, "Judge endpoint not found")

    kwargs = dict(
        suite_id=suite.id,
        endpoint=endpoint,
        model=data.model,
        repeats=data.repeats,
        temperature=data.temperature,
        max_tokens=data.max_tokens,
        weight_profile=data.weight_profile,
        judge_endpoint=judge_endpoint,
        judge_model=data.judge_model if needs_judge else "",
    )

    if stream:
        return StreamingResponse(
            eval_runner._stream_eval(**kwargs),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    start: dict = {}
    complete: dict = {}
    results: list[dict] = []
    async for kind, payload in eval_runner._execute_eval(**kwargs):
        if kind == "start":
            start = payload
        elif kind == "task_result":
            results.append(payload)
        elif kind == "complete":
            complete = payload
        elif kind == "error":
            raise HTTPException(500, payload.get("message", "Eval failed"))

    return {
        "run_id": start.get("run_id"),
        "status": complete.get("status"),
        "cancelled": complete.get("cancelled", False),
        "aggregate": complete.get("aggregate", {}),
        "results": results,
    }


@app.get("/api/eval/status")
async def eval_status():
    return eval_runner.eval_status()


@app.post("/api/eval/runs/{run_id}/cancel")
async def cancel_eval(run_id: str):
    if not eval_runner.cancel_eval(run_id):
        raise HTTPException(409, "Eval run is not running on this server")
    return {"ok": True}


@app.get("/api/eval/runs")
async def get_eval_runs(
    limit: int = 100,
    suite_id: str | None = None,
    model: str | None = None,
):
    return db.list_eval_runs(limit, suite_id, model)


@app.get("/api/eval/runs/{run_id}")
async def get_eval_run(run_id: str):
    run = db.get_eval_run(run_id)
    if not run:
        raise HTTPException(404, "Eval run not found")
    tasks = db.list_eval_tasks(run.suite_id)
    task_map = {t.id: t for t in tasks}
    results = []
    for tr in db.list_eval_task_results(run_id):
        task = task_map.get(tr.task_id)
        d = asdict(tr)
        d["task_name"] = task.name if task else ""
        d["category"] = task.category if task else ""
        d["grader"] = task.grader if task else ""
        d["expected"] = task.expected if task else {}
        results.append(d)
    return {"run": asdict(run), "tasks": [asdict(t) for t in tasks], "results": results}


@app.delete("/api/eval/runs/{run_id}")
async def delete_eval_run(run_id: str):
    db.delete_eval_run(run_id)
    return {"ok": True}


@app.post("/api/eval/task-results/{task_result_id}/override")
async def override_eval_task(task_result_id: str, data: EvalOverrideRequest):
    tr = db.get_eval_task_result(task_result_id)
    if not tr:
        raise HTTPException(404, "Eval task result not found")
    db.set_eval_task_override(task_result_id, data.score, data.note)
    run = await eval_runner.recompute_eval_run(tr.eval_run_id)
    updated = db.get_eval_task_result(task_result_id)
    return {
        "task_result": asdict(updated),
        "run": asdict(run) if run else None,
    }


@app.delete("/api/eval/task-results/{task_result_id}/override")
async def clear_eval_task_override(task_result_id: str):
    tr = db.get_eval_task_result(task_result_id)
    if not tr:
        raise HTTPException(404, "Eval task result not found")
    db.clear_eval_task_override(task_result_id)
    run = await eval_runner.recompute_eval_run(tr.eval_run_id)
    updated = db.get_eval_task_result(task_result_id)
    return {
        "task_result": asdict(updated),
        "run": asdict(run) if run else None,
    }


@app.get("/api/eval/runs/{run_id}/compare-previous")
async def compare_previous_eval_run(run_id: str):
    current = db.get_eval_run(run_id)
    if not current:
        raise HTTPException(404, "Eval run not found")
    previous = db.get_previous_eval_run(run_id)
    if not previous:
        return {
            "current": asdict(current),
            "previous": None,
            "delta": None,
            "regressions": [],
            "judge_model_changed": False,
        }

    tasks = {t.id: t for t in db.list_eval_tasks(current.suite_id)}
    curr_results = db.list_eval_task_results(run_id)
    prev_results = db.list_eval_task_results(previous.id)

    def per_task(results):
        grouped: dict[str, list[float]] = {}
        for tr in results:
            if tr.error:
                continue
            grouped.setdefault(tr.task_id, []).append(eval_runner.effective_score(tr))
        return {tid: sum(scores) / len(scores) for tid, scores in grouped.items()}

    def passed_tasks(results):
        return {
            tr.task_id for tr in results
            if not tr.error and eval_runner.effective_passed(tr)
        }

    curr_scores = per_task(curr_results)
    prev_scores = per_task(prev_results)
    curr_passed = passed_tasks(curr_results)
    prev_passed = passed_tasks(prev_results)

    regressions = []
    for task_id, curr_score in curr_scores.items():
        if task_id not in prev_scores:
            continue
        prev_score = prev_scores[task_id]
        delta = curr_score - prev_score
        regressed = delta <= -0.2 or (task_id in prev_passed and task_id not in curr_passed)
        if regressed:
            task = tasks.get(task_id)
            regressions.append({
                "task_id": task_id,
                "task_name": task.name if task else "",
                "category": task.category if task else "",
                "previous_score": round(prev_score, 4),
                "current_score": round(curr_score, 4),
                "delta": round(delta, 4),
                "previous_passed": task_id in prev_passed,
                "current_passed": task_id in curr_passed,
            })

    ca, pa = current.aggregate or {}, previous.aggregate or {}
    cc, pc = ca.get("consistency"), pa.get("consistency")
    delta = {
        "quality_score": round(ca.get("quality_score", 0.0) - pa.get("quality_score", 0.0), 2),
        "pass_at_k": round(ca.get("pass_at_k", 0.0) - pa.get("pass_at_k", 0.0), 4),
        "consistency": (round(cc - pc, 4) if cc is not None and pc is not None else None),
        "categories": {
            cat: round(score - (pa.get("categories") or {}).get(cat, 0.0), 4)
            for cat, score in (ca.get("categories") or {}).items()
        },
    }
    return {
        "current": asdict(current),
        "previous": asdict(previous),
        "delta": delta,
        "regressions": regressions,
        "judge_model_changed": current.judge_model != previous.judge_model,
    }


@app.get("/api/eval/runs/{run_id}/export")
async def export_eval_run(run_id: str, format: str = Query(default="json")):
    run = db.get_eval_run(run_id)
    if not run:
        raise HTTPException(404, "Eval run not found")
    tasks = {t.id: t for t in db.list_eval_tasks(run.suite_id)}
    results = db.list_eval_task_results(run_id)

    if format.lower() == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "run_id", "model", "suite_key", "suite_version", "weight_profile",
            "judge_model", "task_id", "task_name", "category", "grader",
            "repeat_index", "score", "max_score", "normalized_score",
            "effective_score", "passed", "effective_passed", "error",
            "override_score", "override_note", "benchmark_result_id",
        ])
        for tr in results:
            task = tasks.get(tr.task_id)
            writer.writerow([
                run.id, run.model, run.suite_key, run.suite_version,
                run.weight_profile, run.judge_model, tr.task_id,
                task.name if task else "", task.category if task else "",
                task.grader if task else "", tr.repeat_index, tr.score,
                tr.max_score, tr.normalized_score,
                eval_runner.effective_score(tr), 1 if tr.passed else 0,
                1 if eval_runner.effective_passed(tr) else 0,
                tr.error, "" if tr.override_score is None else tr.override_score,
                tr.override_note, tr.benchmark_result_id,
            ])
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="eval-{run_id}.csv"'},
        )

    payload = {
        "run": asdict(run),
        "tasks": [asdict(t) for t in tasks.values()],
        "results": [asdict(tr) for tr in results],
    }
    return Response(
        content=json.dumps(payload, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="eval-{run_id}.json"'},
    )


@app.get("/api/eval/trends")
async def eval_trends(
    suite_id: str,
    weight_profile: str | None = None,
    suite_version: int | None = None,
    model: str | None = None,
    limit: int = 500,
):
    suite = db.get_eval_suite(suite_id)
    if not suite:
        raise HTTPException(404, "Suite not found")
    profile = weight_profile or suite.weights_profile
    version = suite_version if suite_version is not None else suite.version
    points = db.get_eval_trends(suite.id, profile, version, model, limit)
    return {
        "suite_id": suite.id,
        "suite_key": suite.key,
        "suite_version": version,
        "weight_profile": profile,
        "points": points,
    }


@app.get("/api/eval/leaderboard")
async def eval_leaderboard(
    suite_id: str,
    weight_profile: str | None = None,
    suite_version: int | None = None,
    judge_model: str | None = None,
):
    suite = db.get_eval_suite(suite_id)
    if not suite:
        raise HTTPException(404, "Suite not found")
    profile = weight_profile or suite.weights_profile
    version = suite_version if suite_version is not None else suite.version
    entries = db.get_eval_leaderboard(suite.id, profile, version)
    if judge_model is not None:
        entries = [e for e in entries if e["judge_model"] == judge_model]
    return {
        "suite_id": suite.id,
        "suite_key": suite.key,
        "suite_version": version,
        "weight_profile": profile,
        "judge_model": judge_model,
        "entries": entries,
    }


@app.get("/api/eval/models/{model:path}")
async def eval_model_card(model: str, suite_id: str | None = None):
    history = db.get_eval_model_history(model, suite_id)
    return {
        "model": model,
        "suite_id": suite_id,
        "latest": history[0] if history else None,
        "history": history,
    }


def main():
    import uvicorn
    # Bind localhost by default: the app has no auth and serves stored API
    # keys, so it must not be exposed to the network unintentionally.
    uvicorn.run("app.main:app", host="127.0.0.1", port=9090)
