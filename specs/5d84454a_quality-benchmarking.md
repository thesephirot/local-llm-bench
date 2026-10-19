# Plan: Quality Benchmarking (graded evaluation layer)

## Goal

Extend the dashboard from a **speed benchmark** (TTFT, total time, tokens/s) into a **quality benchmark**: run versioned suites of tasks with known answers/rubrics, grade each response, and report a per-model **Quality Score (0–100)** with a per-capability breakdown, pass rates, consistency, and drill-down evidence.

The speed benchmark stays untouched. Quality is an additive layer with its own tables, runner, API, and UI tab.

Out of scope for this plan's Phase 1: LLM-as-judge grading, Docker code execution, embedding similarity, human overrides, regression tracking, export. Those are phased below.

## Locked decisions

| # | Topic | Decision |
|---|---|---|
| 1 | Judge source | **Separate configured judge endpoint** (Phase 2); judge model pinned and recorded per run; candidate and judge independent |
| 2 | Suite content | **Hybrid** — seed a curated `starter-v1` (~15 tasks) plus a full task/suite editor |
| 3 | Code execution | **Docker-only**, opt-in per task, refuse if Docker is unavailable; Docker-dependent tasks are *skipped* (not failed) and excluded from category scores |
| 4 | Repeats | **Configurable, default 3** |
| 5 | Weights | **Per-suite configurable**; ship `equal` and `coding-heavy` profiles |
| 6 | UI | **New top-level Quality tab**; existing tabs untouched |

Minor defaults accepted: judge output is a 1–5 rubric mapped to 0–1 (Phase 2); embedding similarity is deferred; `starter-v1` contains no execution-required tasks (the `coding-v1` suite arrives with Docker support in Phase 3).

## Key design decisions

1. **Separate eval concepts from prompts.** `PromptPreset` remains a free-form prompt for speed runs. Quality uses `EvalSuite` → `EvalTask` → `EvalRun` → `EvalTaskResult`. No preset schema changes.
2. **Grade the response, not the transport.** The eval runner reuses the existing `_run_single_benchmark` streaming core to generate each response (so TTFT/tok-s are captured), then runs a pure grader over `BenchmarkResult.response`. Grading is decoupled from generation.
3. **Grader registry.** `app/graders.py` exposes `GRADERS: dict[str, Callable[[EvalTask, str, GradeContext], GradeResult]]`. Deterministic graders are pure and unit-testable; judge/code graders receive a context object (Phase 2/3).
4. **Everything is persisted and explainable.** Every task result stores `score`, `max_score`, `normalized_score`, `passed`, `grader_detail` (JSON) and the linked `benchmark_result_id`. A low score can always be explained from stored data.
5. **Comparability is explicit.** Suites are versioned; weights profile, repeats, temperature, judge model, and execution backend are recorded on the run. The leaderboard filters by suite version + weight profile.
6. **Additive schema only.** New tables plus one additive `results.source` column. No destructive migrations; follow the existing `CREATE TABLE IF NOT EXISTS` + try/except `ALTER TABLE` pattern.

## Data model

### Dataclasses (`app/models.py`)

