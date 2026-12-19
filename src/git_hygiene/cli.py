"""CLI: `hygiene` (interactive), `hygiene [PATH]`, `hygiene commit ...`, `hygiene push ...`."""
from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path
from typing import Optional

import typer

from . import __version__, config as config_mod
from .model import Severity

scan_app = typer.Typer(
    add_completion=False,
    help="Scan Git repos for unfinished, unpushed, or risky state.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
commit_app = typer.Typer(add_completion=False, help="Commit with safety guards (dry-run by default).")
push_app = typer.Typer(add_completion=False, help="Push with safety guards (dry-run by default; never force).")
setup_app = typer.Typer(add_completion=False, help="Configure API keys, local summarizer, and default folder.")
install_app = typer.Typer(add_completion=False, help="Install hygiene command onto your User PATH.")

EXIT = {Severity.CLEAN: 0, Severity.INFO: 0, Severity.WARN: 1, Severity.CRITICAL: 2}
UNAVAILABLE_DECISION = "[decision: unavailable, using deterministic]"


def _version(v: bool):
    if v:
        typer.echo(__version__)
        raise typer.Exit()


def _resolve_decision(
    decision: bool | None,
    provider_name: str,
    model: str | None,
    timeout: float,
):
    """Return (enabled, provider_or_None, optional_note)."""
    if decision is False or provider_name == "none":
        return False, None, None
    has_key = bool(os.environ.get("OPENROUTER_API_KEY"))
    if decision is None:
        if provider_name != "openrouter" or not has_key:
            return False, None, None
    if provider_name == "jev":
        from .decision.jev import JevProvider

        return True, JevProvider(), None
    if not has_key:
        return True, None, UNAVAILABLE_DECISION
    from .decision.openrouter import OpenRouterProvider

    return True, OpenRouterProvider(model=model, timeout=timeout), None


def _status_chips(
    decision_provider: str = "openrouter",
    decision_model: str | None = None,
    ai_provider: str | None = None,
    ai_model: str | None = None,
) -> tuple[str, str, str]:
    from .decision.openrouter import DEFAULT_MODEL as DEFAULT_DEC_MODEL
    from .llm.providers import DEFAULT_MODELS
    from .summarize import LocalSummarizerConfig

    if decision_provider == "none" or not os.environ.get("OPENROUTER_API_KEY"):
        dec_label = "off"
    else:
        slug = decision_model or os.environ.get("HYGIENE_DECISION_MODEL") or DEFAULT_DEC_MODEL
        dec_label = slug.split("/")[-1]

    cfg = LocalSummarizerConfig.from_env()
    sum_label = cfg.model

    if ai_provider == "none":
        llm_label = "template"
    else:
        name = ai_provider or os.environ.get("HYGIENE_AI_PROVIDER")
        if not name and os.environ.get("OPENROUTER_API_KEY"):
            name = "openrouter"
        if not name or name == "none":
            llm_label = "template"
        else:
            llm_label = ai_model or os.environ.get("HYGIENE_AI_MODEL") or DEFAULT_MODELS.get(name, name)
    return dec_label, sum_label, llm_label


def _run_batch_decisions(reports, prov, *, threshold: float, max_repos: int, hash_paths: bool, secret_globs, console=None) -> tuple[int, int]:
    from . import render
    from .decision import assess, has_questions
    from .decision.cache import DiskCache

    cache = DiskCache("decision")
    candidates = [r for r in render.sort_reports(reports) if r.final_severity != Severity.CLEAN][:max_repos]
    attempted = 0
    ok = 0

    def _run():
        nonlocal attempted, ok
        for r in candidates:
            if not has_questions(r, "scan"):
                continue
            attempted += 1
            assess(
                r, prov, mode="scan", threshold=threshold,
                cache=cache, hash_paths=hash_paths, secret_globs=secret_globs,
            )
            if r.commit_decision is not None or r.push_decision is not None:
                ok += 1

    if console is not None and candidates:
        with console.status("[bold #a855f7]Querying Nemotron 3.5 Decision...[/]"):
            _run()
    else:
        _run()
    return attempted, ok


def _prompt_api_key(console, current_key: str) -> str | None:
    """Prompt for OpenRouter API key; bare Enter never skips silently."""
    from rich.prompt import Prompt

    if current_key:
        label = "OpenRouter API key [dim][input hidden][/] ('keep' to keep, 'skip' to skip)"
    else:
        label = "OpenRouter API key [dim][input hidden][/] (type 'skip' for offline)"
    while True:
        raw = Prompt.ask(label, password=True, show_default=False).strip()
        low = raw.lower()
        if not raw:
            hint = "type 'keep' to keep current or 'skip' to continue" if current_key else "type 'skip' to continue offline"
            console.print(f"[yellow]No key entered. Paste your key, or {hint}.[/]")
            continue
        if low in ("s", "skip"):
            console.print("[dim]Skipped OpenRouter API key.[/]")
            return None
        if current_key and low in ("k", "keep"):
            console.print(f"[dim]Keeping key: {config_mod.mask_secret(current_key)}[/]")
            return current_key
        console.print(f"[green]Captured key: {config_mod.mask_secret(raw)}[/]")
        return raw


def _parse_selection(spec: str, max_idx: int) -> list[int]:
    """Parse 1-based selections like '1,3-5' into sorted unique 0-based indices."""
    picked: set[int] = set()
    for part in spec.split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            pieces = tok.split("-", 1)
            start, end = int(pieces[0].strip()), int(pieces[1].strip())
            if start < 1 or end < start or end > max_idx:
                raise ValueError(f"range out of bounds: {tok}")
            picked.update(range(start - 1, end))
        else:
            idx = int(tok)
            if idx < 1 or idx > max_idx:
                raise ValueError(f"number out of bounds: {tok}")
            picked.add(idx - 1)
    if not picked:
        raise ValueError("no files selected")
    return sorted(picked)


def _list_stageable_files(repo: Path) -> list[tuple[str, str]]:
    """Return (status_label, path) for unstaged/untracked working-tree entries."""
    from . import gitx, scan as scan_mod

    code, out = gitx.run_git(repo, "status", "--porcelain=v1", "-uall", check=False, strip=False)
    if code != 0 or not out:
        return []
    rows: list[tuple[str, str]] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        xy, path_part = line[:2], line[3:]
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1]
        path_part = path_part.strip('"')
        if xy == "??":
            status = "untracked"
        elif xy[1] == "D":
            status = "deleted"
        elif xy[1] != " ":
            status = "modified"
        else:
            continue
        if scan_mod.is_secret(path_part, scan_mod.DEFAULT_SECRET_GLOBS):
            status = "secret"
        rows.append((status, path_part))
    return rows


