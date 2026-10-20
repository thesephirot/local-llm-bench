# Plan: Phase 4 — Quality Analytics

## Goal

Make the collected quality data *actionable*: a quality-vs-speed tradeoff
scatter (the model-selection view), per-preset quality aggregates, judge
opinions on chain steps, and batch re-grading of stored results. All grading
machinery from Phases 1–3 is reused; no new grading logic.

## Changes

### 1. Quality-vs-speed scatter (Trends tab)

Chart.js scatter (`chartScatter`): x = tokens/sec, y = quality %, one point
per graded result, one colored dataset per model (shared palette), point
`title`-like tooltip via Chart.js tooltip callbacks showing model, preset and
score. Data source: `/api/history?limit=500` (already carries
`tokens_per_second` + `quality_score`); only rows with `quality_score != null`.
Caption shows the graded-run count; empty state message when none.

### 2. Per-preset quality aggregates (Dashboard)

`database.get_summary()` gains `preset_stats`: for successful runs grouped by
`preset_name`, `[{preset, count, avg_latency_ms (round 2), avg_tps (round 2),
avg_quality (round 3 or None)}]`, ordered by preset name. Dashboard renders a
"Quality by Preset" table (Preset, Runs, Avg Quality, Avg Tok/s, Avg Latency)
under Model Averages; hidden when there are no runs.

### 3. Judge opinions on chain steps

Chain step cards (SSE `step` events already carry
`benchmark_result.quality_score` / `grader_type` since Phase 1) append a
quality badge (`· Q 92%`, colored via `qualityCls`) when present, in both
`renderStreamStep` and the running-chain card.

### 4. Batch re-grading

`POST /api/regrade` body `{preset?: str, model?: str, only_ungraded?: bool =
false, limit: int = 500 (1..5000)}`:

- Only successful results (`success = 1`) are considered; everything else is
  `skipped`.
- Each result is matched to a preset by display name; missing/no-grader
  presets are `skipped`.
- Judge presets re-run the judge (async, per-result); deterministic presets
  grade via `_grade_deterministic` (thread pool) — both reuse the exact
  Phase 2/3 code paths.
- Persisted via `db.update_result_quality(...)`; response:
  `{total, updated, skipped, failed, errors: [{result_id, preset, error}] (≤20)}`.
- UI: **Re-grade All** button in History (next to Clear All) with a confirm
  dialog warning that judge presets make one LLM call each; shows the summary
  afterwards and reloads.

## Verification

1. `uv run pytest` — all tests pass.
2. Trends tab shows the scatter for graded runs; Dashboard shows Quality by
   Preset; chain step cards show Q badges; Re-grade All updates old rows
   (verifiable via `/api/history` before/after).

## Out of scope

- Per-preset quality inside the Compare view, quality trend forecasts,
  export/reporting.
