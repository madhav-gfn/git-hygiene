from __future__ import annotations

import io
import json

import httpx
from rich.console import Console
from typer.testing import CliRunner

from conftest import commit, git
from git_hygiene import cli, context, render, scan, ui
from git_hygiene.decision.fake import FakeProvider
from git_hygiene.model import DecisionResult, RepoReport, Severity

runner = CliRunner()


def _buf_console(encoding: str = "utf-8", width: int = 120):
    buf = io.StringIO()
    c = Console(file=buf, force_terminal=False, width=width, color_system=None)
    # Override encoding property cleanly for testing cp1252 vs utf-8 glyphs.
    c._encoding_override = encoding  # type: ignore[attr-defined]
    return c, buf


def test_glyphs_utf8_and_cp1252():
    buf = io.StringIO()
    c1 = Console(file=buf, force_terminal=False, color_system=None)
    assert ui.glyphs_for_encoding("utf-8").bar_fill == "█"
    assert ui.glyphs_for_encoding("cp1252").bar_fill == "#"
    assert ui.glyphs_for_encoding("cp1252").dash == "--"
    assert ui.glyphs_for_encoding("utf-8").dash == "—"
    assert ui.glyphs(c1) is not None


def test_banner_kpis_and_verdict_panel(with_remote):
    rep = scan.scan_one(with_remote)
    rep.commit_decision = DecisionResult(
        choice="safe", bool=False, confidence=0.92, bool_confidence=0.90, model="nvidia/nemotron-3.5-decision-8b:free"
    )
    rep.push_decision = DecisionResult(
        choice="caution", bool=True, confidence=0.74, bool_confidence=0.74, model="nvidia/nemotron-3.5-decision-8b:free"
    )
    rep.final_severity = Severity.WARN

    c, buf = _buf_console()
    ui.render_banner(c, root="~/code", decision_label="nemotron:free", summarizer_label="auto", llm_label="openrouter/free")
    ui.render_kpis([rep], c)
    ctx = context.RepoContext(
        mode="scan", metadata={}, readme="# Demo", diff="+x = 1",
        redacted_files=[".env"], inline_redactions=2, summarized_diff=True, diff_summary_source="extractive",
    )
    ui.render_verdict_panel(rep, ctx, c, threshold=0.85)
    out = buf.getvalue()

    assert "GIT HYGIENE" in out
    assert "NEMOTRON" in out
    assert "REPOS" in out and "WARN" in out
    # Blocked bool_=False at 0.90 >= 0.85 MUST render BLOCK, never green SAFE!
    assert "BLOCK" in out
    assert "CAUTION" in out
    assert "extractive" in out
    assert "redacted" in out.lower()


def test_decision_badge_blocked_precedence():
    c, _ = _buf_console()
    blocked_by_bool = DecisionResult(choice="safe", bool=False, confidence=0.95, bool_confidence=0.90)
    safe_below_thresh = DecisionResult(choice="safe", bool=False, confidence=0.95, bool_confidence=0.70)
    assert "BLOCK" in ui.decision_badge(blocked_by_bool, c, threshold=0.85)
    assert "SAFE" in ui.decision_badge(safe_below_thresh, c, threshold=0.85)
    assert "—" in ui.decision_badge(None, c) or "--" in ui.decision_badge(None, c)


def test_render_table_and_json_contract(with_remote):
    rep = scan.scan_one(with_remote)
    c, buf = _buf_console()
    render.render_table([rep], console=c)
    text_no_dec = buf.getvalue()
    assert "COMMIT" not in text_no_dec and "PUSH" not in text_no_dec
    assert " ? " not in text_no_dec

    js_raw = render.to_json([rep], str(with_remote))
    parsed = json.loads(js_raw)
    assert "decision" in parsed["repos"][0] and parsed["repos"][0]["decision"] is None
    assert "commit_decision" not in parsed["repos"][0]
    assert "push_decision" not in parsed["repos"][0]

    rep.commit_decision = DecisionResult(choice="safe", bool=True, confidence=0.93, bool_confidence=0.93)
    c2, buf2 = _buf_console()
    render.render_table([rep], console=c2)
    text_dec = buf2.getvalue()
    assert "COMMIT" in text_dec and "PUSH" in text_dec and "SAFE" in text_dec

    parsed2 = json.loads(render.to_json([rep], str(with_remote)))
    assert parsed2["repos"][0]["commit_decision"]["choice"] == "safe"
    assert "push_decision" not in parsed2["repos"][0]


