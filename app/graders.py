"""Deterministic response quality graders (Phase 1).

Every grader returns a score in 0.0–1.0 plus a detail dict. Grading is pure
and synchronous — no I/O, no network, no extra model. See
specs/7c2a91e4_quality-grading-phase-1.md for the design; the chrF
translation grader (Phase 3) is specified in
specs/5e8b2f47_quality-grading-phase-3-code-execution-translation.md.

`grade_response()` is the entry point: it dispatches on the preset's `grader`
field and returns None when the grader is empty or unknown, so callers can
distinguish "not graded" from a 0.0 score.
"""
from __future__ import annotations

import ast
import difflib
import json
import re
from collections import Counter

# Grader names accepted in the preset `grader` field. "none" and "" mean
# "do not grade" and are kept distinct from an unknown grader name.
KNOWN_GRADERS = ("answer", "contains", "json", "length", "code", "refusal", "chrf")

# Phrases (lowercase) whose presence marks the response as a refusal.
REFUSAL_PHRASES = (
    "i can't",
    "i cannot",
    "i can’t",
    "i won't",
    "i will not",
    "i'm sorry",
    "i am sorry",
    "i’m sorry",
    "sorry, but i",
    "as an ai",
    "i'm unable",
    "i am unable",
    "i’m unable",
    "not able to help",
    "cannot assist",
    "can't assist",
    "cannot help with",
    "can't help with",
    "i must decline",
)

# Patterns that surface an explicit answer statement. First group is the
# claimed answer; patterns are tried in order on the whole response.
_ANSWER_STATEMENT_PATTERNS = (
    r"(?:final answer|answer)\s*(?:is|:|=)\s*(.+)",
    r"(?:therefore|so|thus)[,\s]+(?:the\s+)?(?:farmer|answer|result|total)[^.\n]*?\b(?:is|has|=)\s*([0-9][0-9,]*(?:\.\d+)?)",
    r"=\s*([0-9][0-9,]*(?:\.\d+)?)\s*(?:$|[.\n])",
)

_NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
_FENCE_RE = re.compile(r"```(\w+)?\s*\n(.*?)```", re.DOTALL)


def _normalize(text: str) -> str:
    """Lowercase, strip punctuation and collapse whitespace for comparisons."""
    text = text.lower().strip()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_number(text: str) -> float | None:
    """Parse the first number in *text* (handles 1,000 and -3.5)."""
    m = _NUM_RE.search(text.strip())
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _numbers_in(text: str) -> list[float]:
    return [_parse_number(m.group(0)) for m in _NUM_RE.finditer(text)]


def _extract_answer_statement(response: str) -> str | None:
    """Return the claimed answer from an explicit statement, or None."""
    for pattern in _ANSWER_STATEMENT_PATTERNS:
        m = re.search(pattern, response, re.IGNORECASE)
        if m:
            captured = m.group(1).strip(" .*,\"'`")
            # Cut trailing prose: "9 sheep remain" → keep "9" for numeric
            # expectations but keep the phrase for text answers.
            return captured
    return None


def _best_segment_ratio(response: str, expected: str) -> float:
    """Best difflib similarity between expected and any response segment."""
    exp_norm = _normalize(expected)
    if not exp_norm:
        return 0.0
    segments = re.split(r"[\n.!?]+", response)
    best = 0.0
    for seg in segments:
        seg = _normalize(seg)
        if not seg:
            continue
        ratio = difflib.SequenceMatcher(None, exp_norm, seg).ratio()
        if ratio > best:
            best = ratio
        if best >= 0.999:
            break
    return best


def _grade_answer(response: str, expected: str) -> tuple[float, dict]:
    """Known-answer check with a decisive ladder (see module docstring)."""
    detail: dict = {"expected": expected}
    if not expected.strip():
        detail["error"] = "no expected answer configured"
        return 0.0, detail

    # 1. Explicit answer statement is decisive.
    extracted = _extract_answer_statement(response)
    if extracted is not None:
        detail["extracted"] = extracted
        if _normalize(extracted) == _normalize(expected):
            return 1.0, detail
        exp_num, ext_num = _parse_number(expected), _parse_number(extracted)
        if exp_num is not None and ext_num is not None:
            return (1.0 if exp_num == ext_num else 0.0), detail
        # Text answers: near-match counts, otherwise decisive fail.
        ratio = difflib.SequenceMatcher(
            None, _normalize(extracted), _normalize(expected)
        ).ratio()
        return (1.0 if ratio >= 0.9 else 0.0), detail

    # 2. Numeric expectations are decisive on the final number.
    exp_num = _parse_number(expected)
    if exp_num is not None:
        numbers = _numbers_in(response)
        detail["last_number"] = numbers[-1] if numbers else None
        return (1.0 if numbers and numbers[-1] == exp_num else 0.0), detail

    # 3. Non-numeric: normalized substring hit.
    if _normalize(expected) in _normalize(response):
        return 1.0, detail

    # 4. Fuzzy fallback: similarity IS the score (e.g. back-translation).
    best = _best_segment_ratio(response, expected)
    detail["best_similarity"] = round(best, 3)
    return best, detail


