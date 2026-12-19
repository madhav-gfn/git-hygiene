"""Per-user CLI installer (copies hygiene.exe to user bin dir and adds to User PATH)."""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "git-hygiene"


@dataclass(frozen=True)
class InstallResult:
    ok: bool
    exe_path: Path | None
    bin_dir: Path
    path_updated: bool
    message: str


def default_bin_dir() -> Path:
    if os.name == "nt":
        return Path(user_data_dir(APP_NAME, appauthor=False)) / "bin"
    return Path.home() / ".local" / "bin"


def _find_source_exe() -> Path | None:
    if getattr(sys, "frozen", False):
        p = Path(sys.executable).resolve()
        return p if p.is_file() else None
    exe_name = "hygiene.exe" if os.name == "nt" else "hygiene"
    for cand in (Path.cwd() / "dist" / exe_name, Path(__file__).resolve().parents[2] / "dist" / exe_name):
        if cand.is_file():
            return cand.resolve()
    return None


def _norm_dir(p: str) -> str:
    return os.path.normcase(os.path.normpath(p.strip()))


def _add_to_user_path_windows(bin_dir: Path) -> bool:
    import winreg

    target = str(bin_dir)
    norm_target = _norm_dir(target)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            current, reg_type = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, reg_type = "", winreg.REG_EXPAND_SZ
        entries = [e for e in (current or "").split(";") if e.strip()]
        if any(_norm_dir(e) == norm_target for e in entries):
            return False
        entries.append(target)
        new_value = ";".join(entries)
        winreg.SetValueEx(key, "Path", 0, reg_type if reg_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ, new_value)
    _broadcast_env_change()
    return True


def _broadcast_env_change() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG, 2000, None
        )
    except Exception:
        pass


def is_in_user_path(bin_dir: Path | None = None) -> bool:
    target = str(bin_dir or default_bin_dir())
    norm_target = _norm_dir(target)
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
                current, _ = winreg.QueryValueEx(key, "Path")
            return any(_norm_dir(e) == norm_target for e in (current or "").split(";") if e.strip())
        except OSError:
            return False
    return any(_norm_dir(e) == norm_target for e in os.environ.get("PATH", "").split(os.pathsep) if e.strip())


def is_installed(bin_dir: Path | None = None) -> bool:
    bdir = bin_dir or default_bin_dir()
    exe_name = "hygiene.exe" if os.name == "nt" else "hygiene"
    return (bdir / exe_name).is_file() and is_in_user_path(bdir)


def install_to_path(
    *,
    source_exe: Path | None = None,
    bin_dir: Path | None = None,
    path_updater=None,
) -> InstallResult:
    """Install standalone executable into user bin dir and register it on User PATH."""
    bdir = (bin_dir or default_bin_dir()).expanduser().resolve()
    src = (source_exe or _find_source_exe())
    if src is None or not src.is_file():
        return InstallResult(
            ok=False,
            exe_path=None,
            bin_dir=bdir,
            path_updated=False,
            message="Standalone executable not found. Run ./build.ps1 first (or install via pip install -e .).",
        )

    exe_name = "hygiene.exe" if os.name == "nt" else "hygiene"
    dest = bdir / exe_name
    bdir.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)

    path_updated = False
    if path_updater is not None:
        path_updated = bool(path_updater(bdir))
    elif os.name == "nt":
        path_updated = _add_to_user_path_windows(bdir)
    else:
        path_updated = False

    cur_path = os.environ.get("PATH", "")
    if not any(_norm_dir(e) == _norm_dir(str(bdir)) for e in cur_path.split(os.pathsep) if e.strip()):
        os.environ["PATH"] = f"{bdir}{os.pathsep}{cur_path}" if cur_path else str(bdir)

    if os.name == "nt":
        note = "Open a new terminal and run `hygiene` from anywhere." if path_updated else "Already on User PATH — run `hygiene` from any terminal."
    else:
        note = f"Add {bdir} to your shell PATH if needed, then run `hygiene`."
    return InstallResult(ok=True, exe_path=dest, bin_dir=bdir, path_updated=path_updated, message=note)
