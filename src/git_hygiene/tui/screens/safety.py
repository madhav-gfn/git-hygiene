"""Level 3d — Nemotron 3.5 Decision Safety Check Screen."""
from __future__ import annotations

from pathlib import Path

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Static

from ... import context as context_mod
from ...decision import assess, is_blocked
from ...decision.cache import DiskCache
from ...model import DecisionResult, RepoReport
from ..widgets import TextPreviewModal, TooltipBar


def _format_verdict(title: str, d: DecisionResult | None, threshold: float = 0.85) -> str:
    if d is None:
        return f"[bold]{title}[/]\n[dim]— not evaluated yet[/]"
    if is_blocked(d, threshold):
        conf = d.bool_confidence if (d.bool_ is False and d.choice != "block" and d.bool_confidence is not None) else d.confidence
        style, head = "#ef4444", "✖ BLOCK"
    elif d.choice == "caution":
        conf, style, head = d.confidence, "#eab308", "▲ CAUTION"
    else:
        conf, style, head = d.confidence, "#22c55e", "✓ SAFE"
    filled = int(round(max(0.0, min(1.0, conf)) * 12))
    bar = "█" * filled + "░" * (12 - filled)
    lines = [
        f"[bold]{title}[/]",
        f"[bold {style}]{head}[/]  [{style}]{bar} {int(round(conf * 100))}%[/]",
    ]
    if d.bool_ is not None:
        bconf = d.bool_confidence if d.bool_confidence is not None else d.confidence
        blab = "yes" if d.bool_ else "no"
        bcol = "#22c55e" if d.bool_ else "#ef4444"
        lines.append(f"[dim]safe-to-{title.lower()}:[/] [{bcol}]{blab} ({int(round(bconf * 100))}%)[/]")
    if d.model:
        lines.append(f"[dim]model: {d.model}[/]")
    return "\n".join(lines)


class SafetyScreen(Screen[RepoReport]):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("r", "run_check", "Re-run AI"),
        Binding("p", "preview_context", "Preview Context"),
    ]

    def __init__(self, report: RepoReport):
        super().__init__()
        self.report = report
        self.repo = Path(report.path)
        self.ctx: context_mod.RepoContext | None = None
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-card-ai"):
            yield Static(f"[bold #a855f7]NEMOTRON 3.5 DECISION SAFETY CHECK[/]   {self.repo}")
            yield Static("", id="safety-meta")
        with Horizontal(classes="split-row"):
            yield Static("", id="verdict-commit", classes="split-col")
            yield Static("", id="verdict-push", classes="split-col")
        with Horizontal(classes="action-bar"):
            b_run = Button("Re-run AI [R]", id="btn-run", variant="primary")
            b_run.tooltip = "Re-evaluate diff & README with Nemotron 3.5 Decision"
            yield b_run
            b_pre = Button("Preview Context [P]", id="btn-preview")
            b_pre.tooltip = "Inspect exact redacted diff & README sent to OpenRouter"
            yield b_pre
            yield Button("Back [Esc]", id="btn-back")
        yield Static("", id="safety-status", classes="status-line")
        yield TooltipBar(id="safety-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self._render_verdicts()
        self.query_one("#safety-tooltip", TooltipBar).set_tip(
            "[R] Run Nemotron 3.5 Decision · [P] Preview redacted context · [Esc] Back"
        )
        if self.report.commit_decision is None and self.report.push_decision is None:
            self.action_run_check()

    def _set_status(self, msg: str) -> None:
        self.query_one("#safety-status", Static).update(msg)

    def _render_verdicts(self) -> None:
        self.query_one("#verdict-commit", Static).update(_format_verdict("COMMIT", self.report.commit_decision))
        self.query_one("#verdict-push", Static).update(_format_verdict("PUSH", self.report.push_decision))
        chips = []
        if self.ctx is not None:
            chips.append(f"diff summary: {self.ctx.diff_summary_source or 'none'}")
            chips.append(f"readme summary: {self.ctx.readme_summary_source or 'none'}")
            chips.append(f"redacted files: {len(self.ctx.redacted_files)}")
            chips.append(f"inline redacted: {self.ctx.inline_redactions}")
        self.query_one("#safety-meta", Static).update("  |  ".join(chips) if chips else "[dim]Severity floor cannot be lowered by AI.[/]")
        if self.report.decision_error and self.report.commit_decision is None and self.report.push_decision is None:
            self._set_status(f"Decision unavailable: {self.report.decision_error}")

    def action_run_check(self) -> None:
        from ...cli import _resolve_decision

        if self._busy:
            return
        _, prov, note = _resolve_decision(True, "openrouter", None, 15.0)
        if prov is None:
            self._set_status(note or "OpenRouter API key not configured. Press [S] Setup on Dashboard.")
            return
        self._ai_worker(prov)

    @work(thread=True)
    def _ai_worker(self, prov) -> None:
        self._busy = True
        self.app.call_from_thread(self._set_status, "Analyzing redacted diff & README with Nemotron...")
        ctx = context_mod.build_context(self.repo, self.report, mode="scan")
        assess(self.report, prov, mode="scan", context=ctx, threshold=0.85, cache=DiskCache("decision"))
        self.app.call_from_thread(self._apply_ai, ctx)

    def _apply_ai(self, ctx: context_mod.RepoContext) -> None:
        self._busy = False
        self.ctx = ctx
        self._render_verdicts()
        if self.report.commit_decision or self.report.push_decision:
            self._set_status("Nemotron evaluation complete.")

    def action_preview_context(self) -> None:
        if self._busy:
            return
        self._preview_worker()

    @work(thread=True)
    def _preview_worker(self) -> None:
        ctx = self.ctx or context_mod.build_context(self.repo, self.report, mode="scan")
        text = (
            f"Mode: {ctx.mode}  |  Files: {len(ctx.files)}  |  "
            f"Redacted files: {len(ctx.redacted_files)}  |  Inline redactions: {ctx.inline_redactions}\n\n"
            f"=== README ===\n{ctx.readme or '(none)'}\n\n"
            f"=== DIFF ===\n{ctx.diff or '(empty)'}"
        )
        self.app.call_from_thread(self._open_preview, ctx, text)

    def _open_preview(self, ctx: context_mod.RepoContext, text: str) -> None:
        self.ctx = ctx
        self.app.push_screen(TextPreviewModal("REDACTED CONTEXT SENT TO MODELS", text))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-run":
            self.action_run_check()
        elif bid == "btn-preview":
            self.action_preview_context()
        elif bid == "btn-back":
            self.action_go_back()

    def action_go_back(self) -> None:
        self.dismiss(self.report)
