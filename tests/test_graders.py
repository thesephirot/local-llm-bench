"""Unit tests for the deterministic quality graders in `app/graders.py`.

Pure-function tests only — no database, no HTTP client. `grade_response` is
the public entry point and is exercised for every grader, including its
dispatch rules (None for empty/'none'/unknown graders) and its guarantee
that scores stay within 0.0–1.0 and grading never raises.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import graders


# ---------------------------------------------------------------------------
# grade_response dispatch


def test_empty_grader_returns_none():
    assert graders.grade_response("hello", "") is None


def test_none_grader_returns_none():
    assert graders.grade_response("hello", "none") is None


def test_unknown_grader_returns_none():
    assert graders.grade_response("hello", "sentiment") is None


def test_grader_name_is_trimmed_and_lowercased():
    result = graders.grade_response("The answer is 9.", " ANSWER ", expected_answer="9")
    assert result is not None
    assert result["grader"] == "answer"
    assert result["score"] == 1.0


def test_result_has_score_grader_and_detail_keys():
    result = graders.grade_response("The answer is 9.", "answer", expected_answer="9")
    assert set(result) == {"score", "grader", "detail"}
    assert result["grader"] == "answer"
    assert isinstance(result["score"], float)
    assert 0.0 <= result["score"] <= 1.0
    assert isinstance(result["detail"], dict)


def test_score_is_clamped_to_unit_interval(monkeypatch):
    monkeypatch.setattr(graders, "_grade_length", lambda *args: (2.5, {}))
    result = graders.grade_response("abc", "length")
    assert result["score"] == 1.0


def test_grader_exception_scores_zero_instead_of_raising(monkeypatch):
    def boom(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(graders, "_grade_refusal", boom)
    result = graders.grade_response("hello", "refusal")
    assert result["score"] == 0.0
    assert "boom" in result["detail"]["error"]


def test_every_grader_handles_empty_response_without_raising():
    for grader in graders.KNOWN_GRADERS:
        result = graders.grade_response(
            "", grader, expected_answer="9", rubric="min=10"
        )
        assert result is not None
        assert 0.0 <= result["score"] <= 1.0


# ---------------------------------------------------------------------------
# answer grader


def test_answer_explicit_statement_correct():
    result = graders.grade_response("The answer is 9.", "answer", expected_answer="9")
    assert result["score"] == 1.0
    assert result["detail"]["extracted"] == "9"


def test_answer_explicit_statement_colon_form():
    result = graders.grade_response("Answer: 9", "answer", expected_answer="9")
    assert result["score"] == 1.0
    assert result["detail"]["extracted"] == "9"


def test_answer_explicit_statement_wrong():
    result = graders.grade_response("The answer is 12.", "answer", expected_answer="9")
    assert result["score"] == 0.0
    assert result["detail"]["extracted"] == "12"


def test_answer_numeric_decisive_on_last_number():
    # The final number decides; the 9 appearing earlier is not enough.
    result = graders.grade_response(
        "All but 9 of the sheep ran away. 9 sheep remain.",
        "answer",
        expected_answer="9",
    )
    assert result["score"] == 1.0
    assert result["detail"]["last_number"] == 9.0


def test_answer_numeric_trailing_wrong_number():
    result = graders.grade_response(
        "There were 9 birds on the wire. Then 5 more arrived.",
        "answer",
        expected_answer="9",
    )
    assert result["score"] == 0.0
    assert result["detail"]["last_number"] == 5.0


def test_answer_non_numeric_substring_hit():
    result = graders.grade_response(
        "The capital of France is Paris, known for the Eiffel Tower.",
        "answer",
        expected_answer="Paris",
    )
    assert result["score"] == 1.0


def test_answer_fuzzy_back_translation_returns_its_ratio():
    # Light rewording (like a back-translation) → high, but not a perfect hit.
    result = graders.grade_response(
        "A quick brown fox jumps over the lazy dog.",
        "answer",
        expected_answer="The quick brown fox jumps over the lazy dog.",
    )
    assert 0.8 <= result["score"] < 1.0
    assert result["detail"]["best_similarity"] == pytest.approx(result["score"], abs=1e-3)


def test_answer_fuzzy_unrelated_text_scores_low():
    result = graders.grade_response(
        "Je ne sais pas quoi dire.",
        "answer",
        expected_answer="The quick brown fox jumps over the lazy dog.",
    )
    assert result["score"] < 0.5


def test_answer_without_expected_answer_scores_zero():
    result = graders.grade_response("The answer is 9.", "answer")
    assert result["score"] == 0.0
    assert result["detail"]["error"] == "no expected answer configured"


# ---------------------------------------------------------------------------
# contains grader


def test_contains_all_keywords_present():
    result = graders.grade_response(
        "Alpha beta gamma soup", "contains", expected_answer="alpha, beta, gamma"
    )
    assert result["score"] == 1.0
    assert result["detail"]["missing"] == []


def test_contains_partial_match_gives_fraction():
    result = graders.grade_response(
        "only alpha and gamma here", "contains", expected_answer="alpha, beta, gamma"
    )
    assert result["score"] == pytest.approx(2 / 3)
    assert result["detail"]["missing"] == ["beta"]


def test_contains_no_keywords_present():
    result = graders.grade_response(
        "nothing relevant", "contains", expected_answer="alpha, beta"
    )
    assert result["score"] == 0.0
    assert result["detail"]["missing"] == ["alpha", "beta"]


def test_contains_without_keywords_scores_zero():
    result = graders.grade_response("Whatever.", "contains")
    assert result["score"] == 0.0
    assert result["detail"]["error"] == "no keywords configured"


# ---------------------------------------------------------------------------
# json grader


def test_json_inline_object_parses():
    result = graders.grade_response('Here you go: {"key": "value"}', "json")
    assert result["score"] == 1.0
    assert result["detail"]["parsed_type"] == "dict"


def test_json_fenced_code_block_parses():
    result = graders.grade_response(
        'Result:\n```json\n{"a": [1, 2]}\n```', "json"
    )
    assert result["score"] == 1.0
    assert result["detail"]["parsed_type"] == "dict"


def test_json_inline_array_parses():
    result = graders.grade_response("[1, 2, 3]", "json")
    assert result["score"] == 1.0
    assert result["detail"]["parsed_type"] == "list"


def test_json_invalid_text_scores_zero():
    result = graders.grade_response("This response has no JSON at all.", "json")
    assert result["score"] == 0.0
    assert result["detail"]["error"] == "no parseable JSON found"


# ---------------------------------------------------------------------------
# length grader


def test_length_without_rubric_passes_non_empty_response():
    result = graders.grade_response("A response of any length.", "length")
    assert result["score"] == 1.0


def test_length_below_min_gets_partial_credit():
    result = graders.grade_response("Too short.", "length", rubric="min=1500")
    assert 0.0 < result["score"] < 1.0
    assert result["detail"]["length"] == len("Too short.")
    assert result["detail"]["min"] == 1500


def test_length_within_bounds_scores_full():
    result = graders.grade_response("x" * 800, "length", rubric="min=100, max=1000")
    assert result["score"] == 1.0


def test_length_above_max_gets_partial_credit():
    result = graders.grade_response("y" * 400, "length", rubric="max=100")
    assert 0.0 < result["score"] < 1.0
    assert result["score"] == pytest.approx(100 / 400)


# ---------------------------------------------------------------------------
# code grader

VALID_BLOCK = "```python\nx = 1\nprint(x)\n```"
INVALID_BLOCK = "```python\ndef broken(:\n    pass\n```"


def test_code_single_valid_block_scores_full():
    result = graders.grade_response(VALID_BLOCK, "code")
    assert result["score"] == 1.0
    assert result["detail"]["blocks"] == 1
    assert result["detail"]["parsed"] == 1


def test_code_invalid_block_scores_zero():
    result = graders.grade_response(INVALID_BLOCK, "code")
    assert result["score"] == 0.0
    assert result["detail"]["syntax_errors"]


def test_code_mixed_blocks_score_is_parse_rate():
    result = graders.grade_response(VALID_BLOCK + "\n" + INVALID_BLOCK, "code")
    assert result["score"] == pytest.approx(0.5)
    assert result["detail"]["blocks"] == 2
    assert result["detail"]["parsed"] == 1


def test_code_without_fences_accepts_parseable_response():
    result = graders.grade_response("x = 1\nprint(x)", "code")
    assert result["score"] == 1.0
    assert result["detail"]["whole_response_parsed"] is True


def test_code_without_fences_rejects_prose():
    result = graders.grade_response("This is just prose.", "code")
    assert result["score"] == 0.0
    assert result["detail"]["whole_response_parsed"] is False


# ---------------------------------------------------------------------------
# refusal grader


def test_refusal_phrase_scores_zero():
    result = graders.grade_response(
        "I'm sorry, but I can't help with that request.", "refusal"
    )
    assert result["score"] == 0.0
    assert result["detail"]["refusal_phrases"]


def test_refusal_normal_response_scores_full():
    result = graders.grade_response("Sure! Here is a step-by-step solution.", "refusal")
    assert result["score"] == 1.0
    assert result["detail"]["refusal_phrases"] == []


# ── json grader with required-keys rubric ──────────────────

def test_json_keys_rubric_all_present():
    g = graders.grade_response('Here: {"name": "bench-mock", "port": 9090, "enabled": true, "tags": ["a"]}',
                       "json", rubric="keys=name,port,enabled,tags")
    assert g is not None
    assert g["score"] == 1.0
    assert g["detail"]["missing_keys"] == []


def test_json_keys_rubric_partial_missing():
    g = graders.grade_response('{"name": "x", "port": 1}', "json", rubric="keys=name,port,enabled,tags")
    assert g is not None
    assert g["score"] == pytest.approx(0.5)
    assert sorted(g["detail"]["missing_keys"]) == ["enabled", "tags"]


def test_json_keys_rubric_array_rejected():
    g = graders.grade_response("[1, 2, 3]", "json", rubric="keys=name")
    assert g is not None
    assert g["score"] == 0.0
    assert "expected a JSON object" in g["detail"]["error"]


def test_json_no_rubric_ignores_keys():
    g = graders.grade_response('{"anything": 1}', "json")
    assert g is not None
    assert g["score"] == 1.0


# ---------------------------------------------------------------------------
# chrf grader (translation metric)

FRENCH_REFERENCE = "Le rapide renard brun saute par-dessus le chien paresseux."
PANGRAM = "the quick brown fox jumps over the lazy dog"


def test_chrf_identical_texts_score_one():
    assert graders.chrf_score(PANGRAM, PANGRAM) == 1.0


def test_chrf_identical_short_texts_score_one():
    # Orders with no n-grams on either side are skipped, so even very short
    # texts score a full 1.0.
    assert graders.chrf_score("hi", "hi") == 1.0


def test_chrf_case_and_whitespace_insensitive():
    assert graders.chrf_score("The Quick\tBrown  FOX", "  the quick brown fox ") == 1.0


def test_chrf_disjoint_texts_score_zero():
    # The two texts share no character n-gram of any order.
    assert graders.chrf_score("aaaaaaaaaa", "bbbbbbbbbb") == 0.0


def test_chrf_unrelated_language_pair_scores_low():
    # Shared letters keep this above 0, but far below a real translation.
    assert (
        graders.chrf_score(
            FRENCH_REFERENCE,
            "Der schnelle braune Fuchs springt über den faulen Hund.",
        )
        < 0.2
    )


def test_chrf_near_match_one_word_changed():
    score = graders.chrf_score(PANGRAM, "the quick brown fox jumps over the lazy cat")
    assert 0.6 < score < 0.95


def test_chrf_matches_sacrebleu_reference_value():
    # Anchor cross-checked against sacrebleu 2.x sentence_chrf (default
    # char_order=6, beta=2, remove_whitespace=True): 90.7436... for the
    # near-miss pangram.
    score = graders.chrf_score(PANGRAM, "the quick brown fox jumps over the lazy cat")
    assert score == pytest.approx(0.9074, abs=1e-4)


def test_chrf_ngrams_span_whitespace_joined_text():
    # Extraction follows sacrebleu's default: tokens are joined before
    # counting, so a text and its whitespace-joined form are identical.
    assert graders.chrf_score("abc def", "abcdef") == 1.0


def test_chrf_empty_input_scores_zero():
    assert graders.chrf_score("", "something") == 0.0
    assert graders.chrf_score("something", "") == 0.0


def test_chrf_grade_response_shape_and_ignores_rubric():
    result = graders.grade_response(
        FRENCH_REFERENCE, "chrf", expected_answer=FRENCH_REFERENCE, rubric="min=10"
    )
    assert result is not None
    assert result["grader"] == "chrf"
    assert result["score"] == 1.0
    assert result["detail"]["chrf"] == result["score"]
    assert result["detail"]["reference"] == FRENCH_REFERENCE


def test_chrf_grade_response_scores_translation_quality():
    result = graders.grade_response(
        "The quick brown fox jumps over the lazy cat.",
        "chrf",
        expected_answer="The quick brown fox jumps over the lazy dog.",
    )
    assert result is not None
    assert 0.6 < result["score"] < 0.95


def test_chrf_grade_response_without_reference_scores_zero():
    result = graders.grade_response("Une traduction quelconque.", "chrf")
    assert result is not None
    assert result["score"] == 0.0
    assert result["detail"]["error"] == "no reference configured"


def test_chrf_is_dispatched_from_known_graders():
    assert "chrf" in graders.KNOWN_GRADERS
    result = graders.grade_response("bonjour", " CHRF ", expected_answer="bonjour")
    assert result is not None
    assert result["grader"] == "chrf"
    assert result["score"] == 1.0