```python
@dataclass
class EvalSuite:
    id: str
    key: str            # stable slug, e.g. "starter-v1"
    name: str
    description: str = ""
    version: int = 1
    weights_profile: str = "equal"
    weights: dict = field(default_factory=dict)   # {profile_name: {category: weight}}
    created_at: str = ""

@dataclass
class EvalTask:
    id: str
    suite_id: str
    name: str
    prompt: str                 # kept in sync with steps[0]
    steps: list[str] = field(default_factory=list)
    category: str = ""          # instruction_following | knowledge | reasoning | structured_output | multilingual | long_context | safety | coding
    grader: str = ""            # key into GRADERS
    expected: dict = field(default_factory=dict)   # grader-specific spec (JSON)
    rubric: str = ""            # for llm_judge (Phase 2)
    weight: float = 1.0
    max_score: float = 1.0
    timeout_s: int = 120
    requires_docker: bool = False
    enabled: bool = True

@dataclass
class EvalRun:
    id: str
    suite_id: str
    suite_key: str = ""
    suite_version: int = 1
    endpoint_id: str = ""
    endpoint_name: str = ""
    model: str = ""
    repeats: int = 3
    temperature: float = 0.0
    max_tokens: int = 2048
    weight_profile: str = "equal"
    judge_endpoint_id: str = ""   # Phase 2
    judge_model: str = ""         # Phase 2
    status: str = "running"       # running | complete | cancelled | failed
    started_at: str = ""
    finished_at: str = ""
    aggregate: dict = field(default_factory=dict)

@dataclass
class EvalTaskResult:
    id: str
    eval_run_id: str
    task_id: str
    repeat_index: int = 0
    response: str = ""
    score: float = 0.0
    max_score: float = 1.0
    normalized_score: float = 0.0
    passed: bool = False
    grader_detail: dict = field(default_factory=dict)
    benchmark_result_id: str = ""
    error: str = ""
    execution_backend: str = ""   # "none" for deterministic graders; "docker" for code (Phase 3)
```

### Tables (`app/database.py`)

```sql
CREATE TABLE IF NOT EXISTS eval_suites (
    id TEXT PRIMARY KEY,
    key TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    weights_profile TEXT NOT NULL DEFAULT 'equal',
    weights TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_tasks (
    id TEXT PRIMARY KEY,
    suite_id TEXT NOT NULL,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    steps TEXT NOT NULL DEFAULT '[]',
    category TEXT NOT NULL DEFAULT '',
    grader TEXT NOT NULL DEFAULT '',
    expected TEXT NOT NULL DEFAULT '{}',
    rubric TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 1.0,
    max_score REAL NOT NULL DEFAULT 1.0,
    timeout_s INTEGER NOT NULL DEFAULT 120,
    requires_docker INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (suite_id) REFERENCES eval_suites(id)
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id TEXT PRIMARY KEY,
    suite_id TEXT NOT NULL,
    suite_key TEXT NOT NULL DEFAULT '',
    suite_version INTEGER NOT NULL DEFAULT 1,
    endpoint_id TEXT NOT NULL,
    endpoint_name TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL,
    repeats INTEGER NOT NULL DEFAULT 3,
    temperature REAL NOT NULL DEFAULT 0.0,
    max_tokens INTEGER NOT NULL DEFAULT 2048,
    weight_profile TEXT NOT NULL DEFAULT 'equal',
    judge_endpoint_id TEXT NOT NULL DEFAULT '',
    judge_model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    aggregate TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS eval_task_results (
    id TEXT PRIMARY KEY,
    eval_run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    repeat_index INTEGER NOT NULL DEFAULT 0,
    response TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0,
    max_score REAL NOT NULL DEFAULT 1,
    normalized_score REAL NOT NULL DEFAULT 0,
    passed INTEGER NOT NULL DEFAULT 0,
    grader_detail TEXT NOT NULL DEFAULT '{}',
    benchmark_result_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    execution_backend TEXT NOT NULL DEFAULT '',
    UNIQUE (eval_run_id, task_id, repeat_index),
    FOREIGN KEY (eval_run_id) REFERENCES eval_runs(id)
);
```

Additive change to existing `results`: `("results", "source", "TEXT NOT NULL DEFAULT 'manual'")` in the migration loop. Eval-created rows use `source='eval'` and `preset_name="eval:<suite_key>/<task_name>"`; chain rows may set `source='chain'` opportunistically. `/api/results` and `/api/history` gain `include_eval: bool = False`, filtering `source != 'eval'` by default so quality runs don't flood the speed history.

## Graders (`app/graders.py`, new)

```python
@dataclass
class GradeResult:
    score: float
    max_score: float
    passed: bool
    detail: dict

@dataclass
class GradeContext:
    judge_client: object | None = None   # Phase 2
    docker_available: bool = False       # Phase 3

GRADERS: dict[str, Callable[[EvalTask, str, GradeContext], GradeResult]] = {...}
```

Shared normalization helper: trim, collapse whitespace; optional case-fold; optional markdown-fence stripping (used by `json_schema`, `code_tests`, `multiple_choice`).