def _run_setup_wizard(console, *, first_run: bool = False) -> dict:
    """Interactive setup wizard for LLM keys, local summarizer, default root, and PATH install."""
    from rich import box
    from rich.panel import Panel
    from rich.prompt import Prompt

    from . import installer, ui
    from .summarize import DEFAULT_BASE_URL, DEFAULT_MODEL

    cfg = config_mod.load_config()
    cur_or = os.environ.get("OPENROUTER_API_KEY") or cfg.get("OPENROUTER_API_KEY") or ""
    cur_url = os.environ.get("HYGIENE_LOCAL_BASE_URL") or cfg.get("HYGIENE_LOCAL_BASE_URL") or DEFAULT_BASE_URL
    cur_model = os.environ.get("HYGIENE_LOCAL_MODEL") or cfg.get("HYGIENE_LOCAL_MODEL") or DEFAULT_MODEL
    cur_root = cfg.get("default_root") or str(Path.cwd())
    installed = installer.is_installed()

    title = "FIRST-RUN SETUP" if first_run else "GIT HYGIENE SETUP"
    intro = (
        f"Config file: [dim]{config_mod.config_path()}[/]\n"
        f"OpenRouter key: [bold]{config_mod.mask_secret(cur_or)}[/]\n"
        f"Local summarizer: [bold]{cur_model}[/] @ [dim]{cur_url}[/]\n"
        f"CLI on User PATH: [{'bold ' + ui.SAFE_COLOR if installed else 'dim'}]{'installed' if installed else 'not installed'}[/]\n\n"
        "[dim]Environment variables always override saved config. Type 'skip' at the key prompt to run offline.[/]"
    )
    console.print(Panel(intro, title=f"[bold {ui.ACCENT}]{title}[/]", box=box.ROUNDED, border_style=ui.ACCENT, padding=(0, 1)))

    new_or = _prompt_api_key(console, cur_or)
    if new_or:
        cfg["OPENROUTER_API_KEY"] = new_or
        os.environ["OPENROUTER_API_KEY"] = new_or

    new_url = Prompt.ask("Local OpenAI-compatible summarizer URL", default=cur_url).strip()
    if new_url:
        cfg["HYGIENE_LOCAL_BASE_URL"] = new_url
        os.environ["HYGIENE_LOCAL_BASE_URL"] = new_url

    new_model = Prompt.ask("Local summarizer model", default=cur_model).strip()
    if new_model:
        cfg["HYGIENE_LOCAL_MODEL"] = new_model
        os.environ["HYGIENE_LOCAL_MODEL"] = new_model

    new_root = Prompt.ask("Default projects folder when launched from exe", default=cur_root).strip()
    if new_root:
        cfg["default_root"] = str(Path(new_root).expanduser().resolve())

    cfg["setup_completed"] = True
    saved_path = config_mod.save_config(cfg)
    console.print(f"[{ui.SAFE_COLOR}]Saved config to {saved_path}[/]")

    if not installed and installer._find_source_exe() is not None:
        if Prompt.ask("Install `hygiene` command to your User PATH now?", choices=["y", "n"], default="y") == "y":
            res = installer.install_to_path()
            style = ui.SAFE_COLOR if res.ok else ui.WARN_COLOR
            console.print(f"[{style}]{res.message}[/] ({res.exe_path or res.bin_dir})")

    return cfg


