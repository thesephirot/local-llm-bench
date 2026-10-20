from __future__ import annotations

import asyncio
import datetime
import json
import logging
import sqlite3
import os
import uuid
from contextlib import contextmanager
from dataclasses import fields
from typing import List

logger = logging.getLogger(__name__)


def _filtered_for(cls, d: dict) -> dict:
    """Keep only keys that are fields of *cls*.

    Databases written by older experiments can carry extra columns (e.g.
    endpoints.is_judge, results.source); row dicts are filtered so dataclass
    construction never breaks on unknown legacy columns."""
    valid = {f.name for f in fields(cls)}
    return {k: v for k, v in d.items() if k in valid}

from .models import EndpointConfig, PromptPreset, ChainConfig, BenchmarkResult, ChainRunResult, ChainStepResult

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "benchmarks.db")

# Seed presets when no user presets exist
SEED_PRESETS = [
    {"key": "simple", "name": "Simple Echo", "description": "Short conversational prompt — measures basic latency.",
     "prompt": "Hello, how are you today?"},
    {"key": "code", "name": "Code Generation", "description": "Code generation — tests structured output.",
     "prompt": "Write a Python function that computes the Fibonacci sequence up to n terms using an iterative approach. Include docstrings and type hints."},
    {"key": "reasoning", "name": "Logical Reasoning", "description": "Trick question — tests reasoning over pattern-matching.",
     "prompt": "A farmer has 17 sheep. All but 9 run away. How many sheep does the farmer have left? Explain your reasoning step by step."},
    {"key": "long", "name": "Long Response", "description": "Long-form generation — tests sustained throughput.",
     "prompt": "Write a comprehensive essay about the history and impact of the internet, covering its origins in the 1960s, the rise of the World Wide Web, the dot-com bubble, social media, and the modern era. Include key dates and figures."},
    {"key": "translation", "name": "Translation", "description": "Round-trip translation — tests multilingual ability.",
     "prompt": 'Translate the following English paragraph into French, then back into English: "The quick brown fox jumps over the lazy dog." Show each step.'},
    # Added in seed version 2 — graded capability presets.
    {"key": "math", "name": "Math Word Problem", "description": "Two-step arithmetic — tests numeric reasoning.",
     "grader": "answer", "expected_answer": "12",
     "prompt": "A shop sells apples at 3 for $2. How much do 18 apples cost, in dollars? Think step by step, then end your reply with 'Answer: <number>'."},
    {"key": "riddle", "name": "Trick Question", "description": "Classic bat-and-ball riddle — tests careful reasoning over pattern-matching.",
     "grader": "answer", "expected_answer": "5",
     "prompt": "A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. How much does the ball cost, in cents? Think carefully, then end your reply with 'Answer: <number>'."},
    {"key": "instruction", "name": "Instruction Following", "description": "Response must include required terms — tests prompt compliance.",
     "grader": "contains", "expected_answer": "resolver, cache, ttl",
     "prompt": "Explain how DNS resolution works in two or three short paragraphs. Your explanation must include all of these terms: resolver, cache, TTL."},
    {"key": "json", "name": "Structured JSON", "description": "Strict machine-readable output — tests format compliance.",
     "grader": "json", "rubric": "keys=name,port,enabled,tags",
     "prompt": 'Return ONLY a valid JSON object — no markdown fences, no explanation. It must describe a service using exactly these keys: name (string "bench-mock"), port (integer 9090), enabled (boolean true), tags (array of strings).'},
    {"key": "memory", "name": "Context Memory", "description": "Two-turn conversation — tests context retention across turns.",
     "grader": "answer", "expected_answer": "Christian",
     "prompt": "My name is Christian. Acknowledge this briefly.",
     "steps": ["My name is Christian. Acknowledge this briefly.",
               "What is my name? Reply with just the name and nothing else."]},
    # Added in seed version 3 — the judge-graded open-ended preset.
    {"key": "open_ended", "name": "Open Question (Judge)", "description": "Open-ended explanation — graded by the configured judge model (⚙ Judge).",
     "grader": "judge", "rubric": "",
     "prompt": "Explain the difference between TCP and UDP to a junior developer. Cover reliability, ordering, and typical use cases, and state when you would choose each."},
    # Added in seed version 4 — code execution + chrF translation presets.
    {"key": "code_tests", "name": "Code Tests (Execution)",
     "description": "Write is_palindrome — verified by executing test cases in a sandbox.",
     "grader": "code",
     "prompt": "Write a Python function is_palindrome(s) that returns True if the string is a palindrome, ignoring case, spaces and punctuation. Provide only the function inside a single Python code block.",
     "test_cases": [
         {"name": "abba", "call": "is_palindrome('Abba')", "expected": "True", "match": "exact"},
         {"name": "not palindrome", "call": "is_palindrome('hello')", "expected": "False", "match": "exact"},
         {"name": "sentence with punctuation", "call": "is_palindrome('A man, a plan, a canal: Panama')", "expected": "True", "match": "exact"},
     ]},
    {"key": "translation_fr", "name": "Translation FR (chrF)",
     "description": "English→French translation — scored with chrF against a reference.",
     "grader": "chrf", "expected_answer": "Le rapide renard brun saute par-dessus le chien paresseux.",
     "prompt": 'Translate the following sentence into French. Reply with ONLY the translation, nothing else: "The quick brown fox jumps over the lazy dog."'},
    {"key": "translation_de", "name": "Translation DE (chrF)",
     "description": "English→German translation — scored with chrF against a reference.",
     "grader": "chrf", "expected_answer": "Der schnelle braune Fuchs springt über den faulen Hund.",
     "prompt": 'Translate the following sentence into German. Reply with ONLY the translation, nothing else: "The quick brown fox jumps over the lazy dog."'},
]