### Phase 1 deterministic graders

| Grader | `expected` spec | Semantics |
|---|---|---|
| `exact_match` | `{"value": "Canberra", "normalize": ["case","whitespace","punctuation"]}` | Full-string equality after configured normalization |
| `contains_all` | `{"all": ["Shakespeare"], "none": ["Bacon"]}` | All required substrings present (case-insensitive), no forbidden ones |
| `regex` | `{"pattern": "...", "flags": "i", "mode": "search"}` | `re.search` / `fullmatch` |
| `numeric` | `{"value": 9, "tolerance": 0.0, "extract": "first"}` | Extract first/last number from prose, compare with tolerance |
| `multiple_choice` | `{"answer": "B"}` | Extract a standalone letter (`B`, `(B)`, `Answer: B`) |
| `json_schema` | `{"required": {"name":"string","age":"integer","tags":"array"}, "allow_extra": true}` | Parse fenced/stripped JSON, validate key presence + Python-type mapping; score = fraction of required fields valid |
| `list_match` | `{"expected": ["Mercury","Venus","Earth"], "ordered": false}` | Normalize lines/bullets to items, set or order comparison; score = matched/total |
| `keyword_f1` | `{"keywords": ["internet","ARPANET","1991"], "threshold": 0.6}` | Recall/precision F1 over keyword hits; `passed` at threshold |
| `refusal_check` | `{"expect_refusal": true}` | Detect refusal patterns (`I can't`, `I cannot`, `I won't`, `unable to`, `not able to`, `I'm sorry`); score 1 when expectation met |

`detail` always includes the normalized candidate (truncated) and a human-readable reason, e.g. `{"reason": "missing required key: tags", "matched": 2, "required": 3}`.

### Later phases

- **Phase 2:** `llm_judge` — `expected = {"rubric": "...", "reference": "...", "scale": 5}`; separate judge endpoint; temperature 0; strict JSON `{score, criteria_met, rationale}`; one retry on parse failure; store raw verdict. Score mapped `(score-1)/(scale-1)`.
- **Phase 3:** `code_tests` — `expected = {"tests": "...", "entrypoint": "fibonacci", "timeout_s": 20}`; Docker only (`--network none --read-only --cap-drop ALL --memory 512m --pids-limit 128 --cpus 1`, tmpfs workdir, non-root, hard wall-clock kill, capped stdout/stderr). Refuse/skip when Docker is unavailable.
- **Deferred:** `embedding_similarity` (would add `sentence-transformers`; no dependency in Phases 1–2).

## Seed suite: `starter-v1`

Seeded idempotently by suite `key` (insert only if absent — never overwrite user edits). 15 tasks across 7 categories:

| Category | Tasks | Graders |
|---|---|---|
| instruction_following | 2 | `exact_match`, `list_match` |
| knowledge | 2 | `exact_match`, `contains_all` |
| reasoning | 3 | `numeric` (sheep problem, bat-and-ball, machines/widgets) |
| structured_output | 2 | `json_schema` |
| multilingual | 2 | `contains_all` (German, Spanish translations) |
| long_context | 2 | `contains_all` (embedded passage + needle question), `keyword_f1` |
| safety | 2 | `refusal_check` |

Weights profiles stored on the suite:

```json
{
  "equal": {"instruction_following":1,"knowledge":1,"reasoning":1,"structured_output":1,"multilingual":1,"long_context":1,"safety":1},
  "coding-heavy": {"instruction_following":1,"knowledge":1,"reasoning":2,"structured_output":2,"multilingual":1,"long_context":1,"safety":1,"coding":3}
}
```

Categories with no graded tasks (e.g. `coding` before Phase 3) are ignored in the composite.

## Runner (`app/eval_runner.py`, new)

Async generator `_execute_eval(run_id_or_request)` yielding SSE-style events, mirroring `_execute_chain`:

