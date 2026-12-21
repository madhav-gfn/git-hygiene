from __future__ import annotations

import subprocess

from conftest import ENV, commit, git, new_repo
from git_hygiene import remote_check


def test_remote_check_no_remote(tmp_path):
    repo = new_repo(tmp_path, "solo", branch="main")
    commit(repo, "a.txt", "1\n", "init")
    st = remote_check.inspect_remotes(repo)
    assert st.has_remote is False
    assert st.summary == "No remote configured"


def test_remote_check_behind_diverged_and_default_main(tmp_path):
    bare = tmp_path / "r.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, env=ENV)

    w1 = new_repo(tmp_path, "w1", branch="main")
    commit(w1, "base.txt", "base\n", "init")
    git(w1, "remote", "add", "origin", str(bare))
    git(w1, "push", "-q", "-u", "origin", "main")

    # Feature branch tracking origin/feat while origin/main moves ahead
    git(w1, "checkout", "-q", "-b", "feat")
    commit(w1, "f1.txt", "feat1\n", "feat: one")
    git(w1, "push", "-q", "-u", "origin", "feat")

    w2 = tmp_path / "w2"
    subprocess.run(["git", "clone", "-q", str(bare), str(w2)], check=True, env=ENV)
    commit(w2, "m1.txt", "main new\n", "main: remote update")
    git(w2, "push", "-q", "origin", "main")
    git(w2, "checkout", "-q", "feat")
    commit(w2, "f2.txt", "feat remote\n", "feat: remote commit")
    git(w2, "push", "-q", "origin", "feat")

    # Local feat also adds a commit -> diverged vs upstream AND behind origin/main
    commit(w1, "f_local.txt", "local\n", "feat: local commit")

    st = remote_check.inspect_remotes(w1, fetch=True)
    assert st.has_remote is True
    assert st.fetch_ok is True
    assert st.upstream is not None
    assert st.upstream.ref == "origin/feat"
    assert st.upstream.ahead == 1 and st.upstream.behind == 1
    assert any("feat: remote commit" in ln for ln in st.upstream.incoming)
    assert any("feat: local commit" in ln for ln in st.upstream.outgoing)
    assert st.default_remote is not None
    assert st.default_remote.ref == "origin/main"
    assert st.default_remote.behind == 1
    assert st.default_remote.same_as_upstream is False
    assert "origin/main has 1 new" in st.summary
