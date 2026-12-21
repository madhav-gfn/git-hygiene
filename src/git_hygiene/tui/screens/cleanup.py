"""Level 3c — Visual Space & Cleanup Screens (single repo & all workspace repos)."""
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

from ... import cleanup, config as config_mod
from ..widgets import ConfirmDeleteModal, PaginationBar, TooltipBar


class RepoCleanupScreen(Screen[int]):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("space", "toggle_item", "Toggle"),
        Binding("a", "select_safe", "Select Safe"),
        Binding("c", "clear_sel", "Clear"),
        Binding("d", "delete_selected", "Delete"),
        Binding("left", "prev_page", "Prev Page"),
        Binding("pageup", "prev_page", "Prev Page"),
        Binding("right", "next_page", "Next Page"),
        Binding("pagedown", "next_page", "Next Page"),
        Binding("r", "rescan", "Rescan"),
    ]

    def __init__(self, repo: Path):
        super().__init__()
        self.repo = repo.resolve()
        self.items: list[cleanup.CleanupItem] = []
        self.selected: set[str] = set()
        self.page = 0
        self.page_size = config_mod.get_page_size()
        self._page_items: list[cleanup.CleanupItem] = []
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-card"):
            yield Static(f"[bold #38bdf8]SPACE & CLEANUP[/]   {self.repo}")
            yield Static("Scanning...", id="clean-summary")
        table = DataTable(id="clean-table", classes="main-table", cursor_type="row", zebra_stripes=True)
        table.add_columns("SEL", "VISUAL", "SIZE", "CATEGORY", "PATH", "NOTES")
        yield table
        yield PaginationBar(classes="pagination-bar")
        with Horizontal(classes="action-bar"):
            b_tog = Button("Toggle [Space]", id="btn-toggle")
            b_tog.tooltip = "Select or unselect the highlighted item for deletion"
            yield b_tog
            b_safe = Button("Select Safe [A]", id="btn-safe", variant="primary")
            b_safe.tooltip = "Select all untracked safe cache/temp files & folders"
            yield b_safe
            b_clr = Button("Clear [C]", id="btn-clear")
            b_clr.tooltip = "Clear current selection"
            yield b_clr
            b_del = Button("Delete Selected [D]", id="btn-delete", variant="error")
            b_del.tooltip = "Remove selected items (uses Recycle Bin / Permanent / Always ask preference)"
            yield b_del
            b_ref = Button("Rescan [R]", id="btn-rescan")
            b_ref.tooltip = "Recalculate sizes"
            yield b_ref
            yield Button("Back [Esc]", id="btn-back")
        yield Static("", id="clean-status", classes="status-line")
        yield TooltipBar(id="clean-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self.query_one("#clean-tooltip", TooltipBar).set_tip(
            "↑/↓ move · Space toggle · A select safe caches · D delete selected · ←/→ page · Esc back"
        )
        self._scan_worker()

    def _set_status(self, msg: str) -> None:
        self.query_one("#clean-status", Static).update(msg)

    @work(thread=True)
    def _scan_worker(self) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, "Measuring temp, cache, build, and dependency folders...")
        rc = cleanup.scan_repo_cleanup(self.repo)
        self.app.call_from_thread(self._apply_scan, rc)

    def _apply_scan(self, rc: cleanup.RepoCleanup) -> None:
        self._busy = False
        self.items = rc.items
        valid = {i.rel_path for i in self.items if not i.is_self_exe}
        self.selected &= valid
        self._render_table()
        self._set_status(
            f"Found {len(self.items)} item(s) · Delete mode: {config_mod.get_delete_mode()}"
        )
        self.query_one("#clean-table", DataTable).focus()

    def _render_table(self) -> None:
        total_b = sum(i.size_bytes for i in self.items)
        safe_b = sum(i.size_bytes for i in self.items if i.category == "safe" and not i.tracked and not i.is_self_exe)
        sel_b = sum(i.size_bytes for i in self.items if i.rel_path in self.selected)
        self.query_one("#clean-summary", Static).update(
            f"Reclaimable: [bold #eab308]{cleanup.format_size(total_b)}[/]   ·   "
            f"Safe caches: [bold #22c55e]{cleanup.format_size(safe_b)}[/]   ·   "
            f"Selected: [bold #38bdf8]{cleanup.format_size(sel_b)}[/] ({len(self.selected)})"
        )
        max_b = max((i.size_bytes for i in self.items), default=1)
        total = len(self.items)
        total_pages = max(1, math.ceil(total / self.page_size))
        self.page = max(0, min(self.page, total_pages - 1))
        start = self.page * self.page_size
        end = min(total, start + self.page_size)
        self._page_items = self.items[start:end]

        table = self.query_one("#clean-table", DataTable)
        prev = table.cursor_row
        table.clear()
        for it in self._page_items:
            mark = Text("[x]", style="bold #22c55e") if it.rel_path in self.selected else Text("[ ]", style="dim")
            bstyle = "#22c55e" if it.category == "safe" else ("#eab308" if it.category == "build" else "#ef4444")
            bar = Text(cleanup.bar_text(it.size_bytes, max_b, width=14), style=bstyle)
            notes = []
            if it.is_self_exe:
                notes.append("ACTIVE EXE")
            if it.tracked:
                notes.append("TRACKED")
            table.add_row(
                mark,
                bar,
                cleanup.format_size(it.size_bytes),
                Text(it.label, style=bstyle),
                it.rel_path,
                ", ".join(notes) if notes else "—",
            )
        self.query_one(PaginationBar).update_page(self.page, total_pages, start, end, total)
        if self._page_items:
            table.move_cursor(row=min(max(prev, 0), len(self._page_items) - 1))

    def _current_item(self) -> cleanup.CleanupItem | None:
        idx = self.query_one("#clean-table", DataTable).cursor_row
        return self._page_items[idx] if 0 <= idx < len(self._page_items) else None

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if 0 <= event.cursor_row < len(self._page_items):
            it = self._page_items[event.cursor_row]
            hint = "BLOCKED (contains running exe)" if it.is_self_exe else "[Space] toggle selection"
            if it.tracked:
                hint = "WARNING: contains git-tracked file(s) · " + hint
            self.query_one("#clean-tooltip", TooltipBar).set_tip(
                f"{it.rel_path} · {cleanup.format_size(it.size_bytes)} ({it.file_count} files) · {hint}"
            )

    def action_toggle_item(self) -> None:
        it = self._current_item()
        if it is None:
            return
        if it.is_self_exe:
            self._set_status("Refused: cannot delete folder containing the running executable.")
            return
        if it.rel_path in self.selected:
            self.selected.remove(it.rel_path)
        else:
            self.selected.add(it.rel_path)
        self._render_table()

    def action_select_safe(self) -> None:
        self.selected = {
            i.rel_path for i in self.items if i.category == "safe" and not i.tracked and not i.is_self_exe
        }
        self._render_table()
        self._set_status(f"Selected {len(self.selected)} safe cache item(s).")

    def action_clear_sel(self) -> None:
        self.selected.clear()
        self._render_table()

    def action_delete_selected(self) -> None:
        if self._busy:
            return
        targets = [i for i in self.items if i.rel_path in self.selected]
        if not targets:
            self._set_status("Nothing selected. Press [Space] to toggle items or [A] for safe caches.")
            return
        total_b = sum(i.size_bytes for i in targets)
        tracked_warn = any(i.tracked for i in targets)
        preview = "\n".join(f"  • {i.rel_path} ({cleanup.format_size(i.size_bytes)})" for i in targets[:8])
        if len(targets) > 8:
            preview += f"\n  ... (+{len(targets) - 8} more)"
        body = f"Remove {len(targets)} item(s) freeing [bold]{cleanup.format_size(total_b)}[/]?\n\n{preview}"
        if tracked_warn:
            body += "\n\n[bold #ef4444]Warning: selection includes git-tracked files![/]"
        pref = config_mod.get_delete_mode()
        self.app.push_screen(
            ConfirmDeleteModal(body, pref_mode=pref),
            callback=lambda mode: self._run_delete(targets, mode),
        )

    def _run_delete(self, targets: list[cleanup.CleanupItem], mode: str | None) -> None:
        if not mode:
            self._set_status("Cleanup cancelled.")
            return
        self._delete_worker(targets, mode)

    @work(thread=True)
    def _delete_worker(self, targets: list[cleanup.CleanupItem], mode: str) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, f"Deleting {len(targets)} item(s) via {mode}...")
        res = cleanup.delete_items(self.repo, targets, mode="recycle" if mode == "recycle" else "permanent")
        rc = cleanup.scan_repo_cleanup(self.repo)
        self.app.call_from_thread(self._after_delete, res, rc)

    def _after_delete(self, res: cleanup.DeleteResult, rc: cleanup.RepoCleanup) -> None:
        self._busy = False
        self.selected.clear()
        self._apply_scan(rc)
        msg = f"Removed {len(res.deleted)} item(s), freed {cleanup.format_size(res.freed_bytes)}."
        if res.errors:
            msg += f" Errors: {'; '.join(res.errors[:2])}"
        self._set_status(msg)

    def action_prev_page(self) -> None:
        if self.page > 0:
            self.page -= 1
            self._render_table()

    def action_next_page(self) -> None:
        total_pages = max(1, math.ceil(len(self.items) / self.page_size))
        if self.page < total_pages - 1:
            self.page += 1
            self._render_table()

    def action_rescan(self) -> None:
        if not self._busy:
            self._scan_worker()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-toggle":
            self.action_toggle_item()
        elif bid == "btn-safe":
            self.action_select_safe()
        elif bid == "btn-clear":
            self.action_clear_sel()
        elif bid == "btn-delete":
            self.action_delete_selected()
        elif bid == "btn-rescan":
            self.action_rescan()
        elif bid == "page-prev":
            self.action_prev_page()
        elif bid == "page-next":
            self.action_next_page()
        elif bid == "btn-back":
            self.action_go_back()

    def action_go_back(self) -> None:
        self.dismiss(sum(i.size_bytes for i in self.items))