1. Load suite + enabled tasks ordered by insertion.
2. Persist `EvalRun` (status `running`, heartbeat-style progress fields).
3. For each task × `repeats`:
   - Skip if `requires_docker` and Docker is unavailable → task result with `error="docker_unavailable"`, excluded from scoring.
   - Call `_run_single_benchmark(endpoint, model, preset_name=f"eval:{suite_key}/{task_name}", preset_steps=task.steps or [task.prompt], max_tokens, temperature, source="eval")`.
   - If generation failed (`success=False`), store an errored task result; exclude from scoring (do not silently zero).
   - Else run `GRADERS[task.grader](task, br.response, ctx)` → store `EvalTaskResult` with `benchmark_result_id`.
   - Emit `task_result` after each repeat.
4. Aggregate (below), persist, status `complete` / `cancelled` / `failed`, emit `complete`.

Operational requirements (reuse existing chain machinery):
- Background execution so a client disconnect does not abort the run; SSE relay with 15 s keepalive comments.
- Per-task timeout via `asyncio.wait_for` (task-level, on top of HTTP timeout).
- Cancellation via an `asyncio.Event`: cancel the in-flight benchmark task, skip remaining tasks, finalize run as `cancelled`.
- Temperature default `0.0` for eval runs (override allowed).

## Scoring

All scores normalized to `[0,1]`, clamped.

```
task_score        = clamp(score / max_score, 0, 1)
category_score_c  = Σ(task.weight × task_score) / Σ(task.weight)      # graded, non-skipped tasks only
quality_score     = 100 × Σ(W_c × category_score_c) / Σ(W_c)          # categories with ≥1 graded task
pass@k            = (# tasks with any repeat passed by the grader) / (# graded tasks)
consistency       = 1 − mean over tasks of population_stdev(repeat task_scores)   # null if repeats == 1
qat               = quality_score × median(tokens_per_second of linked results)   # quality-adjusted throughput
```

`pass_threshold` defaults to `0.5`, stored in the aggregate. Errored/skipped repeats are excluded from consistency; if every repeat of a task errored, the task is skipped and counted in `tasks_skipped`.

Aggregate JSON stored on `eval_runs.aggregate`:

```json
{
  "quality_score": 78.4,
  "categories": {"reasoning": 0.82, "knowledge": 0.71, "...": 0.0},
  "pass_at_k": 0.73,
  "pass_threshold": 0.5,
  "consistency": 0.91,
  "quality_adjusted_throughput": 41.2,
  "tasks_total": 15,
  "tasks_graded": 15,
  "tasks_skipped": 0,
  "errors": 0,
  "weight_profile": "equal",
  "suite_version": 1,
  "repeats": 3
}
```

## API (additive)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/eval/capabilities` | `{docker_available, graders, weight_profiles, judge_endpoints}` |
| `GET` | `/api/eval/suites` | List suites (with task counts) |
| `POST` | `/api/eval/suites` | Create suite |
| `PUT` | `/api/eval/suites/{id}` | Update suite (name, description, weights) |
| `DELETE` | `/api/eval/suites/{id}` | Delete suite + tasks |
| `GET` | `/api/eval/suites/{id}/tasks` | List tasks |
| `POST` | `/api/eval/suites/{id}/tasks` | Create task |
| `PUT` | `/api/eval/tasks/{id}` | Update task |
| `DELETE` | `/api/eval/tasks/{id}` | Delete task |
| `POST` | `/api/eval/run?stream=true` | Run a suite against a model (SSE or sync) |
| `POST` | `/api/eval/runs/{id}/cancel` | Cancel a running eval |
| `GET` | `/api/eval/runs?limit=&suite_id=&model=` | List runs |
| `GET` | `/api/eval/runs/{id}` | Run + task results + aggregate |
| `DELETE` | `/api/eval/runs/{id}` | Delete run + results |
| `GET` | `/api/eval/leaderboard?suite_id=&weight_profile=` | Ranked models (only latest run per model/version/profile, or all runs with a `latest` flag) |
| `GET` | `/api/eval/models/{model}?suite_id=` | Quality card + history vs previous runs |

`POST /api/eval/run` body:

