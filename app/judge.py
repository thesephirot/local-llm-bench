"""LLM-as-judge grading.

The judge is a *separately configured* endpoint/model (locked decision):
the candidate endpoint generates the answer, the judge endpoint scores it
against a rubric. The judge model is pinned per eval run and recorded, so
runs judged by different models are not silently mixed.

The judge is asked for strict JSON; one repair retry is attempted when the
response is not a valid verdict.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field

import httpx

from .graders import PASS_THRESHOLD, GradeResult, extract_json
from .models import EndpointConfig

logger = logging.getLogger(__name__)

JUDGE_TIMEOUT = httpx.Timeout(
    connect=10.0,
    read=float(os.environ.get("LLM_BENCH_JUDGE_TIMEOUT_S", "180")),
    write=30.0,
    pool=10.0,
)
JUDGE_MAX_TOKENS = int(os.environ.get("LLM_BENCH_JUDGE_MAX_TOKENS", "600"))


class JudgeError(Exception):
    """Raised when the judge endpoint fails or returns an unusable verdict."""


def judge_headers(endpoint: EndpointConfig) -> dict:
    headers = {"Content-Type": "application/json"}
    if endpoint.api_key:
        headers["Authorization"] = f"Bearer {endpoint.api_key}"
    try:
        headers.update(json.loads(endpoint.extra_headers or "{}"))
    except (json.JSONDecodeError, TypeError):
        pass
    return headers


def _build_messages(task, response: str, scale: int,
                    repair: tuple[str, str] | None = None) -> list[dict]:
    rubric = (
        task.rubric
        or (task.expected or {}).get("rubric")
        or "Score correctness, completeness, and adherence to the task."
    )
    reference = (task.expected or {}).get("reference") or ""
    system = (
        "You are a strict, impartial grader. Evaluate the candidate answer "
        "against the rubric and reference answer. Do not be swayed by length "
        "or confident tone. Return ONLY a JSON object with keys: "
        f'"score" (integer 1-{scale}), "criteria_met" (array of strings), '
        'and "rationale" (one or two sentences). No markdown fences.'
    )
    task_text = "\n\n".join(task.steps) if task.steps else task.prompt
    user = f"TASK PROMPT:\n{task_text}\n\nRUBRIC:\n{rubric}\n"
    if reference:
        user += f"\nREFERENCE ANSWER:\n{reference}\n"
    user += (
        f"\nCANDIDATE ANSWER:\n{response}\n\n"
        f'Return ONLY JSON: {{"score": <integer 1-{scale}>, '
        '"criteria_met": [<strings>], "rationale": "<short explanation>"}}'
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    if repair:
        messages.append({"role": "assistant", "content": repair[0]})
        messages.append({"role": "user", "content": repair[1]})
    return messages


def parse_verdict(raw: str, scale: int = 5) -> dict:
    """Parse and validate a judge verdict. Raises JudgeError when unusable."""
    data = extract_json(raw)
    if not isinstance(data, dict):
        raise JudgeError("judge response is not a JSON object")

    score = data.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise JudgeError("judge response has no numeric score")
    score = float(score)
    if score < 1 or score > scale:
        raise JudgeError(f"judge score {score} is outside 1..{scale}")

    criteria = data.get("criteria_met")
    if criteria is None:
        criteria = []
    if not isinstance(criteria, list):
        criteria = [str(criteria)]

    rationale = data.get("rationale")
    if rationale is None:
        rationale = ""
    return {
        "score": score,
        "criteria_met": [str(x) for x in criteria],
        "rationale": str(rationale),
    }


@dataclass
class JudgeClient:
    endpoint: EndpointConfig
    model: str
    timeout: httpx.Timeout = field(default_factory=lambda: JUDGE_TIMEOUT)

    async def grade(self, task, response: str) -> GradeResult:
        """Ask the judge endpoint to score one response."""
        if not self.model:
            raise JudgeError("judge model is not configured")
        scale = int((task.expected or {}).get("scale", 5) or 5)
        scale = max(2, scale)
        headers = judge_headers(self.endpoint)
        url = f"{self.endpoint.base_url}/v1/chat/completions"

        raw = ""
        last_error: JudgeError | None = None
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for attempt in range(2):
                repair = None
                if attempt == 1:
                    repair = (
                        raw,
                        f"That was not a valid verdict. Return ONLY a JSON object "
                        f'with "score" as an integer from 1 to {scale}, '
                        '"criteria_met" as an array of strings, and "rationale".',
                    )
                payload = {
                    "model": self.model,
                    "messages": _build_messages(task, response, scale, repair),
                    "temperature": 0.0,
                    "max_tokens": JUDGE_MAX_TOKENS,
                }
                try:
                    r = await client.post(url, json=payload, headers=headers)
                except httpx.HTTPError as e:
                    raise JudgeError(f"judge request failed: {e}") from e

                if r.status_code >= 400:
                    raise JudgeError(
                        f"judge HTTP {r.status_code}: {r.text[:300]}"
                    )
                try:
                    data = r.json()
                    raw = (
                        (data.get("choices") or [{}])[0]
                        .get("message", {})
                        .get("content") or ""
                    )
                except (ValueError, KeyError, TypeError, IndexError) as e:
                    raise JudgeError(f"judge response malformed: {e}") from e

                try:
                    verdict = parse_verdict(raw, scale)
                except JudgeError as e:
                    last_error = e
                    continue

                fraction = (verdict["score"] - 1) / (scale - 1)
                fraction = max(0.0, min(1.0, fraction))
                max_score = float(task.max_score or 1.0)
                return GradeResult(
                    score=fraction * max_score,
                    max_score=max_score,
                    passed=fraction >= PASS_THRESHOLD,
                    detail={
                        "reason": verdict["rationale"] or (
                            f"judge score {verdict['score']}/{scale}"
                        ),
                        "judge_score": verdict["score"],
                        "scale": scale,
                        "criteria_met": verdict["criteria_met"],
                        "rationale": verdict["rationale"],
                        "raw": raw[:2000],
                        "attempts": attempt + 1,
                        "judge_model": self.model,
                    },
                )

        raise last_error or JudgeError("judge returned no usable verdict")
