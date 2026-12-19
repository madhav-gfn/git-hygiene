"""Build secret-safe, size-bounded repository context (diffs + README + metadata)."""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from . import gitx, summarize as summarize_mod
from .decision.redact import redact_path
from .model import RepoReport
from .scan import DEFAULT_SECRET_GLOBS, is_secret

MAX_FILE_PREVIEW_CHARS = 2000

_README_CANDIDATES = ("readme.md", "readme.rst", "readme.txt", "readme")
_DIFF_SPLIT_RE = re.compile(r"(?=^diff --git )", re.MULTILINE)
_PRIVATE_KEY_RE = re.compile(
    r"([+-]?-----BEGIN [^-]+ PRIVATE KEY-----.*?[+-]?-----END [^-]+ PRIVATE KEY-----)",
    re.DOTALL,
)
_INLINE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_SECRET]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"), "[REDACTED_SECRET]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{16,}"), "[REDACTED_SECRET]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]+"), r"\1[REDACTED_SECRET]"),
    (re.compile(r"""(?i)(password\s*[:=]\s*['"])[^'"]+(['"])"""), r"\1[REDACTED_SECRET]\2"),
    (re.compile(r"""(?i)(api[_-]?key\s*[:=]\s*['"])[^'"]+(['"])"""), r"\1[REDACTED_SECRET]\2"),
]


class RepoContext(BaseModel):
    mode: Literal["commit", "push", "scan"]
    metadata: dict[str, Any]
    readme: str = ""
    diff: str = ""
    diff_stat: str = ""
    files: list[str] = Field(default_factory=list)
    redacted_files: list[str] = Field(default_factory=list)
    inline_redactions: int = 0
    summarized_readme: bool = False
    summarized_diff: bool = False
    readme_summary_source: Literal["local", "extractive"] | None = None
    diff_summary_source: Literal["local", "extractive"] | None = None


def build_metadata(report: RepoReport, hash_paths: bool = False) -> dict[str, Any]:
    d = report.model_dump(
        mode="json",
        include={
            "branch", "state", "staged", "unstaged", "untracked", "ahead", "behind",
            "stash_count", "oldest_stash_seconds", "secret_files", "severity", "issues", "impact",
        },
    )
    d["repo"] = redact_path(report.path, hash_paths)
    return d


def redact_secrets(text: str) -> tuple[str, int]:
    """Scrub multi-line private key blocks and common inline credential literals."""
    if not text:
        return "", 0
    total = 0
    text, n = _PRIVATE_KEY_RE.subn("[REDACTED_SECRET]", text)
    total += n
    for pat, repl in _INLINE_PATTERNS:
        text, n = pat.subn(repl, text)
        total += n
    return text, total


def _strip_ab_prefix(p: str) -> str:
    p = p.replace("\\", "/")
    if p.startswith(("a/", "b/")):
        return p[2:]
    return p


def _parse_diff_paths(header_line: str) -> list[str]:
    rest = header_line[len("diff --git "):].strip()
    if not rest:
        return []
    try:
        tokens = shlex.split(rest, posix=True)
    except ValueError:
        tokens = rest.split()
    return [_strip_ab_prefix(t) for t in tokens[:2]]


def _redact_diff_files(raw_diff: str, secret_globs: list[str]) -> tuple[str, list[str]]:
    if not raw_diff:
        return "", []
    sections = [s for s in _DIFF_SPLIT_RE.split(raw_diff) if s]
    out: list[str] = []
    redacted_files: list[str] = []
    for sec in sections:
        if not sec.startswith("diff --git "):
            out.append(sec)
            continue
        header = sec.splitlines()[0]
        paths = _parse_diff_paths(header)
        display_path = paths[-1] if paths else "unknown"
        secret_hit = next((p for p in paths if is_secret(p, secret_globs)), None)
        if secret_hit is not None:
            if secret_hit not in redacted_files:
                redacted_files.append(secret_hit)
            out.append(f"[REDACTED SECRET FILE DIFF: {secret_hit}]\n")
            continue
        if "GIT binary patch" in sec or re.search(r"^Binary files .* differ$", sec, re.MULTILINE):
            out.append(f"[BINARY FILE CHANGED: {display_path}]\n")
            continue
        out.append(sec if sec.endswith("\n") else sec + "\n")
    return "".join(out).strip(), redacted_files