@setup_app.command("setup")
def setup() -> None:
    """Configure OpenRouter API key, local summarizer, default folder, and optional PATH install."""
    from rich.console import Console

    config_mod.load_into_env()
    _run_setup_wizard(Console(), first_run=False)


@install_app.command("install")
def install(
    bin_dir: Optional[Path] = typer.Option(None, "--bin-dir", help="Custom install directory"),
) -> None:
    """Install hygiene.exe to your User bin directory and add it to User PATH."""
    from rich.console import Console

    from . import installer, ui

    console = Console()
    res = installer.install_to_path(bin_dir=bin_dir)
    if not res.ok:
        console.print(f"[red]{res.message}[/]")
        raise typer.Exit(1)
    console.print(f"[bold {ui.SAFE_COLOR}]Installed:[/] {res.exe_path}")
    console.print(res.message)


def _interactive(root: Path | None = None) -> None:
    """Keyboard-driven Rich cockpit; mutations always require confirmation."""
    from rich.console import Console
    from rich.prompt import Prompt

    from . import context as context_mod, gitx, render, scan as scan_mod, ui
    from .decision import assess, is_blocked
    from .decision.cache import DiskCache
    from .llm import commit_msg
    from .llm.providers import resolve_ai_provider
    from .mutate import commit as mc, guards, push as mp

    console = Console()
    cfg = config_mod.load_into_env()
    if config_mod.needs_first_run_setup(cfg):
        cfg = _run_setup_wizard(console, first_run=True)

    base = (root or Path.cwd()).expanduser().resolve()
    threshold = 0.85

    def _rescan(target: Path):
        with console.status("[bold #38bdf8]Scanning repositories...[/]"):
            repos = scan_mod.discover(target)
            return scan_mod.scan_all(repos)

    reports = _rescan(base)
    if not reports and root is None:
        saved_root = config_mod.get_default_root(cfg)
        if saved_root is not None and saved_root != base:
            base = saved_root
            reports = _rescan(base)
    if not reports and root is None:
        entered = Prompt.ask(f"No Git repos found in {base}. Folder to scan (Enter to quit)", default="").strip()
        if not entered:
            return
        cand = Path(entered).expanduser().resolve()
        if cand.exists() and cand.is_dir():
            base = cand
            cfg["default_root"] = str(base)
            config_mod.save_config(cfg)
            reports = _rescan(base)

    while True:
        dec_label, sum_label, llm_label = _status_chips()
        console.clear()
        ui.render_banner(
            console,
            root=str(base),
            decision_label=dec_label,
            summarizer_label=sum_label,
            llm_label=llm_label,
        )
        ui.render_kpis(reports, console)
        ordered = render.sort_reports(reports)
        render.render_table(ordered, console=console, selectable=True, threshold=threshold, root=str(base))
        if not reports:
            console.print("No Git repositories found.")
            return
        console.print(
            "\n[bold][#][/] Inspect repo  ·  [bold][D][/] AI scan top repos  ·  "
            "[bold][S][/] Setup  ·  [bold][R][/] Rescan  ·  [bold][Q][/] Quit"
        )
        choice = Prompt.ask("Select", default="q").strip().lower()
        if choice == "q":
            return
        if choice == "s":
            cfg = _run_setup_wizard(console, first_run=False)
            new_default = config_mod.get_default_root(cfg)
            if new_default is not None and new_default != base:
                base = new_default
                reports = _rescan(base)
            Prompt.ask("Press Enter")
            continue
        if choice == "r":
            reports = _rescan(base)
            continue
        if choice == "d":
            enabled, prov, note = _resolve_decision(True, "openrouter", None, 15.0)
            if prov is None:
                console.print(f"[dim]{note or UNAVAILABLE_DECISION}[/]")
                Prompt.ask("Press Enter")
            else:
                attempted, ok = _run_batch_decisions(
                    reports, prov, threshold=threshold, max_repos=10,
                    hash_paths=False, secret_globs=None, console=console,
                )
                if attempted > 0 and ok == 0:
                    console.print(f"[dim]{UNAVAILABLE_DECISION}[/]")
                    Prompt.ask("Press Enter")
            continue
        try:
            report = ordered[int(choice) - 1]
        except (ValueError, IndexError):
            console.print("[red]Choose a listed number.[/]")
            Prompt.ask("Press Enter")
            continue

        repo = Path(report.path)
        cache = DiskCache("decision")
        cached_ctx = None
        _, dec_prov, _ = _resolve_decision(None, "openrouter", None, 15.0)
        if dec_prov is not None and report.commit_decision is None and report.push_decision is None:
            with console.status("[bold #a855f7]Analyzing diff & README with Nemotron...[/]"):
                cached_ctx = context_mod.build_context(repo, report, mode="scan")
                assess(report, dec_prov, mode="scan", context=cached_ctx, threshold=threshold, cache=cache)

        def _interactive_stage() -> bool:
            from rich import box
            from rich.table import Table

            entries = _list_stageable_files(repo)
            if not entries:
                console.print("[yellow]No unstaged or untracked files to stage.[/]")
                return False
            tbl = Table(box=box.SIMPLE_HEAD, header_style="bold")
            tbl.add_column("#", justify="right", no_wrap=True)
            tbl.add_column("TYPE", no_wrap=True)
            tbl.add_column("PATH")
            for idx, (kind, p) in enumerate(entries, 1):
                style = "bold red" if kind == "secret" else ("cyan" if kind == "untracked" else "yellow")
                tbl.add_row(str(idx), f"[{style}]{kind}[/]", p)
            console.print(tbl)
            sel = Prompt.ask("Stage file numbers (e.g. 1,3 or 1-2, 'b' to cancel)", default="b").strip()
            if sel.lower() in ("b", "q", "cancel"):
                return False
            indices = _parse_selection(sel, len(entries))
            chosen = [entries[i][1] for i in indices]
            guards.check_stage_paths(chosen)
            gitx.run_git(repo, "add", "--", *chosen)
            console.print(f"[green]Staged {len(chosen)} file(s):[/] {', '.join(chosen)}")
            return True

        def _draft_message(c_ctx):
            ai_prov = resolve_ai_provider(None, None)
            with console.status("[bold #22c55e]Drafting commit message...[/]"):
                suggested, src = commit_msg.suggest_with_source(repo, ai_prov, context=c_ctx)
            while True:
                ui.render_commit_preview(c_ctx.files, c_ctx.diff_stat, suggested, src, console)
                msg_choice = Prompt.ask(
                    "Message ([Enter]=use, [R]=regen, [B]=cancel, or type custom)", default=""
                ).strip()
                if msg_choice.lower() == "r":
                    with console.status("[bold #22c55e]Regenerating commit message...[/]"):
                        suggested, src = commit_msg.suggest_with_source(repo, ai_prov, context=c_ctx)
                    continue
                if msg_choice.lower() == "b":
                    return None
                return msg_choice or suggested

        def _do_commit(pre_msg: str | None = None) -> bool:
            nonlocal report, cached_ctx
            if not guards.staged_files(repo):
                if Prompt.ask("Nothing is staged yet. Stage files now?", choices=["y", "n"], default="y") == "y":
                    if not _interactive_stage():
                        return False
                    report = scan_mod.scan_one(repo)
                else:
                    return False
            mc.validate_commit_preconditions(repo, include=None, staged_only=True)
            with console.status("[bold #38bdf8]Preparing staged context...[/]"):
                c_ctx = context_mod.build_context(repo, report, mode="commit")
                cached_ctx = c_ctx
            if dec_prov is not None:
                with console.status("[bold #a855f7]Running Nemotron commit gate...[/]"):
                    assess(report, dec_prov, mode="commit", context=c_ctx, threshold=threshold, cache=cache)
                ui.render_verdict_panel(report, c_ctx, console, threshold=threshold)
            if is_blocked(report.commit_decision, threshold):
                reason = Prompt.ask("Nemotron BLOCKED commit. Override reason (type 'abort' to cancel)", default="abort").strip()
                if not reason or reason.lower() == "abort":
                    console.print("[yellow]Commit aborted.[/]")
                    return False
                mp.log_override(repo, reason, action="commit")
            elif report.commit_decision and report.commit_decision.choice == "caution":
                console.print("[yellow]Warning: Nemotron flagged this commit as caution.[/]")
            final_msg = pre_msg if pre_msg else _draft_message(c_ctx)
            if not final_msg:
                console.print("[dim]Commit cancelled.[/]")
                return False
            if Prompt.ask(f"Commit staged files with message:\n  {final_msg}\nProceed?", choices=["y", "n"], default="n") == "y":
                cmds = mc.plan_commit(repo, include=None, staged_only=True, message=final_msg)
                sha = mc.execute(repo, cmds)
                console.print(f"[green]Committed {sha}[/]")
                return True
            return False

        mutated = False
        while True:
            console.clear()
            ui.render_repo_card(report, console)
            if dec_prov is not None or report.commit_decision or report.push_decision:
                ui.render_verdict_panel(report, cached_ctx, console, threshold=threshold)
            console.print(
                "\n[bold][1][/] Stage files  ·  [bold][2][/] Commit staged  ·  "
                "[bold][3][/] Generate message  ·  [bold][4][/] Push branch  ·  "
                "[bold][5][/] Preview context  ·  [bold][6][/] Re-run AI  ·  [bold][B][/] Back"
            )
            action = Prompt.ask("Action", default="b").strip().lower()
            if action in ("b", "q"):
                break
            try:
                if action == "1":
                    if _interactive_stage():
                        report = scan_mod.scan_one(repo)
                        mutated = True
                        if dec_prov is not None:
                            with console.status("[bold #a855f7]Refreshing Nemotron verdict...[/]"):
                                cached_ctx = context_mod.build_context(repo, report, mode="scan")
                                assess(report, dec_prov, mode="scan", context=cached_ctx, threshold=threshold, cache=cache)
                elif action == "2":
                    if _do_commit():
                        report = scan_mod.scan_one(repo)
                        mutated = True
                        cached_ctx = None
                elif action == "3":
                    if not guards.staged_files(repo):
                        if Prompt.ask("Nothing is staged yet. Stage files first?", choices=["y", "n"], default="y") == "y":
                            if not _interactive_stage():
                                Prompt.ask("Press Enter to continue")
                                continue
                            report = scan_mod.scan_one(repo)
                            mutated = True
                        else:
                            Prompt.ask("Press Enter to continue")
                            continue
                    with console.status("[bold #38bdf8]Preparing staged context...[/]"):
                        c_ctx = context_mod.build_context(repo, report, mode="commit")
                    drafted = _draft_message(c_ctx)
                    if drafted and Prompt.ask("Commit now using this message?", choices=["y", "n"], default="n") == "y":
                        if _do_commit(pre_msg=drafted):
                            report = scan_mod.scan_one(repo)
                            mutated = True
                            cached_ctx = None
                elif action == "4":
                    if not report.branch or report.branch == "(detached)":
                        console.print("[red]Cannot push without a current branch.[/]")
                    else:
                        new_branch: str | None = None
                        try:
                            cmd, warnings = mp.plan_push(repo, report, report.branch)
                        except guards.GuardError as exc:
                            if "protected" in str(exc).lower() and (
                                Prompt.ask(f"{exc}\nPush to a new branch instead?", choices=["y", "n"], default="y") == "y"
                            ):
                                cand = Prompt.ask("New branch name").strip()
                                if not cand:
                                    console.print("[yellow]Push cancelled.[/]")
                                    Prompt.ask("Press Enter to continue")
                                    continue
                                new_branch = cand
                                cmd, warnings = mp.plan_push(repo, report, report.branch, new_branch=new_branch)
                            else:
                                raise
                        remote = mp.remote_for(repo, report.branch)
                        p_ctx = None
                        if dec_prov is not None:
                            with console.status("[bold #a855f7]Running Nemotron push gate...[/]"):
                                p_ctx = context_mod.build_context(repo, report, mode="push")
                                assess(report, dec_prov, mode="push", context=p_ctx, threshold=threshold, cache=cache)
                            ui.render_verdict_panel(report, p_ctx, console, threshold=threshold)
                        if is_blocked(report.push_decision, threshold):
                            reason = Prompt.ask(
                                "Nemotron BLOCKED push. Override reason (type 'abort' to cancel)", default="abort"
                            ).strip()
                            if not reason or reason.lower() == "abort":
                                console.print("[yellow]Push aborted.[/]")
                                Prompt.ask("Press Enter to continue")
                                continue
                            mp.log_override(repo, reason, action="push")
                        elif report.push_decision and report.push_decision.choice == "caution":
                            warnings = [*warnings, "Nemotron flagged this push as caution."]
                        ui.render_push_preview(report.branch, new_branch or report.branch, remote, cmd, warnings, console)
                        if Prompt.ask("Push this branch?", choices=["y", "n"], default="n") == "y":
                            console.print(mp.execute(repo, cmd))
                            report = scan_mod.scan_one(repo)
                            mutated = True
                            cached_ctx = None
                elif action == "5":
                    with console.status("[bold #38bdf8]Building redacted context preview...[/]"):
                        cached_ctx = context_mod.build_context(repo, report, mode="scan")
                    ui.render_context_preview(cached_ctx, console)
                elif action == "6":
                    _, dec_prov, note = _resolve_decision(True, "openrouter", None, 15.0)
                    if dec_prov is None:
                        console.print(f"[dim]{note or UNAVAILABLE_DECISION}[/]")
                    else:
                        with console.status("[bold #a855f7]Re-running Nemotron 3.5 Decision...[/]"):
                            cached_ctx = context_mod.build_context(repo, report, mode="scan")
                            assess(report, dec_prov, mode="scan", context=cached_ctx, threshold=threshold, cache=cache)
                        continue
            except (guards.GuardError, gitx.GitError, ValueError) as exc:
                console.print(f"[red]Action refused: {exc}[/]")
            Prompt.ask("Press Enter to continue")
        if mutated:
            reports = _rescan(base)


