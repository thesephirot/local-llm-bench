"""Quality evaluation runner.

Executes an eval suite against one model: for every task and every repeat,
generate a response through the existing streaming benchmark core, grade it,
persist the task result, and aggregate a quality score.

Execution mirrors the chain runner: background task, SSE relay with
keepalive, and immediate cancellation of the in-flight request.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import statistics
from dataclasses import asdict

from . import code_runner
from . import database as db
from .code_runner import CodeRunnerError, docker_available, docker_image_available
from .graders import PASS_THRESHOLD, GradeContext, grade
from .judge import JudgeClient, JudgeError
from .models import EvalRun, EvalTask, EvalTaskResult

logger = logging.getLogger(__name__)

# Live state keyed by eval run id (used by /api/eval/status and cancel).
_ACTIVE_EVALS: dict[str, dict] = {}
_CANCEL_EVENTS: dict[str, asyncio.Event] = {}
_BACKGROUND_TASKS: set[asyncio.Task] = set()

def _task_result_dict(tr: EvalTaskResult, task: EvalTask) -> dict:
    d = asdict(tr)
    d["task_name"] = task.name
    d["category"] = task.category
    d["grader"] = task.grader
    return d


def effective_score(tr: EvalTaskResult) -> float:
    """Human override wins; otherwise the automatic normalized score."""
    return tr.override_score if tr.override_score is not None else tr.normalized_score


def effective_passed(tr: EvalTaskResult) -> bool:
    if tr.override_score is not None:
        return tr.override_score >= PASS_THRESHOLD
    return tr.passed


def _aggregate(
    run: EvalRun,
    suite,
    tasks: list[EvalTask],
    results: list[EvalTaskResult],
    tps_values: list[float],
    ttft_values: list[float],
) -> dict:
    """Compute the run-level quality metrics from graded task results."""
    by_task: dict[str, list[EvalTaskResult]] = {}
    for tr in results:
        if tr.error:
            continue
        by_task.setdefault(tr.task_id, []).append(tr)

    weights = (suite.weights or {}).get(run.weight_profile)
    if not weights:
        weights = (suite.weights or {}).get("equal") or {}

    category_pairs: dict[str, list[tuple[float, float]]] = {}
    task_scores: dict[str, float] = {}
    for task in tasks:
        graded = by_task.get(task.id)
        if not graded:
            continue
        task_score = statistics.fmean(effective_score(tr) for tr in graded)
        task_scores[task.id] = task_score
        category_pairs.setdefault(task.category, []).append((task.weight, task_score))

    categories = {
        cat: (sum(w * s for w, s in pairs) / sum(w for w, _ in pairs))
        for cat, pairs in category_pairs.items()
        if sum(w for w, _ in pairs) > 0
    }
    if categories:
        num = sum(weights.get(cat, 1.0) * score for cat, score in categories.items())
        den = sum(weights.get(cat, 1.0) for cat in categories)
        quality_score = 100.0 * num / den if den else 0.0
    else:
        quality_score = 0.0

    graded_tasks = list(task_scores)
    pass_at_k = (
        sum(
            1 for task in tasks
            if task.id in task_scores
            and any(effective_passed(tr) for tr in by_task[task.id])
        ) / len(graded_tasks)
        if graded_tasks else 0.0
    )

    consistency = None
    if run.repeats > 1:
        stds = [
            statistics.pstdev([effective_score(tr) for tr in graded])
            for graded in by_task.values()
            if len(graded) >= 2
        ]
        if stds:
            consistency = max(0.0, 1.0 - statistics.fmean(stds))

    median_tps = statistics.median(tps_values) if tps_values else 0.0
    median_ttft = statistics.median(ttft_values) if ttft_values else 0.0

    return {
        "quality_score": round(quality_score, 2),
        "categories": {k: round(v, 4) for k, v in categories.items()},
        "pass_at_k": round(pass_at_k, 4),
        "pass_threshold": PASS_THRESHOLD,
        "consistency": round(consistency, 4) if consistency is not None else None,
        "quality_adjusted_throughput": round(quality_score * median_tps, 2),
        "median_tps": round(median_tps, 2),
        "median_ttft": round(median_ttft, 1),
        "tasks_total": len(tasks),
        "tasks_graded": len(graded_tasks),
        "tasks_skipped": len(tasks) - len(graded_tasks),
        "errors": sum(1 for tr in results if tr.error),
        "weight_profile": run.weight_profile,
        "suite_version": run.suite_version,
        "repeats": run.repeats,
    }


async def recompute_eval_run(run_id: str) -> EvalRun | None:
    """Rebuild a run's aggregate after a human score override."""
    run = await db._db_sync(db.get_eval_run, run_id)
    if run is None:
        return None
    suite = await db._db_sync(db.get_eval_suite, run.suite_id)
    tasks = await db._db_sync(db.list_eval_tasks, run.suite_id)
    results = await db._db_sync(db.list_eval_task_results, run_id)

    tps_values: list[float] = []
    ttft_values: list[float] = []
    for tr in results:
        if not tr.benchmark_result_id:
            continue
        br = await db._db_sync(db.get_result, tr.benchmark_result_id)
        if br and br.get("success"):
            if br.get("tokens_per_second"):
                tps_values.append(float(br["tokens_per_second"]))
            if br.get("time_to_first_token_ms"):
                ttft_values.append(float(br["time_to_first_token_ms"]))

    run.aggregate = _aggregate(run, suite, tasks, results, tps_values, ttft_values)
    await db._db_sync(db.save_eval_run, run)
    return run


