import json

import pytest
from conftest import commit, git
from git_hygiene import scan
from git_hygiene.llm import commit_msg
from git_hygiene.llm.base import FakeLLM
from git_hygiene.llm.explain import explain, sanitized_input
from git_hygiene.mutate import commit as mc, guards, push as mp


def test_explain_input_sanitized(with_remote):
    (with_remote / "a.txt").write_text("PRIVATE-BODY")
    r = scan.scan_one(with_remote)
    p = FakeLLM("ok")
    assert explain([r], p) == "ok"
    assert "PRIVATE-BODY" not in p.calls[0][1]
    json.loads(p.calls[0][1])


def test_explain_failure_returns_none(with_remote):
    r = scan.scan_one(with_remote)
    assert explain([r], FakeLLM(raises=RuntimeError())) is None


def test_commit_msg_fallback(with_remote):
    (with_remote / "docs").mkdir()
    (with_remote / "docs" / "x.md").write_text("hi")
    git(with_remote, "add", "docs/x.md")
    assert commit_msg.suggest(with_remote, None).startswith("docs")
    assert commit_msg.suggest(with_remote, FakeLLM(raises=RuntimeError())).startswith("docs")
    assert commit_msg.suggest(with_remote, FakeLLM("feat: thing")) == "feat: thing"


def test_commit_dry_run_does_not_commit(with_remote):
    (with_remote / "a.txt").write_text("new")
    git(with_remote, "add", "a.txt")
    before = git(with_remote, "rev-parse", "HEAD")
    cmds = mc.plan_commit(with_remote, include=None, staged_only=True, message="m")
    assert cmds[-1][:2] == ["git", "commit"]
    assert git(with_remote, "rev-parse", "HEAD") == before  # planning never executes


def test_refuse_untracked_secret(with_remote):
    (with_remote / ".env").write_text("K=1")
    (with_remote / "a.txt").write_text("new")
    git(with_remote, "add", "a.txt")
    with pytest.raises(guards.GuardError, match="secret"):
        mc.plan_commit(with_remote, include=None, staged_only=True, message="m")
    # explicit acknowledgement allows commit; .env is still never staged
    cmds = mc.plan_commit(with_remote, include=None, staged_only=True, message="m", excluded={".env"})
    assert all(".env" not in " ".join(c) for c in cmds)


def test_refuse_staged_secret_and_blanket_add(with_remote):
    (with_remote / ".env").write_text("K=1")
    git(with_remote, "add", "-f", ".env")
    with pytest.raises(guards.GuardError):
        mc.plan_commit(with_remote, include=None, staged_only=True, message="m")
    for bad in (".", "-A"):
        with pytest.raises(guards.GuardError):
            guards.check_stage_paths([bad])
    with pytest.raises(guards.GuardError):
        guards.check_stage_paths(["config/id_rsa"])


def test_refuse_detached_commit_and_push(with_remote):
    git(with_remote, "checkout", "-q", "--detach")
    (with_remote / "a.txt").write_text("d")
    git(with_remote, "add", "a.txt")
    with pytest.raises(guards.GuardError, match="broken"):
        mc.plan_commit(with_remote, include=None, staged_only=True, message="m")
    with pytest.raises(guards.GuardError):
        mp.plan_push(with_remote, scan.scan_one(with_remote), "feat")


def test_protected_branch_push(tmp_path):
    from conftest import new_repo
    import subprocess
    bare = tmp_path / "r.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    d = new_repo(tmp_path, "w", branch="main")
    commit(d)
    git(d, "remote", "add", "origin", str(bare))
    git(d, "push", "-q", "-u", "origin", "main")
    commit(d, "b.txt", "2")
    rep = scan.scan_one(d)
    with pytest.raises(guards.GuardError, match="protected"):
        mp.plan_push(d, rep, "main")
    cmd, warns = mp.plan_push(d, rep, "main", allow_protected=True)
    assert warns and "--force" not in cmd
    cmd, _ = mp.plan_push(d, rep, "main", new_branch="feat/safe")
    assert cmd == ["git", "push", "--set-upstream", "origin", "main:feat/safe"]
    mp.execute(d, cmd)
    assert "feat/safe" in git(bare, "branch", "--list")


