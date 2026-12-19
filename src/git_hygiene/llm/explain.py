from __future__ import annotations

import json

from ..decision.redact import redact_path
from ..model import RepoReport, Severity
from ..prompts import PROMPT_VERSION, load


def sanitized_input(reports: list[RepoReport], max_repos: int = 25, hash_paths: bool = False) -> str:
    """The ONLY thing the LLM sees: redacted report JSON, never diffs/contents."""
    ranked = sorted(reports, key=lambda r: -r.final_severity.rank)
    shown = [r for r in ranked if r.final_severity != Severity.CLEAN][:max_repos]
    clean = [redact_path(r.path, hash_paths) for r in ranked if r.final_severity == Severity.CLEAN]
    repos = []
    for r in shown:
        d = r.model_dump(
            mode="json", exclude={"decision", "commit_decision", "push_decision", "decision_error", "error"}
        )
        d["path"] = redact_path(r.path, hash_paths)
        repos.append(d)
    out = {"version": 1, "repos": repos, "clean_repos": clean[:50]}
    skipped = len([r for r in ranked if r.final_severity != Severity.CLEAN]) - len(shown)
    if skipped > 0:
        out["truncated"] = f"{skipped} more repos omitted (--ai-max-repos)"
    return json.dumps(out)


def explain(reports: list[RepoReport], provider, max_repos: int = 25, hash_paths: bool = False,
            cache=None) -> str | None:
    from ..decision import cache as cache_mod
    cache = cache or cache_mod.NullCache()
    payload = sanitized_input(reports, max_repos, hash_paths)
    k = cache_mod.key(getattr(provider, "name", "llm"), PROMPT_VERSION, payload)
    hit = cache.get(k)
    if hit:
        return hit["text"]
    try:
        text = provider.complete(load("explain"), payload, max_tokens=500)
    except Exception:
        return None
    cache.put(k, {"text": text})
    return text
