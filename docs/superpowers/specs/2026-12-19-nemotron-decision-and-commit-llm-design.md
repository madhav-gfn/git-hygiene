# Nemotron Decision & Diff-Aware Commit LLM Design

**Date:** 2026-12-19  
**Project:** `git-hygiene`

## 1. Overview & Goals

Upgrade `git-hygiene` from a metadata-only triage tool into a diff- and README-aware safety gate and commit-message assistant:

1. **NVIDIA Nemotron 3.5 Decision 8B (`nvidia/nemotron-3.5-decision-8b:free`)** via OpenRouter's native Decisions API (`POST /api/v1/decisions`) evaluates both:
   - **Commit readiness (`safe_to_commit` / `commit_risk`)**: whether staged/pending changes are coherent, non-secret, complete, and aligned with the repository's `README*`.
   - **Push readiness (`safe_to_push` / `push_risk`)**: whether unpushed commits and working-tree state are safe to push.
2. **Local Coding Summarization Model** via any local OpenAI-compatible HTTP server (`LM Studio`, `llama.cpp`, `vLLM`, or `Ollama`) condenses large diffs and large `README*` files locally before sending context to cloud models, with a deterministic code-aware fallback when no local server is running.
3. **Commit-Message LLM** via OpenRouter's free router (`openrouter/free`)—alongside existing `openai`, `anthropic`, and `ollama` providers—generates conventional commit messages from the redacted/summarized staged diff, `README*` summary, and diffstat, falling back to `template_message()` on failure.
4. **Zero-bloat packaging**: All model calls use `httpx` over HTTP, keeping `dist/hygiene.exe` lightweight and offline-resilient.

---

## 2. Architecture & Data Flow

```text
Repo (git diff + README* + RepoReport metadata)
  │
  ▼
[context.py]  Exclude secret files + scrub inline secret patterns
  │           (automatically calls summarize.py when summarize=True)
  ▼
[summarize.py]  If diff > MAX_DIFF_CHARS or README > MAX_README_CHARS:
  │               ├─ Try local OpenAI-compatible server (chunked code summary)
  │               └─ Fallback: deterministic code-aware extractor
  │
  ├──────────────────────────────────────┐
  ▼                                      ▼
[decision/openrouter.py]        [llm/commit_msg.py]
POST /api/v1/decisions          POST /api/v1/chat/completions (or openai/anthropic/ollama)
nvidia/nemotron-3.5-decision-8b openrouter/free
Batched: commit + push checks   Generates commit message (fallback: template_message)
  │                                      │
  ▼                                      ▼
[cli.py / mutate / render]  Deterministic GuardError checks always win;
                            unsafe Nemotron verdict blocks unless --override-with-reason
```

### Architectural Invariants
- **Deterministic guards cannot be weakened**: `GuardError` checks (staged/untracked secrets, broken repo states, protected branches, never force-push) always run first and refuse unconditionally.
- **Severity composition rule stands**: `final_severity = max(deterministic_floor, decision_escalation)`. Nemotron can raise severity (`CLEAN`/`INFO` → `WARN`/`CRITICAL`), never lower it.
- **Offline & quota resilience**: Any timeout, HTTP 429, or unreachable endpoint degrades cleanly to deterministic guards, extractive summarization, and `template_message()`.

---

## 3. Unit Boundaries & Interfaces

### 3.1 Context Builder (`src/git_hygiene/context.py`)
Single responsibility: gather sanitized repository context (`RepoContext`) for `commit`, `push`, or `scan`.

```python
MAX_FILE_PREVIEW_CHARS = 2000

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
```

Entry point: `build_context(repo: Path, report: RepoReport, *, mode: Literal["commit", "push", "scan"], include: list[str] | None = None, hash_paths: bool = False, summarize: bool = True) -> RepoContext`.

