# git-hygiene

> Answers "what's the risk, and what do I do about it?" — not "is it dirty?"

`hygiene` scans every Git repo under a folder, ranks what's unfinished, unpushed, or risky, and gates commits and pushes with **NVIDIA Nemotron 3.5 Decision 8B**, **local coding summarization**, and **free LLM commit messages** over secret-redacted diffs and `README*`.

---

## Quick Start (Windows `.exe` — Simple Mode)

1. **Double-click `dist\hygiene.exe`** (or run `./build.ps1` once to build it from source).
2. **First-run setup runs automatically** if no LLM environment variables or saved config exist yet:
   - Paste your free **`OPENROUTER_API_KEY`** (type `skip` or `s` to run completely offline; bare `Enter` will not skip accidentally).
   - Confirm or customize the **local summarizer URL/model** (optional; falls back deterministically if no local server is running).
   - Pick a **default projects folder** so double-clicking `hygiene.exe` scans your repos immediately.
   - Choose **`y`** when asked to **install `hygiene` to your User PATH** (copies to `%LOCALAPPDATA%\git-hygiene\bin\hygiene.exe`, no admin rights needed).
3. **Open a new terminal** and use `hygiene` from anywhere:

```powershell
hygiene                        # Interactive Rich cockpit
hygiene scan . --only-issues   # Scan current folder
hygiene scan E:\Projects       # Scan a projects folder
hygiene setup                  # Re-run setup wizard anytime
hygiene install                # Install/update `hygiene` on User PATH
```

> **Note:** On subsequent launches, if your keys/config are already set (via environment variables **or** saved config), `hygiene` skips setup and launches straight into the dashboard. Environment variables always override saved config (`%APPDATA%\git-hygiene\config.json` on Windows).

---

## Free-tier OpenRouter Setup (One Key for Everything)

You can set `OPENROUTER_API_KEY` via `hygiene setup` (saved locally outside the repo) **or** as an environment variable:

```powershell
$env:OPENROUTER_API_KEY = "sk-or-..."
```

- **Decision model (commit & push readiness):** `nvidia/nemotron-3.5-decision-8b:free` via `POST https://openrouter.ai/api/v1/decisions` (override with `--decision-model` or `HYGIENE_DECISION_MODEL`).
- **Commit-message LLM:** `openrouter/free` via `POST https://openrouter.ai/api/v1/chat/completions` (override with `--ai-provider` / `--ai-model` or `HYGIENE_AI_PROVIDER` / `HYGIENE_AI_MODEL`). Existing `openai`, `anthropic`, and `ollama` providers are also supported.
- **Safety composition rule:** Nemotron can only **raise** severity, never lower it. Hard deterministic guards (`GuardError` on secrets, broken repo state, protected branches, no force-push) always win.

---

## Large Diff & README Local Summarization

Oversized diffs and `README*` files are condensed locally before leaving your machine using any **local OpenAI-compatible server** (`Ollama /v1`, `LM Studio`, `llama.cpp`, `vLLM`). If no local server is reachable, `hygiene` falls back seamlessly to a deterministic code-aware extractor (diffstat, headers, signatures, risk lines, and README headings).

| Environment variable | Default | Purpose |
|---|---|---|
| `HYGIENE_LOCAL_BASE_URL` | `http://localhost:11434/v1` | Local OpenAI-compatible base URL |
| `HYGIENE_LOCAL_MODEL` | `qwen2.5-coder:3b` | Local coding model for chunked summaries |
| `HYGIENE_LOCAL_API_KEY` | `local` | Optional bearer token for local server |
| `HYGIENE_MAX_DIFF_CHARS` | `8000` | Diff budget before local summarization |
| `HYGIENE_MAX_README_CHARS` | `4000` | README budget before local summarization |
| `HYGIENE_LOCAL_TIMEOUT` | `20.0` | Read timeout in seconds (connect timeout is `2.0s`) |

---

## Commands & Flags

### Scan
```bash
hygiene scan [PATH] [--only-issues] [--json] [--decision | --no-decision] \
  [--decision-model SLUG] [--decision-timeout 15.0] [--decision-max-repos 10]
```
Auto-enables Nemotron on non-clean repos (capped by `--decision-max-repos`) when `OPENROUTER_API_KEY` is configured. Pass `--no-decision` to stay strictly offline.

### Commit & Push (guarded, dry-run by default)
```bash
hygiene commit <repo> --staged-only [--message MSG | --message-ai | --no-message-ai] \
  [--decision | --no-decision] [--decision-threshold 0.85] [--decision-timeout 15.0] \
  [--override-with-reason "why"] [--yes]

hygiene push <repo> --branch X [--new-branch Y] [--dry-run] \
  [--decision | --no-decision] [--decision-threshold 0.85] [--decision-timeout 15.0] \
  [--override-with-reason "why"] [--yes]
```
Never force-pushes. Never auto-stages untracked files. Refuses on secrets, protected branches, broken repo state, and high-confidence Nemotron `block` / `safe=false` verdicts (unless `--override-with-reason` is logged to `overrides.jsonl`).

### Interactive Cockpit Hotkeys
Run `hygiene` with no arguments (or double-click `hygiene.exe`):
- **Main screen:** `[#]` Inspect repo · `[D]` AI scan top repos · `[S]` Setup · `[R]` Rescan · `[Q]` Quit
- **Repo screen:** `[1]` Stage files (explicit picker, blocks secrets) · `[2]` Commit staged (Nemotron gate + AI message preview) · `[3]` Generate commit message (standalone draft/regen/commit) · `[4]` Push branch (Nemotron gate + new-branch option if protected) · `[5]` Preview exact redacted diff/README context · `[6]` Re-run Nemotron · `[B]` Back

---

## Privacy & Redaction

- No network calls unless `--decision`, `--ai`/`--explain`, or `OPENROUTER_API_KEY` is configured (disable per command with `--no-decision` / `--no-message-ai`).
- Saved keys live outside the repo in your OS user config directory (`%APPDATA%\git-hygiene\config.json` on Windows, `0600` permissions on POSIX).
- Secret-pattern files (`.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa`, `id_ed25519`, `.aws/credentials`, etc.) never have their diff or file body uploaded—they are replaced with `[REDACTED SECRET FILE DIFF: <path>]`.
- Inline credentials (multi-line private key blocks, `AKIA...`, `ghp_...`, `sk-...`, `Bearer ...`, `password=...`, `api_key=...`) are scrubbed to `[REDACTED_SECRET]` in diffs and READMEs before leaving the machine, and the `inline_redactions` count is passed to Nemotron so it still flags leaked credentials.
- `--ai-redact-paths` hashes repository path segments.

## Exit Codes
`0` clean/info · `1` warnings · `2` critical or guard/decision refusal. Network/API/summarizer failures never crash the command or change exit codes.

## Develop & Build from Source
```powershell
pip install -e ".[dev,build]"
pytest -q
./build.ps1   # Builds dist\hygiene.exe (requires Git on PATH)
```

License: [MIT](LICENSE).