def test_never_force():
    for bad in ("--force", "-f", "--force-with-lease", "+main:main", "--mirror"):
        with pytest.raises(guards.GuardError):
            guards.assert_no_force(["push", "origin", bad])


def test_override_logged(with_remote, tmp_path):
    mp.log_override(with_remote, "because")
    logs = list((tmp_path / "_state").rglob("overrides.jsonl"))
    assert logs
    entry = json.loads(logs[0].read_text(encoding="utf-8").splitlines()[-1])
    assert entry["reason"] == "because" and entry["action"] == "push"

    mp.log_override(with_remote, "hotfix", action="commit")
    entry2 = json.loads(logs[0].read_text(encoding="utf-8").splitlines()[-1])
    assert entry2["reason"] == "hotfix" and entry2["action"] == "commit"


def test_openrouter_llm_provider_and_resolution(monkeypatch):
    import httpx
    from git_hygiene.llm.providers import DEFAULT_MODELS, OpenRouterLLMProvider, resolve_ai_provider

    assert DEFAULT_MODELS["openrouter"] == "openrouter/free"
    assert resolve_ai_provider(None, None) is None

    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    p = resolve_ai_provider(None, None)
    assert isinstance(p, OpenRouterLLMProvider) and p.model == "openrouter/free"
    assert resolve_ai_provider("none", None) is None

    monkeypatch.setenv("HYGIENE_AI_PROVIDER", "ollama")
    p_env = resolve_ai_provider(None, None)
    assert p_env.name == "ollama"
    p_flag = resolve_ai_provider("openrouter", "meta-llama/custom:free")
    assert p_flag.name == "openrouter" and p_flag.model == "meta-llama/custom:free"

    seen = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "feat: add widget"}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers
        seen["json"] = json
        return FakeResp()

    monkeypatch.setattr(httpx, "post", fake_post)
    assert p_flag.complete("sys", "usr", max_tokens=200) == "feat: add widget"
    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer or-key"
    assert seen["json"]["model"] == "meta-llama/custom:free"


def test_commit_msg_sends_redacted_diff_and_readme(with_remote):
    from git_hygiene import context

    (with_remote / "README.md").write_text("# Widget App\nFollow conventional commits.\n", encoding="utf-8")
    (with_remote / "widget.py").write_text(
        "def make_widget():\n    return 'sk-abcdefghijklmnopqrstuvwxyz1234'\n",
        encoding="utf-8",
    )
    git(with_remote, "add", "widget.py")
    p = FakeLLM("```text\nfeat(widget): add make_widget helper\n```")
    msg, src = commit_msg.suggest_with_source(with_remote, p, intent="add widget")
    assert msg == "feat(widget): add make_widget helper"
    assert src == "fake"
    prompt_sent = p.calls[0][1]
    assert "Widget App" in prompt_sent
    assert "def make_widget()" in prompt_sent
    assert "sk-abcdefghijklmnopqrstuvwxyz1234" not in prompt_sent
    assert "[REDACTED_SECRET]" in prompt_sent
    assert "add widget" in prompt_sent

    rep = scan.scan_one(with_remote)
    ctx = context.build_context(with_remote, rep, mode="commit", summarize=False)
    tmpl, tmpl_src = commit_msg.suggest_with_source(with_remote, None, context=ctx)
    assert tmpl_src == "template" and "widget.py" in tmpl


def test_validate_commit_preconditions(with_remote):
    with pytest.raises(guards.GuardError, match="nothing staged"):
        mc.validate_commit_preconditions(with_remote, include=None, staged_only=True)
    (with_remote / "ok.txt").write_text("hi\n", encoding="utf-8")
    git(with_remote, "add", "ok.txt")
    rep, warnings = mc.validate_commit_preconditions(with_remote, include=None, staged_only=True)
    assert rep.staged == 1 and warnings == []

    git(with_remote, "checkout", "-q", "--detach")
    with pytest.raises(guards.GuardError, match="broken"):
        mc.validate_commit_preconditions(with_remote, include=None, staged_only=True)
