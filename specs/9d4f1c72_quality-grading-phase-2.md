# Plan: Quality Grading Phase 2 — LLM-as-Judge

## Goal

Add rubric-based **LLM-as-judge** grading for open-ended presets, using any
configured endpoint as the judge model (local strong model keeps everything
offline). Complements the Phase 1 deterministic graders; the `judge_model`
column reserved in Phase 1 now becomes active.

## Design

### Opt-in via preset grader

A preset with `grader: "judge"` is graded by the judge model instead of a
deterministic grader. `preset.rubric` carries the judge criteria (free text);
when empty, a sensible default rubric (correctness, completeness,
instruction-following, clarity, each 1–10) is used. Grading stays automatic on
every successful run (including chains) and on retro-grade.

### Judge configuration (global)

The judge is just another configured endpoint + model, stored in the `meta`
table (`judge_endpoint_id`, `judge_model`) that Phase 1 introduced:

- `GET /api/judge` → `{"endpoint_id","model","endpoint_name"}` (empty strings
  when unset)
- `POST /api/judge` `{"endpoint_id","model"}` → validates the endpoint exists
  (404 otherwise); empty `endpoint_id` or `model` clears the config
- `database.get_judge_config() -> dict | None`,
  `save_judge_config(endpoint_id, model)`, `clear_judge_config()` — defensive
  against a missing `meta` table

### Judge call (`app/judge.py`, new module — pure functions)

- `DEFAULT_RUBRIC` — default criteria text
- `build_judge_prompt(transcript: str, rubric: str = "") -> str` — instructs a
  1–10 scale per dimension plus `overall`, strict-JSON-only verdict:
  `{"scores": {"<dim>": <1-10>}, "overall": <1-10>, "rationale": "..."}`
- `parse_verdict(text: str) -> dict | None` — tolerant parsing for weak local
  judges: (1) first `{...}` block `json.loads` (2) `"overall": <n>` regex
  (3) `N / 10`-style fallback. Returns
  `{"overall": float 0..1, "dimensions": dict[str, float], " rationale": str}`
  or `None`. Normalization: values > 10 → /100, else /10; clamped to 0..1.

`app/main.py` builds the transcript from `result.steps` (`USER:`/`ASSISTANT:`
lines) or `prompt`/`response` for single-step runs, then:

- `_judge_grade(result, grading) -> dict | None` (async): resolves the judge
  config via `db.get_judge_config()` (None → ungraded), POSTs non-streaming
  `{"model", "messages", "temperature": 0, "max_tokens": 600}` to
  `_api_url(base, "chat/completions")` with the endpoint's auth headers and a
  120 s read timeout, parses the verdict. Any failure → `None` + warning log;
  a judge failure must never fail the benchmark itself. On success:
  `{"score": overall, "detail": {"dimensions", "rationale", "judge_model",
  "judge_endpoint"}}`.
- The grading block in `_run_single_benchmark` dispatches: `grader == "judge"`
  → `await _judge_grade(...)`, else the Phase 1 `graders.grade_response` path.
- `POST /api/grade/{result_id}` gains the same judge branch; a judge failure
  there surfaces as **502** with a clear message (inline runs just stay
  ungraded).
- Shared `_endpoint_headers(ep)` helper extracted from the duplicated
  api-key/extra-headers logic and used by the judge call.

### Results

`grader_type="judge"`, `judge_model=<model id>`, `quality_score=overall`,
`quality_detail={"dimensions", "rationale", "judge_model", "judge_endpoint"}`.
No schema migration needed.

## Changes

1. `app/judge.py` (new) + `tests/test_judge.py` (new) — prompt builder,
   tolerant verdict parser, unit tests.
2. `app/database.py` — judge-config CRUD on the `meta` table.
3. `app/main.py` — `/api/judge` routes, `_endpoint_headers`, `_judge_grade`,
   grading dispatch, judge branch in the retro-grade endpoint.
4. `static/` — ⚙ Judge button + config modal (endpoint/model pickers),
   `judge` option + hint in the preset grader select, judge badge in the
   preset list, judge-aware quality detail rendering, cache-bust v=9.
5. `tests/test_judge_api.py` (new) — API integration with separate fake
   benchmark/judge servers.
6. `README.md` — Phase 2 section.

## Out of scope

- Pairwise/position-bias judging, judge ensembles, per-run judge override
  (the global config covers the single-user dashboard), cost accounting.

## Verification

1. `uv run pytest` — all tests pass.
2. Configure a judge (`POST /api/judge`), set a preset's grader to `judge`,
   run a benchmark: result arrives graded with `judge_model` set and the
   detail modal shows per-dimension scores + rationale.
