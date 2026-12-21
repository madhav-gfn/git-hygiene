"""Textual App entry point for git-hygiene."""
from __future__ import annotations

from pathlib import Path

from textual.app import App

from .. import config as config_mod


class HygieneApp(App[None]):
    TITLE = "GIT HYGIENE"
    CSS_PATH = "styles.tcss"

    def __init__(self, root: Path | None = None, *, skip_first_run: bool = False):
        super().__init__()
        self.cfg = config_mod.load_into_env()
        self.scan_root = (root or Path.cwd()).expanduser().resolve()
        self._explicit_root = root is not None
        self._skip_first_run = skip_first_run

    def on_mount(self) -> None:
        from .screens.dashboard import DashboardScreen
        from .screens.setup import SetupScreen

        if not self._explicit_root:
            saved = config_mod.get_default_root(self.cfg)
            if saved is not None:
                from .. import scan as scan_mod

                if not scan_mod.discover(self.scan_root, depth=2):
                    self.scan_root = saved

        if not self._skip_first_run and config_mod.needs_first_run_setup(self.cfg):
            self.push_screen(SetupScreen(first_run=True), callback=self._after_first_run)
        else:
            self.push_screen(DashboardScreen(self.scan_root))

    def _after_first_run(self, _saved: bool | None) -> None:
        from .screens.dashboard import DashboardScreen

        self.cfg = config_mod.load_into_env()
        if not self._explicit_root:
            saved = config_mod.get_default_root(self.cfg)
            if saved is not None:
                self.scan_root = saved
        self.push_screen(DashboardScreen(self.scan_root))


def run_tui(root: Path | None = None) -> None:
    HygieneApp(root=root).run()
