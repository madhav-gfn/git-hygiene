from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from rich import box

from . import ui
from .model import RepoReport, Severity
from .scan import tildify


def sort_reports(reports: list[RepoReport]) -> list[RepoReport]:
    return sorted(reports, key=lambda r: (-r.final_severity.rank, r.path))


def _short_repo(path: str, max_len: int = 30, root: str | None = None) -> str:
    if root:
        try:
            rel = str(os.path.relpath(path, root))
            if not rel.startswith(".."):
                shown = rel if rel != "." else os.path.basename(path)
            else:
                shown = tildify(path)
        except ValueError:
            shown = tildify(path)
    else:
        shown = tildify(path)
    if len(shown) <= max_len:
        return shown
    parts = shown.replace("\\", "/").split("/")
    if len(parts) >= 2:
        tail = "/".join(parts[-2:])
        prefix = "..." + os.sep
        if len(prefix) + len(tail) <= max_len:
            return prefix + tail.replace("/", os.sep)
    return shown[: max_len - 1] + "…"


def to_json(reports: list[RepoReport], root: str, redact_home: bool = True) -> str:
    repos = []
    for r in sort_reports(reports):
        exclude: set[str] = set()
        if not r.error:
            exclude.add("error")
        if r.commit_decision is None:
            exclude.add("commit_decision")
        if r.push_decision is None:
            exclude.add("push_decision")
        if not r.decision_error:
            exclude.add("decision_error")
        d = r.model_dump(mode="json", by_alias=True, exclude=exclude)
        d["path"] = tildify(r.path) if redact_home else r.path
        repos.append(d)
    payload = {
        "version": 1,
        "root": root,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repos": repos,
    }
    return json.dumps(payload, indent=2)


def _fmt_stash(r: RepoReport, dash: str) -> str:
    if not r.stash_count:
        return dash
    return f"{r.stash_count} ({r.oldest_stash_seconds // 86400}d)"


def _fmt_dirty(r: RepoReport, dash: str) -> str:
    parts: list[str] = []
    if r.staged:
        parts.append(f"{r.staged}s")
    if r.unstaged:
        parts.append(f"{r.unstaged}u")
    if r.untracked:
        parts.append(f"{r.untracked}?")
    return " ".join(parts) if parts else dash


def render_table(
    reports: list[RepoReport],
    only_issues: bool = False,
    console=None,
    selectable: bool = False,
    threshold: float = 0.85,
    root: str | None = None,
) -> None:
    from rich.console import Console
    from rich.table import Table

    console = console or Console()
    g = ui.glyphs(console)
    rows = sort_reports(reports)
    if only_issues:
        rows = [r for r in rows if r.final_severity != Severity.CLEAN]
    has_decisions = any(r.commit_decision is not None or r.push_decision is not None for r in rows)

    term_w = max(getattr(console, "width", 100) or 100, 80)
    compact = term_w < 105
    repo_max = 36 if term_w >= 130 else (26 if term_w >= 105 else 18)
    branch_max = 18 if term_w >= 105 else 12
    show_stash = not compact

    table = Table(
        show_header=True,
        header_style="bold",
        box=box.SIMPLE_HEAD if compact else box.ROUNDED,
        border_style=ui.MUTED,
        padding=(0, 1),
        pad_edge=not compact,
        expand=True if compact else False,
    )
    if selectable:
        table.add_column("#", justify="right", no_wrap=True)
    table.add_column("STATE", no_wrap=True, min_width=6)
    table.add_column("REPO", no_wrap=True, max_width=repo_max, overflow="ellipsis")
    table.add_column("BRANCH", no_wrap=True, max_width=branch_max, overflow="ellipsis")
    table.add_column("DIRTY", no_wrap=True)
    table.add_column("SYNC", no_wrap=True)
    if show_stash:
        table.add_column("STASH", no_wrap=True)
    if has_decisions:
        table.add_column("COMMIT", no_wrap=True)
        table.add_column("PUSH", no_wrap=True)
    table.add_column("ISSUES", overflow="fold", min_width=14 if compact else 18)

    for index, r in enumerate(rows, 1):
        ab = f"+{r.ahead}/-{r.behind}" if (r.ahead or r.behind) else g.dash
        values = [
            ui.severity_badge(r.final_severity, console),
            _short_repo(r.path, max_len=repo_max, root=root),
            r.branch or g.dash,
            _fmt_dirty(r, g.dash),
            ab,
        ]
        if show_stash:
            values.append(_fmt_stash(r, g.dash))
        if has_decisions:
            values.append(ui.decision_badge(r.commit_decision, console, threshold=threshold))
            values.append(ui.decision_badge(r.push_decision, console, threshold=threshold))
        values.append(", ".join(r.issues) if r.issues else g.dash)
        if selectable:
            values.insert(0, f"[bold]{index}[/]")
        table.add_row(*values)
    console.print(table)
    total = len(reports)
    bad = sum(1 for r in reports if r.final_severity != Severity.CLEAN)
    console.print(f"[dim]{total} repos scanned, {bad} with findings[/]")