@scan_app.command()
def scan(
    path: Path = typer.Argument(None, help="Scan root (default: cwd)"),
    root: Optional[Path] = typer.Option(None, "--root", help="Scan root (alternative to PATH)"),
    depth: int = typer.Option(4, "--depth"),
    ignore: str = typer.Option("", "--ignore", help='Comma-separated, e.g. "vendor,node_modules"'),
    only_issues: bool = typer.Option(False, "--only-issues"),
    fast: bool = typer.Option(False, "--fast", help="Skip untracked scan"),
    stash_max_age: str = typer.Option("30d", "--stash-max-age"),
    secret_patterns: Optional[Path] = typer.Option(None, "--secret-patterns"),
    impact_config: Optional[Path] = typer.Option(None, "--impact-config"),
    jobs: int = typer.Option(0, "--jobs", help="0 = cpu count"),
    json_out: bool = typer.Option(False, "--json"),
    exit_code: bool = typer.Option(False, "--exit-code", help="Explicit; non-zero on warn/critical is always on"),
    decision: Optional[bool] = typer.Option(None, "--decision/--no-decision"),
    decision_provider: str = typer.Option("openrouter", "--decision-provider"),
    decision_model: Optional[str] = typer.Option(None, "--decision-model"),
    decision_threshold: float = typer.Option(0.85, "--decision-threshold"),
    decision_timeout: float = typer.Option(15.0, "--decision-timeout"),
    decision_max_repos: int = typer.Option(10, "--decision-max-repos"),
    ai: bool = typer.Option(False, "--ai"),
    ai_provider: Optional[str] = typer.Option(None, "--ai-provider"),
    ai_model: Optional[str] = typer.Option(None, "--ai-model"),
    ai_max_repos: int = typer.Option(25, "--ai-max-repos"),
    ai_redact_paths: bool = typer.Option(False, "--ai-redact-paths"),
    explain: bool = typer.Option(False, "--explain"),
    version: bool = typer.Option(False, "--version", callback=_version, is_eager=True),
):
    from rich.console import Console

    from . import render, scan as scan_mod, ui
    from .impact import load_area_config

    config_mod.load_into_env()
    console = Console()
    err = Console(stderr=True)
    base = (root or path or Path.cwd()).expanduser()
    if not base.exists():
        err.print(f"[red]no such directory:[/] {base}")
        raise typer.Exit(64)

    secret_globs = scan_mod.load_secret_patterns(secret_patterns)
    repos = scan_mod.discover(base, depth, [x.strip() for x in ignore.split(",") if x.strip()])
    reports = scan_mod.scan_all(
        repos, jobs=jobs, fast=fast,
        stash_max_age_s=scan_mod.parse_duration(stash_max_age),
        secret_globs=secret_globs,
        area_map=load_area_config(impact_config),
    )

    notes: list[str] = []
    enabled, prov, dec_note = _resolve_decision(decision, decision_provider, decision_model, decision_timeout)
    if dec_note:
        notes.append(dec_note)
    elif enabled and prov is not None:
        attempted, ok = _run_batch_decisions(
            reports, prov, threshold=decision_threshold, max_repos=decision_max_repos,
            hash_paths=ai_redact_paths, secret_globs=secret_globs,
            console=None if json_out else console,
        )
        if attempted > 0 and ok == 0:
            first_err = next((r.decision_error for r in reports if r.decision_error), None)
            notes.append(f"{UNAVAILABLE_DECISION}: {first_err}" if first_err else UNAVAILABLE_DECISION)

    narrative = None
    if ai or explain:
        from .decision.cache import DiskCache
        from .llm.explain import explain as run_explain
        from .llm.providers import resolve_ai_provider

        llm_prov = resolve_ai_provider(ai_provider, ai_model)
        if llm_prov is None:
            notes.append("[ai: no provider configured (--ai-provider, $HYGIENE_AI_PROVIDER, or $OPENROUTER_API_KEY)]")
        else:
            narrative = run_explain(reports, llm_prov, ai_max_repos, ai_redact_paths, DiskCache("llm"))
            if narrative is None:
                notes.append("[ai: unavailable, showing deterministic output]")

    if json_out:
        sys.stdout.write(render.to_json(
            [r for r in reports if not only_issues or r.final_severity != Severity.CLEAN], str(base)) + "\n")
    else:
        dec_label, sum_label, llm_label = _status_chips(
            "none" if not enabled else decision_provider, decision_model, ai_provider, ai_model
        )
        ui.render_banner(
            console, root=str(base), decision_label=dec_label, summarizer_label=sum_label, llm_label=llm_label
        )
        ui.render_kpis(reports, console)
        render.render_table(reports, only_issues, console=console, threshold=decision_threshold, root=str(base))
        if narrative:
            typer.echo("\n" + narrative)
    for n in notes:
        err.print(n, style="dim", markup=False, highlight=False)

    worst = max((r.final_severity for r in reports), key=lambda s: s.rank, default=Severity.CLEAN)
    raise typer.Exit(EXIT[worst])