def _find_readme(repo: Path) -> str:
    try:
        entries = {e.name.lower(): e for e in repo.iterdir() if e.is_file()}
    except OSError:
        return ""
    for cand in _README_CANDIDATES:
        p = entries.get(cand)
        if p is not None:
            try:
                return p.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return ""
    return ""


def _preview_file(repo: Path, rel_path: str, secret_globs: list[str]) -> tuple[str, bool, bool]:
    """Return (preview_diff, was_secret, was_included)."""
    norm = rel_path.replace("\\", "/")
    if is_secret(norm, secret_globs):
        return f"[REDACTED SECRET FILE DIFF: {norm}]\n", True, True
    repo_root = repo.resolve()
    try:
        target = (repo_root / norm).resolve()
        if not target.is_relative_to(repo_root) or not target.is_file():
            return "", False, False
    except (OSError, ValueError):
        return "", False, False
    try:
        raw = target.read_bytes()[: MAX_FILE_PREVIEW_CHARS * 4]
    except OSError:
        return "", False, False
    if b"\x00" in raw:
        return f"[BINARY FILE CHANGED: {norm}]\n", False, True
    text = raw.decode("utf-8", errors="replace")[:MAX_FILE_PREVIEW_CHARS]
    body = "\n".join(f"+{ln}" for ln in text.splitlines())
    header = f"diff --git a/{norm} b/{norm}\nnew file preview\n+++ b/{norm}\n"
    return f"{header}{body}\n", False, True


