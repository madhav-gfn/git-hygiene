"""Level 2 — Focused Repo Overview Screen (progressive disclosure menu)."""
from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Label, ListItem, ListView, Static

from ... import remote_check, scan as scan_mod
from ...model import RepoReport, Severity
from ..widgets import TooltipBar

_MENU_ITEMS = [
    ("git", "1. Git Changes", "Stage files · Commit · Generate AI message · Preview redacted diff",
     "Open staged/unstaged file picker, draft commit messages, and commit safely."),
    ("remote", "2. Remote & Upstream", "Check upstream & remote main · Fetch live · Push safely",
     "Compare against tracking upstream and origin/main; fetch on demand or push."),
    ("cleanup", "3. Space & Cleanup", "Visual disk usage of caches, build outputs, and deps · Remove",
     "Inspect temporary/deletable files visually and remove with Recycle Bin or permanent delete."),
    ("safety", "4. AI Safety Check", "Nemotron 3.5 Decision commit & push verdicts · Re-run",
     "View calibrated risk scores, confidence bars, redactions, or API diagnostics."),
    ("back", "← Back to Dashboard [Esc]", "Return to the repository list",
     "Return to the paginated dashboard (Escape works everywhere)."),
]


class RepoScreen(Screen[dict]):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("1", "open_git", "Git Changes"),
        Binding("2", "open_remote", "Remote"),
        Binding("3", "open_cleanup", "Cleanup"),
        Binding("4", "open_safety", "Safety"),
    ]

    def __init__(self, report: RepoReport, *, remote_status: remote_check.RemoteStatus | None = None):
        super().__init__()
        self.report = report
        self.repo = Path(report.path)
        self.remote_status = remote_status
        self.mutated = False
        self.space_bytes: int | None = None

    def compose(self) -> ComposeResult:
        yield Static("", id="repo-card", classes="section-card")
        items: list[ListItem] = []
        for key, title, desc, tip in _MENU_ITEMS:
            item = ListItem(Label(f"[bold]{title}[/]   [dim]{desc}[/]"), id=f"menu-{key}")
            item.tooltip = tip
            items.append(item)
        yield ListView(*items, id="repo-menu", classes="menu-list")
        yield TooltipBar(id="repo-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self._render_card()
        self.query_one("#repo-menu", ListView).focus()
        self.query_one("#repo-tooltip", TooltipBar).set_tip(_MENU_ITEMS[0][3])

    def _render_card(self) -> None:
        r = self.report
        sev_style = {
            Severity.CRITICAL: "bold white on #ef4444",
            Severity.WARN: "bold black on #eab308",
            Severity.INFO: "bold black on #38bdf8",
            Severity.CLEAN: "bold #22c55e",
        }[r.final_severity]
        lines = [
            f"[bold #38bdf8]{r.path}[/]   →   [bold]{r.branch or 'no branch'}[/]   [{sev_style}] {r.final_severity.value.upper()} [/]",
            f"[dim]Worktree:[/] {r.staged} staged · {r.unstaged} unstaged · {r.untracked} untracked"
            f"   [dim]Sync:[/] +{r.ahead}/-{r.behind} ({r.state.value})",
        ]
        if self.remote_status is not None:
            lines.append(f"[dim]Remote:[/] {self.remote_status.summary}")
        if r.secret_files:
            lines.append(f"[bold #ef4444]Secrets detected:[/] {', '.join(r.secret_files)}")
        if r.issues:
            lines.append(f"[dim]Findings:[/] {', '.join(r.issues)}")
        self.query_one("#repo-card", Static).update("\n".join(lines))

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if event.item is None:
            return
        idx = self.query_one("#repo-menu", ListView).index
        if idx is not None and 0 <= idx < len(_MENU_ITEMS):
            self.query_one("#repo-tooltip", TooltipBar).set_tip(_MENU_ITEMS[idx][3])

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        item_id = event.item.id or ""
        if item_id == "menu-git":
            self.action_open_git()
        elif item_id == "menu-remote":
            self.action_open_remote()
        elif item_id == "menu-cleanup":
            self.action_open_cleanup()
        elif item_id == "menu-safety":
            self.action_open_safety()
        else:
            self.action_go_back()

    def _refresh_report(self) -> None:
        self.report = scan_mod.scan_one(self.repo)
        self.mutated = True
        self._render_card()

    def action_open_git(self) -> None:
        from .git_changes import GitChangesScreen

        self.app.push_screen(GitChangesScreen(self.report), callback=self._on_child_done)

    def action_open_remote(self) -> None:
        from .remote import RemoteScreen

        self.app.push_screen(
            RemoteScreen(self.report, initial_status=self.remote_status),
            callback=self._on_remote_done,
        )

    def action_open_cleanup(self) -> None:
        from .cleanup import RepoCleanupScreen

        self.app.push_screen(RepoCleanupScreen(self.repo), callback=self._on_cleanup_done)

    def action_open_safety(self) -> None:
        from .safety import SafetyScreen

        self.app.push_screen(SafetyScreen(self.report), callback=self._on_safety_done)

    def _on_child_done(self, changed: bool | None) -> None:
        if changed:
            self._refresh_report()

    def _on_remote_done(self, result: dict | None) -> None:
        if result:
            if result.get("remote_status") is not None:
                self.remote_status = result["remote_status"]
            if result.get("mutated"):
                self.report = scan_mod.scan_one(self.repo)
                self.mutated = True
            self._render_card()

    def _on_cleanup_done(self, total_bytes: int | None) -> None:
        if total_bytes is not None:
            self.space_bytes = total_bytes

    def _on_safety_done(self, updated_report: RepoReport | None) -> None:
        if updated_report is not None:
            self.report = updated_report
            self._render_card()

    def action_go_back(self) -> None:
        self.dismiss({
            "mutated": self.mutated,
            "remote_status": self.remote_status,
            "repo_path": str(self.repo),
            "space_bytes": self.space_bytes,
        })
