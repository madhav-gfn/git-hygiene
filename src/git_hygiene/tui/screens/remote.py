"""Level 3b — Remote & Upstream Change Inspection + Guarded Push."""
from __future__ import annotations

from pathlib import Path

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Static

from ... import context as context_mod, gitx, remote_check, scan as scan_mod
from ...decision import assess, is_blocked
from ...decision.cache import DiskCache
from ...model import RepoReport
from ...mutate import guards, push as mp
from ..widgets import ConfirmModal, InputModal, TooltipBar


def _format_branch_card(title: str, diff: remote_check.BranchDiff | None, empty_msg: str) -> str:
    if diff is None:
        return f"[bold]{title}[/]\n[dim]{empty_msg}[/]"
    style = "#22c55e"
    if diff.ahead and diff.behind:
        style = "#ef4444"
    elif diff.behind:
        style = "#eab308"
    elif diff.ahead:
        style = "#38bdf8"
    lines = [
        f"[bold]{title}[/]  ({diff.ref})",
        f"[{style}]{diff.status_label}[/]" + ("  [dim](same as upstream)[/]" if diff.same_as_upstream else ""),
    ]
    if diff.incoming:
        lines.append("\n[bold #eab308]Incoming (remote has):[/]")
        lines.extend(f"  ↓ {ln}" for ln in diff.incoming[:6])
    if diff.outgoing:
        lines.append("\n[bold #38bdf8]Outgoing (local has):[/]")
        lines.extend(f"  ↑ {ln}" for ln in diff.outgoing[:6])
    return "\n".join(lines)