- **README discovery**: Searches repo root case-insensitively in priority order (`README.md`, `README.rst`, `README.txt`, `README`).
- **Diff selection by mode**:
  - `commit`: collects `git diff --cached` plus `--stat` and `--name-only`. If `include` paths are given:
    - Partition `include` into tracked vs untracked paths via `git ls-files -- <paths>`.
    - When `gitx.has_head(repo)` is `True`: runs `git diff HEAD -- <tracked_paths>` for tracked files and reads bounded text previews (`MAX_FILE_PREVIEW_CHARS` per file) for untracked files in `include`.
    - When `gitx.has_head(repo)` is `False` (`RepoState.EMPTY`, no `HEAD` commit yet): skips `git diff HEAD` and reads bounded text previews (`MAX_FILE_PREVIEW_CHARS` per file) for non-secret text files in `include` / staged index (`git diff --cached` works on empty repos too).
  - `push`: `git diff @{u}...HEAD` (three-dot diff against merge-base so commits on a behind upstream are not inverted as deletions) when an upstream exists; otherwise `git log -n 5 -p --no-color` (when `has_head` is `True` and `NO_UPSTREAM`) plus working-tree `git diff --stat`.
  - `scan`: compact combined diff prioritizing staged (`--cached`), then unstaged (`git diff`), then unpushed (`git diff @{u}...HEAD` if `ahead > 0`).
- **Windows encoding safety**: `gitx.run_git()` uses `encoding="utf-8", errors="replace"` and `DiskCache` uses `encoding="utf-8"` so non-ASCII diffs never raise `UnicodeDecodeError` on Windows cp1252 consoles.
- **Binary file handling**: Binary diffs (`Binary files ... differ` or NUL `\x00` bytes in untracked previews) are replaced with `[BINARY FILE CHANGED: <path>]`.
- **Pre-model secret filtering**:
  - Files matching `secret_globs` (via `scan.is_secret`) never have their diff or preview body read or included; they are replaced with `[REDACTED SECRET FILE DIFF: <path>]` and recorded in `redacted_files`.
  - Inline secret literals are scrubbed to `[REDACTED_SECRET]` in both `diff` and `readme`:
    - Multi-line private key blocks using `re.DOTALL`: `-----BEGIN [^-]+ PRIVATE KEY-----.*?-----END [^-]+ PRIVATE KEY-----` (also handling diff `+`/`-` line prefixes).
    - Common token/key patterns: `AKIA[0-9A-Z]{16}`, `gh[pousr]_[A-Za-z0-9_]{16,}`, `sk-[A-Za-z0-9_-]{16,}`, `Bearer\s+[A-Za-z0-9._-]+`, `password\s*[:=]\s*['"][^'"]+['"]`, `api[_-]?key\s*[:=]\s*['"][^'"]+['"]`.
  - `metadata` uses `redact_path(report.path, hash_paths)` matching existing path privacy.
- When `summarize=True`, `build_context()` invokes `summarize.summarize_context(ctx)` before returning.

### 3.2 Local Coding Summarizer (`src/git_hygiene/summarize.py`)
Single responsibility: ensure `readme` and `diff` fit within configured character budgets without silently discarding critical changes at the tail.

- **Configuration (env + optional function overrides)**:
  - `HYGIENE_LOCAL_BASE_URL` (default `http://localhost:11434/v1`)
  - `HYGIENE_LOCAL_MODEL` (default `qwen2.5-coder:3b`)
  - `HYGIENE_LOCAL_API_KEY` (optional, default `"local"`)
  - `HYGIENE_MAX_DIFF_CHARS` (default `8000`)
  - `HYGIENE_MAX_README_CHARS` (default `4000`)
  - `HYGIENE_LOCAL_TIMEOUT` (default `20.0` seconds read timeout, `2.0` seconds connect timeout so unreachable servers fail immediately)
- **Local LLM summarization**:
  - If `len(diff) > max_diff_chars`, splits diff cleanly at `diff --git` file boundaries (and `@@` hunk boundaries, falling back to line-level chunking if a single hunk exceeds `max_diff_chars`) into chunks `<= max_diff_chars`. Summarizes each chunk via `POST {base_url}/chat/completions` focusing on modified symbols, behavioral intent, config/dependency edits, and risk signals (debug prints, commented-out code, incomplete TODOs, potential leaked credentials), then merges chunk summaries to fit within `max_diff_chars`.
  - If `len(readme) > max_readme_chars`, summarizes README into project purpose, tech stack, and repo/commit/branch guidelines within `max_readme_chars`.
