# LLM Benchmark Dashboard

A lightweight dashboard for benchmarking OpenAI-compatible LLM endpoints. Save endpoint configs, pick models, run preset benchmarks, and view results — all from a clean browser UI.

## Quick Start

The easiest way to run the dashboard is the start script (installs dependencies automatically on first run):

```bash
./start.sh          # foreground, http://127.0.0.1:9090
./start.sh --bg     # background, logs to /tmp/llm-bench.log
```

Override the bind address with environment variables:

```bash
HOST=0.0.0.0 PORT=8080 ./start.sh
```

Or start it manually:

```bash
# Install dependencies (one-time)
uv sync

# Start the server
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 9090
```

You can also use the CLI entry point (available after `uv sync`):

```bash
llm-bench
```

> The `llm-bench` command is defined in `pyproject.toml` as `[project.scripts]` and delegates to `app.main:main`.

Then open **http://localhost:9090** in your browser.

> **Security note:** the app has no authentication and serves stored API keys
> to any client that can reach it. Bind to `127.0.0.1` (the default) unless
> you understand the exposure of `--host 0.0.0.0`.

### Background mode

Use `./start.sh --bg` (logs to `/tmp/llm-bench.log`), or manually:

```bash
nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 9090 > /tmp/uvicorn.log 2>&1 &
```

### Development

```bash
# Install test dependencies and run the test suite
uv sync --extra dev
uv run pytest
```

## Features

- **Endpoint management** — add, edit, and delete OpenAI-compatible API endpoints (base URL, API key, extra headers, judge role)
- **Dynamic model listing** — fetches available models from any saved endpoint
- **5 benchmark presets** — Simple Echo, Code Generation, Logical Reasoning, Long Response, Translation
- **Live streaming** — measures time-to-first-token, total time, and tokens/second
- **Result history** — all runs persisted in SQLite
- **Dark-themed UI** — single-page app with Tailwind CSS
- **Swap Configs (LlamaSwap-style)** — save named configurations bundling endpoint, model, preset, and parameters for one-click re-runs
- **Compare mode** — select ≥2 past results and compare latency, token count, and throughput side by side
- **Charts & Trends** — time-series visualization of benchmark metrics, groupable by day or hour
- **Custom presets** — create, edit, and delete benchmark prompts beyond the 5 shipped presets
- **Chain benchmarks** — run multiple swap configs sequentially with live SSE progress tracking
- **Quality benchmarks** — versioned graded suites, deterministic graders, per-capability quality scores, pass@k, consistency, and a Quality tab with leaderboard + drill-down
- **LLM-as-judge grading** — flag an endpoint as a judge, score open-ended tasks against a rubric, and pin the judge model per run
- **Docker-only code execution** — grade generated Python against hidden unit tests inside a locked-down container; coding tasks are skipped when Docker is unavailable
- **Human overrides** — record a reviewer score and note alongside the automatic score; run aggregates recompute immediately
- **Regression comparison** — compare a run with the previous run for the same model/suite/version/profile
- **Export & quality trends** — download a run as JSON or CSV, and chart quality over time per model
- **Error classification** — HTTP errors, timeouts, and network failures are categorized automatically
- **CLI entry point** — run `llm-bench` after installation to start the dashboard directly
- **Start script** — `./start.sh` bootstraps dependencies and launches the server (foreground or `--bg`)

## Architecture

```
├── app/
│   ├── main.py        # FastAPI routes + benchmark runner
│   ├── eval_runner.py # Quality eval execution + aggregation
│   ├── graders.py     # Deterministic graders + registry
│   ├── database.py    # SQLite layer (endpoints, results, presets, eval suites)
│   └── models.py      # Data classes
├── static/
│   ├── index.html     # Frontend (Tailwind CSS, no build step)
│   └── app.js         # Frontend logic
├── benchmarks.db      # Auto-created SQLite database
├── pyproject.toml     # Dependencies (uv) + CLI entry point (`llm-bench`)
└── uv.lock            # Locked dependency versions
```

### Database

The application uses a single SQLite file (`benchmarks.db`), auto-created on first run. The following tables are managed:

