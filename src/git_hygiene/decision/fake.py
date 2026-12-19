from __future__ import annotations

from typing import Any

from ..model import Decision, DecisionResult


class FakeProvider:
    """Test provider. Records every Decision it receives."""

    name = "fake"

    def __init__(
        self,
        choice: str = "safe",
        safe: bool = True,
        confidence: float = 0.95,
        raises: Exception | None = None,
        *,
        commit_choice: str | None = None,
        commit_safe: bool | None = None,
        bool_confidence: float | None = None,
    ):
        self.choice = choice
        self.safe = safe
        self.confidence = confidence
        self.raises = raises
        self.commit_choice = commit_choice
        self.commit_safe = commit_safe
        self.bool_confidence = bool_confidence
        self.calls: list[Decision] = []

    def _result_for(self, kind: str) -> DecisionResult:
        norm = kind.replace("_", "-")
        if norm in ("safe-to-push", "safe-to-commit"):
            b = self.commit_safe if (norm == "safe-to-commit" and self.commit_safe is not None) else self.safe
            bc = self.bool_confidence if self.bool_confidence is not None else self.confidence
            return DecisionResult(
                bool=b,
                bool_confidence=bc,
                probs={"true": bc if b else 1.0 - bc, "false": 1.0 - bc if b else bc},
                confidence=bc,
                model="fake",
            )
        if norm == "impact-class":
            return DecisionResult(score=5.0, confidence=self.confidence, model="fake")
        ch = self.commit_choice if (norm == "commit-risk" and self.commit_choice is not None) else self.choice
        return DecisionResult(
            choice=ch,
            probs={ch: self.confidence},
            confidence=self.confidence,
            model="fake",
        )

    def decide(self, d: Decision) -> DecisionResult:
        self.calls.append(d)
        if self.raises:
            raise self.raises
        return self._result_for(d.kind)

    def decide_many(self, state: str, questions: dict[str, dict[str, Any]]) -> dict[str, DecisionResult]:
        if self.raises:
            for qkey, qdef in questions.items():
                self.calls.append(
                    Decision(
                        kind=qkey.replace("_", "-"),
                        state=state,
                        question=qdef.get("instructions", ""),
                        options=list(qdef.get("criteria", {}).keys()) if qdef.get("type") == "choice" else [],
                    )
                )
            raise self.raises
        out: dict[str, DecisionResult] = {}
        for qkey, qdef in questions.items():
            kind = qkey.replace("_", "-")
            self.calls.append(
                Decision(
                    kind=kind,
                    state=state,
                    question=qdef.get("instructions", ""),
                    options=list(qdef.get("criteria", {}).keys()) if qdef.get("type") == "choice" else [],
                )
            )
            out[qkey] = self._result_for(kind)
        return out
