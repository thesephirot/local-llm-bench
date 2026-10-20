"""Integration tests for the Phase 1 quality-grading data layer.

Covers: quality column round-trips, update_result_quality, seed-preset
grader backfill, and quality aggregation in summary/trends/history.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import database as db
from app.models import BenchmarkResult, PromptPreset


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    """Point the database layer at an isolated temporary DB (auto-restored)."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db.init_db()
    return db


def _make_result(**overrides) -> BenchmarkResult:
    defaults = dict(
        endpoint_id="ep1",
        endpoint_name="Fake",
        model="m1",
        preset_name="reasoning",
        prompt="q",
        response="The answer is 9.",
        prompt_tokens=1,
        completion_tokens=5,
        total_tokens=6,
        total_time_ms=100.0,
        tokens_per_second=50.0,
        created_at="2025-01-01T00:00:00",
    )
    defaults.update(overrides)
    return BenchmarkResult(**defaults)


# ── Quality round-trip ─────────────────────────────────────

def test_result_quality_roundtrip(fresh_db):
    r = _make_result(
        quality_score=0.9,
        quality_detail={"extracted": "9", "expected": "9"},
        grader_type="answer",
        judge_model="",
    )
    db.save_result(r)

    rows = db.list_results()
    assert len(rows) == 1
    assert rows[0].quality_score == pytest.approx(0.9)
    assert rows[0].grader_type == "answer"
    assert rows[0].quality_detail == {"extracted": "9", "expected": "9"}
    assert rows[0].quality_max == 1.0


def test_ungraded_result_stays_null(fresh_db):
    """A result saved without grading keeps quality_score NULL so SQL AVG
    aggregates only graded runs."""
    db.save_result(_make_result())

    got = db.get_result(_make_result().id)
    assert got is None  # sanity: wrong id lookup returns None

    rows = db.list_results()
    assert rows[0].quality_score is None
    assert rows[0].grader_type == ""
    assert rows[0].quality_detail is None

    compact = db.list_results_compact()
    assert compact[0]["quality_score"] is None
    assert compact[0]["grader_type"] == ""


def test_get_result_decodes_quality_detail(fresh_db):
    """get_result returns raw dicts; quality_detail must arrive as a dict."""
    r = _make_result(quality_score=0.5, quality_detail={"best_similarity": 0.5}, grader_type="answer")
    db.save_result(r)

    got = db.get_result(r.id)
    assert isinstance(got["quality_detail"], dict)
    assert got["quality_detail"]["best_similarity"] == pytest.approx(0.5)


def test_list_results_history_includes_quality(fresh_db):
    db.save_result(_make_result(quality_score=1.0, grader_type="refusal"))

    history = db.list_results_history()
    assert history[0]["quality_score"] == pytest.approx(1.0)
    assert history[0]["grader_type"] == "refusal"


# ── update_result_quality ──────────────────────────────────

def test_update_result_quality(fresh_db):
    r = _make_result()
    db.save_result(r)

    ok = db.update_result_quality(r.id, 0.75, {"extracted": "9"}, "answer")
    assert ok is True

    got = db.get_result(r.id)
    assert got["quality_score"] == pytest.approx(0.75)
    assert got["grader_type"] == "answer"
    assert got["quality_detail"] == {"extracted": "9"}


def test_update_result_quality_missing_id(fresh_db):
    assert db.update_result_quality("nope", 1.0, None, "answer") is False


# ── Seed backfill ──────────────────────────────────────────

def test_seed_presets_get_graders(fresh_db):
    """Fresh DBs seed presets with their grading config already set."""
    presets = {p.key: p for p in db.list_presets()}
    assert presets["reasoning"].grader == "answer"
    assert presets["reasoning"].expected_answer == "9"
    assert presets["code"].grader == "code"
    assert presets["simple"].grader == "refusal"
    assert presets["long"].grader == "length"
    assert presets["long"].rubric == "min=1500"
    assert presets["translation"].grader == "answer"
    assert "quick brown fox" in presets["translation"].expected_answer


