# Plan: Quality Grading Phase 3 — Code Execution + Translation Metrics

## Goal

Two new graded capabilities, both deterministic:

1. **Code execution**: presets may carry `test_cases` (the column reserved in
   Phase 1); the `code` grader now *runs* the model's Python in a sandboxed
   subprocess against them and scores the pass rate.
2. **Translation metrics**: a new `chrf` grader scores a translation against a
   reference using chrF (character n-gram F-score, Popović 2015) — the
   standard MT metric — implemented dependency-free.

## Design

### Test-case schema (preset `test_cases`, JSON list)

```json
[{"name": "abba (optional)", "call": "is_palindrome('Abba')", "expected": "True", "match": "exact"}]
```

- `call` — Python expression evaluated after importing the model's code as a
  module (top-level functions/classes are addressable)
- `expected` — expected value; `match: "exact"` compares `str(result).strip()`
  equality (default), `"contains"` does substring
- Execution: one subprocess `[sys.executable, "-I", runner]` in a fresh temp
  dir with `solution.py` + `tests.json`; limits via `resource.setrlimit`
  (CPU 8 s, AS 512 MB, FSIZE 1 MB; POSIX-only, skipped gracefully elsewhere)
  and a hard `subprocess.run(timeout=…)` (default 10 s). The harness imports
  the solution, evaluates each case, prints one JSON line.

### Scoring

`grade_response("code")` keeps its syntax-parse role. When `test_cases` are
present, `app/main.py` composes: syntax invalid → **0**; otherwise score =
test pass rate, with per-test results attached as `detail.tests` (rendered in
the UI). No test cases → unchanged AST-parse behaviour. The deterministic
grading path is unified into `_grade_deterministic(response, grading)` (sync,
run via `_db_sync`) and reused by `/api/run`, chains, and `/api/grade`.

### chrF grader

`graders.chrf_score(reference, hypothesis, max_n=6, beta=2.0) -> float` —
char n-gram 1..6 F-scores averaged; inputs lowercased, whitespace-collapsed;
n-grams do not cross token boundaries. `grade_response(response, "chrf",
expected_answer=<reference>)` → score + `{"chrf", "reference"}` detail.

### Wiring

`_grading_from_preset` gains `test_cases`; `PresetCreate`/`PresetUpdate` gain
`test_cases: list[dict]`; the retro-grade route uses `_grade_deterministic`
with the preset's test cases.

### New seed presets (seed version 4)

- `translation_fr` — translate a sentence to French, reply only with the
  translation; grader `chrf`, reference `Le rapide renard brun saute par-dessus le chien paresseux.`
- `translation_de` — same to German; reference `Der schnelle braune Fuchs springt über den faulen Hund.`
- `code_tests` — write `is_palindrome` (ignore case/spaces/punctuation); grader
  `code` with three test cases (True/False/True).

## Changes

1. `app/code_runner.py` (new) + `tests/test_code_runner.py` — extraction,
   sandboxed execution, schema handling.
2. `app/graders.py` — `chrf_score` + `chrf` grader (+ `KNOWN_GRADERS`).
3. `app/main.py` — `_grade_deterministic`, test-case threading, preset API
   fields.
4. `app/database.py` — seed version 4 presets (owner: parent session).
5. `static/` — test-cases JSON editor in the preset modal, `chrf` option,
   per-test rendering in `qualityHtml`, cache-bust.
6. `tests/` — unit + API tests; `README.md` — Phase 3 section + security note.

## Out of scope

- Container/netns-level network isolation (subprocess + rlimits only;
  documented limitation), multi-language runner harnesses, chrF++ word n-grams.

## Verification

1. `uv run pytest` — all tests pass.
2. Run the `code_tests` preset against a model: correct code scores 1.0, a
   wrong implementation scores < 1.0 with per-test detail.
3. Run `translation_fr`: score ≈ chrF of the model's translation vs reference.