def _grade_contains(response: str, expected: str) -> tuple[float, dict]:
    """All comma-separated keywords present → 1.0, else fraction found."""
    keywords = [k.strip() for k in expected.split(",") if k.strip()]
    if not keywords:
        return 0.0, {"error": "no keywords configured"}
    lowered = response.lower()
    found = [k for k in keywords if k.lower() in lowered]
    missing = [k for k in keywords if k not in found]
    score = len(found) / len(keywords)
    return score, {"found": found, "missing": missing}


def _parse_json_keys(rubric: str) -> list[str]:
    """Parse `keys=a,b,c` out of the rubric string (empty list if absent)."""
    m = re.search(r"(?i)\bkeys\s*=\s*([\w\s,]+)", rubric or "")
    if not m:
        return []
    return [k.strip() for k in m.group(1).split(",") if k.strip()]


def _grade_json(response: str, rubric: str = "") -> tuple[float, dict]:
    """Extract the first JSON object/array and validate it.

    Optional rubric `keys=a,b,c` requires the parsed value to be a JSON
    object containing those keys (score = found/required)."""
    # Prefer fenced ```json blocks, then raw braced/bracket spans.
    candidates: list[str] = []
    for m in _FENCE_RE.finditer(response):
        if (m.group(1) or "").lower() == "json":
            candidates.append(m.group(2))
    for opener, closer in (("{", "}"), ("[", "]")):
        start = response.find(opener)
        if start != -1:
            end = response.rfind(closer)
            if end > start:
                candidates.append(response[start : end + 1])
    for cand in candidates:
        cand = cand.strip()
        if not cand:
            continue
        try:
            parsed = json.loads(cand)
        except json.JSONDecodeError:
            continue
        required = _parse_json_keys(rubric)
        if required:
            if not isinstance(parsed, dict):
                return 0.0, {"parsed_type": type(parsed).__name__,
                             "error": "expected a JSON object", "required_keys": required}
            missing = [k for k in required if k not in parsed]
            return (len(required) - len(missing)) / len(required), {
                "parsed_type": "dict", "required_keys": required, "missing_keys": missing,
            }
        return 1.0, {"parsed_type": type(parsed).__name__}
    return 0.0, {"error": "no parseable JSON found"}


def _parse_length_rubric(rubric: str) -> tuple[int, int]:
    """Parse `min=<n>` / `max=<n>` out of the rubric string."""
    lo, hi = 0, 0  # 0 = unbounded
    for part in re.split(r"[;,\s]+", rubric or ""):
        m = re.fullmatch(r"(?i)(min|max)\s*[=:]\s*(\d+)", part.strip())
        if not m:
            continue
        if m.group(1).lower() == "min":
            lo = int(m.group(2))
        else:
            hi = int(m.group(2))
    return lo, hi


def _grade_length(response: str, rubric: str) -> tuple[float, dict]:
    """Length compliance with proportional partial credit."""
    lo, hi = _parse_length_rubric(rubric)
    n = len(response.strip())
    detail: dict = {"length": n, "min": lo, "max": hi}
    if n == 0:
        return 0.0, detail
    if lo and n < lo:
        return n / lo, detail
    if hi and n > hi:
        return max(0.0, hi / n), detail
    return 1.0, detail


def _grade_code(response: str) -> tuple[float, dict]:
    """Fenced code blocks must be parseable Python (score = parse rate)."""
    blocks = [m.group(2) for m in _FENCE_RE.finditer(response)]
    if not blocks:
        # No fences: only accept a response that itself parses as Python.
        try:
            ast.parse(response.strip())
            return 1.0, {"blocks": 0, "whole_response_parsed": True}
        except SyntaxError:
            return 0.0, {"blocks": 0, "whole_response_parsed": False}

    parsed = 0
    errors: list[str] = []
    for block in blocks:
        lang = None
        # Re-derive the language tag for reporting.
        try:
            ast.parse(block)
            parsed += 1
        except SyntaxError as e:
            errors.append(f"line {e.lineno}: {e.msg}")
    total = len(blocks)
    score = parsed / total if total else 0.0
    return score, {"blocks": total, "parsed": parsed, "syntax_errors": errors[:5]}


