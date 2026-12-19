"""Thin subprocess wrapper around git plus porcelain parsers."""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path


class GitError(RuntimeError):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def run_git(dir: Path | str, *args: str, check: bool = True, strip: bool = True) -> tuple[int, str]:
    # GIT_OPTIONAL_LOCKS=0: scanning must never contend with an IDE's index.
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    p = subprocess.run(
        ["git", "-C", str(dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if check and p.returncode != 0:
        raise GitError(p.stderr.strip(), p.returncode)
    return p.returncode, (p.stdout.strip() if strip else p.stdout)


@dataclass
class StatusInfo:
    branch: str = ""
    oid: str = ""
    upstream: str | None = None
    ahead: int = 0
    behind: int = 0
    staged: int = 0
    unstaged: int = 0
    untracked_paths: list[str] = field(default_factory=list)


def parse_status_v2(text: str) -> StatusInfo:
    """Parse `git status --porcelain=v2 --branch` output."""
    info = StatusInfo()
    for line in text.splitlines():
        if line.startswith("# branch.head "):
            info.branch = line[len("# branch.head "):]
        elif line.startswith("# branch.oid "):
            info.oid = line[len("# branch.oid "):]
        elif line.startswith("# branch.upstream "):
            info.upstream = line[len("# branch.upstream "):]
        elif line.startswith("# branch.ab "):
            parts = line.split()
            info.ahead = int(parts[2].lstrip("+"))
            info.behind = abs(int(parts[3]))
        elif line.startswith(("1 ", "2 ")):
            xy = line.split(" ", 2)[1]
            if xy[0] != ".":
                info.staged += 1
            if xy[1] != ".":
                info.unstaged += 1
        elif line.startswith("u "):
            info.unstaged += 1
        elif line.startswith("? "):
            info.untracked_paths.append(line[2:])
    return info


def status(repo: Path, fast: bool = False) -> StatusInfo:
    flag = "--untracked-files=no" if fast else "--untracked-files=normal"
    # Raw (unstripped) output matters for porcelain; run_git strips trailing ws only.
    _, out = run_git(repo, "status", "--porcelain=v2", "--branch", flag)
    return parse_status_v2(out)


def is_bare(repo: Path) -> bool:
    code, out = run_git(repo, "rev-parse", "--is-bare-repository", check=False)
    return code == 0 and out == "true"


def has_head(repo: Path) -> bool:
    code, _ = run_git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False)
    return code == 0


def is_detached(repo: Path) -> bool:
    code, _ = run_git(repo, "symbolic-ref", "-q", "--short", "HEAD", check=False)
    return code != 0


def git_path_exists(repo: Path, name: str) -> bool:
    code, out = run_git(repo, "rev-parse", "--git-path", name, check=False)
    if code != 0 or not out:
        return False
    p = Path(out)
    if not p.is_absolute():
        p = Path(repo) / p
    return p.exists()


def has_upstream(repo: Path) -> bool:
    code, _ = run_git(
        repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False
    )
    return code == 0


def stash_timestamps(repo: Path) -> list[int]:
    code, out = run_git(repo, "stash", "list", "--format=%ct", check=False)
    if code != 0 or not out:
        return []
    return [int(x) for x in out.splitlines() if x.strip().isdigit()]


def oldest_stash_age(repo: Path, now: float | None = None) -> tuple[int, int]:
    ts = stash_timestamps(repo)
    if not ts:
        return 0, 0
    now = now if now is not None else time.time()
    return len(ts), int(max(now - t for t in ts))


def numstat(repo: Path, base: str) -> list[tuple[str, str, str]]:
    code, out = run_git(repo, "diff", "--numstat", base, check=False)
    rows = []
    if code != 0:
        return rows
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            rows.append((parts[0], parts[1], parts[2]))
    return rows
