"""Level 1 — Paginated Dashboard Screen with live KPIs and tooltips."""
from __future__ import annotations

import math
from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, DataTable, Static

from ... import cleanup, config as config_mod, remote_check, render, scan as scan_mod
from ...model import RepoReport, Severity
from ..widgets import HelpModal, KpiStrip, PaginationBar, TooltipBar


def _status_cell(sev: Severity) -> Text:
    if sev == Severity.CRITICAL:
        return Text(" CRIT ", style="bold white on #ef4444")
    if sev == Severity.WARN:
        return Text(" WARN ", style="bold black on #eab308")
    if sev == Severity.INFO:
        return Text(" INFO ", style="bold black on #38bdf8")
    return Text("✓ OK", style="bold #22c55e")


def _dirty_cell(r: RepoReport) -> str:
    parts = []
    if r.staged:
        parts.append(f"{r.staged}s")
    if r.unstaged:
        parts.append(f"{r.unstaged}u")
    if r.untracked:
        parts.append(f"{r.untracked}?")
    return " ".join(parts) if parts else "—"


def _summary_cell(r: RepoReport) -> str:
    if r.commit_decision is not None:
        return f"commit:{r.commit_decision.choice}"
    if r.issues:
        first = r.issues[0]
        return first if len(r.issues) == 1 else f"{first} (+{len(r.issues) - 1})"
    return "clean"


