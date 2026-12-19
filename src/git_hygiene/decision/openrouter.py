"""OpenRouter Decisions API v1 provider for NVIDIA Nemotron 3.5 Decision 8B."""
from __future__ import annotations

import os
import time
from typing import Any

from ..model import Decision, DecisionResult
from .base import QUESTIONS

DEFAULT_MODEL = "nvidia/nemotron-3.5-decision-8b:free"
URL = "https://openrouter.ai/api/v1/decisions"


def _parse_answer(ans: dict[str, Any], model: str, latency_ms: int) -> DecisionResult:
    atype = ans.get("type")
    if atype == "noul" or (atype is None and "noul" in ans):
        p = max(0.0, min(1.0, float(ans["noul"])))
        b = p >= 0.5
        conf = max(p, 1.0 - p)
        return DecisionResult(
            bool=b,
            bool_confidence=conf,
            probs={"true": p, "false": 1.0 - p},
            confidence=conf,
            model=model,
            latency_ms=latency_ms,
        )
    if atype == "score" or (atype is None and "score" in ans):
        return DecisionResult(
            score=float(ans["score"]),
            confidence=float(ans.get("confidence", 0.0)),
            model=model,
            latency_ms=latency_ms,
        )
    raw_probs = ans.get("probabilities") or ans.get("probs") or {}
    probs = {str(k): float(v) for k, v in raw_probs.items()}
    choice = ans.get("choice")
    if not choice:
        if not probs:
            raise ValueError("no valid choice or probabilities in decision response")
        choice = max(probs, key=probs.get)
    conf = float(probs.get(choice, ans.get("confidence", 0.0)))
    return DecisionResult(choice=choice, probs=probs, confidence=conf, model=model, latency_ms=latency_ms)


def _single_question(d: Decision) -> tuple[str, dict[str, Any]]:
    key = d.kind.replace("-", "_")
    if key in QUESTIONS:
        return key, QUESTIONS[key]
    if key == "impact_class":
        if isinstance(d.rubric, dict):
            criteria: dict[str, str] = {str(k): str(v) for k, v in d.rubric.items()}
        elif isinstance(d.rubric, list) and d.rubric:
            criteria = {str(i): str(item) for i, item in enumerate(d.rubric)}
        else:
            criteria = {"0": "trivial", "10": "severe"}
        return key, {
            "type": "score",
            "instructions": d.question or "Rate blast radius from 0 (trivial) to 10 (severe).",
            "criteria": criteria,
        }
    if d.options:
        return key, {
            "type": "choice",
            "instructions": d.question,
            "criteria": {opt: opt for opt in d.options},
        }
    return key, {"type": "noul", "instructions": d.question}


class OpenRouterProvider:
    name = "openrouter"

    def __init__(self, model: str | None = None, timeout: float = 15.0, api_key: str | None = None):
        self.model = model or os.environ.get("HYGIENE_DECISION_MODEL") or DEFAULT_MODEL
        self.timeout = timeout
        self.api_key = api_key if api_key is not None else os.environ.get("OPENROUTER_API_KEY", "")

    def decide_many(self, state: str, questions: dict[str, dict[str, Any]]) -> dict[str, DecisionResult]:
        import httpx

        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY not set")
        t0 = time.monotonic()
        r = httpx.post(
            URL,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={"model": self.model, "state": state, "questions": questions},
            timeout=self.timeout,
        )
        r.raise_for_status()
        latency_ms = int((time.monotonic() - t0) * 1000)
        data = r.json()
        resp_model = data.get("model") or self.model
        answers = data.get("answers")
        if not isinstance(answers, dict):
            raise ValueError("missing answers map in decision response")
        out: dict[str, DecisionResult] = {}
        for qkey in questions:
            if qkey in answers and isinstance(answers[qkey], dict):
                out[qkey] = _parse_answer(answers[qkey], resp_model, latency_ms)
        if not out:
            raise ValueError("no matching answers in decision response")
        return out

    def decide(self, d: Decision) -> DecisionResult:
        qkey, qdef = _single_question(d)
        res = self.decide_many(d.state, {qkey: qdef})
        return res[qkey]
