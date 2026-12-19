from __future__ import annotations

import httpx

from git_hygiene import summarize


class _FakeResp:
    def __init__(self, text: str, status: int = 200):
        self._text = text
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "err",
                request=httpx.Request("POST", "http://x"),
                response=httpx.Response(self.status_code),
            )

    def json(self):
        return {"choices": [{"message": {"content": self._text}}]}


def test_small_text_not_summarized(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("should not call local server")

    monkeypatch.setattr(httpx, "post", boom)
    diff_out, diff_sum = summarize.summarize_diff("diff --git a/x b/x\n+hello", max_chars=200)
    rd_out, rd_sum = summarize.summarize_readme("# Repo\nSmall readme.", max_chars=200)
    assert not diff_sum and "+hello" in diff_out
    assert not rd_sum and "Small readme." in rd_out


def test_large_diff_uses_local_openai_server_and_chunks(monkeypatch):
    seen_urls: list[str] = []
    seen_payloads: list[dict] = []

    def fake_post(url, headers=None, json=None, timeout=None):
        seen_urls.append(url)
        seen_payloads.append(json)
        return _FakeResp("Modified function foo; added debug print.")

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setenv("HYGIENE_LOCAL_BASE_URL", "http://localhost:1234/v1/")
    monkeypatch.setenv("HYGIENE_LOCAL_MODEL", "qwen2.5-coder:3b")

    big_diff = (
        "diff --git a/a.py b/a.py\n@@ -1,2 +1,20 @@\n" + "+def foo():\n+    pass\n" * 60
        + "diff --git a/b.py b/b.py\n@@ -1,2 +1,20 @@\n" + "+def bar():\n+    print('dbg')\n" * 60
    )
    out, src = summarize.summarize_diff_with_source(big_diff, max_chars=400)
    assert src == "local"
    assert len(out) <= 400
    assert seen_urls and all(u == "http://localhost:1234/v1/chat/completions" for u in seen_urls)
    assert seen_payloads[0]["model"] == "qwen2.5-coder:3b"
    assert len(seen_payloads) >= 2


def test_large_diff_falls_back_to_extractive_on_connect_error(monkeypatch):
    def fail(*a, **kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "post", fail)
    big_diff = (
        "diff --git a/app.py b/app.py\n"
        "@@ -1,5 +1,50 @@\n"
        "+def authenticate_user(token):\n"
        "+    # TODO: remove debug bypass\n"
        "+    print('debug token')\n"
        + "+    x = 1\n" * 120
    )
    out, src = summarize.summarize_diff_with_source(big_diff, diff_stat=" app.py | 123 +++", max_chars=350)
    assert src == "extractive"
    assert len(out) <= 350
    assert "app.py | 123 +++" in out
    assert "def authenticate_user" in out or "TODO" in out


def test_large_readme_fallback_keeps_headings(monkeypatch):
    def fail(*a, **kw):
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(httpx, "post", fail)
    readme = (
        "# My Service\nFast API backend.\n"
        + ("Filler detail.\n" * 100)
        + "\n## Commit Guidelines\nUse conventional commits.\n"
    )
    out, src = summarize.summarize_readme_with_source(readme, max_chars=260)
    assert src == "extractive"
    assert len(out) <= 260
    assert "# My Service" in out
    assert "## Commit Guidelines" in out


def test_chunk_diff_splits_single_huge_hunk():
    huge = "diff --git a/a.py b/a.py\n@@ -1 +1,500 @@\n" + ("+line_content_1234567890\n" * 100)
    chunks = summarize.chunk_diff(huge, chunk_size=300)
    assert len(chunks) > 1
    assert all(len(c) <= 300 for c in chunks)


def test_context_discovers_readme_and_scrubs_inline_secrets(with_remote):
    from git_hygiene import context, scan
    from conftest import git

    (with_remote / "readme.md").write_text(
        "# Demo Project\nUses Bearer my.secret.jwt.token123\n", encoding="utf-8"
    )
    key_block = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEAtestline1\n"
        "MIIEowIBAAKCAQEAtestline2\n"
        "-----END RSA PRIVATE KEY-----\n"
    )
    (with_remote / "app.py").write_text(
        "API = 'sk-abcdefghijklmnopqrstuvwxyz1234'\n"
        "GH = 'ghp_1234567890abcdefghij123456'\n"
        "AWS = 'AKIAIOSFODNN7EXAMPLE'\n"
        "password = 'supersecretpassword'\n"
        'api_key = "anothersecretvalue"\n'
        + key_block,
        encoding="utf-8",
    )
    git(with_remote, "add", "app.py", "readme.md")
    rep = scan.scan_one(with_remote)
    ctx = context.build_context(with_remote, rep, mode="commit", summarize=False)

    assert "# Demo Project" in ctx.readme
    assert "my.secret.jwt.token123" not in ctx.readme
    for secret in (
        "sk-abcdefghijklmnopqrstuvwxyz1234",
        "ghp_1234567890abcdefghij123456",
        "AKIAIOSFODNN7EXAMPLE",
        "supersecretpassword",
        "anothersecretvalue",
        "MIIEowIBAAKCAQEAtestline1",
    ):
        assert secret not in ctx.diff
    assert "[REDACTED_SECRET]" in ctx.diff
    assert ctx.inline_redactions >= 7


