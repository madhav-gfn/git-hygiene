from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from .. import gitx
from ..prompts import load

if TYPE_CHECKING:
    from ..context import RepoContext

_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\n?(.*?)\n?```$", re.DOTALL)


def staged_summary(repo: Path) -> tuple[str, list[str]]:
    """Diff stat + staged filenames only (quick fallback helper)."""
    _, stat = gitx.run_git(repo, "diff", "--cached", "--stat")
    _, names = gitx.run_git(repo, "diff", "--cached", "--name-only")
    return stat, [n for n in names.splitlines() if n]


def template_message(files: list[str], intent: str | None = None) -> str:
    """Deterministic fallback — always available."""
    if intent:
        return f"chore: {intent}"
    if not files:
        return "chore: update"
    if all(f.startswith(("docs/", "README")) or f.endswith(".md") for f in files):
        kind = "docs"
    elif all("test" in f.lower() for f in files):
        kind = "test"
    else:
        kind = "chore"
    if len(files) == 1:
        return f"{kind}: update {files[0]}"
    top = sorted({f.split("/")[0] for f in files})
    scope = top[0] if len(top) == 1 else None
    head = f"{kind}({scope})" if scope else kind
    return f"{head}: update {len(files)} files"


def _strip_fences(msg: str) -> str:
    text = msg.strip()
    m = _FENCE_RE.match(text)
    if m:
        return m.group(1).strip()
    return text


def suggest_with_source(
    repo: Path,
    provider=None,
    intent: str | None = None,
    *,
    context: RepoContext | None = None,
) -> tuple[str, str]:
    """Return (commit_message, source_label) where source_label is model name or 'template'."""
    if provider is None:
        files = list(context.files) if context is not None else staged_summary(repo)[1]
        return template_message(files, intent), "template"

    if context is None:
        from .. import context as context_mod
        from ..scan import scan_one

        report = scan_one(repo)
        context = context_mod.build_context(repo, report, mode="commit")

    files = list(context.files)
    user_parts = [f"Intent: {intent or 'n/a'}"]
    if context.readme:
        label = "README summary" if context.summarized_readme else "README"
        user_parts.append(f"{label}:\n{context.readme}")
    if files:
        user_parts.append("Files:\n" + "\n".join(files))
    if context.diff_stat:
        user_parts.append(f"Stat:\n{context.diff_stat}")
    if context.diff:
        diff_label = "Staged diff (summarized)" if context.summarized_diff else "Staged diff"
        user_parts.append(f"{diff_label}:\n{context.diff}")
    user = "\n\n".join(user_parts)

    try:
        raw = provider.complete(load("commit_msg"), user, max_tokens=200)
        msg = _strip_fences(raw or "")
        if not msg:
            return template_message(files, intent), "template"
        source = getattr(provider, "model", None) or getattr(provider, "name", "ai")
        return msg, str(source)
    except Exception:
        return template_message(files, intent), "template"


def suggest(
    repo: Path,
    provider=None,
    intent: str | None = None,
    *,
    context: RepoContext | None = None,
) -> str:
    msg, _ = suggest_with_source(repo, provider, intent, context=context)
    return msg
