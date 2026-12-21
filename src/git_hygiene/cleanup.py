"""Scan repositories for temporary, build, cache, and reinstallable space + safe cleanup."""
from __future__ import annotations

import fnmatch
import os
import shutil
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from . import gitx

CleanupCategory = Literal["safe", "build", "deps"]
DeleteMode = Literal["recycle", "permanent"]

SAFE_DIR_NAMES = frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".cache", ".sass-cache", ".eslintcache", ".parcel-cache",
})
BUILD_DIR_NAMES = frozenset({
    "dist", "build", "target", ".next", ".nuxt", ".turbo",
    "coverage", "htmlcov", "out",
})
DEPS_DIR_NAMES = frozenset({"node_modules", ".venv", "venv"})
SAFE_FILE_GLOBS = ("*.pyc", "*.pyo", "*.tmp", "*.log", ".DS_Store", "Thumbs.db")

CATEGORY_LABELS: dict[CleanupCategory, str] = {
    "safe": "Safe cache",
    "build": "Build output",
    "deps": "Dependencies",
}


@dataclass
class CleanupItem:
    repo: Path
    path: Path
    rel_path: str
    category: CleanupCategory
    size_bytes: int
    is_dir: bool
    file_count: int = 1
    tracked: bool = False
    is_self_exe: bool = False

    @property
    def label(self) -> str:
        return CATEGORY_LABELS[self.category]


@dataclass
class RepoCleanup:
    repo: Path
    items: list[CleanupItem] = field(default_factory=list)
    error: str | None = None

    @property
    def total_bytes(self) -> int:
        return sum(i.size_bytes for i in self.items)

    @property
    def safe_bytes(self) -> int:
        return sum(i.size_bytes for i in self.items if i.category == "safe" and not i.tracked and not i.is_self_exe)


@dataclass
class DeleteResult:
    deleted: list[str] = field(default_factory=list)
    freed_bytes: int = 0
    errors: list[str] = field(default_factory=list)


def format_size(num_bytes: int) -> str:
    n = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}" if n >= 10 else f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} TB"


def bar_text(size: int, max_size: int, width: int = 16, *, fill: str = "█", empty: str = "░") -> str:
    if max_size <= 0 or size <= 0:
        return empty * width
    ratio = max(0.0, min(1.0, size / max_size))
    filled = max(1, int(round(ratio * width))) if size > 0 else 0
    return fill * filled + empty * (width - filled)


def _dir_size(path: Path) -> tuple[int, int]:
    total = 0
    count = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                            count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, count


def _contains_self_exe(path: Path, is_dir: bool) -> bool:
    if not getattr(sys, "frozen", False):
        return False
    try:
        exe = Path(sys.executable).resolve()
        target = path.resolve()
        return exe == target or (is_dir and exe.is_relative_to(target))
    except (OSError, ValueError):
        return False


def _dir_category(name: str) -> CleanupCategory | None:
    if name in SAFE_DIR_NAMES:
        return "safe"
    if name in BUILD_DIR_NAMES:
        return "build"
    if name in DEPS_DIR_NAMES:
        return "deps"
    return None


def _is_safe_file(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pat) for pat in SAFE_FILE_GLOBS)


def _has_tracked_files(repo: Path, rel_paths: list[str]) -> set[str]:
    if not rel_paths:
        return set()
    tracked_hits: set[str] = set()
    # Batch query via git ls-files for speed and accuracy
    norm_map = {p.replace("\\", "/"): p for p in rel_paths}
    code, out = gitx.run_git(repo, "ls-files", "--", *norm_map.keys(), check=False)
    if code != 0 or not out:
        return tracked_hits
    tracked_files = [ln.replace("\\", "/") for ln in out.splitlines() if ln.strip()]
    for norm in norm_map:
        prefix = norm.rstrip("/") + "/"
        if any(tf == norm or tf.startswith(prefix) for tf in tracked_files):
            tracked_hits.add(norm)
    return tracked_hits


def scan_repo_cleanup(repo: Path | str, *, max_depth: int = 5) -> RepoCleanup:
    """Find temporary, cache, build, and reinstallable dependency entries inside a repo."""
    repo_p = Path(repo).resolve()
    result = RepoCleanup(repo=repo_p)
    if not repo_p.exists() or not repo_p.is_dir():
        result.error = "repository directory not found"
        return result

    found: list[CleanupItem] = []

    def walk(d: Path, level: int) -> None:
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                name = entry.name
                p = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if name == ".git":
                        continue
                    cat = _dir_category(name)
                    if cat is not None:
                        sz, cnt = _dir_size(p)
                        rel = os.path.relpath(p, repo_p).replace("\\", "/")
                        found.append(
                            CleanupItem(
                                repo=repo_p, path=p, rel_path=rel, category=cat,
                                size_bytes=sz, is_dir=True, file_count=cnt,
                                is_self_exe=_contains_self_exe(p, True),
                            )
                        )
                        continue  # do not descend into already-matched folder
                    if level < max_depth:
                        walk(p, level + 1)
                elif entry.is_file(follow_symlinks=False) and _is_safe_file(name):
                    sz = entry.stat(follow_symlinks=False).st_size
                    rel = os.path.relpath(p, repo_p).replace("\\", "/")
                    found.append(
                        CleanupItem(
                            repo=repo_p, path=p, rel_path=rel, category="safe",
                            size_bytes=sz, is_dir=False, file_count=1,
                            is_self_exe=_contains_self_exe(p, False),
                        )
                    )
            except OSError:
                continue

    walk(repo_p, 0)
    tracked_set = _has_tracked_files(repo_p, [it.rel_path for it in found])
    for it in found:
        it.tracked = it.rel_path in tracked_set
    found.sort(key=lambda i: (-i.size_bytes, i.rel_path))
    result.items = found
    return result


def scan_workspace_cleanup(repos: list[Path], *, max_depth: int = 5) -> list[RepoCleanup]:
    results = [scan_repo_cleanup(r, max_depth=max_depth) for r in repos]
    results.sort(key=lambda rc: (-rc.total_bytes, str(rc.repo)))
    return results


def _on_rm_error(func, path, exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        raise exc


def delete_items(
    repo: Path | str,
    items: list[CleanupItem],
    mode: DeleteMode,
) -> DeleteResult:
    """Safely delete selected cleanup items inside repo via Recycle Bin or permanent removal."""
    repo_root = Path(repo).resolve()
    res = DeleteResult()
    for item in items:
        try:
            if item.is_self_exe or _contains_self_exe(item.path, item.is_dir):
                res.errors.append(f"refused (contains running executable): {item.rel_path}")
                continue
            if item.path.is_symlink():
                res.errors.append(f"refused (symlink): {item.rel_path}")
                continue
            target = item.path.resolve()
            if target == repo_root or not target.is_relative_to(repo_root):
                res.errors.append(f"refused (outside repo): {item.rel_path}")
                continue
            if not target.exists():
                continue
            if mode == "recycle":
                from send2trash import send2trash

                send2trash(str(target))
            else:
                if item.is_dir and target.is_dir():
                    shutil.rmtree(target, onexc=_on_rm_error)
                else:
                    try:
                        target.unlink()
                    except PermissionError:
                        os.chmod(target, stat.S_IWRITE)
                        target.unlink()
            res.deleted.append(item.rel_path)
            res.freed_bytes += item.size_bytes
        except Exception as exc:
            res.errors.append(f"{item.rel_path}: {exc}")
    return res