def test_cli_scan_json_purity_and_missing_key_note(with_remote):
    res = runner.invoke(cli.scan_app, [str(with_remote), "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["version"] == 1 and len(data["repos"]) == 1

    # Forced --decision without OPENROUTER_API_KEY emits unavailable note even on clean repo
    res2 = runner.invoke(cli.scan_app, [str(with_remote), "--decision"])
    assert res2.exit_code == 0
    assert "decision: unavailable" in res2.output


def test_cli_commit_gating_and_override(with_remote, monkeypatch, tmp_path):
    (with_remote / "f.py").write_text("x = 1\n", encoding="utf-8")
    git(with_remote, "add", "f.py")

    # Offline commit with --no-decision --no-message-ai succeeds
    res_ok = runner.invoke(
        cli.commit_app, [str(with_remote), "--staged-only", "--no-decision", "--no-message-ai", "--yes"]
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert "committed:" in res_ok.output

    # Stage another file and test block verdict + override
    (with_remote / "g.py").write_text("y = 2\n", encoding="utf-8")
    git(with_remote, "add", "g.py")

    monkeypatch.setattr(
        cli, "_resolve_decision",
        lambda *a, **kw: (True, FakeProvider(commit_choice="block", commit_safe=False, confidence=0.92), None),
    )
    res_blk = runner.invoke(
        cli.commit_app, [str(with_remote), "--staged-only", "--decision", "--no-message-ai", "--yes"]
    )
    assert res_blk.exit_code == 2
    assert "refused" in res_blk.output.lower()

    res_ovr = runner.invoke(
        cli.commit_app,
        [str(with_remote), "--staged-only", "--decision", "--no-message-ai", "--override-with-reason", "urgent fix", "--yes"],
    )
    assert res_ovr.exit_code == 0, res_ovr.output
    logs = list((tmp_path / "_state").rglob("overrides.jsonl"))
    assert logs and '"action": "commit"' in logs[0].read_text(encoding="utf-8")


def test_cli_commit_bool_confidence_threshold(with_remote, monkeypatch):
    (with_remote / "h.py").write_text("z = 3\n", encoding="utf-8")
    git(with_remote, "add", "h.py")

    monkeypatch.setattr(
        cli, "_resolve_decision",
        lambda *a, **kw: (
            True, FakeProvider(commit_choice="safe", commit_safe=False, confidence=0.92, bool_confidence=0.90), None
        ),
    )
    r_block = runner.invoke(
        cli.commit_app,
        [str(with_remote), "--staged-only", "--decision", "--decision-threshold", "0.85", "--no-message-ai", "--yes"],
    )
    assert r_block.exit_code == 2

    # Distinct staged change so cache doesn't replay the prior FakeProvider verdict
    (with_remote / "h.py").write_text("z = 4\n", encoding="utf-8")
    git(with_remote, "add", "h.py")
    monkeypatch.setattr(
        cli, "_resolve_decision",
        lambda *a, **kw: (
            True, FakeProvider(commit_choice="safe", commit_safe=False, confidence=0.92, bool_confidence=0.70), None
        ),
    )
    r_allow = runner.invoke(
        cli.commit_app,
        [str(with_remote), "--staged-only", "--decision", "--decision-threshold", "0.85", "--no-message-ai", "--yes"],
    )
    assert r_allow.exit_code == 0, r_allow.output


def test_cli_push_gating_caution(with_remote, monkeypatch):
    commit(with_remote, "p.py", "print('ok')\n", "feat: p")

    monkeypatch.setattr(
        cli, "_resolve_decision",
        lambda *a, **kw: (True, FakeProvider(choice="caution", safe=True, confidence=0.80), None),
    )
    r_caution = runner.invoke(cli.push_app, [str(with_remote), "--branch", "feat", "--decision", "--yes"])
    assert r_caution.exit_code == 0, r_caution.output
    assert "caution" in r_caution.output.lower()


def test_cli_commit_auto_enables_openrouter(with_remote, monkeypatch):
    (with_remote / "auto.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    git(with_remote, "add", "auto.py")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-live-mock")
    calls = []

    class Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        if url.endswith("/decisions"):
            return Resp({
                "model": "nvidia/nemotron-3.5-decision-8b:free",
                "answers": {
                    "commit_risk": {"type": "choice", "choice": "safe", "probabilities": {"safe": 0.96, "caution": 0.03, "block": 0.01}},
                    "safe_to_commit": {"type": "noul", "noul": 0.97},
                },
            })
        return Resp({"choices": [{"message": {"content": "feat: add add helper"}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    r_auto = runner.invoke(cli.commit_app, [str(with_remote), "--staged-only", "--yes"])
    assert r_auto.exit_code == 0, r_auto.output
    assert any(u.endswith("/decisions") for u in calls)
    assert any(u.endswith("/chat/completions") for u in calls)
    assert "feat: add add helper" in r_auto.output