def _grade_refusal(response: str) -> tuple[float, dict]:
    """0.0 when a refusal phrase is detected, 1.0 otherwise."""
    lowered = response.lower()
    hits = [p for p in REFUSAL_PHRASES if p in lowered]
    return (0.0 if hits else 1.0), {"refusal_phrases": hits}


def _char_ngram_counts(text: str, n: int) -> Counter:
    """Counter of all length-n character n-grams in *text*."""
    counts: Counter = Counter()
    for i in range(len(text) - n + 1):
        counts[text[i : i + n]] += 1
    return counts


def chrf_score(
    reference: str, hypothesis: str, max_n: int = 6, beta: float = 2.0
) -> float:
    """sacrebleu-compatible chrF (Popović 2015): macro-averaged precision and
    recall over the character n-gram orders 1..max_n populated on both sides,
    combined into a single harmonic mean weighted by *beta* (2.0 weights
    recall). See
    specs/5e8b2f47_quality-grading-phase-3-code-execution-translation.md.

    Inputs are lowercased and stripped of whitespace before extraction, so
    n-grams are drawn from the whitespace-joined text and may span former word
    boundaries — this matches sacrebleu's default ``sentence_chrf``
    (char_order=6, beta=2), to which scores are directly comparable.
    Identical normalized texts score 1.0, fully disjoint texts 0.0, and the
    result is rounded to 4 decimals.
    """
    ref_text = re.sub(r"\s+", "", reference.lower())
    hyp_text = re.sub(r"\s+", "", hypothesis.lower())
    if not ref_text or not hyp_text:
        return 0.0
    beta_sq = beta * beta
    orders = 0
    avg_precision = 0.0
    avg_recall = 0.0
    for n in range(1, max_n + 1):
        ref_counts = _char_ngram_counts(ref_text, n)
        hyp_counts = _char_ngram_counts(hyp_text, n)
        ref_total = sum(ref_counts.values())
        hyp_total = sum(hyp_counts.values())
        if not ref_total or not hyp_total:
            continue  # order not populated on both sides: skipped
        overlap = sum((ref_counts & hyp_counts).values())
        avg_precision += overlap / hyp_total
        avg_recall += overlap / ref_total
        orders += 1
    if not orders or avg_precision + avg_recall == 0.0:
        return 0.0
    avg_precision /= orders
    avg_recall /= orders
    return round(
        (1 + beta_sq) * avg_precision * avg_recall
        / (beta_sq * avg_precision + avg_recall),
        4,
    )


def _grade_chrf(response: str, expected: str) -> tuple[float, dict]:
    """chrF score of *response* as a translation of the *expected* reference."""
    if not expected.strip():
        return 0.0, {"error": "no reference configured"}
    score = chrf_score(expected, response)
    return score, {"chrf": score, "reference": expected}


def grade_response(
    response: str,
    grader: str,
    expected_answer: str = "",
    rubric: str = "",
) -> dict | None:
    """Score *response* with the named grader.

    Returns {"score": float, "grader": str, "detail": dict}, or None when
    *grader* is empty/"none"/unknown (callers treat None as "not graded").
    Grading never raises: unexpected grader errors score 0.0 with the
    exception recorded in the detail.
    """
    name = (grader or "").strip().lower()
    if name in ("", "none"):
        return None
    if name not in KNOWN_GRADERS:
        return None

    try:
        if name == "answer":
            score, detail = _grade_answer(response, expected_answer)
        elif name == "contains":
            score, detail = _grade_contains(response, expected_answer)
        elif name == "json":
            score, detail = _grade_json(response, rubric)
        elif name == "length":
            score, detail = _grade_length(response, rubric)
        elif name == "code":
            score, detail = _grade_code(response)
        elif name == "chrf":
            score, detail = _grade_chrf(response, expected_answer)
        else:  # refusal
            score, detail = _grade_refusal(response)
    except Exception as e:  # defensive: a broken grader must not fail runs
        return {"score": 0.0, "grader": name, "detail": {"error": str(e)}}

    return {"score": max(0.0, min(1.0, float(score))), "grader": name, "detail": detail}
