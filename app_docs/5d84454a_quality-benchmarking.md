# Quality Benchmarking — Phase 1

## What Changed and Why It Matters

The dashboard previously measured only speed (TTFT, latency, tok/s). A fluent but wrong answer scored the same as a correct one. Phase 1 adds an additive quality-evaluation layer: versioned task suites, deterministic graders, repeated runs, aggregate quality scores, and a dedicated Quality tab. The existing speed benchmark, presets, chains, and history behavior are unchanged.

### What ships

- **Four new tables** — `eval_suites`, `eval_tasks`, `eval_runs`, `eval_task_results` — plus an additive `results.source` column (`manual` | `chain` | `eval`). Eval generations are linked to their task results via `benchmark_result_id`.
- **Nine deterministic graders** (`app/graders.py`): `exact_match`, `contains_all`, `regex`, `numeric`, `multiple_choice`, `json_schema`, `list_match`, `keyword_f1`, `refusal_check`. Each returns a score, max score, pass verdict, and a human-readable `detail` reason.
- **Seeded `starter-v1` suite** — 15 tasks across instruction following, knowledge, reasoning, structured output, multilingual, long context, and safety, with `equal` and `coding-heavy` weight profiles. Seeding is idempotent by suite key and never overwrites user edits.
- **Eval runner** (`app/eval_runner.py`) — executes task × repeat, reuses `_run_single_benchmark` for generation (so TTFT/tok-s are captured), grades successful responses, persists every repeat, supports per-task timeouts, immediate cancellation, background execution, and SSE progress with keepalive.
- **Aggregation** — Quality Score (0–100), per-category scores, pass@k (grader verdict), consistency (`1 − mean(stdev)`; null when repeats = 1), median tok/s and TTFT, and quality-adjusted throughput. Failed generations are excluded from scoring and reported as `errors`; tasks with no graded repeats are reported as `tasks_skipped`.
- **API** — `/api/eval/capabilities`, suite/task CRUD, `/api/eval/run` (sync or SSE), status/cancel, runs list/detail/delete, versioned leaderboard, and model quality card.
- **Quality tab** — capability banner, suite/task editors, run controls, sortable leaderboard, radar chart + category bars, and per-task drill-down (prompt, expected spec, response, score, grader reason).

## Files Changed

### `app/models.py`
- Added `EvalSuite`, `EvalTask`, `EvalRun`, `EvalTaskResult` dataclasses.
- Added `BenchmarkResult.source` (default `"manual"`).

### `app/graders.py` (new)
- `GradeResult`, `GradeContext`, normalization/JSON/number/list helpers.
- Nine deterministic graders and the `GRADERS` registry; `llm_judge` and `code_tests` are explicit Phase 2/3 stubs and are not registered.

### `app/database.py`
- New `eval_*` tables, indexes, `results.source` migration, and idempotent `starter-v1` seeding (`DEFAULT_WEIGHTS`, `STARTER_V1_TASKS`).
- JSON decode helpers for suites/tasks/runs/task results.
- CRUD for suites, tasks, runs, and task results; versioned leaderboard (latest run per model within suite version + weight profile) and model history.
- Deleting an eval run/suite also deletes its linked benchmark rows.
- Speed-side queries (`summary`, `trends`, `best-worst`, `latest`, filtered results/history) exclude `source='eval'` by default; `include_eval=true` opts in. `delete_all_results` keeps eval-linked rows.

### `app/eval_runner.py` (new)
- `_execute_eval` async generator: suite/task loading, Docker gating for `requires_docker`, repeats, per-task timeout, cancellation race, grading, persistence, aggregation, and failed-run finalization.
- `_stream_eval` SSE relay with 15 s keepalives and background execution; `cancel_eval`, `eval_status`, cached `docker_available()` probe.

### `app/main.py`
- Eval request schemas and routes; capability probe; `include_eval` query params; `source` parameter threaded through `_run_single_benchmark` (chain runs pass `"chain"`, eval runs pass `"eval"`).

### `static/index.html` / `static/app.js`
- New Quality tab/panel and suite/task modals.
- Run controls (suite, endpoint, model, repeats, temperature, max tokens, weight profile), SSE progress, leaderboard, radar chart, run drill-down, suite/task CRUD, and Docker capability banner.

### Tests
- `tests/test_graders.py` — table-driven coverage for all nine graders.
- `tests/test_eval_runner.py` — multi-step context, repeat ordering/persistence, SSE framing, per-task timeout, cancellation.
- `tests/test_eval_api.py` — capabilities, seed idempotency, suite/task CRUD and validation, run scoring, leaderboard latest-per-model, model card, history filtering, partial failure, Docker skip, delete cleanup.

### `README.md`
- New Quality Benchmarking section, API table, schema table, and scoring formulas.

## Verification

- `uv run --extra dev pytest` → **80 passed** (39 pre-existing + 41 new).
- Seeded `starter-v1` graded **100.0** end-to-end against a scripted fake server using correct answers for all 15 tasks.
- Existing speed/chain tests untouched and green, proving backward compatibility.

## Phases

- **Phase 2** — separate judge endpoint, `llm_judge` rubric grader, judge config UI.
- **Phase 3** — Docker-only `code_tests` grader and `coding-v1` suite.
- **Phase 4** — human score overrides, regression view, export, quality trends.