| Table | Description |
|---|---|
| `endpoints` | Saved API endpoint configurations |
| `results` | Benchmark run history with timing and token metrics |
| `presets` | User-defined and seeded benchmark prompts (5 shipped) |
| `chain_configs` | Named chain configurations bundling endpoint, models, preset and parameters |
| `chain_runs` | Aggregated results for sequential chain benchmark executions |
| `chain_steps` | Per-step results within a chain run, including error classification |
| `eval_suites` | Versioned quality suites with per-category weight profiles |
| `eval_tasks` | Graded tasks (prompt, category, grader, expected spec, weight) |
| `eval_runs` | One model × suite × repeats run with aggregate quality metrics |
| `eval_task_results` | Per-task, per-repeat score, pass flag, grader detail, speed link |

No migration system is used; schema changes are handled via inline `ALTER TABLE` with graceful failure on duplicate columns.

## API Endpoints

### Presets

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/presets` | List benchmark presets |
| `POST` | `/api/presets` | Create a new preset |
| `PUT` | `/api/presets/{preset_id}` | Update an existing preset |
| `DELETE` | `/api/presets/{preset_id}` | Delete a preset |

### Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/endpoints` | List saved endpoints |
| `POST` | `/api/endpoints` | Create an endpoint |
| `PUT` | `/api/endpoints/{ep_id}` | Update an endpoint |
| `DELETE` | `/api/endpoints/{ep_id}` | Delete an endpoint |

### Models

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/models?endpoint_id=…` | Fetch available models from an endpoint |

### Swap Configs

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/swap-configs` | List saved swap configurations |
| `POST` | `/api/swap-configs` | Create a swap configuration |
| `PUT` | `/api/swap-configs/{cfg_id}` | Update a swap configuration |
| `DELETE` | `/api/swap-configs/{cfg_id}` | Delete a swap configuration |

### Benchmark

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/run` | Run a benchmark |

### Results

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/results` | List past results (filterable) |
| `GET` | `/api/results/{result_id}` | Get a single result by ID |
| `DELETE` | `/api/results/{result_id}` | Delete a result |
| `DELETE` | `/api/results` | Delete all results |

### History

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/history` | Compact result history (filterable, no prompt/response bodies) |

### Compare

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/compare` | Compare ≥2 results side by side |

### Summary & Trends

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/summary` | Aggregate summary statistics |
| `GET` | `/api/latest` | 20 most recent results (compact) |
| `GET` | `/api/trends` | Time-series trend data, groupable by day or hour |
| `GET` | `/api/best-worst` | Best and worst runs across key metrics |

### Chain Benchmarks

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/run-chain?stream=true` | Run chain with SSE streaming progress |
| `POST` | `/api/run-chain` | Run chain synchronously, returns final result |
| `GET` | `/api/chains` | List all chain runs |
| `GET` | `/api/chains/{chain_id}` | Get a specific chain run with step details |
| `DELETE` | `/api/chains/{chain_id}` | Delete a chain run and its steps |

