# Nemotron Decision, Local Summarizer, Diff-Aware Commit LLM & Rich CLI Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement NVIDIA Nemotron 3.5 Decision 8B (`nvidia/nemotron-3.5-decision-8b:free`) commit/push safety gating over redacted diffs and READMEs, local OpenAI-compatible coding summarization with deterministic fallback, free OpenRouter LLM commit messages (`openrouter/free`), and a polished Rich CLI & interactive terminal UI.

**Architecture:** `context.py` extracts mode-specific git diffs and `README*` while excluding secret files and scrubbing inline credentials (counting `inline_redactions` so Nemotron treats redactions as credential-leak signals). `summarize.py` condenses oversized diffs/READMEs via a local OpenAI-compatible endpoint (`LM Studio` / `llama.cpp` / `vLLM` / `Ollama`) with a code-aware deterministic fallback. `decision/openrouter.py` batches commit and push questions in a single `POST /api/v1/decisions` forward pass, `llm/providers.py` + `llm/commit_msg.py` generate commit messages via `openrouter/free`, and `ui.py` + `render.py` + `cli.py` deliver a modern adaptive UTF-8/ASCII Rich terminal interface with zero extra runtime dependencies.

**Tech Stack:** Python >= 3.12, `typer`, `pydantic`, `httpx`, `rich`, `platformdirs`, `pytest` (no new dependencies).

> **Note:** `e:\Projects\git-hygiene` is not currently initialized as a Git repository. Commit steps below are skipped unless the user initializes Git (`git init`).

---

## File Map

| Action | File | Responsibility |
|---|---|---|
| Modify | `src/git_hygiene/gitx.py` | UTF-8 safe `run_git()` (`encoding="utf-8", errors="replace"`) |
| Modify | `src/git_hygiene/decision/cache.py` | Variadic `key(*parts)` + UTF-8 safe `DiskCache` |
| Modify | `src/git_hygiene/model.py` | `DecisionResult.bool_confidence`, `RepoReport.commit_decision` & `push_decision` |
| Modify | `src/git_hygiene/prompts/__init__.py` | Bump `PROMPT_VERSION = "v2"` |
| Modify | `src/git_hygiene/prompts/commit_msg.txt` | Updated system prompt for staged diff + README + diffstat |
| Create | `src/git_hygiene/summarize.py` | Local OpenAI-compatible chunked coding summarizer + deterministic fallback |
| Create | `src/git_hygiene/context.py` | `RepoContext`, README discovery, mode diffs (`@{u}...HEAD`, empty repo), secret scrubbing |
| Modify | `src/git_hygiene/decision/openrouter.py` | OpenRouter `/api/v1/decisions` v1 (`criteria`+`instructions`), `decide_many()`, `decide()` |
| Modify | `src/git_hygiene/decision/fake.py` | Fix inverted `safe=False` probs, add `decide_many()`, `commit_choice`/`commit_safe` |
| Modify | `src/git_hygiene/decision/base.py` | `BatchDecisionProvider`, `is_blocked()`, batched `assess()` + legacy fallback + cache |
| Modify | `src/git_hygiene/decision/__init__.py` | Export `is_blocked` |
| Modify | `src/git_hygiene/llm/providers.py` | Add `OpenRouterLLMProvider` (`openrouter/free`) + `resolve_ai_provider()` |
| Modify | `src/git_hygiene/llm/commit_msg.py` | Diff + README aware `suggest()` with template fallback |
| Modify | `src/git_hygiene/mutate/commit.py` | Extract `validate_commit_preconditions()` |
| Modify | `src/git_hygiene/mutate/push.py` | Add `action: str = "push"` to `log_override()` |
| Create | `src/git_hygiene/ui.py` | Adaptive glyphs, header banner, KPI strip, verdict panel, confidence bars, previews |
| Modify | `src/git_hygiene/scan.py` | Normalize `\` → `/` in `is_secret()` for Windows path safety |
| Modify | `src/git_hygiene/render.py` | Fix `?` → `g.dash` (including `_fmt_stash`), rounded table with `COMMIT`/`PUSH` badges, conditional JSON exclude |
| Modify | `src/git_hygiene/cli.py` | Tri-state `--decision`/`--no-decision`, `--decision-model`, `--decision-timeout`, `--decision-max-repos`, `--message-ai/--no-message-ai`, upgraded `_interactive()` |
| Modify | `README.md` | Document diff+README context, redaction, `OPENROUTER_API_KEY`, local summarizer, UI |
| Modify | `tests/conftest.py` | Unset `OPENROUTER_API_KEY` / `HYGIENE_*` in `_isolate` so tests never hit network |
| Create | `tests/test_context_summarize.py` | Unit tests for secret redaction, diffs, local summarizer & fallback |
| Modify | `tests/test_decision.py` | Updated context contract + OpenRouter Decisions v1 + `is_blocked` + cache tests |
| Modify | `tests/test_llm_mutate.py` | `OpenRouterLLMProvider`, `resolve_ai_provider`, diff/README `commit_msg`, precondition split, `action` log |
| Create | `tests/test_ui_cli.py` | Rich UI rendering (including cp1252 ASCII fallback), `--json` purity, CLI commit/push/scan gating |

---

## Chunk 1: Foundation, Local Summarizer & Secret-Safe Context Builder

### Task 1: Foundation fixes (`gitx.py`, `cache.py`, `model.py`, `prompts`, `conftest.py`)

**Files:**
- Modify: `src/git_hygiene/gitx.py:17-29`
- Modify: `src/git_hygiene/decision/cache.py:10-33`
- Modify: `src/git_hygiene/model.py:57-96`
- Modify: `src/git_hygiene/prompts/__init__.py`
- Modify: `src/git_hygiene/prompts/commit_msg.txt`
- Modify: `tests/conftest.py:35-41`

- [ ] **Step 1: Update `tests/conftest.py` to isolate API/config env vars**

Edit `_isolate` in `tests/conftest.py` so developer env vars never leak into pytest:

```python
@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "_cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "_state"))
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    for var in (
        "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
        "OLLAMA_HOST",
        "HYGIENE_AI_PROVIDER", "HYGIENE_AI_MODEL",
        "HYGIENE_DECISION_MODEL", "HYGIENE_LOCAL_BASE_URL",
        "HYGIENE_LOCAL_MODEL", "HYGIENE_LOCAL_API_KEY",
        "HYGIENE_MAX_DIFF_CHARS", "HYGIENE_MAX_README_CHARS",
        "HYGIENE_LOCAL_TIMEOUT",
    ):
        monkeypatch.delenv(var, raising=False)