async def _execute_eval(
    suite_id: str,
    endpoint,
    model: str,
    repeats: int = 3,
    temperature: float = 0.0,
    max_tokens: int = 2048,
    weight_profile: str = "equal",
    judge_endpoint=None,
    judge_model: str = "",
):
    """Async generator yielding ("start"|"task_start"|"task_result"|"complete"|"error", payload)."""
    suite = await db._db_sync(db.get_eval_suite, suite_id)
    if suite is None:
        yield ("error", {"message": f"Suite {suite_id} not found"})
        return

    tasks = [t for t in await db._db_sync(db.list_eval_tasks, suite_id) if t.enabled]
    docker_ok = await asyncio.to_thread(docker_available)
    ctx = GradeContext(docker_available=docker_ok)
    judge_client = (
        JudgeClient(judge_endpoint, judge_model)
        if judge_endpoint is not None and judge_model else None
    )

    run = EvalRun(
        suite_id=suite.id,
        suite_key=suite.key,
        suite_version=suite.version,
        endpoint_id=endpoint.id,
        endpoint_name=endpoint.name,
        model=model,
        repeats=repeats,
        temperature=temperature,
        max_tokens=max_tokens,
        weight_profile=weight_profile,
        judge_endpoint_id=judge_endpoint.id if judge_endpoint else "",
        judge_model=judge_model,
        status="running",
        started_at=datetime.datetime.now().isoformat(),
    )
    await db._db_sync(db.save_eval_run, run)

    yield ("start", {
        "run_id": run.id,
        "suite_id": suite.id,
        "suite_key": suite.key,
        "suite_version": suite.version,
        "model": model,
        "total_tasks": len(tasks),
        "repeats": repeats,
        "docker_available": docker_ok,
    })
    _ACTIVE_EVALS[run.id] = {
        "run_id": run.id,
        "total_tasks": len(tasks),
        "repeats": repeats,
        "current_task_index": None,
        "current_task": "",
        "tasks_done": 0,
        "started_at": run.started_at,
    }
    cancel_event = asyncio.Event()
    _CANCEL_EVENTS[run.id] = cancel_event

    results: list[EvalTaskResult] = []
    tps_values: list[float] = []
    ttft_values: list[float] = []
    cancelled = False

    try:
        for task_index, task in enumerate(tasks):
            if cancel_event.is_set():
                cancelled = True
                break
            _ACTIVE_EVALS[run.id].update(
                current_task_index=task_index, current_task=task.name
            )

            needs_code = task.grader == "code_tests"
            if (task.requires_docker or needs_code) and not docker_ok:
                tr = EvalTaskResult(
                    eval_run_id=run.id, task_id=task.id, repeat_index=0,
                    error="docker_unavailable",
                    execution_backend="docker" if needs_code else "none",
                )
                await db._db_sync(db.save_eval_task_result, tr)
                results.append(tr)
                yield ("task_result", _task_result_dict(tr, task))
                continue

            if needs_code:
                image_ok = await asyncio.to_thread(docker_image_available)
                if not image_ok:
                    tr = EvalTaskResult(
                        eval_run_id=run.id, task_id=task.id, repeat_index=0,
                        error="docker_image_missing", execution_backend="docker",
                    )
                    await db._db_sync(db.save_eval_task_result, tr)
                    results.append(tr)
                    yield ("task_result", _task_result_dict(tr, task))
                    continue

            needs_judge = task.grader == "llm_judge"
            if needs_judge and judge_client is None:
                tr = EvalTaskResult(
                    eval_run_id=run.id, task_id=task.id, repeat_index=0,
                    error="judge_unavailable", execution_backend="judge",
                )
                await db._db_sync(db.save_eval_task_result, tr)
                results.append(tr)
                yield ("task_result", _task_result_dict(tr, task))
                continue

            yield ("task_start", {
                "task_id": task.id,
                "name": task.name,
                "category": task.category,
                "grader": task.grader,
                "task_index": task_index,
                "total_tasks": len(tasks),
                "repeats": repeats,
                "requires_docker": task.requires_docker,
            })

            for repeat_index in range(repeats):
                if cancel_event.is_set():
                    cancelled = True
                    break

                from .main import _run_single_benchmark  # lazy: avoids circular import

                bench_task = asyncio.create_task(_run_single_benchmark(
                    endpoint=endpoint,
                    model=model,
                    preset_name=f"eval:{suite.key}/{task.name}",
                    preset_steps=task.steps or [task.prompt],
                    max_tokens=max_tokens,
                    temperature=temperature,
                    source="eval",
                ))
                cancel_task = asyncio.create_task(cancel_event.wait())
                done, pending = await asyncio.wait(
                    {bench_task, cancel_task},
                    timeout=task.timeout_s,
                    return_when=asyncio.FIRST_COMPLETED,
                )

                if cancel_task in done and not bench_task.done():
                    bench_task.cancel()
                    try:
                        await bench_task
                    except (asyncio.CancelledError, Exception):
                        pass
                    cancelled = True
                    break
                cancel_task.cancel()
                try:
                    await cancel_task
                except asyncio.CancelledError:
                    pass

                if not bench_task.done():
                    # Per-task timeout: abort the in-flight request.
                    bench_task.cancel()
                    try:
                        await bench_task
                    except (asyncio.CancelledError, Exception):
                        pass
                    tr = EvalTaskResult(
                        eval_run_id=run.id, task_id=task.id,
                        repeat_index=repeat_index, error="task_timeout",
                        execution_backend="none",
                    )
                    await db._db_sync(db.save_eval_task_result, tr)
                    results.append(tr)
                    yield ("task_result", _task_result_dict(tr, task))
                    continue

                tr = EvalTaskResult(
                    eval_run_id=run.id, task_id=task.id, repeat_index=repeat_index,
                    execution_backend="none",
                )
                try:
                    br = await bench_task
                except Exception as e:  # unexpected runner failure
                    logger.exception("Eval benchmark task failed")
                    tr.error = f"{type(e).__name__}: {e}"
                    br = None

                if br is not None:
                    tr.benchmark_result_id = br.id
                    tr.response = br.response
                    if br.success:
                        if br.tokens_per_second:
                            tps_values.append(float(br.tokens_per_second))
                        if br.time_to_first_token_ms:
                            ttft_values.append(float(br.time_to_first_token_ms))
                        try:
                            if needs_code:
                                tr.execution_backend = "docker"
                                gr = await asyncio.to_thread(
                                    code_runner.run_tests, task, br.response
                                )
                            elif needs_judge:
                                tr.execution_backend = "judge"
                                gr = await judge_client.grade(task, br.response)
                            else:
                                gr = grade(task, br.response, ctx)
                            tr.score = gr.score
                            tr.max_score = gr.max_score
                            tr.passed = gr.passed
                            tr.grader_detail = gr.detail
                            tr.normalized_score = (
                                gr.score / gr.max_score if gr.max_score else 0.0
                            )
                        except JudgeError as e:
                            tr.execution_backend = "judge"
                            tr.error = f"judge_error: {e}"
                        except CodeRunnerError as e:
                            tr.execution_backend = "docker"
                            tr.error = f"code_error: {e}"
                        except Exception as e:
                            logger.exception("Grader failed for task %s", task.id)
                            tr.error = f"grader_error: {type(e).__name__}: {e}"
                    else:
                        tr.error = br.error or "generation_failed"

                await db._db_sync(db.save_eval_task_result, tr)
                results.append(tr)
                yield ("task_result", _task_result_dict(tr, task))

            _ACTIVE_EVALS[run.id]["tasks_done"] = task_index + 1
            if cancelled:
                break

        run.finished_at = datetime.datetime.now().isoformat()
        run.status = "cancelled" if cancelled else "complete"
        run.aggregate = _aggregate(run, suite, tasks, results, tps_values, ttft_values)
        await db._db_sync(db.save_eval_run, run)

        yield ("complete", {
            "run_id": run.id,
            "status": run.status,
            "cancelled": cancelled,
            "finished_at": run.finished_at,
            "aggregate": run.aggregate,
        })
    except Exception as e:
        logger.exception("Eval run failed")
        run.status = "failed"
        run.finished_at = datetime.datetime.now().isoformat()
        run.aggregate = _aggregate(run, suite, tasks, results, tps_values, ttft_values)
        await db._db_sync(db.save_eval_run, run)
        yield ("error", {"message": str(e), "run_id": run.id, "status": "failed"})
    finally:
        _ACTIVE_EVALS.pop(run.id, None)
        _CANCEL_EVENTS.pop(run.id, None)


async def _stream_eval(*args, **kwargs):
    """Relay eval events as SSE frames, keeping the run alive on disconnect."""
    queue: asyncio.Queue = asyncio.Queue()

    async def produce():
        try:
            async for kind, payload in _execute_eval(*args, **kwargs):
                await queue.put((kind, payload))
        except Exception as e:
            logger.exception("Eval execution failed")
            await queue.put(("error", {"message": str(e)}))
        finally:
            await queue.put(None)

    task = asyncio.create_task(produce())
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    while True:
        try:
            item = await asyncio.wait_for(queue.get(), timeout=15)
        except asyncio.TimeoutError:
            yield ": ping\n\n"
            continue
        if item is None:
            break
        kind, payload = item
        yield f"event: {kind}\ndata: {json.dumps(payload)}\n\n"


def cancel_eval(run_id: str) -> bool:
    event = _CANCEL_EVENTS.get(run_id)
    if event is None:
        return False
    event.set()
    return True


def eval_status() -> list[dict]:
    return list(_ACTIVE_EVALS.values())
