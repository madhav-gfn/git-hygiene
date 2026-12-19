import json
import time

from conftest import commit, git, new_repo
from git_hygiene import gitx, render, scan
from git_hygiene.model import RepoState, Severity


def test_clean(with_remote):
    r = scan.scan_one(with_remote)
    assert r.final_severity == Severity.CLEAN and r.state == RepoState.OK


def test_unstaged_and_staged(with_remote):
    (with_remote / "a.txt").write_text("changed")
    r = scan.scan_one(with_remote)
    assert r.unstaged == 1 and r.severity == Severity.WARN
    git(with_remote, "add", "a.txt")
    r = scan.scan_one(with_remote)
    assert r.staged == 1 and r.unstaged == 0


def test_ahead_behind(with_remote):
    commit(with_remote, "b.txt", "1")
    r = scan.scan_one(with_remote)
    assert r.ahead == 1 and r.severity == Severity.WARN
    assert r.impact is not None and r.impact.files_changed == 1


def test_detached_clean_is_warn_dirty_is_critical(with_remote):
    git(with_remote, "checkout", "-q", "--detach")
    assert scan.scan_one(with_remote).state == RepoState.DETACHED
    assert scan.scan_one(with_remote).severity == Severity.WARN
    (with_remote / "a.txt").write_text("dirty")
    assert scan.scan_one(with_remote).severity == Severity.CRITICAL


def test_stash_age(with_remote):
    (with_remote / "a.txt").write_text("wip")
    old = "2020-01-01T00:00:00"
    git(with_remote, "stash", "push", "-q", env={"GIT_COMMITTER_DATE": old, "GIT_AUTHOR_DATE": old})
    r = scan.scan_one(with_remote, stash_max_age_s=30 * 86400)
    assert r.stash_count == 1 and r.oldest_stash_seconds > 365 * 86400
    assert any("stash" in i for i in r.issues) and r.severity == Severity.WARN


def test_untracked_env_flagged(with_remote):
    (with_remote / ".env").write_text("SECRET=1")
    r = scan.scan_one(with_remote)
    assert r.secret_files == [".env"] and r.severity == Severity.WARN


def test_untracked_plain_is_info(with_remote):
    (with_remote / "notes.txt").write_text("hi")
    r = scan.scan_one(with_remote)
    assert r.severity == Severity.INFO and r.secret_files == []


def test_fast_skips_untracked(with_remote):
    (with_remote / ".env").write_text("x")
    r = scan.scan_one(with_remote, fast=True)
    assert r.untracked == 0 and r.secret_files == []


def test_empty_repo(tmp_path):
    d = new_repo(tmp_path)
    r = scan.scan_one(d)
    assert r.state == RepoState.EMPTY and r.severity == Severity.INFO


def test_no_upstream_info(tmp_path):
    d = new_repo(tmp_path)
    commit(d)
    r = scan.scan_one(d)
    assert r.state == RepoState.NO_UPSTREAM and r.severity == Severity.INFO


def test_merge_in_progress(tmp_path):
    d = new_repo(tmp_path, branch="main")
    commit(d, "f.txt", "base")
    git(d, "checkout", "-q", "-b", "other")
    commit(d, "f.txt", "other")
    git(d, "checkout", "-q", "main")
    commit(d, "f.txt", "main")
    try:
        git(d, "merge", "other")
    except Exception:
        pass
    r = scan.scan_one(d)
    assert r.state == RepoState.MERGE and r.severity == Severity.CRITICAL


def test_rebase_in_progress(tmp_path):
    d = new_repo(tmp_path, branch="main")
    commit(d, "f.txt", "base")
    git(d, "checkout", "-q", "-b", "other")
    commit(d, "f.txt", "other")
    git(d, "checkout", "-q", "main")
    commit(d, "f.txt", "main")
    git(d, "checkout", "-q", "other")
    try:
        git(d, "rebase", "main")
    except Exception:
        pass
    r = scan.scan_one(d)
    assert r.state == RepoState.REBASE and r.severity == Severity.CRITICAL


def test_discover_ignore_and_depth(tmp_path):
    new_repo(tmp_path, "a")
    new_repo(tmp_path / "deep" / "er", "b")
    new_repo(tmp_path / "node_modules", "c")
    names = {p.name for p in scan.discover(tmp_path, depth=4)}
    assert names == {"a", "b"}
    assert {p.name for p in scan.discover(tmp_path, depth=1)} == {"a"}
    assert {p.name for p in scan.discover(tmp_path, depth=4, ignore=["deep"])} == {"a"}


def test_json_roundtrip(with_remote):
    commit(with_remote, "b.txt", "1")
    reports = scan.scan_all([with_remote], jobs=2)
    data = json.loads(render.to_json(reports, str(with_remote.parent)))
    assert data["version"] == 1 and data["repos"][0]["ahead"] == 1
    assert data["repos"][0]["final_severity"] == "warn"


def test_porcelain_parser():
    st = gitx.parse_status_v2(
        "# branch.oid abc\n# branch.head feat\n# branch.upstream origin/feat\n# branch.ab +2 -1\n"
        "1 M. N... 100644 100644 100644 a b a.txt\n1 .M N... 100644 100644 100644 a b b.txt\n? c.txt"
    )
    assert (st.ahead, st.behind, st.staged, st.unstaged, st.untracked_paths) == (2, 1, 1, 1, ["c.txt"])


def test_parse_duration():
    assert scan.parse_duration("30d") == 30 * 86400 and scan.parse_duration("2h") == 7200
