from __future__ import annotations

import os
from pathlib import Path

from typer.testing import CliRunner

from git_hygiene import cli, config, installer

runner = CliRunner()


def test_config_load_into_env_respects_existing_env(monkeypatch):
    assert config.needs_first_run_setup() is True
    p = config.save_config({
        "OPENROUTER_API_KEY": "sk-from-config",
        "HYGIENE_LOCAL_MODEL": "qwen2.5-coder:1.5b",
        "setup_completed": True,
    })
    assert p.exists()
    assert config.needs_first_run_setup() is False

    # Env var already set MUST win over config.json
    monkeypatch.setenv("HYGIENE_LOCAL_MODEL", "custom-env-model")
    config.load_into_env()
    assert os.environ["OPENROUTER_API_KEY"] == "sk-from-config"
    assert os.environ["HYGIENE_LOCAL_MODEL"] == "custom-env-model"


def test_config_mask_and_default_root(tmp_path):
    assert config.mask_secret("") == "(not set)"
    assert config.mask_secret("short") == "***"
    assert config.mask_secret("sk-or-1234567890abcd") == "sk-or...abcd"

    proj = tmp_path / "projects"
    proj.mkdir()
    assert config.get_default_root({"default_root": str(proj)}) == proj.resolve()
    assert config.get_default_root({"default_root": str(tmp_path / "missing")}) is None


def test_installer_copies_exe_and_updates_path(tmp_path, monkeypatch):
    src = tmp_path / "dist" / "hygiene.exe"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"MZ-fake-exe")
    bin_dir = tmp_path / "bin"
    seen = []

    res = installer.install_to_path(
        source_exe=src,
        bin_dir=bin_dir,
        path_updater=lambda d: (seen.append(d) or True),
    )
    assert res.ok is True
    assert res.exe_path is not None and res.exe_path.is_file()
    assert res.exe_path.read_bytes() == b"MZ-fake-exe"
    assert seen == [bin_dir.resolve()]
    assert str(bin_dir.resolve()) in os.environ.get("PATH", "")

    # Self-install (source == destination) succeeds without error
    res2 = installer.install_to_path(
        source_exe=res.exe_path,
        bin_dir=bin_dir,
        path_updater=lambda d: False,
    )
    assert res2.ok is True and res2.path_updated is False


def test_installer_missing_exe_returns_error(tmp_path):
    res = installer.install_to_path(
        source_exe=tmp_path / "nope.exe",
        bin_dir=tmp_path / "bin",
        path_updater=lambda d: False,
    )
    assert res.ok is False
    assert "build.ps1" in res.message


def test_cli_install_command_reports_result(tmp_path, monkeypatch):
    src = tmp_path / "hygiene.exe"
    src.write_bytes(b"MZ")
    bin_dir = tmp_path / "userbin"
    monkeypatch.setattr(installer, "_find_source_exe", lambda: src)
    monkeypatch.setattr(installer, "_add_to_user_path_windows", lambda d: True)

    res = runner.invoke(cli.install_app, ["--bin-dir", str(bin_dir)])
    assert res.exit_code == 0, res.output
    assert "Installed:" in res.output
    assert (bin_dir / ("hygiene.exe" if os.name == "nt" else "hygiene")).is_file()


def test_needs_setup_false_when_env_already_set(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-live")
    assert config.needs_first_run_setup({}) is False
