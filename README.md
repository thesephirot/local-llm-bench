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

- **Endpoint management** — add, edit, and delete OpenAI-compatible API endpoints (base URL, API key, extra headers)
- **Dynamic model listing** — fetches available models from any saved endpoint
- **14 benchmark presets** — Simple Echo, Code Generation, Logical Reasoning, Long Response, Translation, Math Word Problem, Trick Question, Instruction Following, Structured JSON, Context Memory, Open Question (Judge), Code Tests (Execution), Translation FR/DE (chrF)
- **Live streaming** — measures time-to-first-token, total time, and tokens/second
- **Result history** — all runs persisted in SQLite
- **Dark-themed UI** — single-page app with Tailwind CSS
- **Swap Configs (LlamaSwap-style)** — save named configurations bundling endpoint, model, preset, and parameters for one-click re-runs
- **Compare mode** — select ≥2 past results and compare latency, token count, and throughput side by side
- **Charts & Trends** — time-series visualization of benchmark metrics, groupable by day or hour
- **Custom presets** — create, edit, and delete benchmark prompts beyond the 14 shipped presets
- **Chain benchmarks** — run multiple swap configs sequentially with live SSE progress tracking
- **Error classification** — HTTP errors, timeouts, and network failures are categorized automatically
- **Quality grading (Phases 1–3)** — deterministic response quality scores (0.0–1.0) from eight built-in graders, rubric-based LLM-as-judge grading via any configured endpoint, sandboxed code-test execution, and chrF translation scoring
- **Quality analytics (Phase 4)** — quality-vs-speed scatter chart, per-preset quality aggregates, judge opinions on chain steps, and batch re-grading of stored results
- **CLI entry point** — run `llm-bench` after installation to start the dashboard directly
- **Start script** — `./start.sh` bootstraps dependencies and launches the server (foreground or `--bg`)

## Architecture

```
├── app/
│   ├── main.py        # FastAPI routes + benchmark runner
│   ├── database.py    # SQLite layer (endpoints, results, presets, swap_configs)
│   └── models.py      # Data classes
├── static/
│   ├── index.html     # Frontend (Tailwind CSS, no build step)
│   └── app.js         # Frontend logic
├── benchmarks.db      # Auto-created SQLite database
├── pyproject.toml     # Dependencies (uv) + CLI entry point (`llm-bench`)
└── uv.lock            # Locked dependency versions
```

### Database

The application uses a single SQLite file (`benchmarks.db`), auto-created on first run. Four tables are managed:

| Table | Description |
|---|---|
| `endpoints` | Saved API endpoint configurations |
| `results` | Benchmark run history with timing and token metrics |
| `presets` | User-defined and seeded benchmark prompts (14 shipped) |
| `swap_configs` | Named LlamaSwap-style saved configurations |
| `chain_runs` | Aggregated results for sequential chain benchmark executions |
| `chain_steps` | Per-step results within a chain run, including error classification |

No migration system is used; schema changes are handled via inline `ALTER TABLE` with graceful failure on duplicate columns.

The `results` table carries the quality columns (`quality_score`, `quality_max`, `quality_detail`, `grader_type`, and the Phase 2-reserved `judge_model`); the `presets` table carries the grading configuration (`grader`, `expected_answer`, `rubric`, and the Phase 3-reserved `test_cases`).

## Quality Grading (Phase 1)

Beyond timing metrics, successful benchmark runs are scored for **response quality**. Deterministic grading is synchronous — pure string parsing, no extra model call, no new dependencies. Scores range from `0.0` to `1.0` (`quality_max` is always `1.0`), and ungraded results keep `quality_score = NULL` so SQL `AVG()` aggregates only graded runs.

When a preset defines a grader, grading runs automatically after each successful benchmark — including chain benchmark steps (multi-step presets grade the final response).

### Graders

| Grader | Behaviour |
|---|---|
| `answer` | Known-answer check with a decisive ladder: an explicit answer statement ("the answer is X", "Answer: X") matches the expectation or fails outright; numeric expectations are decisive on the last number in the response; non-numeric expectations score 1.0 on a normalized substring hit; otherwise the fuzzy similarity between the expected text and the closest response sentence *is* the score (e.g. back-translation quality). |
| `contains` | All comma-separated `expected_answer` keywords present (case-insensitive) → 1.0, else the fraction found. |
| `json` | The first `{...}`/`[...]` block (or fenced code block tagged `json`) must parse → 1.0, else 0.0. With a `keys=a,b,c` rubric the parsed value must be an object containing those keys (score = found/required). |
| `length` | `rubric` with `min=<n>` / `max=<n>` character bounds → 1.0 within bounds, proportional partial credit outside. |
| `code` | Every fenced code block must parse as Python; score = parseable blocks / total blocks, 0.0 when no code is found. A fence-less response is accepted when it parses as Python wholesale. **With preset `test_cases`** (Phase 3), the extracted code is executed in a sandboxed subprocess against them: syntax errors gate the score to 0, otherwise the score is the test pass rate and per-test results land in `quality_detail.tests`. |
| `chrf` | chrF (character n-gram F-score, 1–6 grams, Popović 2015) between the response and the `expected_answer` reference — the standard machine-translation metric, implemented **sacrebleu-compatible** (macro-averaged P/R over populated n-gram orders; scores match `sacrebleu.sentence_chrf`). Identical → 1.0. |
| `refusal` | Refusal-phrase detection ("I can't", "I'm sorry, but", "as an AI", …) → 0.0 when refused, 1.0 otherwise. |