class DashboardScreen(Screen[None]):
    BINDINGS = [
        Binding("left", "prev_page", "Prev Page"),
        Binding("pageup", "prev_page", "Prev Page"),
        Binding("right", "next_page", "Next Page"),
        Binding("pagedown", "next_page", "Next Page"),
        Binding("f", "fetch_page", "Fetch Page"),
        Binding("w", "workspace_cleanup", "Space Audit"),
        Binding("d", "ai_scan", "AI Scan"),
        Binding("s", "open_setup", "Setup"),
        Binding("r", "rescan", "Rescan"),
        Binding("question_mark", "help", "Help"),
        Binding("q", "quit_app", "Quit"),
    ]

    def __init__(self, root: Path):
        super().__init__()
        self.root = root.resolve()
        self.reports: list[RepoReport] = []
        self.remote_map: dict[str, remote_check.RemoteStatus] = {}
        self.space_map: dict[str, int] = {}
        self.page = 0
        self.page_size = config_mod.get_page_size()
        self._page_reports: list[RepoReport] = []
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="banner"):
            yield Static("", id="dash-banner-title", classes="banner-title")
            yield Static("", id="dash-banner-chips", classes="banner-chips")
        yield KpiStrip(classes="kpi-strip")
        table = DataTable(id="repo-table", classes="main-table", cursor_type="row", zebra_stripes=True)
        table.add_columns("STATE", "REPO", "BRANCH", "SYNC", "DIRTY", "SPACE", "SUMMARY")
        yield table
        yield PaginationBar(classes="pagination-bar")
        with Horizontal(classes="action-bar"):
            b_open = Button("Open [Enter]", id="btn-open", variant="primary")
            b_open.tooltip = "Inspect selected repository (Git, Remote, Cleanup, AI)"
            yield b_open
            b_fetch = Button("Fetch [F]", id="btn-fetch")
            b_fetch.tooltip = "Fetch upstream & remote main for repos on this page"
            yield b_fetch
            b_clean = Button("Space [W]", id="btn-space")
            b_clean.tooltip = "Scan & clean temporary/deletable files across all repos"
            yield b_clean
            b_ai = Button("AI Scan [D]", id="btn-ai")
            b_ai.tooltip = "Run Nemotron 3.5 Decision on top flagged repos"
            yield b_ai
            b_setup = Button("Setup [S]", id="btn-setup")
            b_setup.tooltip = "Configure API key, local summarizer, delete preference, PATH"
            yield b_setup
            b_rescan = Button("Rescan [R]", id="btn-rescan")
            b_rescan.tooltip = "Re-scan all Git repositories under root"
            yield b_rescan
            b_help = Button("Help [?]", id="btn-help")
            b_help.tooltip = "Show keyboard & mouse shortcuts"
            yield b_help
            b_quit = Button("Quit [Q]", id="btn-quit")
            b_quit.tooltip = "Exit git-hygiene"
            yield b_quit
        yield Static("", id="dash-status", classes="status-line")
        yield TooltipBar(id="dash-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self._refresh_banner()
        self.query_one("#dash-tooltip", TooltipBar).set_tip(
            "↑/↓ move cursor · ←/→ page · Enter open repo · F fetch · W space audit · S setup · ? help"
        )
        self._rescan_worker()

    def _refresh_banner(self) -> None:
        from ...cli import _status_chips

        dec_label, sum_label, llm_label = _status_chips()
        self.query_one("#dash-banner-title", Static).update(
            f"[bold #38bdf8]GIT HYGIENE[/]   [white]{self.root}[/]"
        )
        self.query_one("#dash-banner-chips", Static).update(
            f"● NEMOTRON: {dec_label}   ● SUMMARIZER: {sum_label}   ● LLM: {llm_label}   "
            f"● DELETE MODE: {config_mod.get_delete_mode()}"
        )

    def _set_status(self, msg: str) -> None:
        self.query_one("#dash-status", Static).update(msg)

    @work(thread=True)
    def _rescan_worker(self) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, "Scanning repositories...")
        repos = scan_mod.discover(self.root)
        reports = scan_mod.scan_all(repos)
        self.app.call_from_thread(self._apply_reports, reports)

    def _apply_reports(self, reports: list[RepoReport]) -> None:
        self._busy = False
        self.reports = render.sort_reports(reports)
        self.page_size = config_mod.get_page_size()
        max_page = max(0, math.ceil(len(self.reports) / self.page_size) - 1)
        self.page = min(self.page, max_page)
        self.query_one(KpiStrip).update_reports(self.reports)
        self._render_page()
        bad = sum(1 for r in self.reports if r.final_severity != Severity.CLEAN)
        if not self.reports:
            self._set_status(f"No Git repositories found in {self.root}. Press [S] Setup to pick another folder.")
        else:
            self._set_status(f"{len(self.reports)} repos scanned · {bad} with findings")
        self.query_one("#repo-table", DataTable).focus()

    def _render_page(self) -> None:
        table = self.query_one("#repo-table", DataTable)
        prev_row = table.cursor_row
        table.clear()
        total = len(self.reports)
        total_pages = max(1, math.ceil(total / self.page_size))
        self.page = max(0, min(self.page, total_pages - 1))
        start = self.page * self.page_size
        end = min(total, start + self.page_size)
        self._page_reports = self.reports[start:end]

        for r in self._page_reports:
            rel = render._short_repo(r.path, max_len=34, root=str(self.root))
            rs = self.remote_map.get(r.path)
            if rs is not None and rs.upstream is not None:
                u = rs.upstream
                sync = f"+{u.ahead}/-{u.behind}" if (u.ahead or u.behind) else "synced"
                if rs.default_remote is not None and not rs.default_remote.same_as_upstream and rs.default_remote.behind:
                    sync += f" (main-{rs.default_remote.behind})"
            else:
                sync = f"+{r.ahead}/-{r.behind}" if (r.ahead or r.behind) else "—"
            sp = cleanup.format_size(self.space_map[r.path]) if r.path in self.space_map else "—"
            table.add_row(
                _status_cell(r.final_severity),
                rel,
                r.branch or "—",
                sync,
                _dirty_cell(r),
                sp,
                _summary_cell(r),
                key=r.path,
            )

        self.query_one(PaginationBar).update_page(self.page, total_pages, start, end, total)
        if self._page_reports:
            target = min(prev_row, len(self._page_reports) - 1) if prev_row >= 0 else 0
            table.move_cursor(row=target)
            self._update_tip_for_row(target)

    def _selected_report(self) -> RepoReport | None:
        table = self.query_one("#repo-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._page_reports):
            return self._page_reports[idx]
        return None

    def _update_tip_for_row(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self._page_reports)):
            return
        r = self._page_reports[row_idx]
        rs = self.remote_map.get(r.path)
        extra = f" · {rs.summary}" if rs else ""
        if r.secret_files:
            extra += f" · SECRET: {', '.join(r.secret_files[:2])}"
        self.query_one("#dash-tooltip", TooltipBar).set_tip(
            f"[Enter] Open {Path(r.path).name} ({r.branch or 'no branch'}){extra} · [←/→] page · [F] fetch · [W] space"
        )

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._update_tip_for_row(event.cursor_row)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self._open_selected()

    def _open_selected(self) -> None:
        from .repo import RepoScreen

        rep = self._selected_report()
        if rep is None:
            return
        self.app.push_screen(
            RepoScreen(rep, remote_status=self.remote_map.get(rep.path)),
            callback=self._on_repo_closed,
        )

    def _on_repo_closed(self, result: dict | None) -> None:
        if not result:
            self._render_page()
            return
        if result.get("remote_status") is not None:
            rs = result["remote_status"]
            self.remote_map[str(rs.repo)] = rs
        if result.get("space_bytes") is not None and result.get("repo_path"):
            self.space_map[result["repo_path"]] = result["space_bytes"]
        if result.get("mutated"):
            self._rescan_worker()
        else:
            self._render_page()

    def action_prev_page(self) -> None:
        if self.page > 0:
            self.page -= 1
            self._render_page()

    def action_next_page(self) -> None:
        total_pages = max(1, math.ceil(len(self.reports) / self.page_size))
        if self.page < total_pages - 1:
            self.page += 1
            self._render_page()

    def action_rescan(self) -> None:
        if not self._busy:
            self._rescan_worker()

    def action_fetch_page(self) -> None:
        if self._busy or not self._page_reports:
            return
        self._fetch_page_worker(list(self._page_reports))

    @work(thread=True)
    def _fetch_page_worker(self, batch: list[RepoReport]) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, f"Fetching remotes for {len(batch)} repos on this page...")
        updated: dict[str, remote_check.RemoteStatus] = {}
        ok_count = 0
        for r in batch:
            rs = remote_check.inspect_remotes(r.path, fetch=True, timeout=15.0)
            updated[r.path] = rs
            if rs.has_remote and rs.fetch_ok:
                ok_count += 1
        self.app.call_from_thread(self._apply_fetch, updated, ok_count, len(batch))

    def _apply_fetch(self, updated: dict[str, remote_check.RemoteStatus], ok_count: int, total: int) -> None:
        self._busy = False
        self.remote_map.update(updated)
        self._render_page()
        self._set_status(f"Fetched {ok_count}/{total} repos on page {self.page + 1}.")

    def action_ai_scan(self) -> None:
        from ...cli import _resolve_decision

        if self._busy:
            return
        _, prov, note = _resolve_decision(True, "openrouter", None, 15.0)
        if prov is None:
            self._set_status(note or "OpenRouter API key not configured. Press [S] Setup.")
            return
        self._ai_scan_worker(prov)

    @work(thread=True)
    def _ai_scan_worker(self, prov) -> None:
        from ...cli import _run_batch_decisions

        self._busy = True
        self.app.call_from_thread(self._set_status, "Running Nemotron 3.5 Decision on top flagged repos...")
        attempted, ok = _run_batch_decisions(
            self.reports, prov, threshold=0.85, max_repos=10,
            hash_paths=False, secret_globs=None, console=None,
        )
        first_err = next((r.decision_error for r in self.reports if r.decision_error), None)
        self.app.call_from_thread(self._apply_ai_scan, attempted, ok, first_err)

    def _apply_ai_scan(self, attempted: int, ok: int, first_err: str | None) -> None:
        self._busy = False
        self.reports = render.sort_reports(self.reports)
        self.query_one(KpiStrip).update_reports(self.reports)
        self._render_page()
        if attempted == 0:
            self._set_status("No uncommitted or unpushed changes need Nemotron review.")
        elif ok == 0:
            self._set_status(f"Nemotron unavailable: {first_err or 'check API key & privacy settings'}")
        else:
            self._set_status(f"Nemotron evaluated {ok}/{attempted} repos.")

    def action_workspace_cleanup(self) -> None:
        from .cleanup import WorkspaceCleanupScreen

        repos = [Path(r.path) for r in self.reports]
        if not repos:
            self._set_status("No repositories to audit.")
            return
        self.app.push_screen(WorkspaceCleanupScreen(repos, root=self.root), callback=self._on_workspace_clean_done)

    def _on_workspace_clean_done(self, space_updates: dict[str, int] | None) -> None:
        if space_updates:
            self.space_map.update(space_updates)
            self._render_page()

    def action_open_setup(self) -> None:
        from .setup import SetupScreen

        self.app.push_screen(SetupScreen(first_run=False), callback=self._on_setup_done)

    def _on_setup_done(self, saved: bool | None) -> None:
        self.app.cfg = config_mod.load_into_env()
        self.page_size = config_mod.get_page_size()
        self._refresh_banner()
        if saved:
            self._render_page()
            self._set_status("Preferences saved.")

    def action_help(self) -> None:
        self.app.push_screen(HelpModal())

    def action_quit_app(self) -> None:
        self.app.exit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "page-prev":
            self.action_prev_page()
        elif bid == "page-next":
            self.action_next_page()
        elif bid == "btn-open":
            self._open_selected()
        elif bid == "btn-fetch":
            self.action_fetch_page()
        elif bid == "btn-space":
            self.action_workspace_cleanup()
        elif bid == "btn-ai":
            self.action_ai_scan()
        elif bid == "btn-setup":
            self.action_open_setup()
        elif bid == "btn-rescan":
            self.action_rescan()
        elif bid == "btn-help":
            self.action_help()
        elif bid == "btn-quit":
            self.action_quit_app()
