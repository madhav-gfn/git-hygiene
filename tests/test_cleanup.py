from __future__ import annotations

import os
import stat
from pathlib import Path

from conftest import commit, git, new_repo
from git_hygiene import cleanup, config


def test_format_size_and_bar():
    assert cleanup.format_size(0) == "0 B"
    assert cleanup.format_size(512) == "512 B"
    assert cleanup.format_size(2048) == "2.00 KB"
    assert cleanup.format_size(5 * 1024 * 1024) == "5.00 MB"
    assert len(cleanup.bar_text(50, 100, width=10)) == 10
    assert cleanup.bar_text(0, 100, width=10) == "░" * 10


def test_scan_cleanup_categories_and_tracked_flag(tmp_path):
    repo = new_repo(tmp_path, "proj", branch="main")
    commit(repo, "app.py", "print('hi')\n", "init")

    cache_dir = repo / "__pycache__"
    cache_dir.mkdir()
    (cache_dir / "app.cpython-313.pyc").write_bytes(b"x" * 1200)

    dist_dir = repo / "dist"
    dist_dir.mkdir()
    (dist_dir / "bundle.js").write_bytes(b"y" * 5000)

    nm_dir = repo / "node_modules"
    nm_dir.mkdir()
    nested = nm_dir / "pkg" / "dist"
    nested.mkdir(parents=True)
    (nested / "index.js").write_bytes(b"z" * 9000)

    (repo / "debug.log").write_bytes(b"log\n" * 50)
    # Tracked temp file should be flagged tracked=True
    (repo / "tracked.log").write_bytes(b"tracked\n")
    git(repo, "add", "tracked.log")
    git(repo, "commit", "-q", "-m", "track log")

    rc = cleanup.scan_repo_cleanup(repo)
    by_rel = {i.rel_path: i for i in rc.items}
    assert "__pycache__" in by_rel and by_rel["__pycache__"].category == "safe"
    assert "dist" in by_rel and by_rel["dist"].category == "build"
    assert "node_modules" in by_rel and by_rel["node_modules"].category == "deps"
    # Nested node_modules/pkg/dist must NOT be double-counted
    assert "node_modules/pkg/dist" not in by_rel
    assert by_rel["debug.log"].tracked is False
    assert by_rel["tracked.log"].tracked is True
    assert rc.total_bytes >= 15200
    assert rc.safe_bytes >= 1200


def test_delete_items_permanent_readonly_and_guards(tmp_path):
    repo = new_repo(tmp_path, "proj2", branch="main")
    commit(repo, "a.py", "1\n", "init")

    ro_dir = repo / "build"
    ro_dir.mkdir()
    ro_file = ro_dir / "artifact.bin"
    ro_file.write_bytes(b"abc" * 100)
    os.chmod(ro_file, stat.S_IREAD)

    outside = tmp_path / "outside.tmp"
    outside.write_bytes(b"keep me")

    rc = cleanup.scan_repo_cleanup(repo)
    build_item = next(i for i in rc.items if i.rel_path == "build")
    bad_outside = cleanup.CleanupItem(
        repo=repo, path=outside, rel_path="../outside.tmp", category="safe", size_bytes=7, is_dir=False
    )
    self_item = cleanup.CleanupItem(
        repo=repo, path=repo / "dist", rel_path="dist", category="build", size_bytes=10, is_dir=True, is_self_exe=True
    )

    res = cleanup.delete_items(repo, [build_item, bad_outside, self_item], mode="permanent")
    assert "build" in res.deleted
    assert not ro_dir.exists()
    assert outside.exists()
    assert any("outside repo" in e for e in res.errors)
    assert any("running executable" in e for e in res.errors)


def test_delete_items_recycle_calls_send2trash(tmp_path, monkeypatch):
    import send2trash as s2t

    trashed = []
    monkeypatch.setattr(s2t, "send2trash", lambda p: trashed.append(p))

    repo = new_repo(tmp_path, "proj3", branch="main")
    tmp_log = repo / "old.log"
    tmp_log.write_bytes(b"12345")
    rc = cleanup.scan_repo_cleanup(repo)
    res = cleanup.delete_items(repo, rc.items, mode="recycle")
    assert res.deleted == ["old.log"]
    assert res.freed_bytes == 5
    assert len(trashed) == 1 and Path(trashed[0]) == tmp_log.resolve()


def test_config_delete_mode_and_page_size():
    assert config.get_delete_mode({}) == "ask"
    assert config.get_delete_mode({"cleanup_delete_mode": "recycle"}) == "recycle"
    assert config.get_delete_mode({"cleanup_delete_mode": "permanent"}) == "permanent"
    assert config.get_delete_mode({"cleanup_delete_mode": "bogus"}) == "ask"
    assert config.get_page_size({}) == 10
    assert config.get_page_size({"page_size": 3}) == 5
    assert config.get_page_size({"page_size": 25}) == 25