### Preset grading fields

| Field | Used by | Description |
|---|---|---|
| `grader` | all | `""`/`none` (ungraded), `answer`, `contains`, `json`, `length`, `code`, `refusal`, or `judge` (LLM-as-judge, Phase 2) |
| `expected_answer` | `answer`, `contains` | Expected answer text, or comma-separated keywords for `contains` |
| `rubric` | `length`, `json`, `judge` | Free-form config string: `min=<n>` / `max=<n>` character bounds for `length`, `keys=a,b,c` required JSON keys for `json`, grading criteria text for `judge` (empty → default rubric) |
| `test_cases` | `code` | JSON list of `{"call": "func(args)", "expected": "...", "match": "exact\|contains", "name": "optional"}` — executed against the model's code in a sandboxed subprocess (temp dir, `python -I`, CPU/memory/file-size rlimits, hard timeout). **Security note:** this is not container isolation — model code can still attempt network access; only run untrusted benchmarks on machines where that is acceptable. |

The shipped presets come with graders preconfigured: Simple Echo → `refusal`, Code Generation → `code`, Logical Reasoning → `answer` (expected `9`), Long Response → `length` (`min=1500`), Translation → `answer` (fuzzy back-translation scoring), Math Word Problem → `answer` (expected `12`), Trick Question → `answer` (bat-and-ball riddle, expected `5`), Instruction Following → `contains` (`resolver, cache, ttl`), Structured JSON → `json` (`keys=name,port,enabled,tags`), Context Memory → `answer` (two-turn conversation, expected the recalled name), Open Question (Judge) → `judge` (open-ended TCP/UDP explanation, needs a configured judge), Code Tests (Execution) → `code` with three executed test cases (is_palindrome), and Translation FR/DE → `chrf` against reference translations. New seed presets are added to existing databases on startup (tracked via a `meta.seed_version` marker, so deleted presets stay deleted); results can also be re-graded retroactively with `POST /api/grade/{result_id}`.

## Quality Grading (Phase 2): LLM-as-Judge

For open-ended prompts (essays, explanations, open questions), any configured endpoint can act as a **judge model** that grades responses against a rubric — a local strong model keeps everything offline.

- Set a preset's grader to `judge` and optionally give it a `rubric` (criteria text; empty → a default rubric scoring correctness, completeness, instruction-following, and clarity, each 1–10).
- Configure the judge once via the ⚙ **Judge** button (or `POST /api/judge`) — it is stored globally and reused for every judge-graded preset, including chain runs and retro-grading.
- Each judge-graded run adds one extra non-streaming LLM call (`temperature 0`), asking for a strict-JSON verdict: per-dimension 1–10 scores, an `overall`, and a short rationale. The verdict parser tolerates prose-wrapped, fenced, or plain-text (`8/10`) replies from weaker judge models.
- Results store `grader_type="judge"`, `judge_model`, and a `quality_detail` with normalized per-dimension scores (`dimensions`), the `rationale`, and the judge endpoint. The judge's opinion is visible in three places: the post-run summary card (right after a benchmark), the result detail modal (dimension bars + rationale), and as a tooltip on the History table's Quality column.
- Failures are non-destructive: an unreachable or garbage-talking judge leaves the benchmark ungraded (a retro-grade surfaces a 502 instead). Thinking models are handled: the judge call allows generous token/time budgets and falls back to `reasoning_content` when `content` is empty; if a verdict still can't be parsed, the raw reply is logged server-side. Use the ⚙ Judge → **Test** button to see exactly what the judge returns.

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/judge` | Current judge config (`{endpoint_id, model, endpoint_name}`, empty when unset) |
| `POST` | `/api/judge` | Set the judge endpoint + model; empty values disable judging |
| `POST` | `/api/test-judge` | Diagnostic probe: sends a tiny grading request and returns `{ok, verdict, raw_excerpt, error}` — use the ⚙ Judge → **Test** button when results come back ungraded |

## Quality Analytics (Phase 4)

- **Quality-vs-speed scatter** (Trends tab): one point per graded run, colored by model — the model-selection view. Sourced from `/api/history?limit=500`; rows without a score are excluded.
- **Quality by Preset** table (Dashboard): per-preset run count, avg quality, avg tok/s and latency (`summary.preset_stats`).
- **Chain step badges**: chain run cards show `· Q N%` per step when graded.
- **Batch re-grading**: `POST /api/regrade` re-scores stored results with their preset's *current* grader (matched by display name). Only successful results are graded; failed runs and graderless presets are skipped. Judge-graded presets make one LLM call per result — use `only_ungraded` or `preset`/`model` filters to keep runs short. The History **Re-grade All** button wraps this.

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
| `POST` | `/api/grade/{result_id}` | Re-grade a stored result with its preset's grader (404 when the preset or grader is missing; 502 when judge grading fails) |
| `POST` | `/api/regrade` | Batch re-grade stored results (`{preset?, model?, only_ungraded?, limit?}` → `{total, updated, skipped, failed, errors}`); judge presets make one LLM call per result |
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
- `quality_score` — deterministic response quality from the preset's grader, `0.0`–`1.0`; `null` when the result is ungraded
- `quality_max` — maximum possible quality score (always `1.0`)
- `quality_detail` — grader-specific detail object (extracted answer, found/missing keywords, syntax errors, …)
- `grader_type` — name of the grader that produced the score (`""` when ungraded)
- `judge_model` — reserved for Phase 2 LLM-as-judge grading (`""` in Phase 1)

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