# ---- commit ----------------------------------------------------------------
@commit_app.command("commit")
def commit(
    repo: Path = typer.Argument(..., help="Repo path"),
    staged_only: bool = typer.Option(False, "--staged-only"),
    include: str = typer.Option("", "--include", help="Comma-separated explicit paths to stage"),
    exclude: str = typer.Option("", "--exclude", help="Acknowledge untracked secret files to leave out"),
    message: Optional[str] = typer.Option(None, "--message", "-m"),
    message_ai: Optional[bool] = typer.Option(None, "--message-ai/--no-message-ai"),
    ai_provider: Optional[str] = typer.Option(None, "--ai-provider"),
    ai_model: Optional[str] = typer.Option(None, "--ai-model"),
    intent: Optional[str] = typer.Option(None, "--intent"),
    force_context: bool = typer.Option(False, "--force-context"),
    override_with_reason: Optional[str] = typer.Option(None, "--override-with-reason"),
    decision: Optional[bool] = typer.Option(None, "--decision/--no-decision"),
    decision_provider: str = typer.Option("openrouter", "--decision-provider"),
    decision_model: Optional[str] = typer.Option(None, "--decision-model"),
    decision_threshold: float = typer.Option(0.85, "--decision-threshold"),
    decision_timeout: float = typer.Option(15.0, "--decision-timeout"),
    yes: bool = typer.Option(False, "--yes", "-y"),
):
    from rich.console import Console

    from . import context as context_mod, gitx, ui
    from .decision import assess, is_blocked
    from .decision.cache import DiskCache
    from .llm import commit_msg
    from .llm.providers import resolve_ai_provider
    from .mutate import commit as mc, guards, push as mp

    config_mod.load_into_env()
    console = Console()
    repo = repo.expanduser().resolve()
    paths = [p.strip() for p in include.split(",") if p.strip()]
    excluded = {e.strip() for e in exclude.split(",") if e.strip()}

    try:
        report, warnings = mc.validate_commit_preconditions(
            repo, include=paths or None, staged_only=staged_only,
            force_context=force_context, excluded=excluded,
        )
    except (guards.GuardError, gitx.GitError) as e:
        typer.secho(f"refused: {e}", fg="red", err=True)
        raise typer.Exit(2)

    for w in warnings:
        typer.secho(f"warning: {w}", fg="yellow", err=True)

    enabled, dec_prov, dec_note = _resolve_decision(decision, decision_provider, decision_model, decision_timeout)
    need_ai_msg = (not message) and (message_ai is not False)
    ctx = None
    if enabled or need_ai_msg:
        ctx = context_mod.build_context(repo, report, mode="commit", include=paths or None)

    if dec_note:
        typer.echo(dec_note, err=True)
    elif enabled and dec_prov is not None and ctx is not None:
        assess(report, dec_prov, mode="commit", context=ctx, threshold=decision_threshold, cache=DiskCache("decision"))
        d = report.commit_decision
        if d is None:
            msg = f"{UNAVAILABLE_DECISION}: {report.decision_error}" if report.decision_error else UNAVAILABLE_DECISION
            typer.echo(msg, err=True)
        else:
            ui.render_verdict_panel(report, ctx, console, threshold=decision_threshold)
            if is_blocked(d, decision_threshold):
                if not override_with_reason:
                    typer.secho(
                        'refused: decision layer blocks this commit (use --override-with-reason "...")',
                        fg="red", err=True,
                    )
                    raise typer.Exit(2)
                mp.log_override(repo, override_with_reason, action="commit")
                typer.echo(f"override logged: {override_with_reason}")
            elif d.choice == "caution":
                typer.secho("warning: decision layer flagged this commit as caution", fg="yellow", err=True)

    msg_source = "manual"
    if not message:
        llm_prov = None
        if message_ai is not False:
            llm_prov = resolve_ai_provider(ai_provider, ai_model)
        message, msg_source = commit_msg.suggest_with_source(repo, llm_prov, intent, context=ctx)
        ui.render_commit_preview(
            ctx.files if ctx is not None else [], ctx.diff_stat if ctx is not None else "",
            message, msg_source, console,
        )

    try:
        cmds = mc.plan_commit(
            repo, include=paths or None, staged_only=staged_only, message=message,
            force_context=force_context, excluded=excluded,
        )
    except (guards.GuardError, gitx.GitError) as e:
        typer.secho(f"refused: {e}", fg="red", err=True)
        raise typer.Exit(2)

    typer.echo("would run:" if not yes else "running:")
    for c in cmds:
        typer.echo("  " + " ".join(_q(x) for x in c))
    if not yes:
        if sys.stdin.isatty() and typer.confirm("execute?"):
            pass
        else:
            typer.echo("dry-run (pass --yes to execute)")
            raise typer.Exit(0)
    sha = mc.execute(repo, cmds)
    typer.echo(f"committed: HEAD {sha}")