```

- [ ] **Step 2: Run existing pytest suite as baseline**

Run: `pytest -q`
Expected: All existing tests pass.

- [ ] **Step 3: Apply UTF-8 fixes, model fields, variadic cache key, and prompt updates**

In `src/git_hygiene/gitx.py`:
```python
    p = subprocess.run(
        ["git", "-C", str(dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
```

In `src/git_hygiene/decision/cache.py`:
```python
def key(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
```
And pass `encoding="utf-8"` to `f.read_text(encoding="utf-8")` and `.write_text(json.dumps(value), encoding="utf-8")`.

In `src/git_hygiene/model.py`:
- On `DecisionResult`: add `bool_confidence: float | None = None`
- On `RepoReport`: add `commit_decision: DecisionResult | None = None` and `push_decision: DecisionResult | None = None`

In `src/git_hygiene/prompts/__init__.py`:
- Set `PROMPT_VERSION = "v2"` and pass `encoding="utf-8"` to `.read_text(encoding="utf-8")`.

In `src/git_hygiene/prompts/commit_msg.txt`:
```text
Write a single conventional-commit message (type(scope): summary, <=72 chars, optional concise body of 1-3 bullets for non-trivial changes) using the intent, README summary, staged files, diff stat, and staged diff (or summary) provided. Output only the commit message, with no markdown fences or preamble.
```

- [ ] **Step 4: Run pytest to confirm baseline still passes**

Run: `pytest -q`
Expected: PASS.

---

### Task 2: Local Coding Summarizer (`src/git_hygiene/summarize.py`)

**Files:**
- Create: `src/git_hygiene/summarize.py`
- Create: `tests/test_context_summarize.py`

- [ ] **Step 1: Write failing tests for summarizer chunking, local OpenAI-compatible calls, and fallback**

Create `tests/test_context_summarize.py`:
```python
from __future__ import annotations

import httpx

from git_hygiene import summarize


class _FakeResp:
    def __init__(self, text: str, status: int = 200):
        self._text = text
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=httpx.Request("POST", "http://x"), response=httpx.Response(self.status_code))

    def json(self):
        return {"choices": [{"message": {"content": self._text}}]}


def test_small_text_not_summarized(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("should not call local server")
    monkeypatch.setattr(httpx, "post", boom)
    diff_out, diff_sum = summarize.summarize_diff("diff --git a/x b/x\n+hello", max_chars=200)
    rd_out, rd_sum = summarize.summarize_readme("# Repo\nSmall readme.", max_chars=200)
    assert not diff_sum and "+hello" in diff_out
    assert not rd_sum and "Small readme." in rd_out


def test_large_diff_uses_local_openai_server_and_chunks(monkeypatch):
    seen_urls = []
    seen_payloads = []

    def fake_post(url, headers=None, json=None, timeout=None):
        seen_urls.append(url)
        seen_payloads.append(json)
        return _FakeResp("Modified function foo; added debug print.")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setenv("HYGIENE_LOCAL_BASE_URL", "http://localhost:1234/v1/")
    monkeypatch.setenv("HYGIENE_LOCAL_MODEL", "qwen2.5-coder:3b")

    big_diff = (
        "diff --git a/a.py b/a.py\n@@ -1,2 +1,20 @@\n" + "+def foo():\n+    pass\n" * 60
        + "diff --git a/b.py b/b.py\n@@ -1,2 +1,20 @@\n" + "+def bar():\n+    print('dbg')\n" * 60
    )
    out, did_sum = summarize.summarize_diff(big_diff, max_chars=400)
    assert did_sum is True
    assert len(out) <= 400
    assert seen_urls and all(u == "http://localhost:1234/v1/chat/completions" for u in seen_urls)
    assert seen_payloads[0]["model"] == "qwen2.5-coder:3b"
    assert len(seen_payloads) >= 2  # chunked across files/hunks


def test_large_diff_falls_back_to_extractive_on_connect_error(monkeypatch):
    def fail(*a, **kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "post", fail)
    big_diff = (
        "diff --git a/app.py b/app.py\n"
        "@@ -1,5 +1,50 @@\n"
        "+def authenticate_user(token):\n"
        "+    # TODO: remove debug bypass\n"
        "+    print('debug token')\n"
        + "+    x = 1\n" * 120
    )
    out, did_sum = summarize.summarize_diff(big_diff, diff_stat=" app.py | 123 +++", max_chars=350)
    assert did_sum is True
    assert len(out) <= 350
    assert "app.py | 123 +++" in out
    assert "def authenticate_user" in out or "TODO" in out


def test_large_readme_fallback_keeps_headings(monkeypatch):
    def fail(*a, **kw):
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(httpx, "post", fail)
    readme = "# My Service\nFast API backend.\n" + ("Filler detail.\n" * 100) + "\n## Commit Guidelines\nUse conventional commits.\n"
    out, did_sum = summarize.summarize_readme(readme, max_chars=260)
    assert did_sum is True
    assert len(out) <= 260
    assert "# My Service" in out
    assert "## Commit Guidelines" in out


def test_chunk_diff_splits_single_huge_hunk():
    huge = "diff --git a/a.py b/a.py\n@@ -1 +1,500 @@\n" + ("+line_content_1234567890\n" * 100)
    chunks = summarize.chunk_diff(huge, chunk_size=300)
    assert len(chunks) > 1
    assert all(len(c) <= 300 for c in chunks)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_context_summarize.py -v`
Expected: FAIL (`ImportError: cannot import name 'summarize'`).

- [ ] **Step 3: Implement `src/git_hygiene/summarize.py`**

Implement:
- `LocalSummarizerConfig.from_env()` reading dynamically (never frozen at import time so monkeypatching works in tests): `HYGIENE_LOCAL_BASE_URL` (default `http://localhost:11434/v1`), `HYGIENE_LOCAL_MODEL` (default `qwen2.5-coder:3b`), `HYGIENE_LOCAL_API_KEY` (default `"local"`), `HYGIENE_MAX_DIFF_CHARS` (default `8000`), `HYGIENE_MAX_README_CHARS` (default `4000`), `HYGIENE_LOCAL_TIMEOUT` (default `20.0`).
- Use `TYPE_CHECKING` for `RepoContext` import (zero circular import risk with `context.py`).
- `chunk_diff(diff: str, chunk_size: int) -> list[str]`: splits on `diff --git ` first, then `@@ ` hunks, then line-level splits (hard-slicing a single line only if longer than `chunk_size`) so every chunk is `<= chunk_size`.
- `_call_local(system: str, user: str, *, max_tokens: int, cfg: LocalSummarizerConfig) -> str`: `httpx.post` to `{base_url.rstrip("/")}/chat/completions` with `httpx.Timeout(cfg.timeout, connect=2.0)`. Any `(httpx.HTTPError, ValueError, KeyError, IndexError, TypeError)` or empty content triggers extractive fallback.
- `extract_diff_summary(diff: str, diff_stat: str, max_chars: int) -> str`: deterministic code-aware extractor keeping `diff_stat`, file headers (`diff --git`, `+++`, `---`), `@@` hunk headers, added/removed signatures (`def `, `async def `, `class `, `function `, `export `, `const `, `fn `, `func `, `type `, `interface `), placeholder lines (`[REDACTED SECRET FILE`, `[BINARY FILE CHANGED`), and risk lines (`TODO`, `FIXME`, `XXX`, `HACK`, `print(`, `console.log`, `debugger`, `secret`, `token`, `password`, `[REDACTED_SECRET]`).
- `extract_readme_summary(readme: str, max_chars: int) -> str`: preserves all markdown headings (`#`, `##`, `###`) and the first non-empty line under each heading, trimming cleanly to `max_chars` (truncating with `\n...[truncated]` if headings alone exceed budget).
- `summarize_diff(diff, *, diff_stat="", max_chars=None, config=None) -> tuple[str, bool]` returning `(text, was_summarized)` — wait: let's also expose `summarize_diff_with_source(...) -> tuple[str, str | None]` returning `(text, "local" | "extractive" | None)` so `ui.py` can display `summarized: local` vs `summarized: extractive` transparency chips! Have `summarize_diff` return `(text, source is not None)` for clean callers.
- Same for `summarize_readme` and `summarize_readme_with_source`.
- `summarize_context(ctx: RepoContext) -> RepoContext` updating `ctx.readme`, `ctx.diff`, `ctx.summarized_readme`, `ctx.summarized_diff`, and optional `ctx.readme_summary_source` / `ctx.diff_summary_source`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_context_summarize.py -v`
Expected: PASS.

---

### Task 3: Secret-Safe Context Builder (`src/git_hygiene/context.py`)

**Files:**
- Create: `src/git_hygiene/context.py`
- Modify: `tests/test_context_summarize.py`

- **Also modify `src/git_hygiene/scan.py`:** normalize `path = path.replace("\\", "/")` inside `is_secret()` so Windows paths like `config\id_rsa` or `.aws\credentials` never bypass secret detection.

- [ ] **Step 1: Add failing tests for `context.py` to `tests/test_context_summarize.py`**

Append tests covering:
- `README.md` / lowercase `readme.md` discovery.
- `commit` mode staged diff + `--include` on tracked & untracked files (without duplicating already-staged paths).
- `commit` mode on `RepoState.EMPTY` (no `HEAD` commit yet) with `--include` (must not raise `GitError`).
- `push` mode uses three-dot `@{u}...HEAD` so upstream-only commits don't show up as inverted deletions.
- Binary file preview (`\x00`) and `Binary files ... differ` diff sections replaced with `[BINARY FILE CHANGED: <path>]`.
- Secret files (`.env`, `.env.local`, `id_rsa`, Windows `config\id_rsa`, AND renames like `diff --git a/.env b/safe.txt`) suppressed with `[REDACTED SECRET FILE DIFF: <path>]` and recorded in `redacted_files`.
- Path traversal guard in `_preview_file()`: paths resolving outside `repo.resolve()` are refused/skipped.
- Multi-line private key block (`-----BEGIN RSA PRIVATE KEY----- ... -----END RSA PRIVATE KEY-----` with diff `+` prefixes) and inline tokens (`sk-...`, `ghp_...`, `AKIA...`, `Bearer ...`, `password="..."`, `api_key="..."`) scrubbed to `[REDACTED_SECRET]` and counted in `inline_redactions`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_context_summarize.py -v`
Expected: FAIL (`ImportError: cannot import name 'context'`).

- [ ] **Step 3: Implement `src/git_hygiene/context.py` and normalize `scan.is_secret()`**

Key details:
- `MAX_FILE_PREVIEW_CHARS = 2000`
- `RepoContext` Pydantic model with: `mode`, `metadata`, `readme`, `diff`, `diff_stat`, `files`, `redacted_files`, `inline_redactions`, `summarized_readme`, `summarized_diff`, `readme_summary_source: Literal["local", "extractive"] | None = None`, `diff_summary_source: Literal["local", "extractive"] | None = None`.
- `_PRIVATE_KEY_RE = re.compile(r"([+-]?-----BEGIN [^-]+ PRIVATE KEY-----.*?[+-]?-----END [^-]+ PRIVATE KEY-----)", re.DOTALL)`
- Inline regexes for `AKIA[0-9A-Z]{16}`, `gh[pousr]_[A-Za-z0-9_]{16,}`, `sk-[A-Za-z0-9_-]{16,}`, `(?i)(Bearer\s+)[A-Za-z0-9._-]+`, `(?i)(password\s*[:=]\s*['"])[^'"]+(['"])`, `(?i)(api[_-]?key\s*[:=]\s*['"])[^'"]+(['"])`.
- `redact_secrets(text: str) -> tuple[str, int]` applying all patterns and counting replacements.
- `_parse_diff_paths(header_line: str) -> list[str]`: parses both `a/...` and `b/...` paths from `diff --git ...` including quoted paths with spaces (`"a/my file"`), normalizing `\` → `/`.
- `_redact_diff_files(raw_diff: str, secret_globs: list[str]) -> tuple[str, list[str]]`: splits by `diff --git ` sections; checks **both** `a/` and `b/` paths against `secret_globs` (so renames like `.env -> safe.txt` never leak); replaces secret sections with `[REDACTED SECRET FILE DIFF: <path>]` and records in `redacted_files`; replaces binary sections (`Binary files ... differ` or `GIT binary patch`) with `[BINARY FILE CHANGED: <path>]`.
- `_preview_file(repo: Path, rel_path: str, secret_globs: list[str]) -> tuple[str, bool]`: normalizes path separators; checks `is_secret` first and returns placeholder + `True` without reading; verifies resolved target `target.resolve().is_relative_to(repo.resolve())` (skips outside-repo paths); reads raw bytes (up to `MAX_FILE_PREVIEW_CHARS * 4`); if `b"\x00"` in bytes returns `[BINARY FILE CHANGED: <path>]`; else decodes UTF-8 (`errors="replace"`), trims to `MAX_FILE_PREVIEW_CHARS`, formats as pseudo-diff header + `+` lines.
- `build_context(repo, report, *, mode="scan", include=None, hash_paths=False, secret_globs=None, summarize=True) -> RepoContext`:
  - Pass `--no-color` to all `git diff` and `git log` commands so ANSI color escapes never pollute model inputs.
  - `metadata` via `decision.redact.redact_path(report.path, hash_paths)` + structured `RepoReport` fields.
  - Discovers `README*` case-insensitively at repo root (priority: `README.md`, `README.rst`, `README.txt`, `README`), scrubs inline secrets.
  - Selects diff for `commit` / `push` / `scan`:
    - `commit`: `git diff --no-color --cached`, `--stat`, `--name-only`; if `include`, deduplicates against already-staged files, partitions remaining paths via `git ls-files -- <paths>` (handles both `has_head=True` with `git diff --no-color HEAD -- <tracked>` and `has_head=False` empty repo via `_preview_file`).
    - `push`: if `gitx.has_upstream(repo)`, uses `git diff --no-color @{u}...HEAD` + `--stat` + `--name-only` (appending working-tree `--stat` note if dirty); elif `gitx.has_head(repo)`, uses `git log --no-color -n 5 -p` + `git diff --stat`.
    - `scan`: combines staged (`--cached`), unstaged (`git diff --no-color`), and unpushed (`git diff --no-color @{u}...HEAD` if `ahead > 0`), and collects combined `diff_stat` and `files`.
  - Applies `_redact_diff_files` then `redact_secrets` to `diff` and `readme`.
  - Calls `summarize.summarize_context(ctx)` (imported cleanly) when `summarize=True`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_context_summarize.py -v`
Expected: PASS.

---

## Chunk 2: Nemotron Decision API v1 & Diff-Aware Commit-Message LLM

### Task 4: OpenRouter Decisions v1, `FakeProvider` & Batched `assess()`

**Files:**
- Modify: `src/git_hygiene/decision/openrouter.py`
- Modify: `src/git_hygiene/decision/fake.py`
- Modify: `src/git_hygiene/decision/base.py`
- Modify: `src/git_hygiene/decision/__init__.py`
- Modify: `tests/test_decision.py`

- [ ] **Step 1: Update `tests/test_decision.py` with failing tests for new contract**

Test:
1. `test_context_includes_readme_and_scrubbed_diff_not_secrets`: builds `RepoContext` with README, non-secret diff, and inline `sk-testsecretkey1234567890`, asserts README + non-secret code are present in `state`, raw secret is absent, and `inline_redactions == 1`.
2. `test_can_raise_never_lower` and `test_critical_floor_not_suppressed` (preserved, updated for `commit_decision` / `push_decision` and `decision`).
3. `test_fallback_on_error_and_low_confidence` (preserved).
4. `test_cache_hit`: verifies second `assess()` with same `RepoContext` does not call provider again, and modifying the diff busts the cache.
5. `test_is_blocked_uses_bool_confidence`: verifies `choice="safe", bool_=False, confidence=0.92, bool_confidence=0.70, threshold=0.85` returns `False`, while `bool_confidence=0.90` returns `True`, and `choice="block"` returns `True`.
6. `test_openrouter_decisions_v1_batched`: monkeypatches `httpx.post`, verifies URL is `https://openrouter.ai/api/v1/decisions`, default model is `nvidia/nemotron-3.5-decision-8b:free`, questions use `type`/`instructions`/`criteria` (not `options`), `state` includes `inline_redactions`, and parses `answers` for `commit_risk`, `safe_to_commit`, `push_risk`, `safe_to_push` in one request.
7. `test_openrouter_429_and_malformed_json_fallback`: verifies `assess()` returns deterministic report cleanly without raising.
8. `test_legacy_single_question_provider_fallback`: a minimal object with only `name = "legacy"` and `decide(d)` (no `decide_many`) works via `assess()`.
9. `test_scan_skips_api_when_nothing_to_commit_or_push`: a repo with only a stale stash (staged=0, unstaged=0, untracked=0, ahead=0, has upstream) makes 0 decision calls.
10. `test_scan_only_queries_applicable_pair`: dirty repo with `ahead=0` queries only `commit_risk`+`safe_to_commit`; clean repo with `ahead=1` queries only `push_risk`+`safe_to_push`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_decision.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `openrouter.py`, `fake.py`, `base.py`, and `__init__.py`**

In `src/git_hygiene/decision/openrouter.py`:
- `DEFAULT_MODEL = "nvidia/nemotron-3.5-decision-8b:free"`
- `URL = "https://openrouter.ai/api/v1/decisions"`
- `OpenRouterProvider(model: str | None = None, timeout: float = 15.0, api_key: str | None = None)` resolving `model or os.environ.get("HYGIENE_DECISION_MODEL") or DEFAULT_MODEL` and `api_key if api_key is not None else os.environ.get("OPENROUTER_API_KEY", "")`.
- `decide_many(self, state: str, questions: dict[str, dict[str, Any]]) -> dict[str, DecisionResult]`:
  - Sends `{"model": self.model, "state": state, "questions": questions}` to `URL` with Bearer key and `timeout=self.timeout`.
  - Uses `resp_model = data.get("model") or self.model` (prevents Pydantic error if `"model": null`).
  - Parses `data["answers"]`:
    - `type == "noul"` (or `"noul" in ans`): `p = max(0.0, min(1.0, float(ans["noul"])))`, `b = p >= 0.5`, `conf = max(p, 1.0 - p)`, returns `DecisionResult(bool=b, bool_confidence=conf, probs={"true": p, "false": 1.0 - p}, confidence=conf, model=resp_model, latency_ms=ms)`.
    - `type == "choice"` (or `"choice" in ans`): reads `probs = {k: float(v) for k, v in ans.get("probabilities", {}).items()}`, `choice = ans.get("choice") or max(probs, key=probs.get)`, `conf = float(probs.get(choice, 0.0))`, returns `DecisionResult(choice=choice, probs=probs, confidence=conf, model=resp_model, latency_ms=ms)`.
    - `type == "score"`: returns `DecisionResult(score=float(ans["score"]), confidence=float(ans.get("confidence", 0.0)), model=resp_model, latency_ms=ms)`.
- `decide(self, d: Decision) -> DecisionResult`: maps `"commit-risk"` → `QUESTIONS["commit_risk"]`, `"safe-to-commit"` → `QUESTIONS["safe_to_commit"]`, `"push-risk"` → `QUESTIONS["push_risk"]`, `"safe-to-push"` → `QUESTIONS["safe_to_push"]`, and `"impact-class"` → `{"type": "score", "instructions": d.question or "Rate blast radius from 0 (trivial) to 10 (severe).", "criteria": d.rubric or {"0": "trivial", "10": "severe"}}` onto a single-question `decide_many()` call (zero `KeyError`!).

In `src/git_hygiene/decision/fake.py`:
- Fix `probs={"true": self.confidence if self.safe else 1 - self.confidence, "false": 1 - self.confidence if self.safe else self.confidence}`.
- Add optional `commit_choice: str | None = None, commit_safe: bool | None = None, bool_confidence: float | None = None`.
- Apply `bool_confidence` consistently to `confidence`, `bool_confidence`, and `probs` for `safe_to_*` / `safe-to-*` results.
- Handle `"commit-risk"`, `"safe-to-commit"`, `"push-risk"`, `"safe-to-push"`, and `"impact-class"` in both `decide()` and `decide_many()`, recording each question as a `Decision` in `self.calls` (raising `self.raises` if set).

In `src/git_hygiene/decision/base.py`:
- Exact `QUESTIONS` definitions matching Section 3.3 of the spec (including `inline_redactions` / `[REDACTED_SECRET]` instructions and `criteria`).
- `BatchDecisionProvider` Protocol with `decide_many`.
- `is_blocked(result: DecisionResult | None, threshold: float = 0.85) -> bool`.
- `build_context_state(report, ctx, hash_paths=False) -> str` serializing `{metadata, readme, diff_stat, diff, redacted_files, inline_redactions}` and applying `redact_path(report.path, hash_paths)` to `metadata["repo"]` even if a pre-built `ctx` was passed.
- Keep `build_state(report, hash_paths=False) -> str` for backward compatibility.
- `_merge_pair(risk_res, safe_res, threshold) -> DecisionResult | None`: drops inconclusive `risk_res.confidence < MIN_CONFIDENCE`; stores `bool_ = safe_res.bool_`, `bool_confidence = safe_res.bool_confidence if safe_res.bool_confidence is not None else safe_res.confidence`, computes `escalation` (only raising).
- `assess(report, provider, *, mode: Literal["scan", "commit", "push"] = "scan", context: RepoContext | None = None, threshold: float = 0.85, cache=None, hash_paths: bool = False, secret_globs: list[str] | None = None) -> RepoReport`:
  - Selects applicable question pairs (`commit` / `push` / `scan` logic).
  - If `questions` is empty, returns `report` without calling provider.
  - Builds `state_str` (uses `context` if given, or builds via `context.build_context(..., secret_globs=secret_globs)` if `report.path` exists on disk, falling back to `build_state(report)` if needed).
  - Checks `DiskCache` using `cache_mod.key(provider_name, model_name, PROMPT_VERSION, mode, state_sha256)`. Only writes non-empty conclusive results to cache.
  - Calls `provider.decide_many(state_str, questions)` when `callable(getattr(provider, "decide_many", None))`, else falls back to per-question `provider.decide(Decision(kind=qkey.replace("_", "-"), ...))`.
  - Sets `report.commit_decision`, `report.push_decision`, `report.decision` (`push_decision` for push/scan when set, else `commit_decision`), and sets `report.final_severity = max(report.final_severity, commit_esc, push_esc)` (never lowers).

In `src/git_hygiene/decision/__init__.py`: export `assess`, `build_state`, `is_blocked`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_decision.py -v`
Expected: PASS.

---

### Task 5: `OpenRouterLLMProvider` & Diff-Aware `commit_msg.py`

**Files:**
- Modify: `src/git_hygiene/llm/providers.py`
- Modify: `src/git_hygiene/llm/commit_msg.py`
- Modify: `tests/test_llm_mutate.py`

- [ ] **Step 1: Add failing tests in `tests/test_llm_mutate.py`**

Add tests for:
- `OpenRouterLLMProvider` calls `https://openrouter.ai/api/v1/chat/completions` with default model `openrouter/free` and `OPENROUTER_API_KEY`.
- `resolve_ai_provider()`: explicit `--ai-provider` > `HYGIENE_AI_PROVIDER` > `"openrouter"` when `OPENROUTER_API_KEY` set > `None`; `"none"` forces `None` even with key set.
- `commit_msg.suggest()` passes `Intent`, `README`, `Files`, `Stat`, and redacted `Diff` (and handles `context=` argument without double-calling git).
- `commit_msg.suggest_with_source()` returns `(msg, model_name_or_template)` so `ui.py` displays the source badge cleanly.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_llm_mutate.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `OpenRouterLLMProvider`, `resolve_ai_provider`, and updated `commit_msg.py`**

In `src/git_hygiene/llm/providers.py`:
- Add `"openrouter": "openrouter/free"` to `DEFAULT_MODELS`.
- Add `OpenRouterLLMProvider(model=None, timeout=30.0, api_key=None)` reading `HYGIENE_AI_MODEL` and `OPENROUTER_API_KEY`, posting to `https://openrouter.ai/api/v1/chat/completions`, parsing `(r.json()["choices"][0]["message"].get("content") or "").strip()`.
- Register `"openrouter": OpenRouterLLMProvider` in `get_provider()`.
- Add `resolve_ai_provider(ai_provider: str | None = None, ai_model: str | None = None)`:
  ```python
  def resolve_ai_provider(ai_provider: str | None = None, ai_model: str | None = None):
      if ai_provider == "none":
          return None
      name = ai_provider or os.environ.get("HYGIENE_AI_PROVIDER")
      if name == "none":
          return None
      if not name and os.environ.get("OPENROUTER_API_KEY"):
          name = "openrouter"
      if not name:
          return None
      return get_provider(name, ai_model)
  ```

In `src/git_hygiene/llm/commit_msg.py`:
- Add `suggest_with_source(repo: Path, provider=None, intent: str | None = None, *, context=None) -> tuple[str, str]`:
  - When `provider is None`: derive `files` from `context.files` if provided, else `staged_summary(repo)`, returning `(template_message(files, intent), "template")`.
  - When `provider is not None`: if `context is None`, call `scan_one(repo)` then `context_mod.build_context(repo, report, mode="commit")`.
  - Prompt body includes `Intent`, `README`, `Files`, `Stat`, and `Diff` (redacted/summarized), calling `provider.complete(..., max_tokens=200)`.
  - Strips surrounding markdown code fences with regex `r"^```[a-zA-Z]*\n?(.*?)\n?```$"`.
  - Returns `(msg, getattr(provider, "model", None) or getattr(provider, "name", "ai"))` or `(template_message(files, intent), "template")`.
- Keep `suggest(repo, provider=None, intent=None, *, context=None) -> str` returning `suggest_with_source(...)[0]`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_llm_mutate.py -v`
Expected: PASS.

---

## Chunk 3: Mutation Preconditions, Kickass Rich CLI/UI & Integration

### Task 6: Split Commit Preconditions & Override Action Logging

**Files:**
- Modify: `src/git_hygiene/mutate/commit.py`
- Modify: `src/git_hygiene/mutate/push.py`
- Modify: `tests/test_llm_mutate.py`

- [ ] **Step 1: Add failing tests for `validate_commit_preconditions()` and `log_override(..., action="commit")`**

In `tests/test_llm_mutate.py`:
- Test `mc.validate_commit_preconditions()` raises `GuardError` when nothing is staged, when secret file is staged, or when HEAD is detached, and returns `(RepoReport, warnings)` when valid.
- Test `mp.log_override(repo, "urgent", action="commit")` writes `"action": "commit"` in `overrides.jsonl`, while default call writes `"action": "push"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_llm_mutate.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `validate_commit_preconditions()` and `log_override(..., action="push")`**

In `src/git_hygiene/mutate/commit.py`:
```python
def validate_commit_preconditions(
    repo: Path,
    *,
    include: list[str] | None,
    staged_only: bool,
    force_context: bool = False,
    excluded: set[str] | None = None,
) -> tuple[RepoReport, list[str]]:
    if not staged_only and not include:
        raise guards.GuardError("specify --staged-only or --include PATH[,PATH...]")
    if include:
        guards.check_stage_paths(include)
    report = scan_one(repo)
    warnings = guards.check_commit_context(repo, report, force_context=force_context, excluded=excluded)
    if not include and not guards.staged_files(repo):
        raise guards.GuardError("nothing staged")
    return report, warnings
```
Have `plan_commit()` delegate precondition checks to `validate_commit_preconditions()`.

In `src/git_hygiene/mutate/push.py`:
```python
def log_override(repo: Path, reason: str, action: str = "push") -> None:
    d = Path(user_log_dir("git-hygiene"))
    try:
        d.mkdir(parents=True, exist_ok=True)
        with (d / "overrides.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "repo": str(repo), "action": action, "reason": reason}) + "\n")
    except OSError:
        pass
```

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_llm_mutate.py -v`
Expected: PASS.

---

### Task 7: Kickass Rich Terminal UI (`src/git_hygiene/ui.py`) & Upgraded `render.py`

**Files:**
- Create: `src/git_hygiene/ui.py`
- Modify: `src/git_hygiene/render.py`
- Create: `tests/test_ui_cli.py`

- [ ] **Step 1: Write failing tests for `ui.py` and `render.py` in `tests/test_ui_cli.py`**

Test:
- `ui.glyphs(ascii_console)` returns ASCII glyphs when console encoding is `cp1252`, and Unicode glyphs on `utf-8`.
- `ui.render_banner(...)` prints `GIT HYGIENE` and live status chips (`NEMOTRON`, `SUMMARIZER`, `LLM`).
- `ui.render_kpis(reports, console)` shows accurate counts for repos, clean, warn, crit, unpushed, secrets.
- `ui.render_verdict_panel(report, ctx, console, threshold=0.85)` renders `COMMIT` and `PUSH` verdicts, confidence bars, redaction count, and summary source badge.
- `render.render_table(...)` uses `—` instead of `?`, adds `COMMIT` and `PUSH` columns when decisions are present, and keeps clean columns when decisions are absent.
- `render.to_json(...)` omits `commit_decision`/`push_decision` when `None` and includes them when populated.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_ui_cli.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `src/git_hygiene/ui.py` and update `src/git_hygiene/render.py`**

In `src/git_hygiene/ui.py`:
- Clean, cohesive palette (`#22c55e` safe/clean, `#eab308` caution/warn, `#ef4444` block/crit, `#38bdf8` info/accent, `#a855f7` AI/Nemotron, muted grays).
- `Glyphs` dataclass + `glyphs(console)` detecting `utf-8` encoding (`(console.encoding or "").lower().startswith("utf")`):
  - Unicode: `ok="✓"`, `warn="▲"`, `crit="✖"`, `dot="●"`, `bar_fill="█"`, `bar_empty="░"`, `arrow="→"`, `dash="—"`, `rule="─"`
  - ASCII: `ok="+"`, `warn="!"`, `crit="X"`, `dot="*"`, `bar_fill="#"`, `bar_empty="-"`, `arrow="->"`, `dash="--"`, `rule="-"`
- `confidence_bar(conf: float, console, width: int = 10) -> str`
- `decision_badge(d: DecisionResult | None, console, threshold: float = 0.85) -> str`: **checks `is_blocked(d, threshold)` FIRST** so a `choice="safe", bool_=False, bool_confidence >= threshold` verdict renders red `BLOCK` (using `bool_confidence`) instead of green `SAFE`; otherwise renders `SAFE 94%`, `CAUTION 72%`, or `g.dash`.
- `render_banner(console, *, root: str, decision_label: str, summarizer_label: str, llm_label: str)`: sleek rounded panel with bold `GIT HYGIENE` title and live pill chips.
- `render_kpis(reports, console)`: compact horizontal `Table.grid` metric cards (`REPOS`, `CLEAN`, `WARN`, `CRIT`, `UNPUSHED`, `SECRETS`).
- `render_repo_card(report, console)`: rich repo header card showing branch, sync `+a/-b`, `staged / unstaged / untracked`, stash age, secrets, impact blast radius (`files`, `+ins/-del`, `areas`, `flags`), and issues.
- `render_verdict_panel(report, ctx, console, threshold=0.85)`: side-by-side `COMMIT` and `PUSH` readiness verdicts using `decision_badge(..., threshold=threshold)` (so blocked `bool_=False` verdicts never look safe!), horizontal confidence bars, `safe_to_commit` / `safe_to_push`, and transparency strip (`summary: local|extractive`, `redacted files: N`, `inline redactions: N`).
- `render_commit_preview(files, diff_stat, message, source, console)`: framed panel showing staged files, diffstat, proposed commit message, and source badge (`openrouter/free` / `template`).
- `render_push_preview(branch, dst, remote, cmd, warnings, console)`: framed panel showing refspec, warnings, and exact command.
- `render_context_preview(ctx, console)`: clean panel showing `README` preview, `diff` preview (syntax-highlighted with `rich.syntax.Syntax(..., "diff")` when non-empty!), and redaction stats so users can inspect what leaves their machine!

In `src/git_hygiene/render.py`:
- Fix `?` → `g.dash` (`—` on UTF-8, `--` on cp1252), including `_fmt_stash(r, dash=g.dash)`.
- Switch table border to `box.ROUNDED` with subtle border style (`bright_black`).
- Show compact `DIRTY` breakdown (`2s 1u 3?` or `g.dash`).
- Add `COMMIT` and `PUSH` columns automatically when any row has `commit_decision` or `push_decision` (passing `threshold` through to `decision_badge`).
- In `to_json()`: omit `commit_decision` and `push_decision` via a conditional `exclude` set when `None` (keeping existing `"decision": null` schema intact for backward compatibility), and remove the dead typo line `d.pop("bool", None) ...`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_ui_cli.py -v`
Expected: PASS.

---

### Task 8: CLI Integration, Interactive Cockpit & Documentation

**Files:**
- Modify: `src/git_hygiene/cli.py`
- Modify: `README.md`
- Modify: `tests/test_ui_cli.py`

- [ ] **Step 1: Add CLI integration tests in `tests/test_ui_cli.py`**

Using `typer.testing.CliRunner`:
- `scan --json`: pure valid JSON on stdout (no banner/spinner leakage), includes `commit_decision`/`push_decision` when mocked decision provider runs.
- `scan` with `--decision` and missing `OPENROUTER_API_KEY`: prints `[decision: unavailable, using deterministic]` to stderr, exit code unchanged.
- `commit --staged-only --no-decision --yes`: commits cleanly without touching network.
- `commit --staged-only --decision --yes` with mocked `block` verdict: refuses with exit code 2 unless `--override-with-reason "..."` is passed (and logs `"action": "commit"`).
- `commit --staged-only --decision --yes` with mocked `choice="safe", safe=False, bool_confidence=0.92, threshold=0.85`: refuses with exit code 2; with `bool_confidence=0.70`: allowed!
- `push --branch feat --decision --yes` with mocked `block` verdict: refuses with exit code 2 unless `--override-with-reason "..."` is passed; `caution` prints warning and proceeds.
- `commit` with `--no-message-ai` uses `template_message`.
- `commit` with `OPENROUTER_API_KEY` set and mocked OpenRouter `/api/v1/decisions` + `/api/v1/chat/completions`: auto-enables Nemotron gating and AI commit message without passing `--decision` or `--message-ai`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_ui_cli.py -v`
Expected: FAIL.

- [ ] **Step 3: Update `src/git_hygiene/cli.py` and `README.md`**

In `src/git_hygiene/cli.py`:
- Shared helpers:
  - `_resolve_decision(decision: bool | None, provider_name: str, model: str | None, timeout: float) -> tuple[bool, Any | None, str | None]`:
    - If `decision is False` or `provider_name == "none"`: returns `(False, None, None)`.
    - If `decision is None`: auto-enables only when `provider_name == "openrouter"` and `os.environ.get("OPENROUTER_API_KEY")` is set (so `provider_name="jev"` never fires unexpectedly in auto mode).
    - If `decision is True` and `provider_name == "openrouter"` and `not os.environ.get("OPENROUTER_API_KEY")`: returns `(True, None, "[decision: unavailable, using deterministic]")` (ensures clean-repo `scan --decision` still emits the note).
    - Otherwise constructs `OpenRouterProvider(model=model, timeout=timeout)` (resolving `HYGIENE_DECISION_MODEL`) or `JevProvider()`.
  - `_status_chips(decision_model: str | None, ai_provider: str | None, ai_model: str | None) -> tuple[str, str, str]`: concise header chip strings for `ui.render_banner`.
  - `_render_decision_note(...)`: concise feedback on commit/push with `caution` warning + `is_blocked(d, threshold)` gating.
- `scan`:
  - `--decision/--no-decision` (default `None`), `--decision-provider` (`"openrouter"`), `--decision-model` (default `None`), `--decision-threshold` (`0.85`), `--decision-timeout` (`15.0`), `--decision-max-repos` (`10`).
  - Tracks `attempted` count (only increments when a repo actually has applicable questions); prints `[decision: unavailable, using deterministic]` only when `unavailable_note` is returned OR (`attempted > 0 and ok == 0`), avoiding false positives on stash-only repos.
  - Sorts non-clean repos via `render.sort_reports(reports)` before capping at `decision_max_repos`, passing `cache=cache, hash_paths=ai_redact_paths, secret_globs=secret_globs` to `assess()`.
  - Renders `ui.render_banner` + `ui.render_kpis` + `render.render_table` (with live `console.status` spinner during Nemotron calls) when NOT `json_out`; under `json_out`, stdout stays pure JSON and notes go to stderr.
- `commit`:
  - Adds `--decision/--no-decision` (`None`), `--decision-provider` (`"openrouter"`), `--decision-model` (`None`), `--decision-threshold` (`0.85`), `--decision-timeout` (`15.0`), `--override-with-reason` (`None`), and changes `--message-ai` to tri-state `Optional[bool] = typer.Option(None, "--message-ai/--no-message-ai")`.
  - Follows exact spec flow: `validate_commit_preconditions()` → `build_context(mode="commit")` → Nemotron `assess(..., mode="commit")` (with `is_blocked` gate + `log_override(..., action="commit")`) → `commit_msg.suggest_with_source(..., context=ctx)` when message omitted → `ui.render_commit_preview` → `plan_commit` → confirm / `--yes` → `mc.execute`. (Remove the stale `note: --include given; message suggestion uses currently staged files only` stderr notice.)
- `push`:
  - Adds tri-state `--decision/--no-decision` (`None`), `--decision-model` (`None`), `--decision-timeout` (`15.0`).
  - Runs `mp.plan_push()` deterministic guards first (and gets `remote = mp.remote_for(repo, branch)` for accurate preview display, fixing the off-by-one `cmd[3]` bug when `--set-upstream` is absent) → only builds `build_context(mode="push")` when decision is enabled → Nemotron `assess(..., mode="push")` → prints `caution` warning + checks `is_blocked(report.push_decision, decision_threshold)` + `log_override(..., action="push")` → `ui.render_push_preview` → confirm / `--yes` → `mp.execute`.
- `_interactive(root=None)`:
  - Scans once *before* the main `while True:` loop so `[D]` Nemotron decisions persist across iterations; rescans only on `[R]` or after a commit/push mutation! Remove unused `from rich.table import Table`.
  - Main menu: `[#]` inspect repo · `[D]` Run Nemotron on top repos · `[R]` Rescan · `[Q]` Quit.
  - Repo screen uses its own nested `while True:` loop so `[3]` (preview redacted context) and `[4]` (re-run Nemotron) stay on the repo screen until `[B]` Back! Shows `ui.render_repo_card`, runs batched Nemotron `assess(..., mode="scan")` (with spinner) on first entry if `OPENROUTER_API_KEY` is set and no decision is cached yet, shows `ui.render_verdict_panel`.
  - Repo actions: `[1]` Commit staged (Nemotron gate + override prompt + framed AI commit preview with accept / edit / `[R]` regenerate) · `[2]` Push branch (Nemotron gate + override prompt + framed push preview) · `[3]` Preview redacted diff/README context (`ui.render_context_preview`) · `[4]` Re-run Nemotron check · `[B]` Back.
- Also in `src/git_hygiene/llm/explain.py`: exclude `commit_decision` and `push_decision` alongside `decision` in `sanitized_input()` to keep explain payloads compact.

In `README.md`:
- Update Privacy section honestly: explain diff + `README*` context, secret-file diff exclusion, inline secret scrubbing + `inline_redactions` signaling, and local summarization before cloud calls.
- Document `OPENROUTER_API_KEY` free-tier setup (`nvidia/nemotron-3.5-decision-8b:free` & `openrouter/free`), `HYGIENE_DECISION_MODEL`, `--decision-model`, `--decision-timeout`, `--no-decision`, `--no-message-ai`, `--override-with-reason`, `--decision-max-repos`, and local summarizer env vars (`HYGIENE_LOCAL_BASE_URL`, `HYGIENE_LOCAL_MODEL`, `HYGIENE_LOCAL_API_KEY`, `HYGIENE_MAX_DIFF_CHARS`, `HYGIENE_MAX_README_CHARS`, `HYGIENE_LOCAL_TIMEOUT`).
- Document the interactive terminal dashboard hotkeys (`[D]`, `[1]`–`[4]`, `[R]`, `[Q]`).

- [ ] **Step 4: Run full pytest suite**

Run: `pytest -v`
Expected: All tests across `test_scan.py`, `test_impact.py`, `test_context_summarize.py`, `test_decision.py`, `test_llm_mutate.py`, and `test_ui_cli.py` PASS.

- [ ] **Step 5: Smoke-test CLI help and visual rendering**

Run:
- `python -m git_hygiene.cli --help` (via `hygiene` entry if editable installed)
- `hygiene scan .` (or `python hygiene_entry.py scan .`)
Expected: Clean header banner, KPI strip, rounded table, zero encoding errors on Windows PowerShell.
