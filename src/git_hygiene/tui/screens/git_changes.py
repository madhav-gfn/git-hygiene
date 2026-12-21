"""Level 3a — Git Changes Screen (stage/unstage, AI commit message, Nemotron commit gate)."""
from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, DataTable, Static

from ... import context as context_mod, gitx, scan as scan_mod
from ...decision import assess, is_blocked
from ...decision.cache import DiskCache
from ...llm import commit_msg
from ...llm.providers import resolve_ai_provider
from ...model import RepoReport
from ...mutate import commit as mc, guards, push as mp
from ..widgets import ConfirmModal, InputModal, TextPreviewModal, TooltipBar


class GitChangesScreen(Screen[bool]):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("space", "toggle_stage", "Stage/Unstage"),
        Binding("g", "generate_msg", "Generate Msg"),
        Binding("c", "commit_staged", "Commit"),
        Binding("p", "preview_context", "Preview Diff"),
        Binding("r", "refresh_files", "Refresh"),
    ]

    def __init__(self, report: RepoReport):
        super().__init__()
        self.report = report
        self.repo = Path(report.path)
        self.entries: list[tuple[str, str, bool]] = []  # (kind, rel_path, is_staged)
        self.draft_msg: str = ""
        self.draft_source: str = ""
        self.changed = False
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-card"):
            yield Static(f"[bold #38bdf8]GIT CHANGES[/]   {self.repo}   →   [bold]{self.report.branch or 'no branch'}[/]")
            yield Static("[dim]Space stages/unstages the highlighted file (secrets blocked). Generate message or commit anytime.[/]")
        table = DataTable(id="changes-table", classes="main-table", cursor_type="row", zebra_stripes=True)
        table.add_columns("STATE", "TYPE", "PATH")
        yield table
        yield Static("[dim]No commit message drafted yet. Press [G] to draft from staged diff + README.[/]", id="msg-preview", classes="msg-box")
        with Horizontal(classes="action-bar"):
            b_stg = Button("Stage/Unstage [Space]", id="btn-stage")
            b_stg.tooltip = "Toggle staging for the highlighted file (never stages secret files)"
            yield b_stg
            b_gen = Button("Generate Msg [G]", id="btn-gen", variant="primary")
            b_gen.tooltip = "Draft or regenerate a conventional commit message via LLM"
            yield b_gen
            b_com = Button("Commit [C]", id="btn-commit", variant="success")
            b_com.tooltip = "Run Nemotron commit gate and commit staged files"
            yield b_com
            b_pre = Button("Preview Diff [P]", id="btn-preview")
            b_pre.tooltip = "Inspect exact redacted diff & README sent to models"
            yield b_pre
            b_ref = Button("Refresh [R]", id="btn-refresh")
            b_ref.tooltip = "Reload working tree status"
            yield b_ref
            yield Button("Back [Esc]", id="btn-back")
        yield Static("", id="git-status", classes="status-line")
        yield TooltipBar(id="git-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self._reload_entries()
        self.query_one("#changes-table", DataTable).focus()
        self.query_one("#git-tooltip", TooltipBar).set_tip(
            "↑/↓ move · Space stage/unstage file · G draft AI message · C commit · P preview redacted diff · Esc back"
        )

    def _set_status(self, msg: str) -> None:
        self.query_one("#git-status", Static).update(msg)

    def _reload_entries(self) -> None:
        code, out = gitx.run_git(self.repo, "status", "--porcelain=v1", "-uall", check=False, strip=False)
        rows: list[tuple[str, str, bool]] = []
        if code == 0 and out:
            for line in out.splitlines():
                if len(line) < 4:
                    continue
                xy, path_part = line[:2], line[3:]
                if " -> " in path_part:
                    path_part = path_part.split(" -> ", 1)[1]
                path_part = path_part.strip('"')
                is_sec = scan_mod.is_secret(path_part, scan_mod.DEFAULT_SECRET_GLOBS)
                if xy == "??":
                    rows.append(("secret" if is_sec else "untracked", path_part, False))
                else:
                    if xy[0] != " ":
                        rows.append(("secret" if is_sec else "staged", path_part, True))
                    if xy[1] != " ":
                        kind = "deleted" if xy[1] == "D" else "modified"
                        rows.append(("secret" if is_sec else kind, path_part, False))
        self.entries = rows
        table = self.query_one("#changes-table", DataTable)
        prev = table.cursor_row
        table.clear()
        for kind, path, is_staged in self.entries:
            state = Text("● STAGED", style="bold #22c55e") if is_staged else Text("○ UNSTAGED", style="dim")
            kstyle = "bold #ef4444" if kind == "secret" else ("#38bdf8" if kind == "untracked" else "#eab308")
            table.add_row(state, Text(kind, style=kstyle), path)
        if self.entries:
            table.move_cursor(row=min(max(prev, 0), len(self.entries) - 1))
            self._update_tip(table.cursor_row)
        else:
            self._set_status("Working tree is clean.")

    def _update_tip(self, idx: int) -> None:
        if 0 <= idx < len(self.entries):
            kind, path, is_staged = self.entries[idx]
            if kind == "secret":
                self.query_one("#git-tooltip", TooltipBar).set_tip(
                    f"SECRET FILE ({path}) — blocked from staging and excluded from AI uploads."
                )
            elif is_staged:
                self.query_one("#git-tooltip", TooltipBar).set_tip(
                    f"[Space] Unstage {path} · [G] Draft message · [C] Commit staged · [Esc] Back"
                )
            else:
                self.query_one("#git-tooltip", TooltipBar).set_tip(
                    f"[Space] Stage {path} · [P] Preview diff · [Esc] Back"
                )

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._update_tip(event.cursor_row)

    def action_toggle_stage(self) -> None:
        if self._busy or not self.entries:
            return
        idx = self.query_one("#changes-table", DataTable).cursor_row
        if not (0 <= idx < len(self.entries)):
            return
        kind, path, is_staged = self.entries[idx]
        try:
            if is_staged:
                gitx.run_git(self.repo, "restore", "--staged", "--", path)
                self._set_status(f"Unstaged: {path}")
            else:
                guards.check_stage_paths([path])
                gitx.run_git(self.repo, "add", "--", path)
                self._set_status(f"Staged: {path}")
            self.changed = True
            self.report = scan_mod.scan_one(self.repo)
            self._reload_entries()
        except (guards.GuardError, gitx.GitError) as exc:
            self._set_status(f"Refused: {exc}")

    def action_refresh_files(self) -> None:
        self.report = scan_mod.scan_one(self.repo)
        self._reload_entries()

    def action_generate_msg(self) -> None:
        if self._busy:
            return
        if not guards.staged_files(self.repo):
            self._set_status("Stage at least one file first (press Space).")
            return
        self._gen_worker()

    @work(thread=True)
    def _gen_worker(self) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, "Drafting commit message from staged diff & README...")
        ctx = context_mod.build_context(self.repo, self.report, mode="commit")
        ai_prov = resolve_ai_provider(None, None)
        msg, src = commit_msg.suggest_with_source(self.repo, ai_prov, context=ctx)
        self.app.call_from_thread(self._apply_draft, msg, src)

    def _apply_draft(self, msg: str, src: str) -> None:
        self._busy = False
        self.draft_msg = msg
        self.draft_source = src
        self.query_one("#msg-preview", Static).update(
            f"[bold #22c55e]Proposed Commit Message[/] [dim](source: {src})[/]\n[bold]{msg}[/]"
        )
        self._set_status("Ready to commit ([C]). Press [G] to regenerate.")

    def action_preview_context(self) -> None:
        if self._busy:
            return
        self._preview_worker()

    @work(thread=True)
    def _preview_worker(self) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, "Building redacted context preview...")
        mode = "commit" if guards.staged_files(self.repo) else "scan"
        ctx = context_mod.build_context(self.repo, self.report, mode=mode)
        text = (
            f"Mode: {ctx.mode}  |  Files: {len(ctx.files)}  |  "
            f"Redacted files: {len(ctx.redacted_files)}  |  Inline redactions: {ctx.inline_redactions}\n"
            f"Diff summary: {ctx.diff_summary_source or 'none'}  |  README summary: {ctx.readme_summary_source or 'none'}\n\n"
            f"=== README ===\n{ctx.readme or '(none)'}\n\n"
            f"=== DIFF ===\n{ctx.diff or '(empty)'}"
        )
        self.app.call_from_thread(self._show_preview, text)

    def _show_preview(self, text: str) -> None:
        self._busy = False
        self._set_status("")
        self.app.push_screen(TextPreviewModal("REDACTED CONTEXT SENT TO MODELS", text))

    def action_commit_staged(self) -> None:
        if self._busy:
            return
        try:
            mc.validate_commit_preconditions(self.repo, include=None, staged_only=True)
        except (guards.GuardError, gitx.GitError) as exc:
            self._set_status(f"Refused: {exc}")
            return
        self._commit_gate_worker()

    @work(thread=True)
    def _commit_gate_worker(self) -> None:
        from ...cli import _resolve_decision

        self._busy = True
        self.app.call_from_thread(self._set_status, "Running Nemotron commit safety check...")
        ctx = context_mod.build_context(self.repo, self.report, mode="commit")
        _, dec_prov, _ = _resolve_decision(None, "openrouter", None, 15.0)
        if dec_prov is not None:
            assess(self.report, dec_prov, mode="commit", context=ctx, threshold=0.85, cache=DiskCache("decision"))
        msg = self.draft_msg
        src = self.draft_source
        if not msg:
            ai_prov = resolve_ai_provider(None, None)
            msg, src = commit_msg.suggest_with_source(self.repo, ai_prov, context=ctx)
        self.app.call_from_thread(self._after_commit_gate, msg, src)

    def _after_commit_gate(self, msg: str, src: str) -> None:
        self._busy = False
        self._apply_draft(msg, src)
        d = self.report.commit_decision
        if is_blocked(d, 0.85):
            self.app.push_screen(
                InputModal(
                    "Nemotron BLOCKED Commit",
                    "Enter an override reason to proceed, or press Esc to abort:",
                    placeholder="Reason for overriding block",
                ),
                callback=lambda reason: self._maybe_override_commit(reason, msg),
            )
            return
        note = ""
        if d is not None and d.choice == "caution":
            note = "\n[yellow]Warning: Nemotron flagged this commit as caution.[/]"
        elif self.report.decision_error:
            note = f"\n[dim]Decision note: {self.report.decision_error}[/]"
        self.app.push_screen(
            InputModal("Confirm Commit Message", f"Edit or press Enter to commit:{note}", value=msg),
            callback=self._execute_commit,
        )

    def _maybe_override_commit(self, reason: str | None, msg: str) -> None:
        if not reason:
            self._set_status("Commit aborted.")
            return
        mp.log_override(self.repo, reason, action="commit")
        self.app.push_screen(
            InputModal("Confirm Override Commit", "Edit or press Enter to commit:", value=msg),
            callback=self._execute_commit,
        )

    def _execute_commit(self, final_msg: str | None) -> None:
        if not final_msg:
            self._set_status("Commit cancelled.")
            return
        try:
            cmds = mc.plan_commit(self.repo, include=None, staged_only=True, message=final_msg)
            sha = mc.execute(self.repo, cmds)
            self.changed = True
            self.draft_msg = ""
            self.draft_source = ""
            self.query_one("#msg-preview", Static).update(f"[green]Committed {sha}:[/] {final_msg}")
            self.report = scan_mod.scan_one(self.repo)
            self._reload_entries()
            self._set_status(f"Committed HEAD {sha}")
        except (guards.GuardError, gitx.GitError) as exc:
            self._set_status(f"Refused: {exc}")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-stage":
            self.action_toggle_stage()
        elif bid == "btn-gen":
            self.action_generate_msg()
        elif bid == "btn-commit":
            self.action_commit_staged()
        elif bid == "btn-preview":
            self.action_preview_context()
        elif bid == "btn-refresh":
            self.action_refresh_files()
        elif bid == "btn-back":
            self.action_go_back()

    def action_go_back(self) -> None:
        self.dismiss(self.changed)
