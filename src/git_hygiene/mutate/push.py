from __future__ import annotations

import json
import time
from pathlib import Path

from platformdirs import user_log_dir

from .. import gitx
from ..model import RepoReport
from . import guards


def remote_for(repo: Path, branch: str) -> str:
    code, out = gitx.run_git(repo, "config", f"branch.{branch}.remote", check=False)
    if code == 0 and out:
        return out
    _, remotes = gitx.run_git(repo, "remote", check=False)
    first = remotes.splitlines()[0] if remotes else ""
    if not first:
        raise guards.GuardError("no remote configured")
    return first


def plan_push(repo: Path, report: RepoReport, branch: str, *, new_branch: str | None = None,
              set_upstream: bool = False, allow_protected: bool = False) -> tuple[list[str], list[str]]:
    warnings = guards.check_push_context(report, branch, allow_protected=allow_protected,
                                         new_branch=new_branch)
    remote = remote_for(repo, branch)
    dst = new_branch or branch
    args = ["push"]
    if set_upstream or new_branch:
        args.append("--set-upstream")
    args += [remote, f"{branch}:{dst}"]
    guards.assert_no_force(args)
    return ["git", *args], warnings


def log_override(repo: Path, reason: str, action: str = "push") -> None:
    d = Path(user_log_dir("git-hygiene"))
    try:
        d.mkdir(parents=True, exist_ok=True)
        with (d / "overrides.jsonl").open("a", encoding="utf-8") as f:
            f.write(
                json.dumps({"ts": time.time(), "repo": str(repo), "action": action, "reason": reason}) + "\n"
            )
    except OSError:
        pass


def execute(repo: Path, cmd: list[str]) -> str:
    guards.assert_no_force(cmd[1:])
    _, out = gitx.run_git(repo, *cmd[1:])
    _, sha = gitx.run_git(repo, "rev-parse", "--short", "HEAD")
    return f"HEAD {sha}\n{out}".strip()
