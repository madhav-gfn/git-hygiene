from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Severity(str, Enum):
    CLEAN = "clean"
    INFO = "info"
    WARN = "warn"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return _RANK[self]

    def __lt__(self, other: "Severity") -> bool:  # type: ignore[override]
        return self.rank < other.rank

    def __le__(self, other: "Severity") -> bool:  # type: ignore[override]
        return self.rank <= other.rank

    def __gt__(self, other: "Severity") -> bool:  # type: ignore[override]
        return self.rank > other.rank

    def __ge__(self, other: "Severity") -> bool:  # type: ignore[override]
        return self.rank >= other.rank


_RANK = {Severity.CLEAN: 0, Severity.INFO: 1, Severity.WARN: 2, Severity.CRITICAL: 3}


def max_severity(*sevs: Severity) -> Severity:
    return max(sevs, key=lambda s: s.rank)


class RepoState(str, Enum):
    OK = "ok"
    DETACHED = "detached-head"
    REBASE = "rebase-in-progress"
    MERGE = "merge-in-progress"
    NO_UPSTREAM = "no-upstream"
    EMPTY = "empty-repo"


class Impact(BaseModel):
    files_changed: int = 0
    insertions: int = 0
    deletions: int = 0
    binary_files: int = 0
    touched_areas: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    risk: Severity = Severity.CLEAN


class DecisionResult(BaseModel):
    choice: str | None = None
    bool_: bool | None = Field(default=None, alias="bool")
    bool_confidence: float | None = None
    score: float | None = None
    probs: dict[str, float] = Field(default_factory=dict)
    confidence: float = 0.0
    model: str = ""
    latency_ms: int = 0
    escalation: Severity = Severity.CLEAN

    model_config = {"populate_by_name": True}


class Decision(BaseModel):
    kind: str  # "push-risk" | "impact-class" | "safe-to-push"
    state: str  # sanitized structured JSON summary — never raw diff
    question: str
    options: list[str] = Field(default_factory=list)
    rubric: list[str] | None = None


class RepoReport(BaseModel):
    path: str
    branch: str = ""
    state: RepoState = RepoState.OK
    staged: int = 0
    unstaged: int = 0
    untracked: int = 0
    ahead: int = 0
    behind: int = 0
    stash_count: int = 0
    oldest_stash_seconds: int = 0
    secret_files: list[str] = Field(default_factory=list)
    severity: Severity = Severity.CLEAN  # deterministic floor
    issues: list[str] = Field(default_factory=list)
    impact: Impact | None = None
    decision: DecisionResult | None = None
    commit_decision: DecisionResult | None = None
    push_decision: DecisionResult | None = None
    decision_error: str | None = None
    final_severity: Severity = Severity.CLEAN
    error: str | None = None

    @property
    def dirty(self) -> int:
        return self.staged + self.unstaged
