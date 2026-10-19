from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from pydantic import BaseModel, Field
from typing import Optional


@dataclass
class EndpointConfig:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    base_url: str = ""
    api_key: str = ""
    extra_headers: str = "{}"  # JSON string
    is_judge: bool = False      # usable as the LLM-as-judge endpoint


@dataclass
class PromptPreset:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    key: str = ""
    name: str = ""
    prompt: str = ""
    description: str = ""
    steps: list[str] = field(default_factory=list)


@dataclass
class ChainConfig:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    endpoint_id: str = ""
    endpoint_name: str = ""
    # Ordered list of models sharing this config's settings; a chain step
    # is executed per model in this order.
    models: list = field(default_factory=list)
    preset_key: str = ""
    preset_name: str = ""
    max_tokens: int = 2048
    temperature: float = 0.7
    notes: str = ""
    created_at: str = ""


@dataclass
class BenchmarkResult:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    endpoint_id: str = ""
    endpoint_name: str = ""
    model: str = ""
    preset_name: str = ""
    prompt: str = ""
    response: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    time_to_first_token_ms: float = 0.0
    total_time_ms: float = 0.0
    tokens_per_second: float = 0.0
    output_length: int = 0
    created_at: str = ""
    success: bool = True
    error: str = ""
    error_category: str = ""   # one of ErrorCategory values
    status_code: int | None = None
    tokens_estimated: bool = False  # True when token counts fell back to char/4 estimate
    steps: list[dict] = field(default_factory=list)  # per-step {prompt, response, prompt_tokens, completion_tokens, total_time_ms}
    source: str = "manual"          # manual | chain | eval


@dataclass
class ChainStepResult:
    """Per-step result within a chain run."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    step_index: int = 0
    config_id: str = ""
    config_name: str = ""
    model: str = ""
    benchmark_result: BenchmarkResult | None = None
    error: str = ""
    success: bool = False
    error_category: str = ""   # one of ErrorCategory values
    status_code: int | None = None


@dataclass
class ChainRunResult:
    """Aggregated result for a full chain execution."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    config_ids: list[str] = field(default_factory=list)
    step_results: list[ChainStepResult] = field(default_factory=list)
    total_steps: int = 0
    completed_steps: int = 0
    failed_steps: int = 0
    started_at: str = ""
    finished_at: str = ""


class ChainRunRequest(BaseModel):
    """Request body for running a chain of benchmarks."""
    config_ids: list[str]


# ── Quality evaluation ─────────────────────────────────────

@dataclass
class EvalSuite:
    """A versioned bundle of graded evaluation tasks."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    key: str = ""
    name: str = ""
    description: str = ""
    version: int = 1
    weights_profile: str = "equal"
    # {profile_name: {category: weight}}
    weights: dict = field(default_factory=dict)
    created_at: str = ""


@dataclass
class EvalTask:
    """One graded task inside a suite."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    suite_id: str = ""
    name: str = ""
    prompt: str = ""
    steps: list[str] = field(default_factory=list)
    category: str = ""
    grader: str = ""
    expected: dict = field(default_factory=dict)
    rubric: str = ""
    weight: float = 1.0
    max_score: float = 1.0
    timeout_s: int = 120
    requires_docker: bool = False
    enabled: bool = True


@dataclass
class EvalRun:
    """One model x one suite x N repeats."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    suite_id: str = ""
    suite_key: str = ""
    suite_version: int = 1
    endpoint_id: str = ""
    endpoint_name: str = ""
    model: str = ""
    repeats: int = 3
    temperature: float = 0.0
    max_tokens: int = 2048
    weight_profile: str = "equal"
    judge_endpoint_id: str = ""
    judge_model: str = ""
    status: str = "running"          # running | complete | cancelled | failed
    started_at: str = ""
    finished_at: str = ""
    aggregate: dict = field(default_factory=dict)


@dataclass
class EvalTaskResult:
    """Per-task, per-repeat graded result."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    eval_run_id: str = ""
    task_id: str = ""
    repeat_index: int = 0
    response: str = ""
    score: float = 0.0
    max_score: float = 1.0
    normalized_score: float = 0.0
    passed: bool = False
    grader_detail: dict = field(default_factory=dict)
    benchmark_result_id: str = ""
    error: str = ""
    execution_backend: str = ""  # none for deterministic graders; docker for code (Phase 3)
    # Human override: stored alongside the automatic score, never replacing it.
    override_score: float | None = None   # normalized 0..1
    override_note: str = ""
    override_at: str = ""


class ErrorCategory(str, Enum):
    """Structured error classification for benchmark steps."""
    HTTP_ERROR = "http_error"
    TIMEOUT = "timeout"
    NETWORK = "network"
    CANCELLED = "cancelled"
    OTHER = "other"
