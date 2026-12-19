"""Discovery + per-repo scanning."""
from __future__ import annotations

import fnmatch
import os
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import gitx, impact as impact_mod
from .model import RepoReport, RepoState, Severity
from .severity import compose, compute_floor

DEFAULT_IGNORE = {"node_modules", "vendor", ".cache", ".venv", "venv", "__pycache__", "target", "dist", "build"}

DEFAULT_SECRET_GLOBS = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "id_rsa", "id_ed25519",
    "credentials*", "*.tfstate", ".npmrc", "*.kubeconfig",
]
SECRET_PATH_SUFFIXES = (".aws/credentials",)


def parse_duration(s: str) -> int:
    s = s.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    if s and s[-1] in units:
        return int(float(s[:-1]) * units[s[-1]])
    return int(float(s))


def load_secret_patterns(path: Path | None) -> list[str]:
    if not path:
        return DEFAULT_SECRET_GLOBS
    return [
        ln.strip() for ln in Path(path).read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]


def is_secret(path: str, globs: Iterable[str]) -> bool:
    norm = path.replace("\\", "/")
    if norm.endswith(SECRET_PATH_SUFFIXES):
        return True
    base = norm.rstrip("/").rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(base, g) for g in globs)


def discover(root: Path, depth: int = 4, ignore: Iterable[str] = ()) -> list[Path]:
    """Walk root; a dir (or file) named .git marks a repo. Don't descend into repos."""
    ignore_set = set(ignore) | DEFAULT_IGNORE
    root = root.resolve()
    found: list[Path] = []

    def walk(d: Path, level: int) -> None:
        try:
            entries = list(os.scandir(d))
        except (PermissionError, FileNotFoundError, NotADirectoryError):
            return
        if any(e.name == ".git" for e in entries):
            found.append(d)
            return  # do not descend: nested repos/submodules are out of scope
        if level >= depth:
            return
        for e in sorted(entries, key=lambda x: x.name):
            if e.is_dir(follow_symlinks=False) and e.name not in ignore_set and not e.name.startswith(".git"):
                walk(Path(e.path), level + 1)

    walk(root, 0)
    return found


def tildify(p: str) -> str:
    home = str(Path.home())
    return "~" + p[len(home):] if p == home or p.startswith(home + os.sep) else p


def scan_one(
    repo: Path,
    *,
    fast: bool = False,
    stash_max_age_s: int = 30 * 86400,
    secret_globs: list[str] | None = None,
    area_map: dict | None = None,
    with_impact: bool = True,
) -> RepoReport:
    repo = Path(repo)
    secret_globs = secret_globs if secret_globs is not None else DEFAULT_SECRET_GLOBS
    report = RepoReport(path=str(repo))
    try:
        if gitx.is_bare(repo):
            report.state = RepoState.OK
            report.final_severity = Severity.CLEAN
            report.issues = ["bare repo (skipped)"]
            return report

        if not gitx.has_head(repo):
            st = gitx.status(repo, fast)
            report.branch = st.branch if st.branch != "(detached)" else ""
            report.state = RepoState.EMPTY
            report.untracked = len(st.untracked_paths)
            report.staged, report.unstaged = st.staged, st.unstaged
        else:
            st = gitx.status(repo, fast)
            report.branch = st.branch
            report.staged, report.unstaged = st.staged, st.unstaged
            report.untracked = len(st.untracked_paths)
            report.ahead, report.behind = st.ahead, st.behind

            if gitx.git_path_exists(repo, "rebase-merge") or gitx.git_path_exists(repo, "rebase-apply"):
                report.state = RepoState.REBASE
            elif gitx.git_path_exists(repo, "MERGE_HEAD"):
                report.state = RepoState.MERGE
            elif gitx.is_detached(repo):
                report.state = RepoState.DETACHED
                report.branch = "(detached)"
            elif st.upstream is None:
                report.state = RepoState.NO_UPSTREAM

        report.secret_files = sorted(
            {p for p in st.untracked_paths if is_secret(p, secret_globs)}
        )
        report.stash_count, report.oldest_stash_seconds = gitx.oldest_stash_age(repo)

        if with_impact and report.state != RepoState.EMPTY:
            report.impact = impact_mod.analyze(
                repo, report.branch, st.upstream is not None, area_map
            )

        report.severity, report.issues = compute_floor(report, stash_max_age_s)
        report.final_severity = compose(report.severity, None)
    except gitx.GitError as e:
        report.error = str(e)
        report.issues = [f"error: {e}"]
        report.severity = Severity.INFO
        report.final_severity = Severity.INFO
    return report


def scan_all(repos: list[Path], jobs: int = 0, **kw) -> list[RepoReport]:
    workers = jobs or os.cpu_count() or 4
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(lambda r: scan_one(r, **kw), repos))
