# git-hygiene

> Answers "what's the risk, and what do I do about it?" — not "is it dirty?"

`hygiene` scans every Git repo under a folder, ranks what's unfinished, unpushed, or risky, checks upstream & remote `main` changes, visually audits temporary/deletable disk space, and gates commits and pushes with **NVIDIA Nemotron 3.5 Decision 8B**, **local coding summarization**, and **free LLM commit messages** over secret-redacted diffs and `README*`.

---

## Quick Start (Windows `.exe` — Simple Mode)

1. **Double-click `dist\hygiene.exe`** (or run `./build.ps1` once to build it from source).
2. **First-run setup runs automatically** if no LLM environment variables or saved config exist yet:
   - Paste your free **`OPENROUTER_API_KEY`** (type `skip` or `s` to run offline; bare `Enter` will not skip accidentally).
   - Confirm or customize the **local summarizer URL/model**.
   - Pick a **default projects folder**, **cleanup delete preference** (`ask` / `recycle` / `permanent`), and **rows per page**.
   - Install `hygiene` onto your **User PATH** (`%LOCALAPPDATA%\git-hygiene\bin\hygiene.exe`, no admin rights needed).
3. **Open a new terminal** and use `hygiene` from anywhere:

```powershell
hygiene                        # Full Textual TUI (arrows, mouse, Esc, pagination, tooltips)
hygiene scan E:\Projects       # Scan a folder (auto-uses Nemotron if key set)
hygiene remotes E:\Projects    # Check upstream & remote main (--fetch for live fetch)
hygiene clean E:\Projects      # Visual temp/cache/build/deps space audit
hygiene setup                  # Re-run setup wizard anytime
hygiene install                # Install/update `hygiene` on User PATH
```

---

## Interactive Textual TUI (Progressive Disclosure)

Run `hygiene` (or double-click `hygiene.exe`) to launch the full keyboard + mouse TUI:

- **Navigation:** `↑`/`↓` move cursor · `←`/`→` or `PgUp`/`PgDn` turn pages · `Enter` open/select · `Space` toggle checkboxes · **`Esc` go back to previous menu** · `?` help guide · `q` quit (from Dashboard).
- **Live Tooltips:** Every screen shows a contextual bottom tooltip bar that updates as you move across repos, menu tiles, and files (plus mouse hover tooltips on buttons).
- **Screen Flow (no information overload):**
  1. **Dashboard** — KPI strip + paginated repo table (`[F]` fetch current page, `[W]` workspace space audit, `[D]` AI scan top repos, `[S]` setup, `[R]` rescan).
  2. **Repo Overview** — focused repo card with 4 grouped actions:
     - **Git Changes:** toggle staging (`Space`, blocks secrets), draft/regen commit messages (`G`), commit with Nemotron gate (`C`), preview exact redacted diff & README (`P`).
     - **Remote & Upstream:** on-demand `git fetch --prune` (`F`), compare with tracking upstream (`@{u}`) and remote default (`origin/main` / `origin/master`) showing incoming/outgoing commits, push safely (`P`, with new-branch prompt on protected branches).
     - **Space & Cleanup:** proportional visual bar charts for safe caches, build artifacts, and reinstallable deps (`node_modules`, `.venv`, etc.); flags git-tracked files and refuses deleting the active executable; toggle with `Space`, select safe caches with `A`, delete with `D` using your preference (**Always ask**, **Recycle Bin**, or **Permanent delete**).
     - **AI Safety Check:** Nemotron commit & push verdicts with confidence bars, redaction/summary chips, exact API error reasons, and `R` to re-run.

---

## Free-tier OpenRouter Setup (One Key for Everything)

Set `OPENROUTER_API_KEY` via `hygiene setup` (`[S]` in the TUI) **or** as an environment variable (env vars always take priority over `%APPDATA%\git-hygiene\config.json`):

```powershell
$env:OPENROUTER_API_KEY = "sk-or-..."
```

- **Decision model:** `nvidia/nemotron-3.5-decision-8b:free` via `POST https://openrouter.ai/api/v1/decisions` (override with `--decision-model` or `HYGIENE_DECISION_MODEL`).
  - If OpenRouter returns HTTP `404` (`free-model-training-violation-by-account`), enable free endpoints at https://openrouter.ai/settings/privacy or switch to `nvidia/nemotron-3.5-decision-8b`.
- **Commit-message LLM:** `openrouter/free` via `POST https://openrouter.ai/api/v1/chat/completions` (override with `--ai-provider` / `--ai-model` or `HYGIENE_AI_PROVIDER` / `HYGIENE_AI_MODEL`). Existing `openai`, `anthropic`, and `ollama` providers remain supported.

---

## Large Diff & README Local Summarization

Oversized diffs and `README*` files are condensed locally using any **local OpenAI-compatible server** (`Ollama /v1`, `LM Studio`, `llama.cpp`, `vLLM`), with a deterministic code-aware fallback when unreachable.

| Environment variable | Default | Purpose |
|---|---|---|
| `HYGIENE_LOCAL_BASE_URL` | `http://localhost:11434/v1` | Local OpenAI-compatible base URL |
| `HYGIENE_LOCAL_MODEL` | `qwen2.5-coder:3b` | Local coding model for chunked summaries |
| `HYGIENE_LOCAL_API_KEY` | `local` | Optional bearer token for local server |
| `HYGIENE_MAX_DIFF_CHARS` | `8000` | Diff budget before local summarization |
| `HYGIENE_MAX_README_CHARS` | `4000` | README budget before local summarization |
| `HYGIENE_LOCAL_TIMEOUT` | `20.0` | Read timeout in seconds (`2.0s` connect timeout) |

---

## CLI Commands

```bash
hygiene scan [PATH] [--only-issues] [--json] [--decision | --no-decision] \
  [--decision-model SLUG] [--decision-timeout 15.0] [--decision-max-repos 10]

hygiene remotes [PATH] [--fetch] [--depth 4]
hygiene clean [PATH] [--depth 4]

hygiene commit <repo> --staged-only [--message MSG | --message-ai | --no-message-ai] \
  [--decision | --no-decision] [--decision-threshold 0.85] [--override-with-reason "why"] [--yes]

hygiene push <repo> --branch X [--new-branch Y] [--dry-run] \
  [--decision | --no-decision] [--decision-threshold 0.85] [--override-with-reason "why"] [--yes]
```

## Privacy & Safety
- No network calls on startup (remote fetch is on-demand only; AI runs only when configured or requested).
- Secret-pattern files (`.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa`, `id_ed25519`, `.aws/credentials`, etc.) never have their diff body uploaded; inline credentials (private key blocks, `AKIA...`, `ghp_...`, `sk-...`, `Bearer ...`, `password=...`, `api_key=...`) are scrubbed to `[REDACTED_SECRET]`.
- Cleanup deletions are strictly confined inside the repo root, never follow symlinks, flag git-tracked files, and refuse deleting the running executable.

## Develop & Build from Source
```powershell
pip install -e ".[dev,build]"
pytest -q
./build.ps1   # Builds dist\hygiene.exe (collects textual + send2trash assets)
```

License: [MIT](LICENSE).
