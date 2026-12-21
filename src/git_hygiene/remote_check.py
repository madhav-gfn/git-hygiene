"""On-demand upstream and remote default-branch change detection."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import gitx


@dataclass
class FetchResult:
    ok: bool
    error: str | None = None


@dataclass
class BranchDiff:
    ref: str
    ahead: int = 0
    behind: int = 0
    incoming: list[str] = field(default_factory=list)
    outgoing: list[str] = field(default_factory=list)
    same_as_upstream: bool = False

    @property
    def status_label(self) -> str:
        if self.ahead and self.behind:
            return f"Diverged (+{self.ahead}/-{self.behind})"
        if self.behind:
            noun = "commit" if self.behind == 1 else "commits"
            return f"Behind by {self.behind} {noun}"
        if self.ahead:
            noun = "commit" if self.ahead == 1 else "commits"
            return f"Ahead by {self.ahead} {noun}"
        return "Up to date"


@dataclass
class RemoteStatus:
    repo: Path
    branch: str = ""
    has_remote: bool = False
    fetch_ok: bool | None = None
    fetch_error: str | None = None
    upstream: BranchDiff | None = None
    default_remote: BranchDiff | None = None

    @property
    def summary(self) -> str:
        if not self.has_remote:
            return "No remote configured"
        parts: list[str] = []
        if self.upstream is not None:
            if self.upstream.behind and self.upstream.ahead:
                parts.append(f"upstream diverged (+{self.upstream.ahead}/-{self.upstream.behind})")
            elif self.upstream.behind:
                parts.append(f"upstream has {self.upstream.behind} new")
            elif self.upstream.ahead:
                parts.append(f"{self.upstream.ahead} unpushed")
            else:
                parts.append("upstream synced")
        else:
            parts.append("no upstream")
        if self.default_remote is not None and not self.default_remote.same_as_upstream:
            if self.default_remote.behind:
                parts.append(f"{self.default_remote.ref} has {self.default_remote.behind} new")
            elif self.default_remote.ahead:
                parts.append(f"{self.default_remote.ahead} ahead of {self.default_remote.ref}")
        return " · ".join(parts)


def fetch_repo(repo: Path | str, timeout: float = 20.0) -> FetchResult:
    """Run non-interactive `git fetch --prune --quiet`; never alters working tree."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        p = subprocess.run(
            ["git", "-C", str(repo), "fetch", "--prune", "--quiet"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
        if p.returncode != 0:
            err = " ".join((p.stderr or p.stdout or "fetch failed").split())
            return FetchResult(ok=False, error=err[:220])
        return FetchResult(ok=True)
    except subprocess.TimeoutExpired:
        return FetchResult(ok=False, error=f"fetch timed out after {int(timeout)}s")
    except OSError as exc:
        return FetchResult(ok=False, error=str(exc)[:220])


def _first_remote(repo: Path) -> str | None:
    code, out = gitx.run_git(repo, "remote", check=False)
    if code != 0 or not out:
        return None
    remotes = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if "origin" in remotes:
        return "origin"
    return remotes[0] if remotes else None


def _ref_exists(repo: Path, ref: str) -> bool:
    code, _ = gitx.run_git(repo, "rev-parse", "--verify", "-q", ref, check=False)
    return code == 0


def _resolve_upstream_ref(repo: Path) -> str | None:
    code, out = gitx.run_git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
    if code == 0 and out.strip():
        return out.strip()
    return None


def _resolve_default_remote_ref(repo: Path, remote: str) -> str | None:
    code, out = gitx.run_git(repo, "symbolic-ref", "-q", "--short", f"refs/remotes/{remote}/HEAD", check=False)
    if code == 0 and out.strip():
        ref = out.strip()
        if _ref_exists(repo, f"refs/remotes/{ref}"):
            return ref
    for cand in (f"{remote}/main", f"{remote}/master", f"{remote}/trunk", f"{remote}/develop"):
        if _ref_exists(repo, f"refs/remotes/{cand}"):
            return cand
    return None


def _compare_ref(repo: Path, ref: str, *, same_as_upstream: bool = False, limit: int = 10) -> BranchDiff:
    diff = BranchDiff(ref=ref, same_as_upstream=same_as_upstream)
    code, counts = gitx.run_git(repo, "rev-list", "--left-right", "--count", f"HEAD...{ref}", check=False)
    if code == 0 and counts:
        parts = counts.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            diff.ahead = int(parts[0])
            diff.behind = int(parts[1])
    if diff.behind > 0:
        code, log_in = gitx.run_git(
            repo, "log", "--no-color", "--oneline", "-n", str(limit), f"HEAD..{ref}", check=False
        )
        if code == 0 and log_in:
            diff.incoming = [ln for ln in log_in.splitlines() if ln.strip()]
    if diff.ahead > 0:
        code, log_out = gitx.run_git(
            repo, "log", "--no-color", "--oneline", "-n", str(limit), f"{ref}..HEAD", check=False
        )
        if code == 0 and log_out:
            diff.outgoing = [ln for ln in log_out.splitlines() if ln.strip()]
    return diff


def inspect_remotes(repo: Path | str, *, fetch: bool = False, timeout: float = 20.0) -> RemoteStatus:
    """Inspect tracking upstream (`@{u}`) and remote default branch (`origin/main` etc.)."""
    repo_p = Path(repo).resolve()
    status = RemoteStatus(repo=repo_p)
    code, br = gitx.run_git(repo_p, "symbolic-ref", "-q", "--short", "HEAD", check=False)
    status.branch = br if (code == 0 and br) else "(detached)"

    remote = _first_remote(repo_p)
    if not remote:
        return status
    status.has_remote = True

    if fetch:
        fr = fetch_repo(repo_p, timeout=timeout)
        status.fetch_ok = fr.ok
        status.fetch_error = fr.error

    if not gitx.has_head(repo_p):
        return status

    upstream_ref = _resolve_upstream_ref(repo_p)
    if upstream_ref and _ref_exists(repo_p, f"refs/remotes/{upstream_ref}"):
        status.upstream = _compare_ref(repo_p, upstream_ref)

    default_ref = _resolve_default_remote_ref(repo_p, remote)
    if default_ref:
        same = upstream_ref is not None and default_ref == upstream_ref
        status.default_remote = _compare_ref(repo_p, default_ref, same_as_upstream=same)
    return status
