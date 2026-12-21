"""Reusable Textual widgets and modals for git-hygiene."""
from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from ..model import RepoReport, Severity


class TooltipBar(Static):
    """Single-line live tooltip bar docked at the bottom of every screen."""

    DEFAULT_CSS = ""

    def set_tip(self, text: str) -> None:
        self.update(text)


class KpiStrip(Horizontal):
    """Compact metric cards shown on the Dashboard."""

    def compose(self) -> ComposeResult:
        for key in ("repos", "clean", "warn", "crit", "unpushed", "secrets"):
            yield Static("0", id=f"kpi-{key}", classes="kpi-card")

    def update_reports(self, reports: list[RepoReport]) -> None:
        total = len(reports)
        clean = sum(1 for r in reports if r.final_severity == Severity.CLEAN)
        warn = sum(1 for r in reports if r.final_severity == Severity.WARN)
        crit = sum(1 for r in reports if r.final_severity == Severity.CRITICAL)
        unpushed = sum(1 for r in reports if r.ahead > 0)
        secrets = sum(len(r.secret_files) for r in reports)
        self.query_one("#kpi-repos", Static).update(f"[bold]{total}[/]\n[dim]REPOS[/]")
        self.query_one("#kpi-clean", Static).update(f"[bold #22c55e]{clean}[/]\n[dim]CLEAN[/]")
        self.query_one("#kpi-warn", Static).update(
            f"[bold {'#eab308' if warn else '#64748b'}]{warn}[/]\n[dim]WARN[/]"
        )
        self.query_one("#kpi-crit", Static).update(
            f"[bold {'#ef4444' if crit else '#64748b'}]{crit}[/]\n[dim]CRIT[/]"
        )
        self.query_one("#kpi-unpushed", Static).update(
            f"[bold {'#38bdf8' if unpushed else '#64748b'}]{unpushed}[/]\n[dim]UNPUSHED[/]"
        )
        self.query_one("#kpi-secrets", Static).update(
            f"[bold {'#ef4444' if secrets else '#64748b'}]{secrets}[/]\n[dim]SECRETS[/]"
        )


class PaginationBar(Horizontal):
    """Previous / Page Info / Next controls for neat table pagination."""

    def compose(self) -> ComposeResult:
        btn_prev = Button("◀ Prev", id="page-prev", variant="default")
        btn_prev.tooltip = "Go to previous page (Left arrow or PageUp)"
        yield btn_prev
        yield Static("Page 1/1", id="page-info", classes="pagination-label")
        btn_next = Button("Next ▶", id="page-next", variant="default")
        btn_next.tooltip = "Go to next page (Right arrow or PageDown)"
        yield btn_next

    def update_page(self, page: int, total_pages: int, start: int, end: int, total_items: int) -> None:
        info = f"Page {page + 1}/{max(total_pages, 1)}"
        if total_items:
            info += f"  ·  showing {start + 1}–{end} of {total_items}"
        else:
            info += "  ·  0 items"
        self.query_one("#page-info", Static).update(info)
        self.query_one("#page-prev", Button).disabled = page <= 0
        self.query_one("#page-next", Button).disabled = page >= total_pages - 1


class ConfirmModal(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("n", "cancel", "No"),
        Binding("y", "confirm", "Yes"),
    ]

    def __init__(self, title: str, body: str, *, confirm_label: str = "Yes", variant: str = "primary"):
        super().__init__()
        self._title = title
        self._body = body
        self._confirm_label = confirm_label
        self._variant = variant

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static(f"[bold #38bdf8]{self._title}[/]")
            yield Static(self._body)
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel [Esc]", id="btn-no")
                yield Button(self._confirm_label, id="btn-yes", variant=self._variant)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "btn-yes")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class InputModal(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, prompt: str, *, placeholder: str = "", value: str = ""):
        super().__init__()
        self._title = title
        self._prompt = prompt
        self._placeholder = placeholder
        self._value = value

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static(f"[bold #38bdf8]{self._title}[/]")
            yield Static(self._prompt)
            yield Input(value=self._value, placeholder=self._placeholder, id="modal-input")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel [Esc]", id="btn-cancel")
                yield Button("OK [Enter]", id="btn-ok", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#modal-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-ok":
            self.dismiss(self.query_one("#modal-input", Input).value.strip())
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmDeleteModal(ModalScreen[str | None]):
    """Returns 'recycle', 'permanent', or None (cancelled)."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("r", "recycle", "Recycle Bin"),
        Binding("p", "permanent", "Permanent"),
    ]

    def __init__(self, body: str, pref_mode: str = "ask"):
        super().__init__()
        self._body = body
        self._pref_mode = pref_mode

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static("[bold #eab308]Confirm Cleanup[/]")
            yield Static(self._body)
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel [Esc]", id="btn-cancel")
                if self._pref_mode in ("ask", "recycle"):
                    yield Button("Recycle Bin [R]", id="btn-recycle", variant="primary")
                if self._pref_mode in ("ask", "permanent"):
                    yield Button("Permanent Delete [P]", id="btn-permanent", variant="error")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-recycle":
            self.dismiss("recycle")
        elif event.button.id == "btn-permanent":
            self.dismiss("permanent")
        else:
            self.dismiss(None)

    def action_recycle(self) -> None:
        if self._pref_mode in ("ask", "recycle"):
            self.dismiss("recycle")

    def action_permanent(self) -> None:
        if self._pref_mode in ("ask", "permanent"):
            self.dismiss("permanent")

    def action_cancel(self) -> None:
        self.dismiss(None)


class TextPreviewModal(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Back"),
        Binding("enter", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

    def __init__(self, title: str, content: str):
        super().__init__()
        self._title = title
        self._content = content

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog-wide"):
            yield Static(f"[bold #a855f7]{self._title}[/]")
            with VerticalScroll(classes="scrollable-body"):
                yield Static(self._content, markup=False)
            with Horizontal(classes="modal-buttons"):
                yield Button("Close [Esc]", id="btn-close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class HelpModal(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("question_mark", "close", "Close"),
        Binding("enter", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

    def compose(self) -> ComposeResult:
        text = (
            "[bold #38bdf8]Navigation[/]\n"
            "  Up / Down     Move highlight cursor\n"
            "  Left / Right  Previous / Next page (or PgUp / PgDn)\n"
            "  Enter         Open selected item / confirm\n"
            "  Space         Toggle selection checkboxes\n"
            "  Esc           Go back to previous menu\n"
            "  Mouse         Click rows, buttons, hover for tooltips\n\n"
            "[bold #38bdf8]Dashboard Shortcuts[/]\n"
            "  F             Fetch upstream & remote main for current page\n"
            "  W             Workspace space audit & cleanup across all repos\n"
            "  D             Run Nemotron AI check on top flagged repos\n"
            "  S             Open Setup & Preferences\n"
            "  R             Rescan repositories\n"
            "  Q             Quit\n"
        )
        with Vertical(classes="modal-dialog"):
            yield Static("[bold #38bdf8]GIT HYGIENE — KEYBOARD & UI GUIDE[/]\n")
            yield Static(text)
            with Horizontal(classes="modal-buttons"):
                yield Button("Close [Esc]", id="btn-close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