### Quality Evaluation

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/eval/capabilities` | Available graders, Docker status, weight profiles |
| `GET` | `/api/eval/suites` | List suites with task counts |
| `POST` | `/api/eval/suites` | Create a suite |
| `PUT` | `/api/eval/suites/{id}` | Update a suite |
| `DELETE` | `/api/eval/suites/{id}` | Delete a suite, its tasks and runs |
| `GET` | `/api/eval/suites/{id}/tasks` | List tasks in a suite |
| `POST` | `/api/eval/suites/{id}/tasks` | Create a task |
| `PUT` | `/api/eval/tasks/{id}` | Update a task |
| `DELETE` | `/api/eval/tasks/{id}` | Delete a task |
| `POST` | `/api/eval/run?stream=true` | Run a suite (SSE progress or sync) |
| `GET` | `/api/eval/status` | Active eval runs |
| `POST` | `/api/eval/runs/{id}/cancel` | Cancel a running eval |
| `GET` | `/api/eval/runs` | List eval runs (filter by suite/model) |
| `GET` | `/api/eval/runs/{id}` | Run detail with task results |
| `DELETE` | `/api/eval/runs/{id}` | Delete an eval run |
| `GET` | `/api/eval/leaderboard?suite_id=&judge_model=` | Latest run per model, ranked by quality |
| `GET` | `/api/eval/models/{model}` | Quality card + run history for a model |
| `POST` | `/api/eval/task-results/{id}/override` | Set a human override score (0–1) and note |
| `DELETE` | `/api/eval/task-results/{id}/override` | Clear a human override |
| `GET` | `/api/eval/runs/{id}/compare-previous` | Delta vs the previous run for the same model/suite/version/profile |
| `GET` | `/api/eval/runs/{id}/export?format=json|csv` | Download the run and task results |
| `GET` | `/api/eval/trends?suite_id=` | Chronological quality points per model |

The chain benchmark feature executes multiple swap configs in sequence, one after another. Each step can succeed or fail independently — partial failures do not abort the entire chain. SSE streaming (`?stream=true`) yields real-time events (`start`, `step`, `complete`, `error`) as each step completes.

#### Request

`POST /api/run-chain` accepts a JSON body:

```json
{
  "config_ids": ["cfg-abc123", "cfg-def456"]
}
```

#### Response (non-streaming)

```json
{
  "id": "chain-run-id",
  "total_steps": 2,
  "completed_steps": 1,
  "failed_steps": 1,
  "started_at": "2025-01-01T00:00:00",
  "finished_at": "2025-01-01T00:01:30",
  "steps": [
    {
      "step_index": 0,
      "config_id": "cfg-abc123",
      "config_name": "My Config",
      "model": "meta-llama/llama-3-70b",
      "success": true,
      "error": "",
      "error_category": null,
      "status_code": null,
      "benchmark_result": {
        "id": "result-id",
        "tokens_per_second": 42.5,
        "total_time_ms": 3200,
        "completion_tokens": 136
      }
    },
    {
      "step_index": 1,
      "config_id": "cfg-def456",
      "config_name": "Second Config",
      "model": "gpt-4",
      "success": false,
      "error": "Rate limited",
      "error_category": "http_error",
      "status_code": 429,
      "benchmark_result": null
    }
  ]
}
```

#### SSE Events (streaming)

| Event | Data |
|---|---|
| `start` | `{"chain_id": "..."}` |
| `step` | Step result with benchmark metrics or error info |
| `complete` | `{"completed_steps": N, "failed_steps": M}` |
| `error` | `{"message": "..."}` |

## Quality Benchmarking

Speed runs answer "how fast?"; quality runs answer "how good?". Quality is an additive layer — presets, chain configs, and the speed dashboard are unchanged.

### Concepts

- **Suite** — a versioned bundle of tasks with per-category weight profiles (`equal`, `coding-heavy`). Three suites are seeded: `starter-v1` (15 deterministic tasks across instruction following, knowledge, reasoning, structured output, multilingual, long context, and safety), `judge-blueprint-v1` (one `llm_judge` task demonstrating rubric-based grading), and `coding-v1` (five Docker-only Python coding tasks graded by hidden unit tests).
- **Task** — one or more prompt steps, a capability category, a grader, and an expected spec/rubric.
- **Run** — one model × one suite × N repeats (default 3, temperature 0). Each repeat is generated through the normal streaming path, graded, and persisted.

### Graders

Deterministic graders are pure functions: `exact_match`, `contains_all`, `regex`, `numeric`, `multiple_choice`, `json_schema`, `list_match`, `keyword_f1`, `refusal_check`.

`refusal_check` normalizes typographic quotes, so a model saying "I can’t…" is detected the same as "I can't…".

`llm_judge` scores open-ended responses against a rubric using a **separately configured judge endpoint/model**. Mark an endpoint as a judge in the endpoint editor, then select the judge endpoint and model in the Quality run controls. The judge is called at temperature 0 and asked for strict JSON (`score` 1–5, `criteria_met`, `rationale`); one repair retry is attempted on invalid JSON. The judge model is recorded on the run and shown on the quality card; the leaderboard warns when runs use different judge models. The UI warns and asks for confirmation when the same endpoint/model is selected as both candidate and judge (self-judging), which is useful as a smoke test but not an independent verdict. Judge failures are excluded from scoring and reported as `errors`.

`code_tests` grades generated Python against hidden unit tests inside a short-lived Docker container. Docker is the security boundary — code is never executed on the host. Tasks are skipped (not scored) when Docker or the runner image is unavailable.

### Code execution

Prerequisites:

```bash
docker pull python:3.11-slim
```

Override the image with `LLM_BENCH_DOCKER_IMAGE`. The runner uses:

```
--network none --read-only --cap-drop ALL --security-opt no-new-privileges
--pids-limit 128 --memory 512m --memory-swap 512m --cpus 1
--user 65534:65534 --tmpfs /tmp:rw,noexec,nosuid,size=16m
-v <tempdir>:/src:ro
```

- Hidden tests are plain Python `test_*` functions using stdlib assertions (no network, no pip).
- Partial credit: score = passed tests / total tests; a task passes only when all tests pass.
- Per-task timeout (default 20 s) kills the container.
- Docker/image failures are reported as task errors and excluded from scoring; candidate crashes/test failures count as task failures.

> **Security note:** Docker's daemon is root-equivalent. Use rootless Docker where possible. The container limits above reduce risk but do not eliminate kernel-level escape risk — only run models you trust enough to execute untrusted code.

### Scoring

```
task_score       = score / max_score                     (0..1)
category_score   = Σ(weight × task_score) / Σ(weight)
quality_score    = 100 × Σ(profile_weight × category) / Σ(profile_weight)
pass@k           = tasks with any repeat passed by the grader / graded tasks
consistency      = 1 − mean(stdev of repeat scores)      (null when repeats = 1)
```

Failed generations are excluded from scoring and reported as `errors`; tasks with no graded repeats are reported as `tasks_skipped`. Comparability requires the same suite version, weight profile, repeats, and judge model; the judge model is pinned per run.

Human overrides are stored separately (`override_score`, `override_note`, `override_at`) and take precedence over the automatic normalized score when aggregating a run. Clearing an override restores the automatic score. The run detail shows a **Compared to previous run** block with quality/category deltas and flagged regressions (drop ≥ 20 percentage points, or a task that passed before and fails now). Runs can be exported as JSON or CSV, and the Quality tab charts quality over time per model.

### Quality tab

The **Quality** tab provides suite/task editing, run controls, a sortable leaderboard, a radar chart of category scores, a **Recent Runs** list (every run for the selected suite — the leaderboard intentionally shows only the latest run per model), compact live progress (one row per task with name, repeat count, and status; expand **Show details** for the per-repeat log), and a per-task drill-down showing the prompt, expected spec, actual response, score, grader reason, and, for `llm_judge` tasks only, the judge score, rationale, and criteria met. Deterministic tasks show their grader reason instead. If a suite has no `llm_judge` tasks, the run controls note that the judge selection is unused; use **+ Judge task** to add one. Eval-created benchmark rows use `source='eval'` and are excluded from History, Dashboard, and Trends by default; pass `include_eval=true` to `/api/results` or `/api/history` to include them.

## Query Parameters

### `/api/results` and `/api/history`

| Parameter | Type | Default | Description |
|---|---|---|---|
| `limit` | int | `200` | Maximum number of results to return |
| `model` | str | — | Filter by model name |
| `preset` | str | — | Filter by preset name |
| `from_date` | str (ISO) | — | Include results on or after this date |
| `to_date` | str (ISO) | — | Include results on or before this date |

`/api/history` additionally accepts `endpoint` (str) to filter by endpoint ID.

### `/api/trends`

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` | str | — | Filter by model name |
| `preset` | str | — | Filter by preset name |
| `endpoint` | str | — | Filter by endpoint ID |
| `from_date` | str (ISO) | — | Include results on or after this date |
| `to_date` | str (ISO) | — | Include results on or before this date |
| `group_by` | str | `day` | Group results by `day` or `hour` |

