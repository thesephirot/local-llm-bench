# Quality Benchmarking — Phase 2: LLM-as-Judge

## What Changed and Why It Matters

Phase 1 could only grade tasks with deterministic answer checks. Open-ended tasks (explanations, summaries, advice) had no way to be scored. Phase 2 adds rubric-based **LLM-as-judge** grading using a separately configured judge endpoint/model, as locked in the design decisions:

- Candidate and judge are independent; the judge model is pinned and recorded per run.
- The judge is asked for strict JSON (`score` 1–5, `criteria_met`, `rationale`) at temperature 0.
- One repair retry is attempted when the verdict is not valid JSON or out of range.
- Judge failures are excluded from scoring and surfaced as `errors`, never silently scored 0.
- Runs judged by different models are flagged as not directly comparable.

## Files Changed

### `app/models.py`
- `EndpointConfig.is_judge` flag (default `False`).
- Existing `EvalRun.judge_endpoint_id` / `judge_model` and `EvalTask.rubric` are now populated and used.

### `app/judge.py` (new)
- `JudgeClient` — calls the judge endpoint's `/v1/chat/completions` with the task prompt, rubric, reference answer, and candidate response.
- `parse_verdict` — validates JSON, numeric score within `1..scale`, criteria list, and rationale.
- One repair retry on invalid verdicts; HTTP/network failures raise immediately (no retry).
- Maps the 1–5 score to `[0,1]` via `(score-1)/(scale-1)` and returns a `GradeResult` with judge details (`judge_score`, `scale`, `criteria_met`, `rationale`, `raw`, `attempts`, `judge_model`).
- Configurable via `LLM_BENCH_JUDGE_TIMEOUT_S` and `LLM_BENCH_JUDGE_MAX_TOKENS`.

### `app/graders.py`
- `llm_judge` is now a supported async grader (`ASYNC_GRADERS` / `SUPPORTED_GRADERS`), implemented outside the synchronous registry.
- `extract_json` exposed for judge verdict parsing; `code_tests` remains the Phase 3 stub.

### `app/eval_runner.py`
- Accepts `judge_endpoint` and `judge_model`, creates a `JudgeClient`, and records both on the run.
- `llm_judge` tasks are graded asynchronously; tasks with no judge configured are skipped with `judge_unavailable`.
- `JudgeError` produces a per-task `judge_error` and excludes that repeat from scoring.

### `app/database.py`
- `endpoints.is_judge` migration and CRUD; `list_judge_endpoints()`.

### `app/main.py`
- Endpoint create/update accept `is_judge`.
- Capabilities now advertise `llm_judge`, judge endpoints, and `phases.judge = True`.
- Task validation accepts `llm_judge`.
- Eval runs with judge tasks require a judge endpoint + model (400/404 otherwise) and pass them to the runner.
- Leaderboard accepts an optional `judge_model` filter.

### `static/index.html` / `static/app.js`
- Endpoint editor checkbox: **Use as judge endpoint**.
- Endpoint list shows a `judge` badge.
- Quality run controls: **Judge Endpoint** and **Judge Model** selectors (models fetched from the chosen judge endpoint).
- Run validation blocks judge-task suites without a judge selection.
- Capability banner shows judge endpoint count.
- Leaderboard warns when entries use different judge models.
- Drill-down shows judge score, rationale, and criteria met.
- Task editor labels the rubric as used by the judge.

### Tests
- `tests/test_judge.py` (new) — verdict parsing, score mapping, retry, HTTP failure, prompt contents, headers.
- `tests/test_eval_api.py` — judge endpoint flag/capabilities, judge-required validation, judge-scored run, retry, judge failure exclusion, leaderboard judge filter.
- `tests/test_eval_runner.py` — `judge_unavailable` skip path.
- `tests/test_graders.py` — registry now includes `llm_judge` as a supported async grader.

### Follow-up UI clarification

- Added a **Recent Runs** table to the Quality tab, listing every run for the selected suite (the leaderboard only shows the latest per model), with View and Delete actions.
- Added a judge hint under the run controls: when the selected suite has no `llm_judge` tasks, it states that the judge endpoint/model selection is unused and points to **+ Judge task**.
- `+ Judge task` opens the task editor with the `llm_judge` grader preselected.

### Judge blueprint suite

Added a seeded `judge-blueprint-v1` suite with one `llm_judge` task ("Explain Rayleigh scattering"), including a rubric and reference answer. It is seeded idempotently for existing DBs and is intended as a copyable blueprint:

- Select **Judge Blueprint** in the Quality tab.
- Choose any endpoint/model as the candidate.
- Choose the judge endpoint/model (the same endpoint/model works as a self-judge smoke test).
- Run and expand the task to see the judge score, rationale, and criteria met.

The UI warns before a self-judge run and marks such runs as `(self-judged)` in the run detail and Recent Runs list.

## Verification

`uv run --extra dev pytest` → **98 passed**.

Manual flow: mark an endpoint as judge → create a task with `llm_judge` + rubric/reference → select judge endpoint/model in Quality run controls → run → quality card shows the pinned judge model and drill-down shows the verdict.

## Phases

- **Phase 3** — Docker-only `code_tests` grader and `coding-v1` suite.
- **Phase 4** — human score overrides, regression view, export, quality trends.
