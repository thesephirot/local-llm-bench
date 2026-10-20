"""Tests for database layer — chain run CRUD."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import database as db
from app.models import ChainRunResult, ChainStepResult


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    """Point the database layer at an isolated temporary DB (auto-restored)."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db.init_db()
    return db


def _make_run(**overrides):
    defaults = dict(
        config_ids=["cfg1"],
        total_steps=1,
        completed_steps=0,
        failed_steps=0,
        started_at="2025-01-01T00:00:00",
        finished_at="2025-01-01T00:01:00",
    )
    defaults.update(overrides)
    return ChainRunResult(**defaults)


def test_save_and_get_chain_run(fresh_db):
    cr = _make_run(config_ids=["cfg1", "cfg2"], total_steps=2, completed_steps=1, failed_steps=1)
    saved = db.save_chain_run(cr)
    assert saved.id == cr.id

    fetched = db.get_chain_run(cr.id)
    assert fetched is not None
    assert fetched.total_steps == 2
    assert fetched.completed_steps == 1
    assert len(fetched.step_results) == 0  # no steps yet


def test_save_and_list_chain_steps(fresh_db):
    cr = _make_run()
    db.save_chain_run(cr)

    cs = ChainStepResult(
        step_index=0,
        config_id="cfg1",
        config_name="Test Config",
        model="test-model",
        success=False,
        error="placeholder",
    )
    db.save_chain_step(cs, cr.id)

    steps = db.list_chain_steps(cr.id)
    assert len(steps) == 1
    assert steps[0].step_index == 0
    assert steps[0].config_name == "Test Config"


def test_delete_chain_run(fresh_db):
    cr = _make_run()
    db.save_chain_run(cr)

    cs = ChainStepResult(step_index=0, config_id="cfg1", config_name="C", model="m")
    db.save_chain_step(cs, cr.id)

    db.delete_chain_run(cr.id)
    assert db.get_chain_run(cr.id) is None
    assert db.list_chain_steps(cr.id) == []


def test_list_chain_runs(fresh_db):
    for i in range(3):
        db.save_chain_run(_make_run(config_ids=[f"cfg{i}"]))

    runs = db.list_chain_runs(limit=10)
    assert len(runs) == 3


def test_row_decoding_ignores_legacy_columns(fresh_db):
    """Databases from older experiments carry extra columns (e.g.
    endpoints.is_judge, results.source). Row -> dataclass decoding must
    ignore unknown columns instead of raising TypeError.

    Regression: /api/endpoints returned 500 with
    "EndpointConfig.__init__() got an unexpected keyword argument 'is_judge'".
    """
    import datetime

    from app.models import BenchmarkResult, EndpointConfig

    with db.get_conn() as conn:
        conn.execute("ALTER TABLE endpoints ADD COLUMN is_judge INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE results ADD COLUMN source TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "INSERT INTO endpoints (id, name, base_url, api_key, extra_headers, is_judge) "
            "VALUES ('e1','Legacy','http://x','','{}',1)"
        )
        conn.commit()

    eps = db.list_endpoints()
    assert len(eps) == 1
    assert isinstance(eps[0], EndpointConfig)
    assert eps[0].id == "e1"
    assert db.get_endpoint("e1").name == "Legacy"

    r = BenchmarkResult(id="r1", endpoint_id="e1", endpoint_name="Legacy",
                        model="m", preset_name="p", prompt="q", response="a",
                        created_at=datetime.datetime.now().isoformat())
    db.save_result(r)
    rows = db.list_results()
    assert len(rows) == 1 and rows[0].id == "r1"