def test_backfill_never_overwrites_user_grader(fresh_db):
    """An explicit 'none' (or any user-set grader) survives re-init."""
    with db.get_conn() as conn:
        conn.execute("UPDATE presets SET grader='none' WHERE key='reasoning'")
        conn.commit()

    db.init_db()  # re-run migrations + backfill
    presets = {p.key: p for p in db.list_presets()}
    assert presets["reasoning"].grader == "none"


def test_preset_grading_fields_roundtrip(fresh_db):
    p = PromptPreset(key="custom", name="Custom", prompt="p", description="d",
                     steps=["p"], grader="contains", expected_answer="foo, bar",
                     rubric="min=10", test_cases=[{"case": 1}])
    db.save_preset(p)

    got = {q.key: q for q in db.list_presets()}["custom"]
    assert got.grader == "contains"
    assert got.expected_answer == "foo, bar"
    assert got.rubric == "min=10"
    assert got.test_cases == [{"case": 1}]

    as_dict = db.presets_as_dict()["custom"]
    assert as_dict["grader"] == "contains"
    assert as_dict["expected_answer"] == "foo, bar"
    assert as_dict["rubric"] == "min=10"
    assert as_dict["test_cases"] == [{"case": 1}]


# ── Aggregations ───────────────────────────────────────────

def test_summary_avg_quality_skips_ungraded(fresh_db):
    """Only graded, successful runs count toward avg_quality."""
    db.save_result(_make_result(model="graded", quality_score=0.8, grader_type="answer"))
    db.save_result(_make_result(model="graded", quality_score=0.6, grader_type="answer"))
    db.save_result(_make_result(model="ungraded"))
    db.save_result(_make_result(model="failed", quality_score=0.1, grader_type="answer",
                                success=False, error="boom", error_category="other"))

    s = db.get_summary()
    assert s["avg_quality"] == pytest.approx(0.7)
    by_model = {m["model"]: m for m in s["model_stats"]}
    assert by_model["graded"]["avg_quality"] == pytest.approx(0.7)
    assert by_model["ungraded"]["avg_quality"] is None


def test_summary_avg_quality_none_when_no_graded(fresh_db):
    db.save_result(_make_result())
    s = db.get_summary()
    assert s["avg_quality"] is None


def test_trends_include_avg_quality(fresh_db):
    db.save_result(_make_result(quality_score=0.5, grader_type="answer",
                                created_at="2025-01-01T10:00:00"))
    db.save_result(_make_result(quality_score=1.0, grader_type="answer",
                                created_at="2025-01-01T11:00:00"))
    db.save_result(_make_result(created_at="2025-01-01T12:00:00"))

    trends = db.get_trends()
    assert len(trends) == 1
    assert trends[0]["avg_quality"] == pytest.approx(0.75)


# ── Seed upgrade (seed_version marker) ─────────────────────

def test_fresh_db_seeds_all_graded_presets(fresh_db):
    """Fresh DBs get all seed presets incl. the graded, judge and v4 sets."""
    keys = {p.key for p in db.list_presets()}
    assert {"math", "riddle", "instruction", "json", "memory", "open_ended",
            "code_tests", "translation_fr", "translation_de"} <= keys
    presets = {p.key: p for p in db.list_presets()}
    assert presets["open_ended"].grader == "judge"
    assert presets["translation_fr"].grader == "chrf"
    assert len(presets["code_tests"].test_cases) == 3
    assert presets["code_tests"].test_cases[0]["call"] == "is_palindrome('Abba')"
    presets = {p.key: p for p in db.list_presets()}
    assert presets["math"].grader == "answer" and presets["math"].expected_answer == "12"
    assert presets["riddle"].expected_answer == "5"
    assert presets["instruction"].grader == "contains"
    assert presets["json"].rubric == "keys=name,port,enabled,tags"
    assert len(presets["memory"].steps) == 2  # multi-turn context test


