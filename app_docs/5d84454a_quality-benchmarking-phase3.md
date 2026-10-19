# Quality Benchmarking — Phase 3: Docker-Only Code Execution

## What Changed and Why It Matters

Phases 1–2 could grade text answers but not code. Phase 3 adds the `code_tests` grader and a `coding-v1` suite: generated Python is executed against hidden unit tests inside a short-lived Docker container, never on the host. Coding tasks are skipped (not scored) when Docker or the configured image is unavailable, so a missing Docker installation cannot silently produce fake coding scores.

## Files Changed

### `app/code_runner.py` (new)
- `extract_code()` — first Python fenced block, else raw response.
- `_HARNESS` — loads `solution.py` and `tests.py`, discovers `test_*` functions, runs each, prints one JSON summary line.
- `run_tests(task, response)` — writes `solution.py`, `tests.py` (`from solution import *` + hidden tests), and `harness.py` to a temp dir; runs Docker; parses the harness output; returns a `GradeResult`.
- Docker contract:
  ```
  docker run --rm --pull never --name llm-bench-<id>
    --network none --read-only --cap-drop ALL
    --security-opt no-new-privileges
    --pids-limit 128 --memory 512m --memory-swap 512m --cpus 1
    --user 65534:65534 --tmpfs /tmp:rw,noexec,nosuid,size=16m
    --workdir /tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/src
    -v <tempdir>:/src:ro <image> python /src/harness.py
  ```
- Hard timeout (`expected.timeout_s`, default 20 s) kills the container; stdout/stderr capped at 8 KB.
- Scoring: `score = passed/total × max_score`; `passed = failed == 0`.
- Docker CLI failures (exit 125/126/127) raise `CodeRunnerError`; candidate crashes/no output become score-0 task failures.
- `docker_available()` and `docker_image_available()` probes cached for 30 s; image configurable via `LLM_BENCH_DOCKER_IMAGE` (default `python:3.11-slim`).

### `app/graders.py`
- `code_tests` added to `SUPPORTED_GRADERS` (implemented outside the synchronous registry, like `llm_judge`).

### `app/database.py`
- Seeded `coding-v1` suite with five Docker-only tasks: Fibonacci (iterative), reverse word order, two-sum indices, FizzBuzz list, and a palindrome bug-fix.
- `CODING_WEIGHTS` provides `equal` and `coding-heavy` profiles including the `coding` category.
- Idempotent seeding by suite key; existing DBs receive it on startup.

### `app/eval_runner.py`
- Docker gating covers `requires_docker` and `code_tests`.
- Missing image skips the task before generation (`docker_image_missing`).
- Code grading runs in a thread (`asyncio.to_thread`) and records `execution_backend="docker"`.
- `CodeRunnerError` is recorded as `code_error` and excluded from scoring.

### `app/main.py`
- `/api/eval/capabilities` adds `docker_image`, `docker_image_available`, and `phases.code_execution = true`.
- `code_tests` task validation: non-empty `expected.tests`, Python only; `requires_docker` is forced on.

### `static/index.html` / `static/app.js`
- Banner shows Docker + image readiness, including the exact `docker pull` command when the image is missing.
- **+ Code task** button opens the task editor with `code_tests` preselected, category `coding`, Docker required, and an expected-tests template.
- Changing a task's grader to `code_tests` auto-checks “Needs Docker”.
- Run drill-down shows tests passed/total, duration, image, failures, and truncated stdout/stderr.

### Tests
- `tests/test_code_runner.py` (new) — extraction, command flags, pass/partial/zero scoring, timeout + container kill, Docker/image failures, harness load errors, candidate crash, output truncation, file layout; optional real-Docker integration test (skipped when unavailable).
- `tests/test_eval_api.py` — `coding-v1` seed idempotency, task validation, Docker-unavailable skip, mocked code execution path.
- `tests/test_graders.py` — `code_tests` supported.

### `README.md`
- Docker prerequisite (`docker pull python:3.11-slim`), runner flags, scoring semantics, and security caveats.

### Compact live progress

Live eval progress is now collapsed by default:

- One row per task: name, `done/total` repeats, and status (`running`, `✓ score`, `✗ score`, `error`, or `skipped`).
- A **Show details** toggle expands the full per-repeat log (the previous behavior).
- On completion the summary line adds quality, graded, and skipped counts; the detail log stays collapsed.

## Verification

`uv run --extra dev pytest` → **124 passed, 1 skipped** (the real-Docker integration test is skipped when Docker/the image is unavailable).

Manual flow:
1. `docker pull python:3.11-slim`
2. Quality tab → Suite **Coding Suite**
3. Select endpoint/model → **Run Eval**
4. Open the run and expand a task to see test counts, failures, and container output.

## Phases

- **Phase 4** — human score overrides, regression view, export, quality trends.