class WorkspaceCleanupScreen(Screen[dict[str, int]]):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("left", "prev_page", "Prev Page"),
        Binding("pageup", "prev_page", "Prev Page"),
        Binding("right", "next_page", "Next Page"),
        Binding("pagedown", "next_page", "Next Page"),
        Binding("r", "rescan", "Rescan"),
    ]

    def __init__(self, repos: list[Path], *, root: Path):
        super().__init__()
        self.repos = repos
        self.root = root
        self.results: list[cleanup.RepoCleanup] = []
        self.page = 0
        self.page_size = config_mod.get_page_size()
        self._page_rows: list[cleanup.RepoCleanup] = []
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-card"):
            yield Static(f"[bold #38bdf8]WORKSPACE SPACE AUDIT[/]   {self.root}")
            yield Static("Scanning all repositories...", id="ws-summary")
        table = DataTable(id="ws-table", classes="main-table", cursor_type="row", zebra_stripes=True)
        table.add_columns("VISUAL", "RECLAIMABLE", "SAFE CACHE", "ITEMS", "REPO")
        yield table
        yield PaginationBar(classes="pagination-bar")
        with Horizontal(classes="action-bar"):
            yield Button("Open Repo [Enter]", id="btn-open", variant="primary")
            yield Button("Rescan [R]", id="btn-rescan")
            yield Button("Back [Esc]", id="btn-back")
        yield Static("", id="ws-status", classes="status-line")
        yield TooltipBar(id="ws-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self.query_one("#ws-tooltip", TooltipBar).set_tip(
            "↑/↓ move · Enter open repo cleanup · ←/→ page · Esc back to dashboard"
        )
        self._scan_worker()

    @work(thread=True)
    def _scan_worker(self) -> None:
        self._busy = True
        results = cleanup.scan_workspace_cleanup(self.repos)
        self.app.call_from_thread(self._apply_results, results)

    def _apply_results(self, results: list[cleanup.RepoCleanup]) -> None:
        self._busy = False
        self.results = results
        self._render_table()
        self.query_one("#ws-table", DataTable).focus()

    def _render_table(self) -> None:
        total_b = sum(rc.total_bytes for rc in self.results)
        safe_b = sum(rc.safe_bytes for rc in self.results)
        self.query_one("#ws-summary", Static).update(
            f"Total reclaimable across {len(self.results)} repos: "
            f"[bold #eab308]{cleanup.format_size(total_b)}[/]   ·   "
            f"Safe caches: [bold #22c55e]{cleanup.format_size(safe_b)}[/]"
        )
        max_b = max((rc.total_bytes for rc in self.results), default=1)
        total = len(self.results)
        total_pages = max(1, math.ceil(total / self.page_size))
        self.page = max(0, min(self.page, total_pages - 1))
        start = self.page * self.page_size
        end = min(total, start + self.page_size)
        self._page_rows = self.results[start:end]

        table = self.query_one("#ws-table", DataTable)
        table.clear()
        for rc in self._page_rows:
            color = "#ef4444" if rc.total_bytes > 200 * 1024 * 1024 else ("#eab308" if rc.total_bytes > 0 else "#64748b")
            bar = Text(cleanup.bar_text(rc.total_bytes, max_b, width=16), style=color)
            rel = str(rc.repo.relative_to(self.root)) if rc.repo.is_relative_to(self.root) else str(rc.repo)
            table.add_row(
                bar,
                cleanup.format_size(rc.total_bytes),
                cleanup.format_size(rc.safe_bytes),
                str(len(rc.items)),
                rel,
            )
        self.query_one(PaginationBar).update_page(self.page, total_pages, start, end, total)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self._open_current()

    def _open_current(self) -> None:
        idx = self.query_one("#ws-table", DataTable).cursor_row
        if 0 <= idx < len(self._page_rows):
            rc = self._page_rows[idx]
            self.app.push_screen(RepoCleanupScreen(rc.repo), callback=lambda _b: self._scan_worker())

    def action_prev_page(self) -> None:
        if self.page > 0:
            self.page -= 1
            self._render_table()

    def action_next_page(self) -> None:
        total_pages = max(1, math.ceil(len(self.results) / self.page_size))
        if self.page < total_pages - 1:
            self.page += 1
            self._render_table()

    def action_rescan(self) -> None:
        if not self._busy:
            self._scan_worker()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-open":
            self._open_current()
        elif bid == "btn-rescan":
            self.action_rescan()
        elif bid == "page-prev":
            self.action_prev_page()
        elif bid == "page-next":
            self.action_next_page()
        elif bid == "btn-back":
            self.action_go_back()

    def action_go_back(self) -> None:
        self.dismiss({str(rc.repo): rc.total_bytes for rc in self.results})