def test_seed_upgrade_adds_new_presets_to_existing_db(fresh_db):
    """A pre-version-2 DB gains the new presets on re-init, without
    touching the presets it already has."""
    with db.get_conn() as conn:
        conn.execute("DELETE FROM presets WHERE key IN ('math','riddle','instruction','json','memory','open_ended','code_tests','translation_fr','translation_de')")
        conn.execute("DELETE FROM meta")
        conn.commit()

    db.init_db()
    keys = {p.key for p in db.list_presets()}
    assert {"math", "json", "memory", "open_ended", "code_tests", "translation_fr"} <= keys
    # seed_version marker now set
    with db.get_conn() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='seed_version'").fetchone()[0] == "4"


def test_seed_upgrade_does_not_overwrite_user_edits(fresh_db):
    """A user-customized preset with the same key is left alone."""
    from app.models import PromptPreset
    db.save_preset(PromptPreset(key="math", name="My Math", prompt="custom",
                                steps=["custom"], grader="length", rubric="min=5"))
    db.init_db()
    presets = {p.key: p for p in db.list_presets()}
    assert presets["math"].name == "My Math"
    assert presets["math"].prompt == "custom"


def test_seed_upgrade_respects_deletions(fresh_db):
    """Once the seed_version marker is recorded, deleting a seed preset
    is permanent — no resurrection on restart."""
    with db.get_conn() as conn:
        conn.execute("DELETE FROM presets WHERE key='riddle'")
        conn.commit()
    db.init_db()
    assert "riddle" not in {p.key for p in db.list_presets()}


# ── Preset stats (Phase 4) ─────────────────────────────────

def test_summary_preset_stats_mixed(fresh_db):
    """preset_stats groups successful runs per preset: count includes all
    successful runs while avg_quality only averages graded ones."""
    db.save_result(_make_result(preset_name="reasoning", total_time_ms=100.0,
                                tokens_per_second=50.0, quality_score=0.8,
                                grader_type="answer"))
    db.save_result(_make_result(preset_name="reasoning", total_time_ms=300.0,
                                tokens_per_second=10.0))  # successful but ungraded
    db.save_result(_make_result(preset_name="code", total_time_ms=200.0,
                                tokens_per_second=25.0, quality_score=0.4,
                                grader_type="code"))
    db.save_result(_make_result(preset_name="code", success=False, error="boom",
                                error_category="other", quality_score=0.9,
                                grader_type="answer"))  # failed: never counted

    s = db.get_summary()
    by_preset = {p["preset"]: p for p in s["preset_stats"]}
    assert set(by_preset) == {"reasoning", "code"}
    # ordered by preset name ASC
    assert [p["preset"] for p in s["preset_stats"]] == ["code", "reasoning"]

    reasoning = by_preset["reasoning"]
    assert reasoning["count"] == 2  # both successful runs, graded or not
    assert reasoning["avg_latency_ms"] == pytest.approx(200.0)
    assert reasoning["avg_tps"] == pytest.approx(30.0)
    assert reasoning["avg_quality"] == pytest.approx(0.8)  # only the graded run

    code = by_preset["code"]
    assert code["count"] == 1  # the failed run is excluded
    assert code["avg_latency_ms"] == pytest.approx(200.0)
    assert code["avg_tps"] == pytest.approx(25.0)
    assert code["avg_quality"] == pytest.approx(0.4)  # failed run's 0.9 ignored


def test_summary_preset_stats_avg_quality_none_when_no_graded(fresh_db):
    db.save_result(_make_result(preset_name="reasoning"))
    db.save_result(_make_result(preset_name="reasoning", total_time_ms=300.0))

    s = db.get_summary()
    assert len(s["preset_stats"]) == 1
    entry = s["preset_stats"][0]
    assert entry["preset"] == "reasoning"
    assert entry["count"] == 2
    assert entry["avg_quality"] is None
    assert entry["avg_latency_ms"] == pytest.approx(200.0)


def test_summary_preset_stats_empty_when_no_success(fresh_db):
    """The zero-success early return carries an empty preset_stats list."""
    db.save_result(_make_result(success=False, error="boom", error_category="other"))

    s = db.get_summary()
    assert s["preset_stats"] == []