### `/api/models`

| Parameter | Type | Required | Description |
|---|---|---|---|
| `endpoint_id` | str | Yes | ID of the endpoint to fetch models from |

## Benchmark Run

### Request

`POST /api/run` accepts a JSON body:

```json
{
  "endpoint_id": "abc-123",
  "model": "gpt-4",
  "preset": "code",
  "max_tokens": 2048,
  "temperature": 0.7
}
```

### Response

The response is the full `BenchmarkResult` object, including:

- `success` — `false` when the run failed (HTTP error, timeout, network); failed runs are persisted but excluded from summary/trend statistics
- `error` / `error_category` / `status_code` — failure details (`error_category` is one of `http_error`, `timeout`, `network`, `other`)
- `total_time_ms` — total request duration in milliseconds
- `time_to_first_token_ms` — time until the first token was received
- `tokens_per_second` — generation throughput (excludes prompt processing time)
- `completion_tokens` — number of generated tokens
- `prompt_tokens` — number of prompt tokens
- `output_length` — character length of the generated output
- `tokens_estimated` — `true` when the server did not return a `usage` chunk and token counts fell back to a character-based estimate (the runner requests `stream_options.include_usage`, so counts are exact on servers that support it)

## Requirements

- Python 3.11+
- [`uv`](https://github.com/astral-sh/uv) for dependency management

### Dependencies

| Package | Version | Purpose |
|---|---|---|
| `fastapi` | `>=0.115` | Web framework |
| `uvicorn[standard]` | `>=0.34` | ASGI server |
| `httpx` | `>=0.28` | Async HTTP client for LLM calls |
| `pydantic` | `>=2.10` | Request/response validation |
