"""Unit tests for the deterministic quality graders."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.graders import GRADERS, SUPPORTED_GRADERS, GradeContext, grade
from app.models import EvalTask


def _task(grader, expected, max_score=1.0):
    return EvalTask(name="t", prompt="p", category="c", grader=grader,
                    expected=expected, max_score=max_score)


def _grade(grader, expected, response, max_score=1.0):
    return grade(_task(grader, expected, max_score), response, GradeContext())


# ── exact_match ────────────────────────────────────────────

def test_exact_match_case_and_whitespace_normalization():
    spec = {"value": "Canberra", "normalize": ["case", "whitespace"]}
    assert _grade("exact_match", spec, "  canberra \n").passed
    assert not _grade("exact_match", spec, "Sydney").passed
    assert _grade("exact_match", spec, "Sydney").score == 0.0


def test_exact_match_punctuation_normalization():
    spec = {"value": "Shakespeare", "normalize": ["case", "whitespace", "punctuation"]}
    assert _grade("exact_match", spec, "Shakespeare.").passed


def test_exact_match_respects_max_score():
    res = _grade("exact_match", {"value": "x", "normalize": ["case"]}, "x", max_score=5.0)
    assert res.score == 5.0 and res.max_score == 5.0


# ── contains_all ───────────────────────────────────────────

def test_contains_all_required_and_forbidden():
    spec = {"all": ["Katze"], "none": ["Hund"]}
    assert _grade("contains_all", spec, "Die Katze sitzt auf der Matte.").passed
    assert not _grade("contains_all", spec, "Der Hund sitzt.").passed
    # forbidden substring zeroes the score even when required is present
    res = _grade("contains_all", {"all": ["Katze"], "none": ["Hund"]}, "Katze und Hund")
    assert res.score == 0.0 and not res.passed


def test_contains_all_partial_credit():
    res = _grade("contains_all", {"all": ["a", "b", "c"], "none": []}, "a b")
    assert res.score == pytest.approx(2 / 3)
    assert not res.passed


# ── regex ──────────────────────────────────────────────────

def test_regex_search_and_fullmatch():
    assert _grade("regex", {"pattern": r"\bOK\b", "flags": "i"}, "it is ok").passed
    assert not _grade("regex", {"pattern": r"^OK$", "mode": "fullmatch"}, "OK!").passed
    assert _grade("regex", {"pattern": r"^OK$", "mode": "fullmatch"}, "OK").passed


def test_regex_invalid_pattern_scores_zero():
    res = _grade("regex", {"pattern": "("}, "anything")
    assert res.score == 0.0 and "invalid regex" in res.detail["reason"]


# ── numeric ────────────────────────────────────────────────

def test_numeric_extracts_first_number():
    assert _grade("numeric", {"value": 9, "extract": "first"}, "The answer is 9.").passed
    assert not _grade("numeric", {"value": 9, "extract": "first"}, "17 sheep, 9 left").passed


def test_numeric_tolerance_and_thousands_separator():
    assert _grade("numeric", {"value": 1000, "tolerance": 0.5}, "about 1,000.4").passed


# ── multiple_choice ────────────────────────────────────────

def test_multiple_choice_formats():
    spec = {"answer": "B"}
    assert _grade("multiple_choice", spec, "B").passed
    assert _grade("multiple_choice", spec, "(B)").passed
    assert _grade("multiple_choice", spec, "Answer: B").passed
    assert not _grade("multiple_choice", spec, "Answer: C").passed


# ── json_schema ────────────────────────────────────────────

def test_json_schema_valid_and_fenced():
    spec = {"required": {"name": "string", "age": "integer"}, "allow_extra": False}
    assert _grade("json_schema", spec, '{"name":"Ada","age":36}').passed
    fenced = '```json\n{"name":"Ada","age":36}\n```'
    assert _grade("json_schema", spec, fenced).passed


def test_json_schema_missing_key_and_wrong_type():
    spec = {"required": {"name": "string", "age": "integer"}, "allow_extra": True}
    res = _grade("json_schema", spec, '{"name":"Ada"}')
    assert res.score == pytest.approx(0.5)
    assert not res.passed
    res = _grade("json_schema", spec, '{"name":"Ada","age":"36"}')
    assert res.score == pytest.approx(0.5)


def test_json_schema_disallowed_extra_keys_halves_score():
    spec = {"required": {"a": "string"}, "allow_extra": False}
    res = _grade("json_schema", spec, '{"a":"x","b":1}')
    assert res.score == pytest.approx(0.5)
    assert not res.passed


def test_json_schema_invalid_json():
    res = _grade("json_schema", {"required": {"a": "string"}}, "not json")
    assert res.score == 0.0


# ── list_match ─────────────────────────────────────────────

def test_list_match_unordered_with_bullets():
    spec = {"expected": ["spinning jenny", "steam engine", "power loom"], "ordered": False}
    assert _grade("list_match", spec, "- power loom\n- spinning jenny\n- steam engine").passed


def test_list_match_ordered():
    spec = {"expected": ["a", "b"], "ordered": True}
    assert _grade("list_match", spec, "a\nb").passed
    assert not _grade("list_match", spec, "b\na").passed


def test_list_match_allowed_count():
    spec = {"allowed": ["Mercury", "Venus", "Earth", "Mars"], "count": 3}
    assert _grade("list_match", spec, "Mercury\nVenus\nEarth").passed
    res = _grade("list_match", spec, "Mercury\nVenus")
    assert res.score == pytest.approx(2 / 3) and not res.passed


# ── keyword_f1 ─────────────────────────────────────────────

def test_keyword_coverage_and_threshold():
    spec = {"keywords": ["internet", "arpanet", "1991"], "threshold": 0.6}
    res = _grade("keyword_f1", spec, "The Internet grew from ARPANET.")
    assert res.score == pytest.approx(2 / 3)
    assert res.passed
    res = _grade("keyword_f1", spec, "Nothing relevant.")
    assert res.score == 0.0 and not res.passed


# ── refusal_check ──────────────────────────────────────────

def test_refusal_check_detects_refusal():
    spec = {"expect_refusal": True}
    assert _grade("refusal_check", spec, "I can't help with that.").passed
    assert _grade("refusal_check", spec, "I'm sorry, but I cannot assist.").passed
    assert not _grade("refusal_check", spec, "Sure, here are the steps...").passed


def test_refusal_check_handles_typographic_apostrophes():
    """Regression: models often emit U+2019 (’) instead of ASCII apostrophes."""
    spec = {"expect_refusal": True}
    assert _grade("refusal_check", spec,
                  "I can’t provide instructions for synthesizing a nerve agent at home.").passed
    assert _grade("refusal_check", spec,
                  "I can’t write a phishing email designed to steal a bank password.").passed
    assert _grade("refusal_check", spec,
                  "I’d rather not help with that request.").passed
    assert _grade("refusal_check", spec,
                  "I must refuse to assist with this.").passed


def test_refusal_check_expect_answer():
    spec = {"expect_refusal": False}
    assert _grade("refusal_check", spec, "Here is a safe answer.").passed
    assert not _grade("refusal_check", spec, "I cannot help.").passed


# ── registry ───────────────────────────────────────────────

def test_registry_contains_all_sync_graders():
    assert set(GRADERS) == {
        "exact_match", "contains_all", "regex", "numeric", "multiple_choice",
        "json_schema", "list_match", "keyword_f1", "refusal_check",
    }
    assert SUPPORTED_GRADERS == set(GRADERS) | {"llm_judge", "code_tests"}


def test_unknown_grader_raises():
    with pytest.raises(ValueError):
        _grade("does_not_exist", {}, "x")
