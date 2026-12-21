"""Setup & Preferences Screen (explicit skip/keep key, delete mode, page size, PATH install)."""
from __future__ import annotations

import os
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Input, Select, Static

from ... import config as config_mod, installer
from ...summarize import DEFAULT_BASE_URL, DEFAULT_MODEL
from ..widgets import TooltipBar


class SetupScreen(Screen[bool]):
    BINDINGS = [Binding("escape", "cancel", "Back / Skip")]

    def __init__(self, *, first_run: bool = False):
        super().__init__()
        self.first_run = first_run
        self._cfg = config_mod.load_config()
        self._cur_or = os.environ.get("OPENROUTER_API_KEY") or self._cfg.get("OPENROUTER_API_KEY") or ""

    def compose(self) -> ComposeResult:
        title = "FIRST-RUN SETUP" if self.first_run else "SETUP & PREFERENCES"
        installed = installer.is_installed()
        cur_url = os.environ.get("HYGIENE_LOCAL_BASE_URL") or self._cfg.get("HYGIENE_LOCAL_BASE_URL") or DEFAULT_BASE_URL
        cur_model = os.environ.get("HYGIENE_LOCAL_MODEL") or self._cfg.get("HYGIENE_LOCAL_MODEL") or DEFAULT_MODEL
        cur_root = self._cfg.get("default_root") or str(Path.cwd())
        cur_del = config_mod.get_delete_mode(self._cfg)
        cur_page = str(config_mod.get_page_size(self._cfg))

        with VerticalScroll(classes="setup-scroll"):
            yield Static(f"[bold #38bdf8]{title}[/]")
            yield Static(
                f"Config file: {config_mod.config_path()}   ·   "
                f"Current OpenRouter key: {config_mod.mask_secret(self._cur_or)}   ·   "
                f"CLI PATH: {'installed' if installed else 'not installed'}",
                classes="setup-hint",
            )
            yield Static("OpenRouter API Key (hidden — bare Enter will NOT skip; click Skip Offline below or type 'skip')", classes="setup-label")
            yield Input(placeholder="Paste sk-or-... or type 'skip' (or 'keep' to retain existing)", password=True, id="inp-key")

            yield Static("Local OpenAI-Compatible Summarizer URL", classes="setup-label")
            yield Input(value=cur_url, id="inp-url")

            yield Static("Local Summarizer Model", classes="setup-label")
            yield Input(value=cur_model, id="inp-model")

            yield Static("Default Projects Folder (used when launching hygiene.exe)", classes="setup-label")
            yield Input(value=cur_root, id="inp-root")

            yield Static("Cleanup Delete Preference", classes="setup-label")
            yield Select(
                options=[
                    ("Always ask (Recycle Bin or Permanent)", "ask"),
                    ("Send to Recycle Bin by default", "recycle"),
                    ("Permanent delete by default", "permanent"),
                ],
                value=cur_del,
                allow_blank=False,
                id="sel-delete-mode",
            )

            yield Static("Dashboard Rows Per Page (5–50)", classes="setup-label")
            yield Input(value=cur_page, id="inp-page-size")

        with Horizontal(classes="action-bar"):
            if not installed and installer._find_source_exe() is not None:
                btn_inst = Button("Install to PATH", id="btn-install")
                btn_inst.tooltip = "Copy hygiene.exe to your User bin folder and add to PATH"
                yield btn_inst
            btn_skip = Button("Skip (Offline)", id="btn-skip")
            btn_skip.tooltip = "Explicitly continue offline without setting an API key"
            yield btn_skip
            if not self.first_run:
                yield Button("Back [Esc]", id="btn-cancel")
            btn_save = Button("Save Settings", id="btn-save", variant="primary")
            btn_save.tooltip = "Save settings to config.json outside the repository"
            yield btn_save

        yield Static("", id="setup-status", classes="status-line")
        yield TooltipBar(id="setup-tooltip", classes="tooltip-bar")

    def on_mount(self) -> None:
        self.query_one("#setup-tooltip", TooltipBar).set_tip(
            "Env vars always override saved config · Enter never skips the API key silently · Use Skip button or type 'skip'"
        )
        self.query_one("#inp-key", Input).focus()

    def _set_status(self, msg: str) -> None:
        self.query_one("#setup-status", Static).update(msg)

    def _save(self, *, explicit_skip: bool = False) -> None:
        raw_key = self.query_one("#inp-key", Input).value.strip()
        low = raw_key.lower()
        if not explicit_skip and not self._cur_or and not raw_key:
            self._set_status("No API key entered. Paste your key, type 'skip', or click 'Skip (Offline)'.")
            self.query_one("#inp-key", Input).focus()
            return
        if raw_key and low not in ("s", "skip", "k", "keep"):
            self._cfg["OPENROUTER_API_KEY"] = raw_key
            os.environ["OPENROUTER_API_KEY"] = raw_key
        elif self._cur_or and (low in ("k", "keep") or (not raw_key and not explicit_skip)):
            self._cfg["OPENROUTER_API_KEY"] = self._cur_or

        url = self.query_one("#inp-url", Input).value.strip()
        if url:
            self._cfg["HYGIENE_LOCAL_BASE_URL"] = url
            os.environ["HYGIENE_LOCAL_BASE_URL"] = url

        model = self.query_one("#inp-model", Input).value.strip()
        if model:
            self._cfg["HYGIENE_LOCAL_MODEL"] = model
            os.environ["HYGIENE_LOCAL_MODEL"] = model

        root = self.query_one("#inp-root", Input).value.strip()
        if root:
            self._cfg["default_root"] = str(Path(root).expanduser().resolve())

        sel_mode = self.query_one("#sel-delete-mode", Select).value
        if sel_mode in config_mod.VALID_DELETE_MODES:
            self._cfg["cleanup_delete_mode"] = str(sel_mode)

        try:
            ps = int(self.query_one("#inp-page-size", Input).value.strip())
            self._cfg["page_size"] = max(5, min(50, ps))
        except ValueError:
            self._cfg["page_size"] = 10

        self._cfg["setup_completed"] = True
        config_mod.save_config(self._cfg)
        self.dismiss(True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-save":
            self._save(explicit_skip=False)
        elif bid == "btn-skip":
            self._save(explicit_skip=True)
        elif bid == "btn-install":
            res = installer.install_to_path()
            self._set_status(res.message)
        elif bid == "btn-cancel":
            self.dismiss(False)

    def action_cancel(self) -> None:
        if self.first_run:
            self._set_status("Click 'Skip (Offline)' to continue without a key, or 'Save Settings'.")
            return
        self.dismiss(False)