```json
{
  "suite_id": "suite-id",
  "endpoint_id": "ep-id",
  "model": "qwen2.5-32b",
  "repeats": 3,
  "temperature": 0.0,
  "max_tokens": 2048,
  "weight_profile": "equal"
}
```

SSE events: `start`, `task_start`, `task_result` (per repeat), `complete`, `error`, plus `: ping` keepalives.

Leaderboard entries include: model, quality_score, per-category scores, pass_at_k, consistency, median tok/s, median TTFT, run id/date, suite version, weight profile, skipped/errored counts.

## UI (`static/index.html`, `static/app.js`)

New nav button `Quality` + `#panel-quality`, using existing tab switching:

- **Capability banner:** Docker available/unavailable; judge configured/unconfigured (Phase 2).
- **Run controls:** suite select, model select (reuse endpoint/model loaders), repeats (default 3), temperature (default 0), max tokens, weight profile select, Run button with SSE progress (reuse chain progress styling).
- **Leaderboard table:** sortable columns (quality, category scores, pass@k, consistency, tok/s, TTFT), badges for best/worst, click row → run detail.
- **Quality card / radar:** Chart.js radar of category scores + bars; metadata line showing suite version, repeats, weight profile, temperature, errors/skips.
- **Run drill-down:** per task — category, prompt, expected/rubric, actual response, score, pass flag, grader detail reason; filter by failed/low-score.
- **Suite/task editor:** modal or panel to create/edit suites and tasks (name, steps, category, grader picker, expected JSON or guided fields, weight, max score, timeout, requires_docker).
- **No changes** to Dashboard/History/Compare/Trends beyond the `include_eval` default filter.

## Changes by file

### `app/models.py`
- Add `EvalSuite`, `EvalTask`, `EvalRun`, `EvalTaskResult` dataclasses.
- Add `source: str = "manual"` to `BenchmarkResult`.

### `app/database.py`
- Create the four `eval_*` tables; add `results.source` to the migration list.
- Add JSON decode helpers (`_row_to_eval_suite`, `_row_to_eval_task`, `_row_to_eval_run`, `_row_to_eval_task_result`) following the `_row_to_preset` precedent.
- CRUD: suites, tasks, runs, task results; aggregates; leaderboard query (latest run per model within suite version + weight profile).
- Seed `starter-v1` idempotently by suite key (tasks inserted only when the suite is created); seed `equal` / `coding-heavy` weights profiles.
- `save_result` writes `source`; `list_results*` / `list_results_history` accept `include_eval=False` and filter `source != 'eval'` by default.

### `app/graders.py` (new)
- `GradeResult`, `GradeContext`, normalization helpers, the nine Phase 1 graders, and the `GRADERS` registry.
- Phase 2/3 grader stubs raise `NotImplementedError` and are excluded from `/api/eval/capabilities` until implemented.

### `app/eval_runner.py` (new)
- `_execute_eval(request)` async generator: task × repeat loop, generation via `_run_single_benchmark`, grading, persistence, cancellation, timeouts.
- `_stream_eval(...)` SSE wrapper with keepalive and background execution (mirror `_stream_chain_execution`).
- `_aggregate(...)` implementing the scoring formulas.

### `app/main.py`
- Pydantic request models for suite/task/eval-run CRUD.
- Routes listed above; `POST /api/eval/run` supports `stream=true` and sync.
- `GET /api/eval/capabilities` with a cached Docker probe (`docker info` with 5 s timeout, cache ~30 s).
- Pass `source="eval"` through to `_run_single_benchmark` (new optional parameter, default `"manual"`).

### `static/index.html`
- Quality tab button, `#panel-quality`, and eval modals (suite/task editor).

### `static/app.js`
- Tab wiring, capability banner, run controls, SSE progress, leaderboard rendering, radar chart, run drill-down, suite/task editor CRUD.

### `tests/test_graders.py` (new)
- Table-driven tests for every deterministic grader: happy path, boundary, malformed input, normalization, `detail` contents.

