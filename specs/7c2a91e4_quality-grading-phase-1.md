# Plan: Response Quality Grading — Phase 1 (Foundation + Deterministic Graders)

## Goal

Measure the **quality** of LLM responses, not just speed. After a successful
benchmark run, the response is scored by a deterministic grader and the score is
stored alongside the timing metrics, flowing into history, compare, summary,
trends, and the UI. No new runtime dependencies; no LLM-as-judge yet (Phase 2).

## Current state

- `app/main.py` `_run_single_benchmark()` streams the response, records timing
  metrics (`total_time_ms`, `time_to_first_token_ms`, `tokens_per_second`,
  token counts) and persists via `db.save_result`. Responses are stored but
  never evaluated.
- `app/database.py` manages SQLite with inline `ALTER TABLE` migrations. The
  `results` and `presets` tables have no quality-related columns.
- `app/models.py` dataclasses are constructed from raw row dicts
  (`BenchmarkResult(**d)`, `PromptPreset(**d)`), so every new DB column must
  have a matching dataclass field or row decoding breaks.
- Presets are user-editable with multi-step support; `_run_single_benchmark`
  receives `preset_name` (display name) and `preset_steps` only — grading
  config must be threaded through separately.
- Stale `__pycache__` remnants (`graders`, `judge`, `eval_runner`) are from a
  previous experiment; no such modules exist in `app/` today.

## Design

### Scoring model

- Every grader returns a score in **0.0–1.0** (`quality_max` is always `1.0`).
- `quality_score` is **NULL** in the DB when a result is not graded (so SQL
  `AVG()` aggregates only graded runs). `grader_type` is `''` when ungraded.
- Multi-step presets grade the **final** response (`result.response`).
- Grading config lives on the preset:
  - `grader` — grader name, one of `''`/`none` (ungraded), `answer`,
    `contains`, `json`, `length`, `code`, `refusal`
  - `expected_answer` — for `answer` (expected answer) and `contains`
    (comma-separated keywords)
  - `rubric` — free-form config string; Phase 1 uses it for `length`
    (`min=<n>`, `max=<n>`, e.g. `"min=1500"`); reserved for the Phase 2 judge
  - `test_cases` — JSON list, reserved for Phase 3 code execution (stored but
    unused in Phase 1)
- Grading happens automatically after a successful run whenever the preset
  defines a grader, in both `/api/run` and chain runs (both funnel through
  `_run_single_benchmark`).

### Graders (`app/graders.py`, new module)

| Grader | Behaviour |
|---|---|
| `answer` | Decisive ladder: (1) explicit answer statement ("answer is X", "Answer: X", final "X is the answer") matching expected (normalized or numeric) → 1.0, mismatch → 0.0; (2) expected is numeric and equals the last number in the response → 1.0 else 0.0; (3) non-numeric expected: normalized substring hit → 1.0; (4) fuzzy fallback: best `difflib.SequenceMatcher` ratio between expected and any response line/sentence — that ratio is the score. |
| `contains` | All comma-separated keywords (case-insensitive) present → 1.0, else fraction found. |
| `json` | Extract first `{...}`/`[...]` block and `json.loads` it → 1.0, else 0.0. |
| `length` | `rubric` parsable `min=`/`max=` (chars). In bounds → 1.0; `len/min` or `max/len` partial credit below 1.0. |
| `code` | Extract fenced code blocks; each Python block must `ast.parse`. Score = parseable blocks / total blocks; 0.0 when no code found. |
| `refusal` | Refusal-phrase detection ("I can't", "I'm sorry, but", "as an AI", …) → 0.0 when refused, 1.0 otherwise. |

### Seed preset upgrades

The 5 shipped presets gain graders: `simple` → `refusal`, `code` → `code`,
`reasoning` → `answer` (expected `9`), `long` → `length` (`min=1500`),
`translation` → `answer` (expected the original sentence — the fuzzy ladder
scores the back-translation quality). On init, seed keys whose stored `grader`
column is empty are backfilled; presets a user has already graded (including
explicit `none`) are left untouched.

### Schema (inline `ALTER TABLE`, per project convention)

