"""Safety guards for commit/push. Refuse by construction."""
from __future__ import annotations

from pathlib import Path

from .. import gitx
from ..impact import is_protected_branch
from ..model import RepoReport, RepoState
from ..scan import DEFAULT_SECRET_GLOBS, is_secret


class GuardError(RuntimeError):
    """A guard refused the operation."""


BROKEN_STATES = {RepoState.DETACHED, RepoState.MERGE, RepoState.REBASE}


def assert_no_force(args: list[str]) -> None:
    """Guard 2: never force-push. No flag, no config, no escape hatch."""
    for a in args:
        if a in {"-f", "--force", "--mirror", "--delete"} or a.startswith("--force") or a.startswith("+"):
            raise GuardError(f"force-style push argument refused: {a!r}")
        if ":" in a and a.split(":", 1)[0].startswith("+"):
            raise GuardError(f"'+refspec' refused: {a!r}")


def staged_files(repo: Path) -> list[str]:
    _, out = gitx.run_git(repo, "diff", "--cached", "--name-only")
    return [x for x in out.splitlines() if x]


def check_commit_context(repo: Path, report: RepoReport, *, force_context: bool = False,
                         excluded: set[str] | None = None) -> list[str]:
    """Returns warnings; raises GuardError on refusal."""
    warnings: list[str] = []
    if report.state in BROKEN_STATES:
        if not force_context:
            raise GuardError(f"broken context ({report.state.value}); refusing to commit "
                             "(use --force-context to commit only)")
        warnings.append(f"committing from broken context: {report.state.value}")
    # Guard 5: secrets. Staged secrets always refuse; untracked secrets must be acknowledged.
    staged_secrets = [f for f in staged_files(repo) if is_secret(f, DEFAULT_SECRET_GLOBS)]
    if staged_secrets:
        raise GuardError(f"secret-pattern file(s) staged: {', '.join(staged_secrets)}; unstage them first")
    excluded = excluded or set()
    pending = [f for f in report.secret_files if f not in excluded]
    if pending:
        raise GuardError(
            f"untracked secret-pattern file(s) present: {', '.join(pending)}; "
            "add to .gitignore or pass --exclude to acknowledge (they are never auto-staged)"
        )
    return warnings


def check_stage_paths(paths: list[str]) -> None:
    """Guard 5: no `git add -A`; secrets never staged explicitly via --include."""
    for p in paths:
        if p in {".", "-A", "--all"} or p.strip() == "":
            raise GuardError("blanket staging refused; list explicit paths")
        if is_secret(p, DEFAULT_SECRET_GLOBS):
            raise GuardError(f"refusing to stage secret-pattern file: {p}")


def check_push_context(report: RepoReport, branch: str, *, allow_protected: bool = False,
                       new_branch: str | None = None) -> list[str]:
    warnings: list[str] = []
    if report.state in BROKEN_STATES:
        raise GuardError(f"never push from a broken state ({report.state.value})")
    if report.state == RepoState.EMPTY:
        raise GuardError("empty repo: nothing to push")
    if report.branch != branch:
        raise GuardError(f"current branch is {report.branch!r}, not {branch!r}; switch explicitly first")
    if is_protected_branch(branch if not new_branch else branch):
        if new_branch:
            if is_protected_branch(new_branch):
                raise GuardError(f"--new-branch {new_branch!r} is itself protected")
        elif not allow_protected:
            raise GuardError(f"{branch!r} is protected; use --new-branch NAME (recommended) or --allow-protected")
        else:
            warnings.append(f"PUSHING TO PROTECTED BRANCH {branch!r}")
    return warnings