class RemoteScreen(Screen[dict]):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("f", "fetch_now", "Fetch"),
        Binding("p", "push_branch", "Push"),
    ]

    def __init__(self, report: RepoReport, *, initial_status: remote_check.RemoteStatus | None = None):
        super().__init__()
        self.report = report
        self.repo = Path(report.path)
        self.remote_status = initial_status
        self.mutated = False
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-card"):
            yield Static(f"[bold #38bdf8]REMOTE & UPSTREAM[/]   {self.repo}   →   [bold]{self.report.branch or 'no branch'}[/]")
            yield Static("", id="remote-summary")
        with Horizontal(classes="split-row"):
            yield Static("", id="card-upstream", classes="split-col")
            yield Static("", id="card-default", classes="split-col")
        with Horizontal(classes="action-bar"):
            b_fetch = Button("Fetch Remotes [F]", id="btn-fetch", variant="primary")
            b_fetch.tooltip = "Run non-interactive `git fetch --prune` (never modifies working tree)"
            yield b_fetch
            b_push = Button("Push Branch [P]", id="btn-push", variant="success")
            b_push.tooltip = "Run Nemotron push gate and push safely (never force-pushes)"
            yield b_push
            yield Button("Back [Esc]", id="btn-back")
        yield Static("", id="remote-status", classes="status-line")
        yield TooltipBar(id="remote-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self.query_one("#remote-tooltip", TooltipBar).set_tip(
            "[F] Fetch live from remotes · [P] Push branch safely · [Esc] Back to repo overview"
        )
        if self.remote_status is None:
            self._inspect_worker(fetch=False)
        else:
            self._render_status(self.remote_status)

    def _set_status(self, msg: str) -> None:
        self.query_one("#remote-status", Static).update(msg)

    @work(thread=True)
    def _inspect_worker(self, *, fetch: bool) -> None:
        self._busy = True
        self.app.call_from_thread(
            self._set_status, "Fetching from remotes..." if fetch else "Comparing with local remote refs..."
        )
        rs = remote_check.inspect_remotes(self.repo, fetch=fetch, timeout=20.0)
        self.app.call_from_thread(self._apply_remote, rs)

    def _apply_remote(self, rs: remote_check.RemoteStatus) -> None:
        self._busy = False
        self.remote_status = rs
        self._render_status(rs)
        if rs.fetch_ok is True:
            self._set_status("Fetch complete (remote refs updated).")
        elif rs.fetch_ok is False:
            self._set_status(f"Fetch failed: {rs.fetch_error}")
        else:
            self._set_status("Showing cached remote refs. Press [F] to fetch live.")

    def _render_status(self, rs: remote_check.RemoteStatus) -> None:
        self.query_one("#remote-summary", Static).update(f"Status: [bold]{rs.summary}[/]")
        self.query_one("#card-upstream", Static).update(
            _format_branch_card("Tracking Upstream", rs.upstream, "No upstream tracking branch configured.")
        )
        self.query_one("#card-default", Static).update(
            _format_branch_card("Remote Default Branch", rs.default_remote, "No remote main/master ref found.")
        )

    def action_fetch_now(self) -> None:
        if not self._busy:
            self._inspect_worker(fetch=True)

    def action_push_branch(self) -> None:
        if self._busy:
            return
        self.report = scan_mod.scan_one(self.repo)
        if not self.report.branch or self.report.branch == "(detached)":
            self._set_status("Cannot push from detached HEAD.")
            return
        try:
            cmd, warnings = mp.plan_push(self.repo, self.report, self.report.branch)
            self._start_push_gate(cmd, warnings, self.report.branch)
        except guards.GuardError as exc:
            if "protected" in str(exc).lower():
                self.app.push_screen(
                    InputModal(
                        "Protected Branch",
                        f"{exc}\nEnter a new branch name to push safely (or Esc to cancel):",
                        placeholder="feat/my-change",
                    ),
                    callback=self._push_new_branch,
                )
            else:
                self._set_status(f"Refused: {exc}")

    def _push_new_branch(self, new_br: str | None) -> None:
        if not new_br:
            self._set_status("Push cancelled.")
            return
        try:
            cmd, warnings = mp.plan_push(self.repo, self.report, self.report.branch, new_branch=new_br)
            self._start_push_gate(cmd, warnings, new_br)
        except (guards.GuardError, gitx.GitError) as exc:
            self._set_status(f"Refused: {exc}")

    @work(thread=True)
    def _start_push_gate(self, cmd: list[str], warnings: list[str], dst: str) -> None:
        from ...cli import _resolve_decision

        self._busy = True
        self.app.call_from_thread(self._set_status, "Running Nemotron push safety check...")
        _, dec_prov, _ = _resolve_decision(None, "openrouter", None, 15.0)
        if dec_prov is not None:
            ctx = context_mod.build_context(self.repo, self.report, mode="push")
            assess(self.report, dec_prov, mode="push", context=ctx, threshold=0.85, cache=DiskCache("decision"))
        self.app.call_from_thread(self._confirm_push, cmd, warnings, dst)

    def _confirm_push(self, cmd: list[str], warnings: list[str], dst: str) -> None:
        self._busy = False
        d = self.report.push_decision
        if is_blocked(d, 0.85):
            self.app.push_screen(
                InputModal(
                    "Nemotron BLOCKED Push",
                    "Enter an override reason to push, or press Esc to abort:",
                    placeholder="Reason for overriding block",
                ),
                callback=lambda reason: self._override_and_confirm_push(reason, cmd, warnings, dst),
            )
            return
        warn_text = ("\n" + "\n".join(f"[yellow]Warning: {w}[/]" for w in warnings)) if warnings else ""
        if d is not None and d.choice == "caution":
            warn_text += "\n[yellow]Warning: Nemotron flagged this push as caution.[/]"
        self.app.push_screen(
            ConfirmModal(
                "Confirm Push",
                f"Push [bold]{self.report.branch} → {dst}[/]\nCommand: {' '.join(cmd)}{warn_text}",
                confirm_label="Push Now",
                variant="success",
            ),
            callback=lambda ok: self._execute_push(ok, cmd),
        )

    def _override_and_confirm_push(self, reason: str | None, cmd: list[str], warnings: list[str], dst: str) -> None:
        if not reason:
            self._set_status("Push aborted.")
            return
        mp.log_override(self.repo, reason, action="push")
        self.app.push_screen(
            ConfirmModal("Confirm Override Push", f"Command: {' '.join(cmd)}", confirm_label="Push Now", variant="error"),
            callback=lambda ok: self._execute_push(ok, cmd),
        )

    def _execute_push(self, ok: bool | None, cmd: list[str]) -> None:
        if not ok:
            self._set_status("Push cancelled.")
            return
        self._push_worker(cmd)

    @work(thread=True)
    def _push_worker(self, cmd: list[str]) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, "Pushing to remote...")
        try:
            out = mp.execute(self.repo, cmd)
            rs = remote_check.inspect_remotes(self.repo, fetch=False)
            self.app.call_from_thread(self._after_push, True, out, rs)
        except (guards.GuardError, gitx.GitError) as exc:
            self.app.call_from_thread(self._after_push, False, str(exc), None)

    def _after_push(self, ok: bool, msg: str, rs: remote_check.RemoteStatus | None) -> None:
        self._busy = False
        if ok:
            self.mutated = True
            self.report = scan_mod.scan_one(self.repo)
            if rs is not None:
                self.remote_status = rs
                self._render_status(rs)
            self._set_status(f"Pushed! {msg.splitlines()[0] if msg else ''}")
        else:
            self._set_status(f"Push failed: {msg}")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-fetch":
            self.action_fetch_now()
        elif bid == "btn-push":
            self.action_push_branch()
        elif bid == "btn-back":
            self.action_go_back()

    def action_go_back(self) -> None:
        self.dismiss({"remote_status": self.remote_status, "mutated": self.mutated})