# ---- push ------------------------------------------------------------------
@push_app.command("push")
def push(
    repo: Path = typer.Argument(..., help="Repo path"),
    branch: str = typer.Option(..., "--branch"),
    new_branch: Optional[str] = typer.Option(None, "--new-branch"),
    set_upstream: bool = typer.Option(False, "--set-upstream"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    yes: bool = typer.Option(False, "--yes", "-y"),
    allow_protected: bool = typer.Option(False, "--allow-protected"),
    override_with_reason: Optional[str] = typer.Option(None, "--override-with-reason"),
    decision: Optional[bool] = typer.Option(None, "--decision/--no-decision"),
    decision_provider: str = typer.Option("openrouter", "--decision-provider"),
    decision_model: Optional[str] = typer.Option(None, "--decision-model"),
    decision_threshold: float = typer.Option(0.85, "--decision-threshold"),
    decision_timeout: float = typer.Option(15.0, "--decision-timeout"),
):
    from rich.console import Console

    from . import context as context_mod, gitx, ui
    from .decision import assess, is_blocked
    from .decision.cache import DiskCache
    from .mutate import guards, push as mp
    from .scan import scan_one

    config_mod.load_into_env()
    console = Console()
    repo = repo.expanduser().resolve()
    report = scan_one(repo)
    try:
        cmd, warnings = mp.plan_push(
            repo, report, branch, new_branch=new_branch,
            set_upstream=set_upstream, allow_protected=allow_protected,
        )
        remote = mp.remote_for(repo, branch)
    except (guards.GuardError, gitx.GitError) as e:
        typer.secho(f"refused: {e}", fg="red", err=True)
        raise typer.Exit(2)

    enabled, dec_prov, dec_note = _resolve_decision(decision, decision_provider, decision_model, decision_timeout)
    if dec_note:
        typer.echo(dec_note, err=True)
    elif enabled and dec_prov is not None:
        ctx = context_mod.build_context(repo, report, mode="push")
        assess(report, dec_prov, mode="push", context=ctx, threshold=decision_threshold, cache=DiskCache("decision"))
        d = report.push_decision
        if d is None:
            msg = f"{UNAVAILABLE_DECISION}: {report.decision_error}" if report.decision_error else UNAVAILABLE_DECISION
            typer.echo(msg, err=True)
        else:
            ui.render_verdict_panel(report, ctx, console, threshold=decision_threshold)
            if is_blocked(d, decision_threshold):
                if not override_with_reason:
                    typer.secho(
                        'refused: decision layer blocks this push (use --override-with-reason "...")',
                        fg="red", err=True,
                    )
                    raise typer.Exit(2)
                mp.log_override(repo, override_with_reason, action="push")
                typer.echo(f"override logged: {override_with_reason}")
            elif d.choice == "caution":
                warnings = [*warnings, "decision layer flagged this push as caution"]

    ui.render_push_preview(branch, new_branch or branch, remote, cmd, warnings, console)
    if dry_run or not yes:
        if dry_run or not (sys.stdin.isatty() and typer.confirm("execute?")):
            typer.echo("dry-run (pass --yes to execute)")
            raise typer.Exit(0)
    out = mp.execute(repo, cmd)
    typer.echo(out)


def _q(s: str) -> str:
    return shlex.quote(s)


def main() -> None:
    config_mod.load_into_env()
    argv = sys.argv[1:]
    if not argv:
        try:
            _interactive()
        except Exception as exc:
            typer.secho(f"error: {exc}", fg="red", err=True)
            if getattr(sys, "frozen", False):
                input("Press Enter to close...")
            raise
    elif argv[0] == "commit":
        sys.argv = [sys.argv[0], *argv[1:]]
        commit_app(prog_name="hygiene")
    elif argv[0] == "push":
        sys.argv = [sys.argv[0], *argv[1:]]
        push_app(prog_name="hygiene")
    elif argv[0] == "scan":
        sys.argv = [sys.argv[0], *argv[1:]]
        scan_app(prog_name="hygiene")
    elif argv[0] == "setup":
        sys.argv = [sys.argv[0], *argv[1:]]
        setup_app(prog_name="hygiene")
    elif argv[0] == "install":
        sys.argv = [sys.argv[0], *argv[1:]]
        install_app(prog_name="hygiene")
    else:
        scan_app(prog_name="hygiene")


if __name__ == "__main__":
    main()
