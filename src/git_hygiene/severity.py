"""Deterministic severity floor + composition with the decision layer."""
from __future__ import annotations

from .model import RepoReport, RepoState, Severity, max_severity


def compute_floor(r: RepoReport, stash_max_age_s: int) -> tuple[Severity, list[str]]:
    issues: list[str] = []
    sev = Severity.CLEAN

    def raise_to(s: Severity) -> None:
        nonlocal sev
        sev = max_severity(sev, s)

    dirty = r.staged + r.unstaged

    if r.state == RepoState.MERGE:
        issues.append("merge in progress")
        raise_to(Severity.CRITICAL)
    if r.state == RepoState.REBASE:
        issues.append("rebase in progress")
        raise_to(Severity.CRITICAL)
    if r.state == RepoState.DETACHED:
        issues.append("detached HEAD")
        raise_to(Severity.CRITICAL if dirty else Severity.WARN)

    if r.staged:
        issues.append(f"{r.staged} staged file{'s' if r.staged != 1 else ''}")
    if r.unstaged:
        issues.append(f"{r.unstaged} unstaged file{'s' if r.unstaged != 1 else ''}")
    if dirty:
        raise_to(Severity.WARN)

    if r.ahead > 0:
        issues.append(f"{r.ahead} commit{'s' if r.ahead != 1 else ''} ahead")
        raise_to(Severity.WARN)
    if r.behind > 0:
        issues.append(f"{r.behind} commit{'s' if r.behind != 1 else ''} behind")

    if r.state == RepoState.NO_UPSTREAM:
        issues.append("no upstream")
        raise_to(Severity.INFO)
    if r.state == RepoState.EMPTY:
        issues.append("empty repo")
        raise_to(Severity.INFO)

    if r.stash_count and r.oldest_stash_seconds > stash_max_age_s:
        days = r.oldest_stash_seconds // 86400
        issues.append(f"{r.stash_count} stash{'es' if r.stash_count != 1 else ''} (oldest {days}d)")
        raise_to(Severity.WARN)

    for f in r.secret_files:
        issues.append(f"{f} untracked")
        raise_to(Severity.WARN)

    if r.untracked and not r.secret_files:
        issues.append(f"{r.untracked} untracked file{'s' if r.untracked != 1 else ''}")
        raise_to(Severity.INFO)

    if r.impact is not None:
        for flag in r.impact.flags:
            if flag in {"no-tests-changed"}:
                continue
            issues.append(flag)
        raise_to(r.impact.risk)

    return sev, issues


def compose(floor: Severity, escalation: Severity | None) -> Severity:
    """The single non-negotiable rule: the decision layer can only raise."""
    if escalation is None:
        return floor
    return max_severity(floor, escalation)
