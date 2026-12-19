from __future__ import annotations

from pathlib import Path

from .. import gitx
from ..model import RepoReport
from ..scan import scan_one
from . import guards


def validate_commit_preconditions(
    repo: Path,
    *,
    include: list[str] | None,
    staged_only: bool,
    force_context: bool = False,
    excluded: set[str] | None = None,
) -> tuple[RepoReport, list[str]]:
    """Validate deterministic commit guards before AI checks or command planning."""
    if not staged_only and not include:
        raise guards.GuardError("specify --staged-only or --include PATH[,PATH...]")
    if include:
        guards.check_stage_paths(include)
    report = scan_one(repo)
    warnings = guards.check_commit_context(repo, report, force_context=force_context, excluded=excluded)
    if not include and not guards.staged_files(repo):
        raise guards.GuardError("nothing staged")
    return report, warnings


def plan_commit(
    repo: Path,
    *,
    include: list[str] | None,
    staged_only: bool,
    message: str,
    force_context: bool = False,
    excluded: set[str] | None = None,
) -> list[list[str]]:
    """Return the exact git commands that would run. Raises GuardError on refusal."""
    validate_commit_preconditions(
        repo, include=include, staged_only=staged_only, force_context=force_context, excluded=excluded
    )
    cmds: list[list[str]] = []
    if include:
        cmds.append(["git", "add", "--", *include])
    cmds.append(["git", "commit", "-m", message])
    return cmds


def execute(repo: Path, cmds: list[list[str]]) -> str:
    for c in cmds:
        gitx.run_git(repo, *c[1:])
    _, sha = gitx.run_git(repo, "rev-parse", "--short", "HEAD")
    return sha
