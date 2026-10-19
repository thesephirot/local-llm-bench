# Quality Benchmarking — Phase 4: Overrides, Regressions, Export, Trends

## What Changed and Why It Matters

Phase 4 makes quality scores auditable and trackable over time:

- **Human overrides** let a reviewer correct a grader decision without destroying the automatic score.
- **Regression comparison** shows what changed versus the previous run for the same model/suite/version/profile.
- **Export** produces JSON or CSV for external analysis or reporting.
- **Quality trends** chart scores over time per model.

## Files Changed

### `app/models.py`
- `EvalTaskResult` gains `override_score` (normalized 0–1), `override_note`, and `override_at`. The automatic `score` / `normalized_score` / `passed` are retained unchanged.

### `app/database.py`
- `eval_task_results` gains `override_score`, `override_note`, `override_at` (schema + migration for existing DBs).
- `save_eval_task_result` persists override fields.
- New: `get_eval_task_result`, `set_eval_task_override`, `clear_eval_task_override`.
- New: `get_previous_eval_run` (same suite/model/version/weight profile, earlier completed run).
- New: `get_eval_trends` (completed runs in chronological order with aggregate fields).

### `app/eval_runner.py`
- `effective_score(tr)` — override wins, otherwise automatic normalized score.
- `effective_passed(tr)` — override pass verdict uses the 0.5 threshold.
- `_aggregate` now uses effective scores for task/category/composite scores, pass@k, and consistency.
- `recompute_eval_run(run_id)` rebuilds and persists a run's aggregate after an override, re-reading linked speed metrics.

### `app/main.py`
- `POST /api/eval/task-results/{id}/override` — set a human score (0–1) + note, recompute the run.
- `DELETE /api/eval/task-results/{id}/override` — clear the override, recompute.
- `GET /api/eval/runs/{id}/compare-previous` — previous run + quality/category/pass@k/consistency deltas and task-level regressions (drop ≥ 20 pp, or pass → fail). Flags judge-model changes.
- `GET /api/eval/runs/{id}/export?format=json|csv` — attachment download. CSV includes automatic and effective scores, override fields, and pass verdicts.
- `GET /api/eval/trends?suite_id=` — chronological quality points per model.

### `static/index.html` / `static/app.js`
- **Override modal** per repeat (hidden for errored repeats): score 0–100, note, Save/Clear.
- Run detail shows effective scores, an `override` badge, and the override note.
- **Compared to previous run** block: quality delta, category deltas, flagged regressions, judge-change warning.
- **JSON / CSV export** buttons in the run header.
- **Quality Trend** line chart (one line per model) in the Quality tab.
- After an override, the leaderboard, Recent Runs, trend chart, and run detail refresh.

### Tests
- `tests/test_eval_api.py` — override recomputes aggregates and leaderboard, clear restores automatic score, validation (422/404), compare-previous deltas/regressions/no-previous, JSON/CSV export, trends filtering.
- Existing tests remain green.

### `README.md`
- New API endpoints and a description of override precedence, regression rules, export, and trends.

## Verification

`uv run --extra dev pytest` → **129 passed, 1 skipped** (real-Docker integration skipped when Docker is unavailable).

Manual flow:
1. Open a run from Recent Runs / leaderboard.
2. Expand a repeat → **Override** → enter a score and note → Save.
3. The run aggregate, leaderboard, Recent Runs, and trend chart update.
4. Compare block shows deltas vs the previous run; export JSON/CSV from the run header.

## Notes

- Overrides never overwrite the automatic score; both are stored and exported.
- Overrides on errored repeats are ignored by aggregation (the UI hides the button).
- Regression comparison requires the same suite version and weight profile; a changed judge model is shown as a comparability warning.
