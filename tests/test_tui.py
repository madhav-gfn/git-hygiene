from __future__ import annotations

import asyncio

from textual.widgets import DataTable, Input, ListView, Static
from typer.testing import CliRunner

from conftest import commit, new_repo
from git_hygiene import cli, config
from git_hygiene.tui.app import HygieneApp
from git_hygiene.tui.screens.cleanup import RepoCleanupScreen
from git_hygiene.tui.screens.dashboard import DashboardScreen
from git_hygiene.tui.screens.remote import RemoteScreen
from git_hygiene.tui.screens.repo import RepoScreen
from git_hygiene.tui.screens.setup import SetupScreen

runner = CliRunner()


def _make_many_repos(tmp_path, count: int = 12):
    root = tmp_path / "ws"
    root.mkdir()
    for i in range(count):
        r = new_repo(root, f"repo-{i:02d}", branch="main")
        commit(r, "a.py", f"x = {i}\n", "init")
        if i == 0:
            cache = r / "__pycache__"
            cache.mkdir()
            (cache / "a.cpython-313.pyc").write_bytes(b"z" * 2048)
    return root


def test_tui_pagination_tooltips_and_escape_navigation(tmp_path):
    root = _make_many_repos(tmp_path, count=12)
    config.save_config({"setup_completed": True, "page_size": 5})

    async def run():
        app = HygieneApp(root=root, skip_first_run=True)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.8)
            assert isinstance(app.screen, DashboardScreen)

            # Wait briefly for threaded scan worker to populate table
            for _ in range(30):
                if len(app.screen.reports) == 12:
                    break
                await pilot.pause(0.1)
            assert len(app.screen.reports) == 12

            page_info = str(app.screen.query_one("#page-info", Static).render())
            assert "Page 1/3" in page_info

            # Right arrow goes to page 2, Left arrow returns to page 1
            await pilot.press("right")
            await pilot.pause(0.2)
            assert "Page 2/3" in str(app.screen.query_one("#page-info", Static).render())

            await pilot.press("left")
            await pilot.pause(0.2)
            assert "Page 1/3" in str(app.screen.query_one("#page-info", Static).render())

            # Arrow down moves cursor and updates tooltip
            table = app.screen.query_one("#repo-table", DataTable)
            tip_before = str(app.screen.query_one("#dash-tooltip", Static).render())
            await pilot.press("down")
            await pilot.pause(0.2)
            assert table.cursor_row == 1
            tip_after = str(app.screen.query_one("#dash-tooltip", Static).render())
            assert tip_after != tip_before

            # Enter opens RepoScreen
            await pilot.press("enter")
            await pilot.pause(0.3)
            assert isinstance(app.screen, RepoScreen)

            # Arrow down updates RepoScreen tooltip
            repo_tip_1 = str(app.screen.query_one("#repo-tooltip", Static).render())
            await pilot.press("down")
            await pilot.pause(0.1)
            repo_tip_2 = str(app.screen.query_one("#repo-tooltip", Static).render())
            assert repo_tip_1 != repo_tip_2

            # Shortcut '2' opens RemoteScreen, Esc pops back to RepoScreen
            await pilot.press("2")
            await pilot.pause(0.4)
            assert isinstance(app.screen, RemoteScreen)
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert isinstance(app.screen, RepoScreen)

            # Shortcut '3' opens RepoCleanupScreen, Esc pops back to RepoScreen
            await pilot.press("3")
            await pilot.pause(0.4)
            assert isinstance(app.screen, RepoCleanupScreen)
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert isinstance(app.screen, RepoScreen)

            # Esc from RepoScreen returns to DashboardScreen
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert isinstance(app.screen, DashboardScreen)

    asyncio.run(run())


def test_tui_setup_requires_explicit_skip(tmp_path):
    root = tmp_path / "empty_ws"
    root.mkdir()

    async def run():
        app = HygieneApp(root=root, skip_first_run=False)
        async with app.run_test(size=(110, 34)) as pilot:
            await pilot.pause(0.3)
            assert isinstance(app.screen, SetupScreen)

            # Clicking Save with empty key MUST NOT silently skip
            await pilot.click("#btn-save")
            await pilot.pause(0.2)
            assert isinstance(app.screen, SetupScreen)
            status = str(app.screen.query_one("#setup-status", Static).render())
            assert "skip" in status.lower()

            # Explicit Skip (Offline) button advances into DashboardScreen
            await pilot.click("#btn-skip")
            await pilot.pause(0.5)
            assert isinstance(app.screen, DashboardScreen)
            assert config.load_config().get("setup_completed") is True

    asyncio.run(run())


def test_cli_remotes_and_clean_commands(tmp_path):
    root = _make_many_repos(tmp_path, count=2)
    r1 = runner.invoke(cli.remotes_app, [str(root)])
    assert r1.exit_code == 0, r1.output
    assert "no upstream" in r1.output

    r2 = runner.invoke(cli.clean_app, [str(root)])
    assert r2.exit_code == 0, r2.output
    assert "Total reclaimable:" in r2.output
    assert "2.00 KB" in r2.output
