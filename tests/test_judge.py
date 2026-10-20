"""Unit tests for the LLM-as-judge core in `app/judge.py`.

Pure-function tests: prompt building and tolerant verdict parsing for
well-formed, wrapped, degraded, and garbage judge replies.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import judge


# ── build_judge_prompt ─────────────────────────────────────

def test_prompt_embeds_rubric_and_markers():
    p = judge.build_judge_prompt("USER: hi\n\nASSISTANT: hello", rubric="Grade wit 1-10.")
    assert "Grade wit 1-10." in p
    assert "--- TASK GIVEN TO THE MODEL ---" in p
    assert "--- MODEL RESPONSE ---" in p
    assert "USER: hi" in p
    assert '"overall"' in p  # verdict shape is specified


def test_prompt_uses_default_rubric_when_empty():
    p = judge.build_judge_prompt("USER: hi\n\nASSISTANT: hello", rubric="   ")
    assert judge.DEFAULT_RUBRIC in p


# ── parse_verdict: structured inputs ───────────────────────

def test_clean_json_verdict():
    v = judge.parse_verdict('{"scores": {"correctness": 10, "clarity": 8}, "overall": 9, "rationale": "Solid."}')
    assert v == {"overall": 0.9, "dimensions": {"correctness": 1.0, "clarity": 0.8},
                 "rationale": "Solid."}


def test_json_in_markdown_fence():
    text = 'Here is my verdict:\n```json\n{"scores": {"a": 5}, "overall": 5, "rationale": "ok"}\n```'
    v = judge.parse_verdict(text)
    assert v is not None
    assert v["overall"] == pytest.approx(0.5)
    assert v["dimensions"]["a"] == pytest.approx(0.5)


def test_json_wrapped_in_prose():
    text = 'Sure! {"scores": {"correctness": 7}, "overall": 7, "rationale": "decent"} Hope that helps.'
    v = judge.parse_verdict(text)
    assert v is not None
    assert v["overall"] == pytest.approx(0.7)
    assert v["rationale"] == "decent"


def test_overall_only_json():
    v = judge.parse_verdict('{"overall": 8}')
    assert v is not None
    assert v["overall"] == pytest.approx(0.8)
    assert v["dimensions"] == {}


def test_missing_overall_averages_dimensions():
    v = judge.parse_verdict('{"scores": {"correctness": 6, "clarity": 8}}')
    assert v is not None
    assert v["overall"] == pytest.approx(0.7)


def test_single_quoted_keys():
    v = judge.parse_verdict("{'scores': {'correctness': 9}, 'overall': 9, 'rationale': 'good'}")
    assert v is not None
    assert v["overall"] == pytest.approx(0.9)
    assert v["dimensions"]["correctness"] == pytest.approx(0.9)


def test_hundred_point_scale():
    v = judge.parse_verdict('{"scores": {"correctness": 85}, "overall": 92, "rationale": "r"}')
    assert v is not None
    assert v["overall"] == pytest.approx(0.92)
    assert v["dimensions"]["correctness"] == pytest.approx(0.85)


def test_non_numeric_scores_dropped():
    v = judge.parse_verdict('{"scores": {"correctness": 8, "vibes": "immaculate"}, "overall": 8}')
    assert v is not None
    assert list(v["dimensions"]) == ["correctness"]


# ── parse_verdict: degraded / text inputs ──────────────────

def test_loose_overall_regex_fallback():
    v = judge.parse_verdict('The verdict: "overall": 6 (see scores above).')
    assert v is not None
    assert v["overall"] == pytest.approx(0.6)


def test_bare_slash_10_fallback():
    assert judge.parse_verdict("I'd give it 7/10.")["overall"] == pytest.approx(0.7)
    assert judge.parse_verdict("Score: 7 / 10")["overall"] == pytest.approx(0.7)
    assert judge.parse_verdict("8 out of 10 overall.")["overall"] == pytest.approx(0.8)


def test_bare_slash_100_fallback():
    assert judge.parse_verdict("I'd rate it 85/100.")["overall"] == pytest.approx(0.85)


def test_out_of_range_values_clamped():
    assert judge.parse_verdict('{"overall": 250}')["overall"] == 1.0
    assert judge.parse_verdict('{"overall": -3}')["overall"] == 0.0


def test_garbage_and_empty_return_none():
    assert judge.parse_verdict("") is None
    assert judge.parse_verdict("   ") is None
    assert judge.parse_verdict("I am sorry, I cannot grade that.") is None
    assert judge.parse_verdict("no numbers here at all") is None
    assert judge.parse_verdict("{broken json") is None
