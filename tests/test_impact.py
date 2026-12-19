from git_hygiene.impact import analyze_rows, is_protected_branch
from git_hygiene.model import Severity


def rows(*paths, a="1", d="0"):
    return [(a, d, p) for p in paths]


def test_migrations():
    i = analyze_rows(rows("db/migrations/001.sql"), "feat")
    assert "touches-migrations" in i.flags and i.risk == Severity.WARN
    assert "migrations/" in i.touched_areas


def test_ci_and_infra():
    assert "touches-ci" in analyze_rows(rows(".github/workflows/ci.yml"), "f").flags
    assert "touches-infra" in analyze_rows(rows("Dockerfile"), "f").flags
    assert "touches-infra" in analyze_rows(rows("main.tf"), "f").flags


def test_binary():
    i = analyze_rows([("-", "-", "logo.png")], "f")
    assert i.binary_files == 1 and "binary-change" in i.flags and i.risk == Severity.WARN


def test_large_diff():
    assert "large-diff" in analyze_rows(rows("a.py", a="600"), "f").flags
    assert "large-diff" in analyze_rows(rows(*[f"f{i}.txt" for i in range(21)]), "f").flags


def test_no_tests_changed():
    i = analyze_rows(rows("src/app.py"), "f")
    assert "no-tests-changed" in i.flags and i.risk == Severity.INFO
    assert "no-tests-changed" not in analyze_rows(rows("src/app.py", "tests/test_app.py"), "f").flags


def test_protected_branch():
    assert "protected-branch" in analyze_rows(rows("a.txt"), "main").flags
    assert is_protected_branch("release/1.2") and not is_protected_branch("feat/x")
