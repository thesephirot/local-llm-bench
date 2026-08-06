# Plan: Add `__version__` constant to `bench` package

## Goal

Expose `__version__ = "0.1.0"` on a top-level `bench` package so that
`python -c "import bench; print(bench.__version__)"` prints `0.1.0`.

## Current state

- There is **no `bench/` directory** in the repo today. The existing Python
  package is `app/` (FastAPI dashboard); `pyproject.toml` declares project
  `llm-bench-dashboard` with no packaging/build-system config, so top-level
  directories at the repo root are importable simply by being on the working
  directory's `sys.path`.
- No existing file needs modification — this is a pure addition.

## Changes

### 1. Create `bench/__init__.py` (new file)

Path: `bench/__init__.py` (repo root, sibling of `app/`).

Contents:

```python
"""Top-level bench package."""

__version__ = "0.1.0"
```

That's it — no other code, imports, or logic.

### Out of scope (do NOT touch)

- No changes to `app/`, `tests/`, `pyproject.toml`, or any other file.
- No version-bumping logic, no `importlib.metadata` lookup, no changelog.

## Verification

From the repo root (use the project venv's python — `uv run python` or plain
`python` with `.venv` activated; the package is importable from the cwd, no
install step needed):

1. `python -c "import bench; print(bench.__version__)"` → prints `0.1.0`.
2. **Done criterion:** `python -c "import bench; assert hasattr(bench, '__version__')"` exits 0.
3. Sanity: `pytest` still passes (nothing should change, but confirm no
   collection surprises from the new directory — `testpaths = ["tests"]` in
   pyproject.toml means `bench/` won't be collected).

Judge each command by exit status, not by scanning output text.