- **Deterministic code-aware fallback**:
  - Triggered automatically when the local server is unreachable, times out, or returns invalid/empty output.
  - For diffs: keeps full `diff_stat`, then allocates remaining budget across files—preserving each file header, `@@` hunk headers, added/removed function/class signatures, and lines containing risk keywords (`TODO`, `FIXME`, `XXX`, `HACK`, `print(`, `console.log`, `debugger`, `secret`, `token`, `password`).
  - For READMEs: preserves markdown headings and leading lines under each section up to `max_readme_chars`.

### 3.3 Nemotron Decision Layer (`src/git_hygiene/model.py`, `src/git_hygiene/decision/`)
- **Data model updates (`model.py`)**:
  - Add `bool_confidence: float | None = None` to `DecisionResult` so threshold gating inspects the `noul` probability confidence independently of `choice`'s confidence.
  - Add `commit_decision: DecisionResult | None = None` and `push_decision: DecisionResult | None = None` on `RepoReport`, keeping `decision: DecisionResult | None = None` populated with the primary active verdict (`push_decision` for scan/push, or `commit_decision` for commit / when only commit is evaluated) for backward compatibility.
- **OpenRouter Decisions API v1 (`decision/openrouter.py`)**:
  - Endpoint: `POST https://openrouter.ai/api/v1/decisions`
  - Default model: `nvidia/nemotron-3.5-decision-8b:free` (overridable via `--decision-model` or `HYGIENE_DECISION_MODEL`).
  - Request payload uses OpenRouter's exact Decisions v1 schema (`state` string + `questions` map where each question specifies `type`, `instructions`, and `criteria`). `state` includes `metadata`, `readme`, `diff_stat`, `diff`, `redacted_files`, and `inline_redactions` (count of scrubbed credential patterns — explicitly referenced in the criteria so Nemotron treats redacted secrets as leaked credentials without uploading raw secrets):
    ```json
    {
      "model": "nvidia/nemotron-3.5-decision-8b:free",
      "state": "<serialized JSON of metadata + readme + diff_stat + diff + redacted_files + inline_redactions>",
      "questions": {
        "commit_risk": {
          "type": "choice",
          "instructions": "Classify the risk of committing the staged or pending changes described in state, considering code completeness, debug leftovers, secrets (including inline_redactions > 0 or [REDACTED_SECRET] placeholders), and alignment with the README.",
          "criteria": {
            "safe": "Coherent, complete change with inline_redactions == 0, no redacted secret files, and no obvious breakage.",
            "caution": "Incomplete work, debug leftovers, risky config edits, or unclear intent worth warning about.",
            "block": "Severe risk: leaked credentials (inline_redactions > 0, [REDACTED_SECRET], or redacted_files), broken/corrupted state, or clearly unsafe/destructive change."
          }
        },
        "safe_to_commit": {
          "type": "noul",
          "instructions": "Is it safe to commit these changes right now based on the diff, README, redaction counts, and repository state?",
          "criteria": {
            "true": "Changes are coherent, non-secret (inline_redactions == 0 and no redacted secret files), and safe to commit.",
            "false": "Changes contain hazards, secrets/redactions, broken code, or unfinished debug leftovers."
          }
        },
        "push_risk": {
          "type": "choice",
          "instructions": "Classify the risk of pushing this repository now based on unpushed commits, branch state, diff, redaction counts, and README.",
          "criteria": {
            "safe": "Clean, coherent commits with inline_redactions == 0 ready to push safely.",
            "caution": "Minor hazards such as dirty working tree, diverging branch, or unverified edits worth warning about.",
            "block": "Severe risk: protected branch hazard, broken repo state, leaked secrets (inline_redactions > 0 or [REDACTED_SECRET]), or unsafe commits."
          }
        },
        "safe_to_push": {
          "type": "noul",
          "instructions": "Is it safe to push this repository to its remote right now?",
          "criteria": {
            "true": "Commits and branch state are non-secret and safe to push.",
            "false": "Pushing now risks breaking remote, leaking secrets/redactions, or pushing unsafe/unfinished work."
          }
        }
      }
    }
    ```
  - Query selection by mode:
    - `commit` mode: sends `commit_risk` + `safe_to_commit` in one request.
    - `push` mode: sends `push_risk` + `safe_to_push` in one request.
    - `scan` mode: includes `commit_risk` + `safe_to_commit` when `staged > 0 or unstaged > 0 or untracked > 0`, and includes `push_risk` + `safe_to_push` when `ahead > 0` or (`state == RepoState.NO_UPSTREAM` and `state != RepoState.EMPTY`). If neither condition holds (e.g., stale stash only), `assess()` skips querying the API.
  - Response parsing:
    - For `noul` answer `a`: `p = float(a["noul"])`, `bool_ = p >= 0.5`, `bool_confidence = max(p, 1.0 - p)`.
    - For `choice` answer `a`: `choice = a["choice"]`, `probs = a["probabilities"]`, `confidence = float(probs[choice])`.