def _unique_lines(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for ln in text.splitlines():
        s = ln.strip().replace("\\", "/")
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _collect_commit_diff(
    repo: Path,
    include: list[str] | None,
    secret_globs: list[str],
) -> tuple[str, str, list[str], list[str]]:
    _, diff = gitx.run_git(repo, "diff", "--no-color", "--cached", check=False)
    _, stat = gitx.run_git(repo, "diff", "--no-color", "--cached", "--stat", check=False)
    _, names = gitx.run_git(repo, "diff", "--no-color", "--cached", "--name-only", check=False)
    files = _unique_lines(names)
    staged_set = set(files)
    parts = [diff] if diff else []
    stat_parts = [stat] if stat else []
    redacted_extra: list[str] = []

    if include:
        extra = [p.replace("\\", "/") for p in include if p.strip()]
        extra = [p for p in extra if p not in staged_set]
        if extra:
            has_head = gitx.has_head(repo)
            tracked: set[str] = set()
            if has_head:
                _, ls_out = gitx.run_git(repo, "ls-files", "--", *extra, check=False)
                tracked = set(_unique_lines(ls_out))
            tracked_list = [p for p in extra if p in tracked]
            untracked_list = [p for p in extra if p not in tracked]
            if tracked_list:
                _, t_diff = gitx.run_git(repo, "diff", "--no-color", "HEAD", "--", *tracked_list, check=False)
                _, t_stat = gitx.run_git(repo, "diff", "--no-color", "HEAD", "--stat", "--", *tracked_list, check=False)
                if t_diff:
                    parts.append(t_diff)
                if t_stat:
                    stat_parts.append(t_stat)
                for p in tracked_list:
                    if p not in files:
                        files.append(p)
            for p in untracked_list:
                preview, was_secret, was_inc = _preview_file(repo, p, secret_globs)
                if not was_inc:
                    continue
                if was_secret and p not in redacted_extra:
                    redacted_extra.append(p)
                if preview:
                    parts.append(preview)
                if p not in files:
                    files.append(p)

    return "\n".join(parts).strip(), "\n".join(stat_parts).strip(), files, redacted_extra


def _collect_push_diff(repo: Path) -> tuple[str, str, list[str]]:
    if gitx.has_upstream(repo):
        _, diff = gitx.run_git(repo, "diff", "--no-color", "@{u}...HEAD", check=False)
        _, stat = gitx.run_git(repo, "diff", "--no-color", "--stat", "@{u}...HEAD", check=False)
        _, names = gitx.run_git(repo, "diff", "--no-color", "--name-only", "@{u}...HEAD", check=False)
        _, wt_stat = gitx.run_git(repo, "diff", "--no-color", "--stat", check=False)
        if wt_stat:
            stat = (stat + "\n\nWorking tree (uncommitted):\n" + wt_stat).strip()
        return diff, stat, _unique_lines(names)
    if gitx.has_head(repo):
        _, diff = gitx.run_git(repo, "log", "--no-color", "-n", "5", "-p", check=False)
        _, stat = gitx.run_git(repo, "log", "--no-color", "-n", "5", "--stat", check=False)
        _, names = gitx.run_git(repo, "log", "--no-color", "-n", "5", "--name-only", "--pretty=format:", check=False)
        _, wt_stat = gitx.run_git(repo, "diff", "--no-color", "--stat", check=False)
        if wt_stat:
            stat = (stat + "\n\nWorking tree (uncommitted):\n" + wt_stat).strip()
        return diff, stat, _unique_lines(names)
    return "", "", []


def _collect_scan_diff(repo: Path, report: RepoReport) -> tuple[str, str, list[str]]:
    parts: list[str] = []
    stats: list[str] = []
    files: list[str] = []

    def _add(label: str, diff_args: tuple[str, ...], stat_args: tuple[str, ...], name_args: tuple[str, ...]):
        _, d = gitx.run_git(repo, *diff_args, check=False)
        _, s = gitx.run_git(repo, *stat_args, check=False)
        _, n = gitx.run_git(repo, *name_args, check=False)
        if d:
            parts.append(f"# {label}\n{d}")
        if s:
            stats.append(f"{label}: {s}")
        for f in _unique_lines(n):
            if f not in files:
                files.append(f)

    _add("staged", ("diff", "--no-color", "--cached"), ("diff", "--no-color", "--cached", "--stat"),
         ("diff", "--no-color", "--cached", "--name-only"))
    _add("unstaged", ("diff", "--no-color"), ("diff", "--no-color", "--stat"),
         ("diff", "--no-color", "--name-only"))
    if report.ahead > 0 and gitx.has_upstream(repo):
        _add("unpushed", ("diff", "--no-color", "@{u}...HEAD"), ("diff", "--no-color", "--stat", "@{u}...HEAD"),
             ("diff", "--no-color", "--name-only", "@{u}...HEAD"))
    return "\n\n".join(parts).strip(), "\n".join(stats).strip(), files


def build_context(
    repo: Path,
    report: RepoReport,
    *,
    mode: Literal["commit", "push", "scan"] = "scan",
    include: list[str] | None = None,
    hash_paths: bool = False,
    secret_globs: list[str] | None = None,
    summarize: bool = True,
) -> RepoContext:
    repo = Path(repo)
    globs = secret_globs if secret_globs is not None else DEFAULT_SECRET_GLOBS

    redacted_extra: list[str] = []
    if mode == "commit":
        raw_diff, diff_stat, files, redacted_extra = _collect_commit_diff(repo, include, globs)
    elif mode == "push":
        raw_diff, diff_stat, files = _collect_push_diff(repo)
    else:
        raw_diff, diff_stat, files = _collect_scan_diff(repo, report)

    diff_body, redacted_files = _redact_diff_files(raw_diff, globs)
    for rf in redacted_extra:
        if rf not in redacted_files:
            redacted_files.append(rf)

    raw_readme = _find_readme(repo)
    readme_clean, rd_redactions = redact_secrets(raw_readme)
    diff_clean, diff_redactions = redact_secrets(diff_body)

    ctx = RepoContext(
        mode=mode,
        metadata=build_metadata(report, hash_paths=hash_paths),
        readme=readme_clean,
        diff=diff_clean,
        diff_stat=diff_stat,
        files=files,
        redacted_files=redacted_files,
        inline_redactions=rd_redactions + diff_redactions,
    )
    if summarize:
        summarize_mod.summarize_context(ctx)
    return ctx