def test_context_suppresses_secret_files_renames_and_windows_paths():
    from git_hygiene import context, scan

    assert scan.is_secret(r"config\id_rsa", scan.DEFAULT_SECRET_GLOBS)
    assert scan.is_secret(r"home\.aws\credentials", scan.DEFAULT_SECRET_GLOBS)

    raw_diff = (
        "diff --git a/.env b/safe.txt\n"
        "similarity index 100%\n"
        "rename from .env\n"
        "rename to safe.txt\n"
        "+DB_PASS=real_secret\n"
        "diff --git a/assets/logo.png b/assets/logo.png\n"
        "Binary files /dev/null and b/assets/logo.png differ\n"
        "diff --git a/main.py b/main.py\n"
        "@@ -1 +1 @@\n"
        "-old()\n"
        "+new()\n"
    )
    redacted, files = context._redact_diff_files(raw_diff, scan.DEFAULT_SECRET_GLOBS)
    assert "real_secret" not in redacted
    assert "[REDACTED SECRET FILE DIFF:" in redacted
    assert ".env" in files
    assert "[BINARY FILE CHANGED: assets/logo.png]" in redacted
    assert "+new()" in redacted


def test_context_commit_include_on_empty_repo_and_binary_preview(tmp_path):
    from conftest import git, new_repo
    from git_hygiene import context, scan

    repo = new_repo(tmp_path, "empty")
    (repo / "hello.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    (repo / "bin.dat").write_bytes(b"\x00\x01\x02\x03")
    (repo / ".env.local").write_text("TOKEN=secret123\n", encoding="utf-8")
    rep = scan.scan_one(repo)
    ctx = context.build_context(
        repo,
        rep,
        mode="commit",
        include=["hello.py", "bin.dat", ".env.local", "../outside.txt"],
        summarize=False,
    )
    assert "def greet():" in ctx.diff
    assert "[BINARY FILE CHANGED: bin.dat]" in ctx.diff
    assert "secret123" not in ctx.diff
    assert ".env.local" in ctx.redacted_files
    assert "outside.txt" not in ctx.diff


def test_context_commit_include_does_not_duplicate_staged(with_remote):
    from conftest import git
    from git_hygiene import context, scan

    (with_remote / "a.txt").write_text("updated content\n", encoding="utf-8")
    git(with_remote, "add", "a.txt")
    rep = scan.scan_one(with_remote)
    ctx = context.build_context(with_remote, rep, mode="commit", include=["a.txt"], summarize=False)
    assert ctx.diff.count("diff --git a/a.txt b/a.txt") == 1


def test_context_push_uses_three_dot_diff_against_merge_base(tmp_path):
    import subprocess
    from conftest import ENV, commit, git, new_repo
    from git_hygiene import context, scan

    bare = tmp_path / "r.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "feat", str(bare)], check=True, env=ENV)
    w1 = new_repo(tmp_path, "w1", branch="feat")
    commit(w1, "base.txt", "base\n", "base")
    git(w1, "remote", "add", "origin", str(bare))
    git(w1, "push", "-q", "-u", "origin", "feat")

    w2 = tmp_path / "w2"
    subprocess.run(["git", "clone", "-q", str(bare), str(w2)], check=True, env=ENV)
    commit(w2, "upstream_only.txt", "from remote\n", "remote commit")
    git(w2, "push", "-q", "origin", "feat")

    git(w1, "fetch", "-q", "origin")
    commit(w1, "local_only.txt", "from local\n", "local commit")

    rep = scan.scan_one(w1)
    ctx = context.build_context(w1, rep, mode="push", summarize=False)
    assert "local_only.txt" in ctx.diff
    assert "upstream_only.txt" not in ctx.diff