- **Provider compatibility, `FakeProvider`, and caching (`decision/base.py`, `decision/fake.py`)**:
  - Define `BatchDecisionProvider` protocol (`decide_many(self, state: str, questions: dict[str, dict[str, Any]]) -> dict[str, DecisionResult]`) implemented by `OpenRouterProvider` and `FakeProvider`. `OpenRouterProvider` also retains `decide(d: Decision) -> DecisionResult` for single-question callers.
  - `assess()` uses `decide_many()` when available; for legacy `DecisionProvider` implementations that only implement `decide(d: Decision)` (such as `JevProvider`), `assess()` falls back to calling `provider.decide()` per question.
  - `FakeProvider` implements `decide_many()` by constructing and appending one `Decision` per question into `self.calls` and returning synthetic `DecisionResult`s controlled by constructor arguments (`choice="safe"`, `safe=True`, `commit_choice=None`, `commit_safe=None`, `confidence=0.9`, `raises=None`).
  - `DiskCache` key for `assess()` is `cache_mod.key(provider_name, model_name, PROMPT_VERSION, mode, sha256(state_str))` (`PROMPT_VERSION = "v2"`), storing serialized `{"commit_decision": ..., "push_decision": ...}`.
  - Threshold helper `is_blocked(result: DecisionResult | None, threshold: float = 0.85) -> bool` returns `True` iff `result is not None` and (`result.choice == "block"` or (`result.bool_ is False` and `(result.bool_confidence if result.bool_confidence is not None else result.confidence) >= threshold`)).
  - Confidence `< MIN_CONFIDENCE` (`0.6`) discards the inconclusive result so the deterministic floor stands.

### 3.4 Commit-Message LLM (`src/git_hygiene/llm/providers.py`, `src/git_hygiene/llm/commit_msg.py`)
- **`OpenRouterLLMProvider`** in `llm/providers.py`:
  - `name = "openrouter"`, `POST https://openrouter.ai/api/v1/chat/completions`, default model `openrouter/free` (overridable via `--ai-model` or `HYGIENE_AI_MODEL`), authenticates via `OPENROUTER_API_KEY`.
  - Auto-resolution helper `resolve_ai_provider(ai_provider: str | None, ai_model: str | None)`:
    1. Explicit `ai_provider` (returns `None` if `"none"`)
    2. `HYGIENE_AI_PROVIDER` env var
    3. `"openrouter"` if `OPENROUTER_API_KEY` is set
    4. `None` (deterministic fallback)
- **Commit message prompt & inputs (`commit_msg.py` & `prompts/commit_msg.txt`)**:
  - `suggest(repo: Path, provider=None, intent: str | None = None, *, context: RepoContext | None = None) -> str` uses `context` if supplied (or builds `RepoContext(mode="commit")` via `context.py`) and passes `Intent`, `README summary`, `Files`, `Diff stat`, and `Staged diff (or summary)` to `provider.complete(..., max_tokens=200)`.
  - Falls back to `template_message(files, intent)` if `provider is None`, raises any exception, or returns empty output.

