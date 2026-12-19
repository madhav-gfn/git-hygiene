import os
import subprocess
from pathlib import Path

import pytest

ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def git(d, *args, env=None):
    return subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True, text=True,
                          env={**ENV, **(env or {})}).stdout.strip()


def new_repo(tmp: Path, name="repo", branch="feat") -> Path:
    d = tmp / name
    d.mkdir(parents=True)
    git(d, "init", "-q", "-b", branch)
    return d


def commit(d: Path, fname="a.txt", content="x", msg="c", env=None):
    p = d / fname
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    git(d, "add", "--", fname)
    git(d, "commit", "-q", "-m", msg, env=env)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "_cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "_state"))
    monkeypatch.setattr("git_hygiene.mutate.push.user_log_dir", lambda app: str(tmp_path / "_state" / app))
    monkeypatch.setattr("git_hygiene.decision.cache.user_cache_dir", lambda app: str(tmp_path / "_cache" / app))
    monkeypatch.setattr("git_hygiene.config.user_config_dir", lambda app, appauthor=False: str(tmp_path / "_config" / app))
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    for var in (
        "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
        "OLLAMA_HOST",
        "HYGIENE_AI_PROVIDER", "HYGIENE_AI_MODEL",
        "HYGIENE_DECISION_MODEL", "HYGIENE_LOCAL_BASE_URL",
        "HYGIENE_LOCAL_MODEL", "HYGIENE_LOCAL_API_KEY",
        "HYGIENE_MAX_DIFF_CHARS", "HYGIENE_MAX_README_CHARS",
        "HYGIENE_LOCAL_TIMEOUT",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def with_remote(tmp_path):
    """Repo on branch 'feat' tracking a bare remote, one commit pushed."""
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "feat", str(bare)], check=True, env=ENV)
    d = new_repo(tmp_path, "work")
    commit(d)
    git(d, "remote", "add", "origin", str(bare))
    git(d, "push", "-q", "-u", "origin", "feat")
    return d
