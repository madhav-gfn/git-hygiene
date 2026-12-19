"""Rich terminal UI components for git-hygiene (adaptive UTF-8 / ASCII glyphs)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from .decision.base import is_blocked
from .model import DecisionResult, RepoReport, Severity
from .scan import tildify

if TYPE_CHECKING:
    from .context import RepoContext

ACCENT = "#38bdf8"
AI_COLOR = "#a855f7"
SAFE_COLOR = "#22c55e"
WARN_COLOR = "#eab308"
CRIT_COLOR = "#ef4444"
MUTED = "bright_black"


@dataclass(frozen=True)
class Glyphs:
    ok: str
    warn: str
    crit: str
    dot: str
    bar_fill: str
    bar_empty: str
    arrow: str
    dash: str
    rule: str


_UTF8 = Glyphs(ok="✓", warn="▲", crit="✖", dot="●", bar_fill="█", bar_empty="░", arrow="→", dash="—", rule="─")
_ASCII = Glyphs(ok="+", warn="!", crit="X", dot="*", bar_fill="#", bar_empty="-", arrow="->", dash="--", rule="-")


def glyphs_for_encoding(encoding: str | None) -> Glyphs:
    return _UTF8 if (encoding or "").lower().startswith("utf") else _ASCII


def glyphs(console: Console | None = None) -> Glyphs:
    c = console or Console()
    enc = getattr(c, "_encoding_override", None) or getattr(c, "encoding", None)
    return glyphs_for_encoding(enc)


def confidence_bar(conf: float, console: Console | None = None, width: int = 10) -> str:
    g = glyphs(console)
    clamped = max(0.0, min(1.0, conf))
    filled = int(round(clamped * width))
    return g.bar_fill * filled + g.bar_empty * (width - filled)


def decision_badge(d: DecisionResult | None, console: Console | None = None, threshold: float = 0.85) -> str:
    g = glyphs(console)
    if d is None:
        return f"[{MUTED}]{g.dash}[/]"
    if is_blocked(d, threshold):
        conf = d.bool_confidence if (d.bool_ is False and d.choice != "block" and d.bool_confidence is not None) else d.confidence
        return f"[bold {CRIT_COLOR}]{g.crit} BLOCK {int(round(conf * 100))}%[/]"
    if d.choice == "caution":
        return f"[bold {WARN_COLOR}]{g.warn} CAUTION {int(round(d.confidence * 100))}%[/]"
    return f"[bold {SAFE_COLOR}]{g.ok} SAFE {int(round(d.confidence * 100))}%[/]"


def severity_badge(sev: Severity, console: Console | None = None) -> str:
    g = glyphs(console)
    if sev == Severity.CRITICAL:
        return f"[bold white on {CRIT_COLOR}] CRIT [/]"
    if sev == Severity.WARN:
        return f"[bold black on {WARN_COLOR}] WARN [/]"
    if sev == Severity.INFO:
        return f"[bold black on {ACCENT}] INFO [/]"
    return f"[bold {SAFE_COLOR}]{g.ok} OK[/]"


def render_banner(
    console: Console,
    *,
    root: str,
    decision_label: str,
    summarizer_label: str,
    llm_label: str,
) -> None:
    g = glyphs(console)
    line = Text()
    line.append(" GIT HYGIENE ", style=f"bold black on {ACCENT}")
    line.append(f"  {tildify(root)}\n", style="bold white")
    dec_style = AI_COLOR if decision_label != "off" else MUTED
    llm_style = SAFE_COLOR if llm_label != "template" else MUTED
    line.append(f"{g.dot} NEMOTRON ", style=f"bold {dec_style}")
    line.append(f"{decision_label}", style=dec_style)
    line.append(f"   {g.dot} SUMMARIZER ", style=f"bold {ACCENT}")
    line.append(f"{summarizer_label}", style=ACCENT)
    line.append(f"   {g.dot} LLM ", style=f"bold {llm_style}")
    line.append(f"{llm_label}", style=llm_style)
    console.print(Panel(line, box=box.ROUNDED, border_style=MUTED, padding=(0, 1)))


def render_kpis(reports: list[RepoReport], console: Console) -> None:
    total = len(reports)
    clean = sum(1 for r in reports if r.final_severity == Severity.CLEAN)
    warn = sum(1 for r in reports if r.final_severity == Severity.WARN)
    crit = sum(1 for r in reports if r.final_severity == Severity.CRITICAL)
    unpushed = sum(1 for r in reports if r.ahead > 0)
    secrets = sum(len(r.secret_files) for r in reports)

    items = [
        ("REPOS", str(total), "bold white"),
        ("CLEAN", str(clean), f"bold {SAFE_COLOR}"),
        ("WARN", str(warn), f"bold {WARN_COLOR}" if warn else MUTED),
        ("CRIT", str(crit), f"bold {CRIT_COLOR}" if crit else MUTED),
        ("UNPUSHED", str(unpushed), f"bold {ACCENT}" if unpushed else MUTED),
        ("SECRETS", str(secrets), f"bold {CRIT_COLOR}" if secrets else MUTED),
    ]
    grid = Table.grid(expand=True, padding=(0, 1))
    for _ in items:
        grid.add_column(ratio=1)
    cells = [
        Panel(
            Text.assemble((f"{val}\n", style), (label, f"dim")),
            box=box.ROUNDED,
            border_style=MUTED,
            padding=(0, 1),
        )
        for label, val, style in items
    ]
    grid.add_row(*cells)
    console.print(grid)


def render_repo_card(report: RepoReport, console: Console) -> None:
    g = glyphs(console)
    branch = report.branch or g.dash
    sync = f"+{report.ahead}/-{report.behind}" if (report.ahead or report.behind) else f"synced"
    title = Text.assemble(
        (f" {tildify(report.path)} ", "bold white"),
        (f" {g.arrow} ", MUTED),
        (branch, f"bold {ACCENT}"),
    )
    grid = Table.grid(padding=(0, 3))
    grid.add_column(style="dim")
    grid.add_column()
    grid.add_row("Severity", severity_badge(report.final_severity, console))
    grid.add_row("Sync / State", f"{sync}  ({report.state.value})")
    grid.add_row("Worktree", f"{report.staged} staged  {g.dot}  {report.unstaged} unstaged  {g.dot}  {report.untracked} untracked")
    if report.stash_count:
        grid.add_row("Stashes", f"{report.stash_count} (oldest {report.oldest_stash_seconds // 86400}d)")
    if report.secret_files:
        grid.add_row("Secrets", f"[bold {CRIT_COLOR}]{', '.join(report.secret_files)}[/]")
    if report.impact and (report.impact.files_changed or report.impact.touched_areas):
        imp = report.impact
        areas = ", ".join(imp.touched_areas[:6]) if imp.touched_areas else g.dash
        grid.add_row("Impact", f"{imp.files_changed} files  +{imp.insertions}/-{imp.deletions}  areas: {areas}")
    if report.issues:
        grid.add_row("Issues", ", ".join(report.issues))
    console.print(Panel(grid, title=title, title_align="left", box=box.ROUNDED, border_style=ACCENT, padding=(0, 1)))


def _verdict_block(label: str, d: DecisionResult | None, console: Console, threshold: float) -> Text:
    g = glyphs(console)
    t = Text()
    t.append(f"{label}\n", style="bold white")
    if d is None:
        t.append(f"{g.dash} not evaluated", style=MUTED)
        return t
    blocked = is_blocked(d, threshold)
    if blocked:
        conf = d.bool_confidence if (d.bool_ is False and d.choice != "block" and d.bool_confidence is not None) else d.confidence
        style = CRIT_COLOR
        head = f"{g.crit} BLOCK"
    elif d.choice == "caution":
        conf = d.confidence
        style = WARN_COLOR
        head = f"{g.warn} CAUTION"
    else:
        conf = d.confidence
        style = SAFE_COLOR
        head = f"{g.ok} SAFE"
    t.append(f"{head}  ", style=f"bold {style}")
    t.append(f"{confidence_bar(conf, console)} {int(round(conf * 100))}%\n", style=style)
    if d.bool_ is not None:
        bconf = d.bool_confidence if d.bool_confidence is not None else d.confidence
        b_label = "yes" if d.bool_ else "no"
        b_style = SAFE_COLOR if d.bool_ else CRIT_COLOR
        t.append(f"safe-to-{label.lower()}: ", style="dim")
        t.append(f"{b_label} ({int(round(bconf * 100))}%)", style=b_style)
    return t


def render_verdict_panel(
    report: RepoReport,
    ctx: RepoContext | None,
    console: Console,
    threshold: float = 0.85,
) -> None:
    grid = Table.grid(expand=True, padding=(0, 2))
    grid.add_column(ratio=1)
    grid.add_column(ratio=1)
    grid.add_row(
        _verdict_block("COMMIT", report.commit_decision, console, threshold),
        _verdict_block("PUSH", report.push_decision, console, threshold),
    )
    meta_chips: list[str] = []
    if ctx is not None:
        if ctx.diff_summary_source:
            meta_chips.append(f"diff summary: {ctx.diff_summary_source}")
        if ctx.readme_summary_source:
            meta_chips.append(f"readme summary: {ctx.readme_summary_source}")
        if ctx.redacted_files:
            meta_chips.append(f"redacted files: {len(ctx.redacted_files)}")
        if ctx.inline_redactions:
            meta_chips.append(f"inline redacted: {ctx.inline_redactions}")
    subtitle = "  |  ".join(meta_chips) if meta_chips else "nemotron 3.5 decision"
    border = AI_COLOR
    if is_blocked(report.commit_decision, threshold) or is_blocked(report.push_decision, threshold):
        border = CRIT_COLOR
    elif (report.commit_decision and report.commit_decision.choice == "caution") or (
        report.push_decision and report.push_decision.choice == "caution"
    ):
        border = WARN_COLOR
    console.print(
        Panel(
            grid,
            title=f"[bold {AI_COLOR}]NEMOTRON VERDICT[/]",
            subtitle=f"[dim]{subtitle}[/]",
            title_align="left",
            box=box.ROUNDED,
            border_style=border,
            padding=(0, 1),
        )
    )
    if report.decision_error and report.commit_decision is None and report.push_decision is None:
        console.print(f"[{WARN_COLOR}]Decision unavailable:[/] {report.decision_error}")


def render_commit_preview(
    files: list[str],
    diff_stat: str,
    message: str,
    source: str,
    console: Console,
) -> None:
    src_style = SAFE_COLOR if source != "template" else MUTED
    body = Table.grid(padding=(0, 1))
    body.add_column(style="dim", no_wrap=True)
    body.add_column()
    body.add_row("Files", ", ".join(files[:12]) + (f" (+{len(files) - 12} more)" if len(files) > 12 else ""))
    if diff_stat.strip():
        stat_lines = diff_stat.strip().splitlines()
        body.add_row("Stat", stat_lines[-1] if len(stat_lines) > 1 else stat_lines[0])
    body.add_row("Message", Text(message, style="bold white"))
    console.print(
        Panel(
            body,
            title="[bold]COMMIT PREVIEW[/]",
            subtitle=f"[{src_style}]source: {source}[/]",
            title_align="left",
            box=box.ROUNDED,
            border_style=SAFE_COLOR if source != "template" else ACCENT,
            padding=(0, 1),
        )
    )


def render_push_preview(
    branch: str,
    dst: str,
    remote: str,
    cmd: list[str],
    warnings: list[str],
    console: Console,
) -> None:
    g = glyphs(console)
    body = Table.grid(padding=(0, 1))
    body.add_column(style="dim", no_wrap=True)
    body.add_column()
    body.add_row("Refspec", f"{branch} {g.arrow} {dst} @ {remote}")
    body.add_row("Command", " ".join(cmd))
    for w in warnings:
        body.add_row("Warning", f"[bold {WARN_COLOR}]{w}[/]")
    console.print(
        Panel(
            body,
            title="[bold]PUSH PREVIEW[/]",
            title_align="left",
            box=box.ROUNDED,
            border_style=WARN_COLOR if warnings else ACCENT,
            padding=(0, 1),
        )
    )


def render_context_preview(ctx: RepoContext, console: Console) -> None:
    chips = [
        f"mode: {ctx.mode}",
        f"files: {len(ctx.files)}",
        f"redacted files: {len(ctx.redacted_files)}",
        f"inline redacted: {ctx.inline_redactions}",
    ]
    if ctx.diff_summary_source:
        chips.append(f"diff summary: {ctx.diff_summary_source}")
    if ctx.readme_summary_source:
        chips.append(f"readme summary: {ctx.readme_summary_source}")
    console.print(
        Panel(
            "  |  ".join(chips),
            title="[bold]REDACTED CONTEXT SENT TO MODELS[/]",
            title_align="left",
            box=box.ROUNDED,
            border_style=AI_COLOR,
            padding=(0, 1),
        )
    )
    if ctx.readme:
        console.print(Panel(ctx.readme[:1200], title="[dim]README[/]", box=box.ROUNDED, border_style=MUTED))
    if ctx.diff:
        snippet = ctx.diff[:4000]
        if len(ctx.diff) > 4000:
            snippet += "\n... [preview clipped at 4000 chars]"
        console.print(
            Panel(
                Syntax(snippet, "diff", theme="ansi_dark", word_wrap=True),
                title="[dim]DIFF[/]",
                box=box.ROUNDED,
                border_style=MUTED,
            )
        )
    else:
        console.print("[dim]No diff content available for this mode.[/]")