```sql
ALTER TABLE results ADD COLUMN quality_score REAL;                -- NULL = ungraded
ALTER TABLE results ADD COLUMN quality_max REAL NOT NULL DEFAULT 1.0;
ALTER TABLE results ADD COLUMN quality_detail TEXT;               -- JSON object
ALTER TABLE results ADD COLUMN grader_type TEXT NOT NULL DEFAULT '';
ALTER TABLE results ADD COLUMN judge_model TEXT NOT NULL DEFAULT '';  -- Phase 2
ALTER TABLE presets ADD COLUMN grader TEXT NOT NULL DEFAULT '';
ALTER TABLE presets ADD COLUMN expected_answer TEXT NOT NULL DEFAULT '';
ALTER TABLE presets ADD COLUMN rubric TEXT NOT NULL DEFAULT '';
ALTER TABLE presets ADD COLUMN test_cases TEXT NOT NULL DEFAULT '[]';
```

`judge_model` is added now to avoid a second migration in Phase 2.

## Changes

1. **`app/graders.py` (new)** — `grade_response(response, grader,
   expected_answer="", rubric="") -> dict | None` returning
   `{"score": float, "grader": str, "detail": dict}`; `None` for unknown/empty
   grader. Pure functions, no I/O.
2. **`app/models.py`** — `BenchmarkResult` gains `quality_score: float | None`,
   `quality_max: float = 1.0`, `quality_detail: dict | None`,
   `grader_type: str = ""`, `judge_model: str = ""`. `PromptPreset` gains
   `grader`, `expected_answer`, `rubric: str = ""` and
   `test_cases: list = []`.
3. **`app/database.py`**
   - Migration columns above; backfill seed-preset graders.
   - `save_result` / `_row_to_benchmark_result` write/read the new columns
     (`quality_detail` JSON-encoded in the DB, dict in the dataclass).
   - `save_preset` / `_row_to_preset` / `presets_as_dict` carry the grading
     fields (`test_cases` JSON-encoded like `steps`).
   - `list_results_compact` and `list_results_history` include
     `quality_score` / `grader_type`.
   - `get_summary` adds overall `avg_quality` and per-model `avg_quality`
     (None when no graded runs). `get_trends` adds `avg_quality` per period.
   - New `update_result_quality(result_id, score, detail, grader_type)` for
     retroactive grading.
4. **`app/main.py`**
   - `_run_single_benchmark` gains a `preset_grading: dict | None = None`
     parameter (`{"grader": …, "expected_answer": …, "rubric": …}`); after a
     successful run it grades and populates the quality fields before saving.
     `/api/run` and `_execute_chain` pass it from the preset.
   - `PresetCreate`/`PresetUpdate` gain the grading fields; create/update
     routes persist them.
   - New `POST /api/grade/{result_id}`: re-grades a stored result against its
     preset (matched by display name) and persists; 404 when the preset or
     grader is missing.
5. **`static/`** — History table gains a sortable Quality column; detail modal
   shows score + grader detail; dashboard stat card + model-table column show
   avg quality; compare cards include quality; Trends gains a quality line
   chart; preset modal gains grader/expected-answer/rubric inputs.
6. **`README.md`** — quality section, new columns, `/api/grade` docs.
7. **Tests** — `tests/test_graders.py` (grader unit tests), additions to
   `tests/test_database.py` (quality round-trip, seed backfill), and
   `tests/test_quality_api.py` (grading on `/api/run`, retro-grade endpoint,
   preset grading fields via API).

## Out of scope (later phases)

- LLM-as-judge grading (Phase 2 — `judge_model` column is reserved).
- Sandboxed code execution against `test_cases` and chrF translation scoring
  (Phase 3).
- Quality-vs-speed scatter chart, per-preset quality breakdowns in chains
  (Phase 4).
- Batch re-grading of all stored results.

## Verification

1. `uv run pytest` — all existing + new tests pass.
2. `uv run python -c "from app import graders; print(graders.grade_response('The answer is 9.', 'answer', expected_answer='9'))"` → score 1.0.
3. Start the app, run a benchmark against the `reasoning` preset: the stored
   result shows a quality score and the History table shows the Quality column.
