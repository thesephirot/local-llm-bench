"""LLM-as-judge grading core (Phase 2).

Pure functions: prompt building and tolerant verdict parsing. The HTTP call
itself lives in app.main._judge_grade. See
specs/9d4f1c72_quality-grading-phase-2.md.

Verdict contract asked from the judge model (strict JSON):

    {"scores": {"<dimension>": <1-10>}, "overall": <1-10>, "rationale": "..."}

parse_verdict is deliberately tolerant — weak local judges often wrap the
JSON in prose/markdown fences, emit single-quoted keys, or answer in plain
text ("8/10"). Every returned score is normalized to 0..1 (values > 10 are
treated as 0-100 scale, everything else as 1-10) and clamped.
"""
from __future__ import annotations

import ast
import json
import re

DEFAULT_RUBRIC = (
    "Score the response on these dimensions, each an integer 1-10:\n"
    "- correctness: factually accurate, no errors\n"
    "- completeness: fully addresses the task\n"
    "- instruction_following: obeys the task's explicit requirements\n"
    "- clarity: well-written, organized, easy to follow"
)

_VERDICT_SPEC = (
    "Return ONLY a JSON object, with no text before or after it, exactly in this shape:\n"
    '{"scores": {"<dimension>": <integer 1-10>}, "overall": <integer 1-10>, '
    '"rationale": "<one short paragraph>"}'
)

_SCORING_GUIDE = (
    "Scoring guide: 1-2 very poor, 3-4 poor, 5-6 adequate, 7-8 good, 9-10 excellent."
)

_OVERALL_RE = re.compile(r'"overall"\s*:\s*([0-9]+(?:\.[0-9]+)?)')
_SCORE_100_RE = re.compile(r"\b(\d{1,3}(?:\.\d+)?)\s*(?:/\s*100|out of 100)\b", re.IGNORECASE)
_SCORE_10_RE = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*(?:/\s*10|out of 10)\b", re.IGNORECASE)


def _norm_score(value) -> float | None:
    """Normalize a judge score to 0..1 (>10 = 0-100 scale, else 1-10)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    v = v / 100.0 if v > 10 else v / 10.0
    return max(0.0, min(1.0, v))


def _first_json_object(text: str) -> str | None:
    """Extract the first balanced {...} block, string-aware."""
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _parse_scores(raw) -> dict[str, float]:
    """Normalize a scores dict; non-numeric entries are dropped."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for name, value in raw.items():
        norm = _norm_score(value)
        if norm is not None:
            out[str(name)] = norm
    return out


def build_judge_prompt(transcript: str, rubric: str = "") -> str:
    """Build the judge prompt: rubric + verdict format + the transcript."""
    rubric_text = (rubric or "").strip() or DEFAULT_RUBRIC
    return (
        "You are a strict but fair evaluator grading an LLM response.\n\n"
        f"RUBRIC\n{rubric_text}\n\n"
        f"{_VERDICT_SPEC}\n\n"
        f"{_SCORING_GUIDE}\n\n"
        "--- TASK GIVEN TO THE MODEL ---\n"
        f"{transcript}\n"
        "--- MODEL RESPONSE ---\n"
        "Grade the response above and reply with the JSON verdict only."
    )


def parse_verdict(text: str) -> dict | None:
    """Parse a judge reply into {"overall", "dimensions", "rationale"}.

    Returns None when no score can be extracted. Never raises.
    """
    if not text or not text.strip():
        return None
    try:
        return _parse_verdict_inner(text)
    except Exception:
        return None


def _parse_verdict_inner(text: str) -> dict | None:
    overall: float | None = None
    dimensions: dict[str, float] = {}
    rationale = ""

    # 1. Structured verdict: first balanced JSON object (json or python-literal).
    block = _first_json_object(text)
    if block is not None:
        parsed = None
        try:
            parsed = json.loads(block)
        except json.JSONDecodeError:
            try:
                parsed = ast.literal_eval(block)  # single-quoted "JSON"
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                parsed = None
        if isinstance(parsed, dict):
            dimensions = _parse_scores(parsed.get("scores"))
            overall = _norm_score(parsed.get("overall"))
            if overall is None and dimensions:
                overall = round(sum(dimensions.values()) / len(dimensions), 4)
            raw_rationale = parsed.get("rationale")
            if isinstance(raw_rationale, str):
                rationale = raw_rationale.strip()

    # 2. Loose "overall": 9 anywhere in the text.
    if overall is None:
        m = _OVERALL_RE.search(text)
        if m:
            overall = _norm_score(m.group(1))

    # 3. Bare score patterns ("8/10", "8 out of 10", "85/100").
    if overall is None:
        m = _SCORE_100_RE.search(text) or _SCORE_10_RE.search(text)
        if m:
            overall = _norm_score(m.group(1))

    if overall is None:
        return None
    return {"overall": overall, "dimensions": dimensions, "rationale": rationale}