# Seed version: bumped whenever SEED_PRESETS gains new presets so existing
# DBs pick them up. A marker row in the meta table records which versions a
# DB has already received — presets a user deleted are never re-added.
CURRENT_SEED_VERSION = 4


def init_db() -> None:
    with get_conn() as conn:
        # Migrate the legacy swap_configs table to chain_configs (pre-rename DBs)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "swap_configs" in tables and "chain_configs" not in tables:
            conn.execute("ALTER TABLE swap_configs RENAME TO chain_configs")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS endpoints (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                base_url TEXT NOT NULL,
                api_key TEXT NOT NULL DEFAULT '',
                extra_headers TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS results (
                id TEXT PRIMARY KEY,
                endpoint_id TEXT NOT NULL,
                endpoint_name TEXT NOT NULL,
                model TEXT NOT NULL,
                preset_name TEXT NOT NULL,
                prompt TEXT NOT NULL,
                response TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                time_to_first_token_ms REAL NOT NULL DEFAULT 0,
                total_time_ms REAL NOT NULL DEFAULT 0,
                tokens_per_second REAL NOT NULL DEFAULT 0,
                output_length INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                success INTEGER NOT NULL DEFAULT 1,
                error TEXT NOT NULL DEFAULT '',
                error_category TEXT NOT NULL DEFAULT '',
                status_code INTEGER,
                tokens_estimated INTEGER NOT NULL DEFAULT 0,
                steps TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS presets (
                id TEXT PRIMARY KEY,
                key TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                prompt TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                steps TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS chain_configs (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                endpoint_id TEXT NOT NULL,
                endpoint_name TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                models TEXT NOT NULL DEFAULT '[]',
                preset_key TEXT NOT NULL DEFAULT '',
                preset_name TEXT NOT NULL DEFAULT '',
                max_tokens INTEGER NOT NULL DEFAULT 2048,
                temperature REAL NOT NULL DEFAULT 0.7,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chain_runs (
                id TEXT PRIMARY KEY,
                config_ids TEXT NOT NULL,
                total_steps INTEGER NOT NULL DEFAULT 0,
                completed_steps INTEGER NOT NULL DEFAULT 0,
                failed_steps INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                current_step_index INTEGER,
                current_model TEXT NOT NULL DEFAULT '',
                steps_done INTEGER NOT NULL DEFAULT 0,
                heartbeat TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS chain_steps (
                id TEXT PRIMARY KEY,
                chain_run_id TEXT NOT NULL,
                step_index INTEGER NOT NULL DEFAULT 0,
                config_id TEXT NOT NULL,
                config_name TEXT NOT NULL,
                model TEXT NOT NULL,
                benchmark_result_id TEXT,
                error TEXT NOT NULL DEFAULT '',
                success INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (chain_run_id) REFERENCES chain_runs(id),
                FOREIGN KEY (benchmark_result_id) REFERENCES results(id)
            );
        """)
        # Migrations: add columns if missing
        for col_def in [
            ("results", "output_length", "INTEGER NOT NULL DEFAULT 0"),
            ("results", "success", "INTEGER NOT NULL DEFAULT 1"),
            ("results", "error", "TEXT NOT NULL DEFAULT ''"),
            ("results", "error_category", "TEXT NOT NULL DEFAULT ''"),
            ("results", "status_code", "INTEGER"),
            ("results", "tokens_estimated", "INTEGER NOT NULL DEFAULT 0"),
            ("presets", "steps", "TEXT NOT NULL DEFAULT '[]'"),
            ("results", "steps", "TEXT NOT NULL DEFAULT '[]'"),
            # Quality grading (Phase 1); quality_score NULL = ungraded
            ("results", "quality_score", "REAL"),
            ("results", "quality_max", "REAL NOT NULL DEFAULT 1.0"),
            ("results", "quality_detail", "TEXT"),
            ("results", "grader_type", "TEXT NOT NULL DEFAULT ''"),
            ("results", "judge_model", "TEXT NOT NULL DEFAULT ''"),
            ("presets", "grader", "TEXT NOT NULL DEFAULT ''"),
            ("presets", "expected_answer", "TEXT NOT NULL DEFAULT ''"),
            ("presets", "rubric", "TEXT NOT NULL DEFAULT ''"),
            ("presets", "test_cases", "TEXT NOT NULL DEFAULT '[]'"),
        ]:
            try:
                conn.execute(f"ALTER TABLE {col_def[0]} ADD COLUMN {col_def[1]} {col_def[2]}")
                conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists
            except Exception:
                logger.warning("Migration failed for %s.%s", col_def[0], col_def[1], exc_info=True)

        # Chain-related tables are created above; add columns if they were added later
        for col_def in [
            ("chain_steps", "benchmark_result_id", "TEXT"),
            ("chain_steps", "error_category", "TEXT NOT NULL DEFAULT ''"),
            ("chain_steps", "status_code", "INTEGER"),
            ("chain_configs", "models", "TEXT NOT NULL DEFAULT '[]'"),
            ("chain_runs", "current_step_index", "INTEGER"),
            ("chain_runs", "current_model", "TEXT NOT NULL DEFAULT ''"),
            ("chain_runs", "steps_done", "INTEGER NOT NULL DEFAULT 0"),
            ("chain_runs", "heartbeat", "TEXT NOT NULL DEFAULT ''"),
        ]:
            try:
                conn.execute(f"ALTER TABLE {col_def[0]} ADD COLUMN {col_def[1]} {col_def[2]}")
                conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists
            except Exception:
                logger.warning("Migration failed for %s.%s", col_def[0], col_def[1], exc_info=True)

        # Backfill multi-model list from the legacy single-model column
        for r in conn.execute("SELECT id, model, models FROM chain_configs").fetchall():
            try:
                existing = json.loads(r["models"] or "[]")
            except json.JSONDecodeError:
                existing = []
            if not existing and r["model"]:
                conn.execute("UPDATE chain_configs SET models=? WHERE id=?",
                             (json.dumps([r["model"]]), r["id"]))
        conn.commit()

        # Seed presets if table is empty
        row = conn.execute("SELECT COUNT(*) FROM presets").fetchone()
        if row[0] == 0:
            for p in SEED_PRESETS:
                _insert_seed_preset(conn, p)
            conn.commit()

        # Backfill seed-preset graders for pre-grading DBs: only when the stored
        # grader is '' (never configured; an explicit 'none' counts as user-set).
        seed_graders = {
            "simple": {"grader": "refusal"},
            "code": {"grader": "code"},
            "reasoning": {"grader": "answer", "expected_answer": "9"},
            "long": {"grader": "length", "rubric": "min=1500"},
            "translation": {"grader": "answer",
                            "expected_answer": "The quick brown fox jumps over the lazy dog."},
        }
        for key, grading in seed_graders.items():
            row = conn.execute("SELECT id FROM presets WHERE key=? AND grader=''", (key,)).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE presets SET grader=?, expected_answer=?, rubric=? WHERE id=?",
                    (grading["grader"], grading.get("expected_answer", ""),
                     grading.get("rubric", ""), row["id"]),
                )
        conn.commit()

        # Add presets introduced after a DB was first created. The meta
        # seed_version marker keeps user-deleted presets from resurrecting.
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        ver_row = conn.execute("SELECT value FROM meta WHERE key='seed_version'").fetchone()
        try:
            seed_version = int(ver_row["value"]) if ver_row else 0
        except (TypeError, ValueError):
            seed_version = 0
        if seed_version < CURRENT_SEED_VERSION:
            for p in SEED_PRESETS:
                if conn.execute("SELECT 1 FROM presets WHERE key=?", (p["key"],)).fetchone():
                    continue  # user already has (possibly customized) it
                _insert_seed_preset(conn, p)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('seed_version', ?)",
                (str(CURRENT_SEED_VERSION),),
            )
            conn.commit()


def _insert_seed_preset(conn, p: dict) -> None:
    """Insert one SEED_PRESETS entry with its grading config and steps."""
    steps = p.get("steps") or []
    preset = PromptPreset(
        key=p["key"], name=p["name"], prompt=p.get("prompt", ""),
        description=p["description"], steps=steps,
        grader=p.get("grader", ""), expected_answer=p.get("expected_answer", ""),
        rubric=p.get("rubric", ""), test_cases=p.get("test_cases") or [],
    )
    conn.execute(
        "INSERT INTO presets (id, key, name, prompt, description, steps, grader, expected_answer, rubric, test_cases) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (preset.id, preset.key, preset.name, preset.prompt, preset.description,
         json.dumps(preset.steps), preset.grader, preset.expected_answer, preset.rubric,
         json.dumps(preset.test_cases)),
    )


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


async def _db_sync(func, *args):
    """Run a synchronous DB function in a thread pool to avoid blocking the event loop."""
    return await asyncio.to_thread(func, *args)


# ── Endpoints ──────────────────────────────────────────────

def save_endpoint(ep: EndpointConfig) -> EndpointConfig:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO endpoints (id, name, base_url, api_key, extra_headers) VALUES (?,?,?,?,?)",
            (ep.id, ep.name, ep.base_url, ep.api_key, ep.extra_headers),
        )
        conn.commit()
    return ep


def list_endpoints() -> List[EndpointConfig]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM endpoints ORDER BY rowid DESC").fetchall()
    return [EndpointConfig(**_filtered_for(EndpointConfig, dict(r))) for r in rows]


def get_endpoint(ep_id: str) -> EndpointConfig | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM endpoints WHERE id=?", (ep_id,)).fetchone()
    if row is None:
        return None
    return EndpointConfig(**_filtered_for(EndpointConfig, dict(row)))


def delete_endpoint(ep_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM endpoints WHERE id=?", (ep_id,))
        conn.commit()


# ── Judge config ───────────────────────────────────────────

JUDGE_ENDPOINT_KEY = "judge_endpoint_id"
JUDGE_MODEL_KEY = "judge_model"


def get_judge_config() -> dict | None:
    """Return {'endpoint_id', 'model'} for the configured judge, or None.

    None is also returned on a missing meta table (pre-Phase-1 DBs)."""
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT key, value FROM meta WHERE key IN (?, ?)",
                (JUDGE_ENDPOINT_KEY, JUDGE_MODEL_KEY),
            ).fetchall()
    except sqlite3.OperationalError:
        return None
    values = {r["key"]: r["value"] or "" for r in rows}
    endpoint_id = values.get(JUDGE_ENDPOINT_KEY, "")
    model = values.get(JUDGE_MODEL_KEY, "")
    if endpoint_id and model:
        return {"endpoint_id": endpoint_id, "model": model}
    return None


def save_judge_config(endpoint_id: str, model: str) -> None:
    """Store the judge endpoint id and model in the meta table."""
    with get_conn() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            [(JUDGE_ENDPOINT_KEY, endpoint_id), (JUDGE_MODEL_KEY, model)],
        )
        conn.commit()


def clear_judge_config() -> None:
    """Remove the judge configuration from the meta table."""
    with get_conn() as conn:
        try:
            conn.execute(
                "DELETE FROM meta WHERE key IN (?, ?)",
                (JUDGE_ENDPOINT_KEY, JUDGE_MODEL_KEY),
            )
        except sqlite3.OperationalError:
            return  # meta table missing — nothing to clear
        conn.commit()


# ── Presets ────────────────────────────────────────────────

def _row_to_preset(row) -> PromptPreset:
    """Map a presets row to the dataclass, decoding the steps/test_cases JSON
    and falling back to [prompt] when steps is empty."""
    d = dict(row)
    try:
        steps = json.loads(d.pop("steps", "[]") or "[]")
    except json.JSONDecodeError:
        steps = []
    if not steps and d.get("prompt"):
        steps = [d["prompt"]]
    d["steps"] = steps
    try:
        test_cases = json.loads(d.pop("test_cases", "[]") or "[]")
    except json.JSONDecodeError:
        test_cases = []
    d["test_cases"] = test_cases
    return PromptPreset(**_filtered_for(PromptPreset, d))


def list_presets() -> List[PromptPreset]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM presets ORDER BY rowid ASC").fetchall()
    return [_row_to_preset(r) for r in rows]


def save_preset(p: PromptPreset) -> PromptPreset:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO presets (id, key, name, prompt, description, steps, "
            "grader, expected_answer, rubric, test_cases) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (p.id, p.key, p.name, p.prompt, p.description, json.dumps(p.steps),
             p.grader, p.expected_answer, p.rubric, json.dumps(p.test_cases)),
        )
        conn.commit()
    return p


def delete_preset(preset_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM presets WHERE id=?", (preset_id,))
        conn.commit()


def presets_as_dict() -> dict:
    """Return presets keyed by their key field (for backward compat)."""
    result = {}
    for p in list_presets():
        result[p.key] = {
            "id": p.id,
            "key": p.key,
            "name": p.name,
            "prompt": p.prompt,
            "description": p.description,
            "steps": p.steps,
            "grader": p.grader,
            "expected_answer": p.expected_answer,
            "rubric": p.rubric,
            "test_cases": p.test_cases,
        }
    return result


# ── Chain Configs ──────────────────────────────────────────

def _row_to_chain_config(row) -> ChainConfig:
    """Map a chain_configs row to the dataclass, decoding the models JSON
    and falling back to the legacy single-model column."""
    d = dict(row)
    legacy_model = d.pop("model", "")
    try:
        models = json.loads(d.pop("models", "[]") or "[]")
    except json.JSONDecodeError:
        models = []
    if not models and legacy_model:
        models = [legacy_model]
    d["models"] = models
    return ChainConfig(**_filtered_for(ChainConfig, d))


def get_chain_config(cfg_id: str) -> ChainConfig | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM chain_configs WHERE id=?", (cfg_id,)).fetchone()
    if row is None:
        return None
    return _row_to_chain_config(row)


def list_chain_configs() -> List[ChainConfig]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM chain_configs ORDER BY created_at DESC").fetchall()
    return [_row_to_chain_config(r) for r in rows]


def save_chain_config(cfg: ChainConfig) -> ChainConfig:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO chain_configs (id, name, endpoint_id, endpoint_name, model, models, "
            "preset_key, preset_name, max_tokens, temperature, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (cfg.id, cfg.name, cfg.endpoint_id, cfg.endpoint_name,
             cfg.models[0] if cfg.models else "", json.dumps(cfg.models),
             cfg.preset_key, cfg.preset_name, cfg.max_tokens, cfg.temperature,
             cfg.notes, cfg.created_at),
        )
        conn.commit()
    return cfg


def delete_chain_config(cfg_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM chain_configs WHERE id=?", (cfg_id,))
        conn.commit()


# ── Results ────────────────────────────────────────────────

def save_result(r: BenchmarkResult) -> BenchmarkResult:
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO results (
                id, endpoint_id, endpoint_name, model, preset_name,
                prompt, response, prompt_tokens, completion_tokens, total_tokens,
                time_to_first_token_ms, total_time_ms, tokens_per_second, output_length, created_at,
                success, error, error_category, status_code, tokens_estimated, steps,
                quality_score, quality_max, quality_detail, grader_type, judge_model
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (r.id, r.endpoint_id, r.endpoint_name, r.model, r.preset_name,
             r.prompt, r.response, r.prompt_tokens, r.completion_tokens, r.total_tokens,
             r.time_to_first_token_ms, r.total_time_ms, r.tokens_per_second,
             r.output_length, r.created_at,
             1 if r.success else 0, r.error, r.error_category, r.status_code,
             1 if r.tokens_estimated else 0, json.dumps(r.steps),
             r.quality_score, r.quality_max,
             json.dumps(r.quality_detail) if r.quality_detail is not None else None,
             r.grader_type, r.judge_model),
        )
        conn.commit()
    return r


def _row_to_benchmark_result(d: dict) -> BenchmarkResult:
    """Decode the steps/quality_detail JSON columns before constructing BenchmarkResult.

    Accepts steps/quality_detail as JSON strings (raw DB row), already-decoded
    values (e.g. from get_result), or missing/None."""
    steps = d.get("steps")
    if isinstance(steps, str):
        try:
            steps = json.loads(steps or "[]")
        except json.JSONDecodeError:
            steps = []
    d["steps"] = steps if isinstance(steps, list) else []
    quality_detail = d.get("quality_detail")
    if isinstance(quality_detail, str):
        try:
            quality_detail = json.loads(quality_detail or "null")
        except json.JSONDecodeError:
            quality_detail = None
    d["quality_detail"] = quality_detail if isinstance(quality_detail, dict) else None
    return BenchmarkResult(**_filtered_for(BenchmarkResult, d))


def list_results(limit: int = 200) -> List[BenchmarkResult]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM results ORDER BY rowid DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_row_to_benchmark_result(dict(r)) for r in rows]


def delete_result(result_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM results WHERE id=?", (result_id,))
        conn.commit()


def update_result_quality(result_id: str, score: float, detail: dict | None, grader_type: str,
                          judge_model: str = "") -> bool:
    """Store a quality grade on an existing result (e.g. retroactive re-grading).

    Returns True when the result row was found and updated."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE results SET quality_score=?, quality_max=1.0, quality_detail=?, grader_type=?, judge_model=? WHERE id=?",
            (score, json.dumps(detail) if detail is not None else None, grader_type,
             judge_model, result_id),
        )
        conn.commit()
        return cur.rowcount > 0


# ── Filtered listing ───────────────────────────────────────

def _build_filter(
    model: str | None = None,
    preset: str | None = None,
    endpoint: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> tuple[str, list]:
    conditions = []
    params: list = []
    if model:
        conditions.append("model = ?")
        params.append(model)
    if preset:
        conditions.append("preset_name = ?")
        params.append(preset)
    if endpoint:
        conditions.append("endpoint_id = ?")
        params.append(endpoint)
    if from_date:
        conditions.append("created_at >= ?")
        params.append(from_date)
    if to_date:
        conditions.append("created_at <= ?")
        params.append(to_date)
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    return where, params


def list_results_filter(
    limit: int = 200,
    model: str | None = None,
    preset: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> List[BenchmarkResult]:
    where, params = _build_filter(model, preset, from_date=from_date, to_date=to_date)
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM results{where} ORDER BY created_at DESC LIMIT ?",
            params,
        ).fetchall()
    return [_row_to_benchmark_result(dict(r)) for r in rows]


def list_results_compact(limit: int = 200) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, endpoint_name, model, preset_name,
                   total_time_ms, tokens_per_second, completion_tokens,
                   prompt_tokens, output_length, created_at,
                   quality_score, grader_type
            FROM results
            ORDER BY created_at DESC LIMIT ?
            """, (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def list_results_history(
    limit: int = 200,
    model: str | None = None,
    preset: str | None = None,
    endpoint: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[dict]:
    """Compact listing for the history table — no prompt/response bodies.

    quality_detail IS included (decoded) so the UI can show judge opinions
    and grader detail inline without fetching each result."""
    where, params = _build_filter(model, preset, endpoint, from_date, to_date)
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT id, endpoint_id, endpoint_name, model, preset_name,
                   total_time_ms, time_to_first_token_ms, tokens_per_second,
                   completion_tokens, output_length, created_at, success, error,
                   quality_score, grader_type, quality_detail
            FROM results{where}
            ORDER BY created_at DESC LIMIT ?
            """,
            params,
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["quality_detail"] = json.loads(d.get("quality_detail") or "null")
        except (json.JSONDecodeError, TypeError):
            d["quality_detail"] = None
        out.append(d)
    return out


def get_result(result_id: str) -> dict | None:
    """Fetch a single result with full prompt/response."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM results WHERE id = ?", (result_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    try:
        d["steps"] = json.loads(d.get("steps", "[]") or "[]")
    except json.JSONDecodeError:
        d["steps"] = []
    try:
        d["quality_detail"] = json.loads(d.get("quality_detail") or "null")
    except (json.JSONDecodeError, TypeError):
        d["quality_detail"] = None
    return d


# ── Comparison ─────────────────────────────────────────────

def compare_results(result_ids: list[str]) -> list[dict]:
    """Fetch full results for comparison."""
    if not result_ids:
        return []
    results = []
    for rid in result_ids:
        r = get_result(rid)
        if r:
            results.append(r)
    return results


# ── Summary statistics ─────────────────────────────────────

def get_summary() -> dict:
    with get_conn() as conn:
        total_runs = conn.execute("SELECT COUNT(*) FROM results").fetchone()[0]
        failed_runs = conn.execute("SELECT COUNT(*) FROM results WHERE success = 0").fetchone()[0]
        ok_runs = total_runs - failed_runs
        if ok_runs == 0:
            return {
                "total_runs": total_runs,
                "failed_runs": failed_runs,
                "unique_models": [],
                "unique_presets": [],
                "avg_latency_ms": 0,
                "avg_ttfb_ms": 0,
                "avg_tps": 0,
                "best_tps": 0,
                "best_tps_model": "",
                "worst_tps": 0,
                "worst_tps_model": "",
                "avg_quality": None,
                "model_stats": [],
                "preset_stats": [],
            }

        row = conn.execute(
            """
            SELECT
                AVG(total_time_ms) as avg_latency_ms,
                AVG(time_to_first_token_ms) as avg_ttfb_ms,
                AVG(tokens_per_second) as avg_tps,
                ROUND(AVG(quality_score), 3) as avg_quality
            FROM results WHERE success = 1
            """
        ).fetchone()
        d = dict(row)

        best = conn.execute(
            "SELECT model, tokens_per_second FROM results WHERE success = 1 ORDER BY tokens_per_second DESC LIMIT 1"
        ).fetchone()
        worst = conn.execute(
            "SELECT model, tokens_per_second FROM results WHERE success = 1 ORDER BY tokens_per_second ASC LIMIT 1"
        ).fetchone()

        models_row = conn.execute("SELECT DISTINCT model FROM results").fetchall()
        presets_row = conn.execute("SELECT DISTINCT preset_name FROM results").fetchall()

        model_stats = []
        models = conn.execute("SELECT DISTINCT model FROM results WHERE success = 1").fetchall()
        for m in models:
            model_name = m[0]
            stat = conn.execute(
                """
                SELECT
                    COUNT(*) as count,
                    AVG(total_time_ms) as avg_latency_ms,
                    AVG(time_to_first_token_ms) as avg_ttfb_ms,
                    AVG(tokens_per_second) as avg_tps,
                    MIN(total_time_ms) as min_latency,
                    MAX(total_time_ms) as max_latency,
                    ROUND(AVG(quality_score), 3) as avg_quality
                FROM results WHERE model = ? AND success = 1
                """, (model_name,)
            ).fetchone()
            sd = dict(stat)
            sd["model"] = model_name
            model_stats.append(sd)

        preset_stats = []
        presets = conn.execute(
            """
            SELECT
                preset_name,
                COUNT(*) as count,
                ROUND(AVG(total_time_ms), 2) as avg_latency_ms,
                ROUND(AVG(tokens_per_second), 2) as avg_tps,
                ROUND(AVG(quality_score), 3) as avg_quality
            FROM results WHERE success = 1
            GROUP BY preset_name ORDER BY preset_name ASC
            """
        ).fetchall()
        for p in presets:
            preset_stats.append({
                "preset": p["preset_name"],
                "count": p["count"],
                "avg_latency_ms": p["avg_latency_ms"],
                "avg_tps": p["avg_tps"],
                "avg_quality": p["avg_quality"],
            })

        return {
            "total_runs": total_runs,
            "failed_runs": failed_runs,
            "unique_models": [r[0] for r in models_row],
            "unique_presets": [r[0] for r in presets_row],
            "avg_latency_ms": round(d["avg_latency_ms"] or 0, 2),
            "avg_ttfb_ms": round(d["avg_ttfb_ms"] or 0, 2),
            "avg_tps": round(d["avg_tps"] or 0, 2),
            "best_tps": round(best[1], 2) if best else 0,
            "best_tps_model": best[0] if best else "",
            "worst_tps": round(worst[1], 2) if worst else 0,
            "worst_tps_model": worst[0] if worst else "",
            "avg_quality": d["avg_quality"],
            "model_stats": model_stats,
            "preset_stats": preset_stats,
        }


def delete_all_results() -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM results")
        conn.commit()


# ── Trends ─────────────────────────────────────────────────

def get_trends(
    model: str | None = None,
    preset: str | None = None,
    endpoint: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    group_by: str = "day",
) -> list[dict]:
    """Time-series trend data grouped by day/hour (successful runs only)."""
    where, params = _build_filter(model, preset, endpoint, from_date, to_date)
    where = (where + " AND success = 1") if where else " WHERE success = 1"

    if group_by == "hour":
        date_fmt = "strftime('%Y-%m-%d %H:00', created_at)"
    else:
        date_fmt = "strftime('%Y-%m-%d', created_at)"

    query = f"""
        SELECT
            {date_fmt} as period,
            COUNT(*) as count,
            AVG(total_time_ms) as avg_latency_ms,
            AVG(time_to_first_token_ms) as avg_ttfb_ms,
            AVG(tokens_per_second) as avg_tps,
            AVG(completion_tokens) as avg_tokens,
            AVG(quality_score) as avg_quality
        FROM results{where}
        GROUP BY period
        ORDER BY period ASC
    """
    with get_conn() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def get_best_worst() -> dict:
    """Return best and worst runs across key metrics (successful runs only)."""
    with get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM results WHERE success = 1").fetchone()[0]
        if total == 0:
            return {}

        best_tps = conn.execute(
            "SELECT * FROM results WHERE success = 1 ORDER BY tokens_per_second DESC LIMIT 1"
        ).fetchone()
        worst_tps = conn.execute(
            "SELECT * FROM results WHERE success = 1 ORDER BY tokens_per_second ASC LIMIT 1"
        ).fetchone()
        best_latency = conn.execute(
            "SELECT * FROM results WHERE success = 1 AND total_time_ms > 0 ORDER BY total_time_ms ASC LIMIT 1"
        ).fetchone()
        worst_latency = conn.execute(
            "SELECT * FROM results WHERE success = 1 ORDER BY total_time_ms DESC LIMIT 1"
        ).fetchone()
        best_ttfb = conn.execute(
            "SELECT * FROM results WHERE success = 1 AND time_to_first_token_ms > 0 ORDER BY time_to_first_token_ms ASC LIMIT 1"
        ).fetchone()
        worst_ttfb = conn.execute(
            "SELECT * FROM results WHERE success = 1 ORDER BY time_to_first_token_ms DESC LIMIT 1"
        ).fetchone()

    return {
        "best_tps": dict(best_tps) if best_tps else None,
        "worst_tps": dict(worst_tps) if worst_tps else None,
        "best_latency": dict(best_latency) if best_latency else None,
        "worst_latency": dict(worst_latency) if worst_latency else None,
        "best_ttfb": dict(best_ttfb) if best_ttfb else None,
        "worst_ttfb": dict(worst_ttfb) if worst_ttfb else None,
    }


# ── Chain Runs ─────────────────────────────────────────────

def save_chain_run(cr: ChainRunResult) -> ChainRunResult:
    """Persist a chain run result (without steps). Uses INSERT OR REPLACE for idempotency."""
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO chain_runs (id, config_ids, total_steps, completed_steps, failed_steps, started_at, finished_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (cr.id, json.dumps(cr.config_ids), cr.total_steps, cr.completed_steps,
             cr.failed_steps, cr.started_at, cr.finished_at),
        )
        conn.commit()
    return cr


_PROGRESS_COLS = ("current_step_index", "current_model", "steps_done", "heartbeat")


def _row_to_chain_run(d: dict) -> ChainRunResult:
    """Build a ChainRunResult from a chain_runs row, stripping the
    live-progress columns (exposed separately via /api/chain-status)."""
    d["config_ids"] = json.loads(d["config_ids"])
    for k in _PROGRESS_COLS:
        d.pop(k, None)
    return ChainRunResult(**_filtered_for(ChainRunResult, d))


def list_chain_runs(limit: int = 100) -> List[ChainRunResult]:
    """List chain runs ordered by most recent."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM chain_runs ORDER BY rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    results = []
    for r in rows:
        cr = _row_to_chain_run(dict(r))
        cr.step_results = list_chain_steps(cr.id)
        results.append(cr)
    return results


def get_chain_run(chain_id: str) -> ChainRunResult | None:
    """Fetch a single chain run with its steps."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM chain_runs WHERE id=?", (chain_id,)).fetchone()
    if row is None:
        return None
    cr = _row_to_chain_run(dict(row))
    cr.step_results = list_chain_steps(chain_id)
    return cr


def update_chain_progress(chain_id: str, step_index: int | None, model: str, steps_done: int) -> None:
    """Heartbeat used by /api/chain-status to survive server restarts."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE chain_runs SET current_step_index=?, current_model=?, steps_done=?, heartbeat=? WHERE id=?",
            (step_index, model, steps_done, datetime.datetime.now().isoformat(), chain_id),
        )
        conn.commit()


def list_unfinished_chains() -> List[dict]:
    """Chains never finalized (running, or orphaned by a crash/restart)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, started_at, total_steps, current_step_index, current_model, steps_done, heartbeat "
            "FROM chain_runs WHERE finished_at='' ORDER BY rowid DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def save_chain_step(cs: ChainStepResult, chain_run_id: str) -> ChainStepResult:
    """Persist a single step within a chain run."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO chain_steps (id, chain_run_id, step_index, config_id, config_name, model, benchmark_result_id, error, success, error_category, status_code) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (cs.id if hasattr(cs, 'id') and cs.id else uuid.uuid4().hex[:12],
             chain_run_id, cs.step_index, cs.config_id, cs.config_name,
             cs.model, cs.benchmark_result.id if cs.benchmark_result else None,
             cs.error, 1 if cs.success else 0,
             getattr(cs, 'error_category', ''), getattr(cs, 'status_code', None)),
        )
        conn.commit()
    return cs


def list_chain_steps(chain_run_id: str) -> List[ChainStepResult]:
    """Fetch all steps for a chain run in order."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM chain_steps WHERE chain_run_id=? ORDER BY step_index ASC",
            (chain_run_id,),
        ).fetchall()
    results = []
    for r in rows:
        d = dict(r)
        cs = ChainStepResult(
            step_index=d["step_index"],
            config_id=d["config_id"],
            config_name=d["config_name"],
            model=d["model"],
            error=d["error"],
            success=bool(d["success"]),
            error_category=d.get("error_category", ""),
            status_code=d.get("status_code"),
        )
        # Attach benchmark_result if available
        if d.get("benchmark_result_id"):
            br = get_result(d["benchmark_result_id"])
            if br:
                cs.benchmark_result = _row_to_benchmark_result(br)
        results.append(cs)
    return results


def delete_chain_run(chain_id: str) -> None:
    """Delete a chain run and all its steps."""
    with get_conn() as conn:
        conn.execute("DELETE FROM chain_steps WHERE chain_run_id=?", (chain_id,))
        conn.execute("DELETE FROM chain_runs WHERE id=?", (chain_id,))
        conn.commit()
