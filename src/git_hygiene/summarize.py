"""Local OpenAI-compatible coding summarizer with deterministic code-aware fallback.

Works with any local OpenAI-compatible endpoint (Ollama `/v1`, LM Studio,
`llama.cpp` `llama-server`, vLLM) without bundling heavy ML libraries.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .context import RepoContext

SummarySource = Literal["local", "extractive"]

DEFAULT_BASE_URL = "http://localhost:11434/v1"
DEFAULT_MODEL = "qwen2.5-coder:3b"
DEFAULT_MAX_DIFF_CHARS = 8000
DEFAULT_MAX_README_CHARS = 4000
DEFAULT_TIMEOUT = 20.0
_CONNECT_TIMEOUT = 2.0

_DIFF_SPLIT_RE = re.compile(r"(?=^diff --git )", re.MULTILINE)
_HUNK_SPLIT_RE = re.compile(r"(?=^@@ )", re.MULTILINE)
_SIG_RE = re.compile(
    r"^[+-]\s*(?:async\s+def|def|class|function|export\s+(?:default\s+)?(?:function|class|const)|"
    r"const\s+\w+\s*=|fn|func|pub\s+fn|type|interface)\b"
)
_RISK_KEYWORDS = (
    "TODO", "FIXME", "XXX", "HACK", "print(", "console.log", "debugger",
    "secret", "token", "password", "[REDACTED_SECRET]", "[REDACTED SECRET FILE",
    "[BINARY FILE CHANGED",
)

_DIFF_SYSTEM = (
    "Summarize this git diff chunk concisely for code-review safety and commit messaging. "
    "Mention files touched, modified symbols/functions, behavioral changes, config edits, "
    "and any risks (debug prints, TODOs, incomplete code, commented-out logic, or [REDACTED_SECRET] markers). "
    "Output compact plain text bullets only."
)
_MERGE_SYSTEM = (
    "Combine these per-chunk git diff summaries into one concise summary preserving all touched files, "
    "key behavior changes, and every risk signal or [REDACTED_SECRET] marker. Output compact plain text only."
)
_README_SYSTEM = (
    "Summarize this repository README concisely: project purpose, tech stack, architecture notes, "
    "and any commit, branch, testing, or release/safety guidelines. Output compact plain text only."
)


@dataclass(frozen=True)
class LocalSummarizerConfig:
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    api_key: str = "local"
    max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS
    max_readme_chars: int = DEFAULT_MAX_README_CHARS
    timeout: float = DEFAULT_TIMEOUT

    @classmethod
    def from_env(cls) -> "LocalSummarizerConfig":
        def _int(name: str, default: int) -> int:
            raw = os.environ.get(name, "").strip()
            try:
                v = int(raw)
                return v if v > 0 else default
            except ValueError:
                return default

        def _float(name: str, default: float) -> float:
            raw = os.environ.get(name, "").strip()
            try:
                v = float(raw)
                return v if v > 0 else default
            except ValueError:
                return default

        return cls(
            base_url=(os.environ.get("HYGIENE_LOCAL_BASE_URL") or DEFAULT_BASE_URL).strip(),
            model=(os.environ.get("HYGIENE_LOCAL_MODEL") or DEFAULT_MODEL).strip(),
            api_key=(os.environ.get("HYGIENE_LOCAL_API_KEY") or "local").strip(),
            max_diff_chars=_int("HYGIENE_MAX_DIFF_CHARS", DEFAULT_MAX_DIFF_CHARS),
            max_readme_chars=_int("HYGIENE_MAX_README_CHARS", DEFAULT_MAX_README_CHARS),
            timeout=_float("HYGIENE_LOCAL_TIMEOUT", DEFAULT_TIMEOUT),
        )


def _trim_to_budget(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    suffix = "\n...[truncated]"
    if max_chars <= len(suffix):
        return text[:max_chars]
    return text[: max_chars - len(suffix)].rstrip() + suffix


def _split_lines_to_size(block: str, chunk_size: int) -> list[str]:
    chunks: list[str] = []
    cur = ""
    for line in block.splitlines(keepends=True):
        if len(line) > chunk_size:
            if cur:
                chunks.append(cur)
                cur = ""
            for i in range(0, len(line), chunk_size):
                chunks.append(line[i : i + chunk_size])
        elif len(cur) + len(line) <= chunk_size:
            cur += line
        else:
            if cur:
                chunks.append(cur)
            cur = line
    if cur:
        chunks.append(cur)
    return chunks


def chunk_diff(diff: str, chunk_size: int) -> list[str]:
    """Split a diff into chunks <= chunk_size along file, hunk, then line boundaries."""
    if not diff:
        return []
    chunk_size = max(1, chunk_size)
    if len(diff) <= chunk_size:
        return [diff]

    file_sections = [s for s in _DIFF_SPLIT_RE.split(diff) if s]
    chunks: list[str] = []
    for section in file_sections:
        if len(section) <= chunk_size:
            chunks.append(section)
            continue
        hunks = [h for h in _HUNK_SPLIT_RE.split(section) if h]
        for h in hunks:
            if len(h) <= chunk_size:
                chunks.append(h)
            else:
                chunks.extend(_split_lines_to_size(h, chunk_size))
    return chunks


def _call_local(system: str, user: str, *, max_tokens: int, cfg: LocalSummarizerConfig) -> str:
    import httpx

    url = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
    r = httpx.post(
        url,
        headers=headers,
        json={
            "model": cfg.model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        },
        timeout=httpx.Timeout(cfg.timeout, connect=_CONNECT_TIMEOUT),
    )
    r.raise_for_status()
    data = r.json()
    content = (data["choices"][0]["message"].get("content") or "").strip()
    if not content:
        raise ValueError("empty local summarizer response")
    return content


def _local_summarize_diff(diff: str, diff_stat: str, max_chars: int, cfg: LocalSummarizerConfig) -> str:
    import httpx

    try:
        # Use a conservative chunk size so prompt + diff stays comfortable for small local models.
        chunk_size = max(min(max_chars, 6000), 120)
        chunks = chunk_diff(diff, chunk_size)
        if len(chunks) > 12:
            # Guard latency on gigantic diffs by prioritizing the first 12 chunks with a note.
            note = f"[...{len(chunks) - 12} additional diff chunks omitted before local summary]"
            chunks = chunks[:12]
        else:
            note = ""

        partials: list[str] = []
        per_chunk_tokens = max(120, min(320, max_chars // max(len(chunks), 1)))
        for idx, chunk in enumerate(chunks, 1):
            user = f"Chunk {idx}/{len(chunks)}:\n{chunk}"
            partials.append(_call_local(_DIFF_SYSTEM, user, max_tokens=per_chunk_tokens, cfg=cfg))

        combined = "\n".join(partials)
        if note:
            combined = f"{combined}\n{note}"
        if diff_stat:
            combined = f"Diff stat:\n{diff_stat.strip()}\n\nSummary:\n{combined}"
        if len(combined) > max_chars:
            merge_budget = max(100, max_chars // 3)
            merged = _call_local(_MERGE_SYSTEM, combined, max_tokens=merge_budget, cfg=cfg)
            if diff_stat and diff_stat.strip() not in merged:
                candidate = f"Diff stat:\n{diff_stat.strip()}\n\nSummary:\n{merged}"
                combined = candidate if len(candidate) <= max_chars else merged
            else:
                combined = merged
        return _trim_to_budget(combined, max_chars)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        raise


def extract_diff_summary(diff: str, diff_stat: str = "", max_chars: int = DEFAULT_MAX_DIFF_CHARS) -> str:
    """Deterministic code-aware fallback preserving stat, headers, signatures, and risk lines."""
    parts: list[str] = []
    if diff_stat.strip():
        parts.append("Diff stat:\n" + diff_stat.strip())

    important: list[str] = []
    secondary: list[str] = []
    for line in diff.splitlines():
        if line.startswith(("diff --git ", "+++ ", "--- ", "@@ ")):
            important.append(line)
        elif any(kw in line for kw in _RISK_KEYWORDS):
            important.append(line)
        elif _SIG_RE.match(line):
            important.append(line)
        elif line.startswith(("+", "-")) and not line.startswith(("+++", "---")) and line[1:].strip():
            secondary.append(line)

    body_lines = list(important)
    # Include a few sample changed lines if budget permits after headers/signatures/risks.
    cur_len = sum(len(p) + 1 for p in parts) + sum(len(ln) + 1 for ln in body_lines)
    if cur_len < max_chars:
        for ln in secondary:
            if cur_len + len(ln) + 1 > max_chars:
                break
            body_lines.append(ln)
            cur_len += len(ln) + 1

    if body_lines:
        parts.append("\n".join(body_lines))
    return _trim_to_budget("\n\n".join(parts) if parts else diff, max_chars)


def extract_readme_summary(readme: str, max_chars: int = DEFAULT_MAX_README_CHARS) -> str:
    """Deterministic README fallback preserving headings and leading context per section."""
    kept: list[str] = []
    take_lead = True
    for line in readme.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            kept.append(stripped)
            take_lead = True
        elif take_lead:
            kept.append(stripped)
            take_lead = False
    if not kept:
        return _trim_to_budget(readme.strip(), max_chars)
    return _trim_to_budget("\n".join(kept), max_chars)


def summarize_diff_with_source(
    diff: str,
    *,
    diff_stat: str = "",
    max_chars: int | None = None,
    config: LocalSummarizerConfig | None = None,
) -> tuple[str, SummarySource | None]:
    cfg = config or LocalSummarizerConfig.from_env()
    budget = max_chars if max_chars is not None else cfg.max_diff_chars
    if not diff or len(diff) <= budget:
        return diff, None
    try:
        return _local_summarize_diff(diff, diff_stat, budget, cfg), "local"
    except Exception:
        return extract_diff_summary(diff, diff_stat, budget), "extractive"


def summarize_diff(
    diff: str,
    *,
    diff_stat: str = "",
    max_chars: int | None = None,
    config: LocalSummarizerConfig | None = None,
) -> tuple[str, bool]:
    text, src = summarize_diff_with_source(diff, diff_stat=diff_stat, max_chars=max_chars, config=config)
    return text, src is not None


def summarize_readme_with_source(
    readme: str,
    *,
    max_chars: int | None = None,
    config: LocalSummarizerConfig | None = None,
) -> tuple[str, SummarySource | None]:
    cfg = config or LocalSummarizerConfig.from_env()
    budget = max_chars if max_chars is not None else cfg.max_readme_chars
    if not readme or len(readme) <= budget:
        return readme, None
    try:
        out = _call_local(_README_SYSTEM, readme[: min(len(readme), 24000)], max_tokens=max(120, budget // 3), cfg=cfg)
        return _trim_to_budget(out, budget), "local"
    except Exception:
        return extract_readme_summary(readme, budget), "extractive"


def summarize_readme(
    readme: str,
    *,
    max_chars: int | None = None,
    config: LocalSummarizerConfig | None = None,
) -> tuple[str, bool]:
    text, src = summarize_readme_with_source(readme, max_chars=max_chars, config=config)
    return text, src is not None


def summarize_context(ctx: RepoContext, config: LocalSummarizerConfig | None = None) -> RepoContext:
    cfg = config or LocalSummarizerConfig.from_env()
    ctx.readme, rd_src = summarize_readme_with_source(ctx.readme, max_chars=cfg.max_readme_chars, config=cfg)
    ctx.summarized_readme = rd_src is not None
    ctx.readme_summary_source = rd_src

    ctx.diff, diff_src = summarize_diff_with_source(
        ctx.diff, diff_stat=ctx.diff_stat, max_chars=cfg.max_diff_chars, config=cfg
    )
    ctx.summarized_diff = diff_src is not None
    ctx.diff_summary_source = diff_src
    return ctx
