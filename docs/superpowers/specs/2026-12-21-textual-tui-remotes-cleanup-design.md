# Textual TUI, Remote/Upstream Checks & Space Cleanup Design

**Date:** 2026-12-21  
**Project:** `git-hygiene`

## 1. Goals
1. Replace the linear Rich prompt loop with a full **Textual TUI** supporting arrow keys, mouse click/scroll, **`Esc` to go back**, neat pagination (`←`/`→` or `PgUp`/`PgDn` + Prev/Next buttons), and a live contextual **Tooltip Bar**.
2. Deliver **progressive disclosure** so users never face information overload:
   - `DashboardScreen` → `RepoScreen` → focused sub-screens (`GitChangesScreen`, `RemoteScreen`, `CleanupScreen`, `SafetyScreen`), plus `WorkspaceCleanupScreen` and `SetupScreen`.
3. Add **on-demand remote & upstream change detection** (`remote_check.py`): checks both tracking upstream (`@{u}`) and remote default branch (`origin/HEAD` / `origin/main` / `origin/master`), showing ahead/behind counts and incoming commits.
4. Add **visual project space & temp cleanup** (`cleanup.py`): scans repos for safe caches, build artifacts, and reinstallable dependency folders, shows proportional horizontal bar charts, lets users toggle and safely delete items right from the UI.
5. Add configurable deletion preference in `config.json`: `cleanup_delete_mode` = `"ask"` | `"recycle"` | `"permanent"` (default `"ask"`), using `send2trash` for Recycle Bin and `shutil.rmtree` (with Windows read-only `onexc`) for permanent deletion.

## 2. Core Modules
- `src/git_hygiene/remote_check.py`: `fetch_repo()`, `inspect_remotes()`, `RemoteStatus`, `BranchDiff`. On-demand fetch only (`git fetch --prune --quiet`).
- `src/git_hygiene/cleanup.py`: `scan_repo_cleanup()`, `scan_workspace_cleanup()`, `delete_items()`, `format_size()`, `bar_text()`. Confines deletion strictly inside `repo.resolve()`, skips symlink escapes, flags git-tracked contents and active executable (`is_self_exe`), refuses deleting `is_self_exe`.
- `src/git_hygiene/config.py`: adds `cleanup_delete_mode` (`"ask"|"recycle"|"permanent"`) and `page_size` (default `10`).

## 3. Textual TUI (`src/git_hygiene/tui/`)
- `styles.tcss`: cohesive dark modern theme matching existing palette (`#38bdf8`, `#a855f7`, `#22c55e`, `#eab308`, `#ef4444`).
- `widgets.py`: `TooltipBar` (live 1-line contextual help bar), `KpiStrip`, `PaginationBar`, `ConfirmDeleteModal` (`[R]` Recycle / `[P]` Permanent / `[Esc]` Cancel when preference is `"ask"`), `InputModal`, `ConfirmModal`.
- `screens/dashboard.py`: paginated repo table (`STATE`, `REPO`, `BRANCH`, `SYNC`, `DIRTY`, `SUMMARY`), live tooltips, hotkeys (`↑`/`↓`, `←`/`→`, `Enter`, `f` fetch page/all, `w` workspace cleanup, `d` AI scan top repos, `s` setup, `r` rescan, `?` help, `q` quit).
- `screens/repo.py`: concise repo card + 4 grouped action tiles (`Git Changes`, `Remote & Upstream`, `Space & Cleanup`, `AI Safety Check`) + `Esc` back.
- `screens/git_changes.py`: stage explicit files (`Space` toggle, blocks secrets), commit with Nemotron gate + LLM message drafting/regeneration, preview redacted diff/README.
- `screens/remote.py`: fetch button (`f`), upstream `@{u}` status & incoming commits, remote default (`origin/main`) status & incoming commits, push action (`p`, with new-branch prompt for protected branches and Nemotron push gate).
- `screens/cleanup.py`: single-repo & workspace visual bar chart of temp/build/deps space, toggle items with `Space`, `a` select safe caches only, `d`/`Enter` delete with preference/confirmation, live refresh.
- `screens/safety.py`: Nemotron commit & push verdict cards with confidence bars, redaction/summary chips, error details (e.g. HTTP 404 privacy guardrail), `r` re-run AI.
- `screens/setup.py`: OpenRouter key with explicit `skip` / `keep` (bare `Enter` never skips), local summarizer URL/model, default projects folder, cleanup delete mode selector (`ask` / `recycle` / `permanent`), page size, and one-click User `PATH` install.

## 4. CLI & Packaging
- `hygiene` (no args) launches the Textual TUI.
- Existing `scan`, `commit`, `push`, `setup`, `install` stay unchanged.
- Adds `hygiene remotes [PATH] [--fetch]` and `hygiene clean [PATH]` CLI helpers.
- `pyproject.toml`: add `textual>=1.0`, `send2trash>=1.8`.
- `build.ps1`: add `--collect-all textual --collect-all send2trash`.