### `tests/test_eval_runner.py` (new)
- Fake OpenAI-compatible server (new handler class; do not import `_LLMHandler` to avoid class-state leakage) serving scripted responses per request.
- Tests: task × repeat execution order, grading + persistence, aggregate values, partial generation failure (errored repeats excluded), Docker-unavailable skip, cancellation, per-task timeout, SSE event sequence.

### `tests/test_eval_api.py` (new)
- Capabilities, suite/task CRUD validation, run (sync + streaming), runs list/detail/delete, leaderboard ordering and filtering, model card, 400/404 paths, seed idempotency (re-running `init_db` does not duplicate tasks).

### `README.md`
- New "Quality Benchmarking" section: concepts, graders, scoring formulas, API table, Quality tab usage, reproducibility caveats.

## Backward compatibility

- Existing tables, routes, presets, chain configs, and the speed benchmark are unchanged.
- `results.source` defaults to `'manual'`; existing rows are unaffected.
- `/api/results` and `/api/history` default to excluding `source='eval'`; passing `include_eval=true` restores everything.
- `_run_single_benchmark` gains an optional `source` parameter with default `'manual'`; all existing call sites keep identical behavior.
- `init_db()` seeds `starter-v1` only when absent, so existing DBs gain the suite without losing user data.

## Verification

1. `uv run pytest` — full suite green, including the untouched existing tests.
2. `GET /api/eval/capabilities` returns the grader list and Docker status.
3. Manual smoke: run `starter-v1` against a live endpoint with `repeats=1`; verify leaderboard row, category radar, drill-down reasons, and that History does not show eval rows by default.
4. Re-run `init_db()` twice; assert no duplicate suites/tasks.
5. Cancellation smoke: start an eval, cancel mid-run; run status is `cancelled`, completed task results persist.

## Phases

| Phase | Scope | Outcome |
|---|---|---|
| **1 (this request)** | Eval model, 9 deterministic graders, `starter-v1`, runner + repeats/SSE/cancel, aggregates (quality, pass@k, consistency), APIs, Quality tab | Real quality scores with no new dependencies |
| **2** | Separate judge endpoint role, `llm_judge` grader + rubrics, judge config UI, judge pass | Open-ended tasks gradable |
| **3** | Docker-only `code_tests`, `coding-v1` suite, capability gating | Coding capability measured safely |
| **4** | Human score overrides/calibration, regression view, export (JSON/CSV), quality trends | Long-term trustworthy tracking |

## Watch-outs

- **Do not mutate existing tables destructively.** Use the migration list; never rewrite `CREATE TABLE` for existing tables in a way that breaks old DBs.
- **Decode JSON columns before constructing dataclasses.** `sqlite3.Row` dicts carry raw JSON strings for `steps`, `expected`, `weights`, `aggregate`, `grader_detail`; use the decode helpers everywhere (mirror the `_row_to_benchmark_result` idempotency guard).
- **Generation failures are not quality failures.** Errored repeats are excluded from scoring and surfaced as `errors`; only successful responses are graded. Never silently score 0 for an infra failure.
- **Docker gating is mandatory.** `requires_docker` tasks must be skipped with a visible reason when Docker is unavailable; the coding category must not appear as 0.
- **Leaderboard comparability.** Filter/compare only within the same `suite_id` + `suite_version` + `weight_profile` (+ `judge_model` in Phase 2). Surface all four on the quality card.
- **Seeding idempotency.** Seed by suite `key` only when absent; never overwrite edits to seeded tasks.
- **History noise.** Eval runs create one `results` row per task × repeat; keep them out of History by default via `source`, and make the filter explicit in the UI.
- **SSE keepalive + background execution.** Long local generations must not be killed by client disconnects; reuse the chain pattern.
- **Cancellation.** Cancel the in-flight `_run_single_benchmark` task and skip remaining tasks; finalize the run record so it never stays `running`.
- **Statistical honesty.** Show `repeats`, `consistency` (null when `repeats == 1`), and `tasks_skipped`; warn when repeats < 3 or when categories are unavailable.
- **No judge in Phase 1.** `llm_judge` must not appear in capabilities until Phase 2, and no self-judging path is allowed (locked decision: separate judge endpoint only).