### 3.5 CLI, Interactive Menu, Mutation & Rendering (`src/git_hygiene/cli.py`, `mutate/`, `render.py`)
- **Shared CLI decision option resolution**:
  - `--decision / --no-decision`: `Optional[bool] = typer.Option(None, "--decision/--no-decision")`. `None` auto-enables when `OPENROUTER_API_KEY` is set and `--decision-provider != "none"`. Explicit `--decision` forces it (emitting `[decision: unavailable, using deterministic]` if unavailable); `--no-decision` disables it unconditionally.
  - `--decision-model`: `Optional[str] = typer.Option(None, "--decision-model")`, resolving via `decision_model or os.environ.get("HYGIENE_DECISION_MODEL") or "nvidia/nemotron-3.5-decision-8b:free"`.
  - `--decision-timeout`: `float = typer.Option(15.0, "--decision-timeout")` exposed on `scan`, `commit`, and `push`.
  - `--decision-provider`: `"openrouter" | "jev" | "none"`. `"none"` disables decisions even if `OPENROUTER_API_KEY` is set; `"jev"` invokes `JevProvider` and degrades gracefully on `NotImplementedError`.
- **Precondition split (`mutate/commit.py`) & override logging (`mutate/push.py`)**:
  - Extract `validate_commit_preconditions(repo, *, include, staged_only, force_context=False, excluded=None) -> tuple[RepoReport, list[str]]` from `plan_commit()`, checking `--staged-only`/`--include`, `check_stage_paths`, `scan_one`, `check_commit_context`, and non-empty staged files when `not include`. `plan_commit()` calls `validate_commit_preconditions()` before assembling commands.
  - Extend `mutate/push.py:log_override(repo: Path, reason: str, action: str = "push")` so commit overrides log `"action": "commit"` while preserving existing callers.
- **`hygiene commit` flow**:
  1. Run `validate_commit_preconditions(...)` (refuses with `GuardError` exit code 2 on secrets, broken state, or nothing staged).
  2. Build `RepoContext(mode="commit", include=paths or None)`.
  3. If decision enabled, call `assess(report, prov, mode="commit", context=ctx, threshold=decision_threshold)` and display verdict. If `is_blocked(report.commit_decision, decision_threshold)`, refuse with exit code 2 unless `--override-with-reason "..."` is given (logged via `log_override(..., action="commit")`). Print `caution` as a yellow warning.
  4. If `--message` is omitted, generate commit message using `commit_msg.suggest(repo, prov, intent, context=ctx)` when `--message-ai` is `True` or auto-enabled (`None` and AI provider resolved); skip AI when `--no-message-ai` is passed.
  5. Build commands with `plan_commit(...)` and preview dry-run unless `--yes` or interactive confirm.
- **`hygiene push` flow**:
  1. Run `plan_push(...)` deterministic guards first.
  2. If decision enabled, build `RepoContext(mode="push")` and call `assess(report, prov, mode="push", context=ctx, threshold=decision_threshold)`.
  3. If `is_blocked(report.push_decision, decision_threshold)`, refuse with exit code 2 unless `--override-with-reason` is given.
  4. Preview dry-run unless `--dry-run` / `--yes` / interactive confirm.
- **`hygiene scan` flow**:
  - Adds `--decision-max-repos: int = typer.Option(10, "--decision-max-repos")`.
  - When decision enabled, iterates non-clean reports sorted by `render.sort_reports(reports)` up to `decision_max_repos`, calling `assess(r, prov, mode="scan", threshold=decision_threshold, cache=cache, hash_paths=ai_redact_paths)`.
  - `render.py`: shows compact commit/push decision badges in the table when any repo has a decision, and includes `commit_decision` / `push_decision` in `to_json()` (omitted when `None` via `exclude_none=True` on those two optional fields).
- **Interactive menu (`_interactive()`) & Rich Terminal UI (`src/git_hygiene/ui.py`)**:
  - Dedicated `ui.py` module provides a polished, high-signal Rich terminal interface with adaptive UTF-8/ASCII glyphs (safe on legacy Windows cp1252 and modern Windows Terminal/POSIX) that stays completely suppressed under `--json`:
    - **Header banner**: compact branded `GIT HYGIENE` bar showing scan root and live provider status chips (`NEMOTRON`, `SUMMARIZER`, `LLM`).
    - **KPI summary strip**: horizontal metric tiles (`REPOS`, `CLEAN`, `WARN`, `CRIT`, `UNPUSHED`, `SECRETS`) above the scan table.
    - **Upgraded scan table (`render.py`)**: rounded borders, color-coded severity badges (`CRIT`, `WARN`, `INFO`, `OK`), clean `—` placeholders (fixing existing `?` placeholders), compact `dirty` breakdown (`2s 1u 3?`), and `COMMIT` / `PUSH` decision badge columns when decisions are present.
    - **Live spinners** (`console.status`) while building context, summarizing locally, calling Nemotron, and generating commit messages.
    - **Repo Command Card & Verdict Panel**: branch/sync/impact metrics, side-by-side `COMMIT` and `PUSH` Nemotron badges with horizontal confidence bars, and transparency chips (`local summary` vs `extractive`, `redacted files`, `inline redactions`).
    - **Commit & Push Preview Panels**: framed commit message preview with source badge (`openrouter/free` / `template`) offering accept / edit / `[R]` regenerate / abort; push refspec & warning card.
    - **Hotkeys**:
      - Main screen: `[#]` inspect repo · `[D]` run Nemotron on top repos · `[R]` rescan · `[Q]` quit
      - Repo screen: `[1]` commit staged (with Nemotron gate + AI message default) · `[2]` push branch (with Nemotron gate) · `[3]` preview redacted diff/README context · `[4]` re-run Nemotron check · `[B]` back
  - Interactive startup stays instant/offline; Nemotron runs when inspecting a repo or pressing `[D]`.

---

## 4. Error Handling

| Failure Mode | Behavior |
|---|---|
| `OPENROUTER_API_KEY` missing (Decision layer) | Auto-mode skips decision silently; explicit `--decision` prints `[decision: unavailable, using deterministic]`. Deterministic guards/severity stand. |
| `OPENROUTER_API_KEY` missing and no `--ai-provider` / `HYGIENE_AI_PROVIDER` (Commit LLM) | `resolve_ai_provider()` returns `None`; `commit_msg.suggest()` uses `template_message()`. |
| OpenRouter HTTP 429 / 5xx / timeout / malformed JSON | Decision returns `None` (`[decision: unavailable, using deterministic]`); commit LLM falls back to `template_message()`. |
| Local summarizer server unreachable / slow / invalid JSON | Falls back seamlessly to deterministic code-aware extractor within budget; never fails the command. |
| Secret file staged or untracked unacknowledged | Deterministic `GuardError` blocks unconditionally before any commit/push or unredacted upload. |
| Nemotron confidence `< MIN_CONFIDENCE` (`0.6`) | Decision treated as inconclusive; deterministic severity stands. |

---

## 5. Testing & Documentation Plan

- **`tests/test_context_summarize.py`**:
  - Secret-file diff suppression, `RepoState.EMPTY` `--include` handling, binary diff placeholders, and multi-line `re.DOTALL` private key + inline token scrubbing across diffs and READMEs.
  - Chunked summarization against a mocked local OpenAI-compatible HTTP endpoint (`httpx` monkeypatch).
  - Deterministic code-aware fallback when local server raises `ConnectError` / `TimeoutError`.
- **`tests/test_decision.py`**:
  - Update tests for the sanitized diff+README `RepoContext` contract (verifying secret files/tokens are scrubbed while non-secret diffs and READMEs are included).
  - Add unit tests for `OpenRouterProvider` against mocked `POST /api/v1/decisions` payloads (`criteria`, `noul`, `choice`, batched commit + push answers), `is_blocked()` threshold gating, error/429 handling, legacy `decide()` fallback, and `DiskCache` hits.
- **`tests/test_llm_mutate.py`**:
  - Test `OpenRouterLLMProvider` (`openrouter/free`), `resolve_ai_provider()`, and `commit_msg.suggest()` receiving redacted staged diff + README context.
  - Test CLI `commit` and `push` gating with mocked Nemotron responses (`block` refusal, `--override-with-reason` logging with `"action": "commit"` / `"push"`, `--no-decision`, offline fallback).
- **`README.md`**:
  - Document diff + README context, secret redaction guarantees, `OPENROUTER_API_KEY` free-tier setup (`nvidia/nemotron-3.5-decision-8b:free` & `openrouter/free`), and local summarizer configuration (`HYGIENE_LOCAL_BASE_URL`, `HYGIENE_LOCAL_MODEL`).
