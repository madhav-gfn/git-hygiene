"""Deterministic impact analysis."""
from __future__ import annotations

import fnmatch
import json
from pathlib import Path

from . import gitx
from .model import Impact, Severity, max_severity

AREA_MAP: dict[str, tuple[str, ...]] = {
    "migrations/": ("migrations/", "migrate/", "db/migrate/"),
    "auth/": ("auth/", "authn/", "authz/", "login/"),
    "ci/": (".github/workflows/", ".gitlab-ci", ".circleci/"),
    "infra/": ("infra/", "terraform/", "k8s/", "deploy/", "helm/"),
    "api/": ("api/", "routes/", "handlers/"),
    "ui/": ("ui/", "frontend/", "components/", "web/"),
    "docs/": ("docs/", "doc/"),
    "tests/": ("tests/", "test/", "__tests__/", "spec/"),
}

CODE_SUFFIXES = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".c", ".cc",
    ".cpp", ".h", ".hpp", ".rb", ".php", ".cs", ".swift", ".scala",
}
PROTECTED_EXACT = {"main", "master"}


def load_area_config(path: Path | None) -> dict[str, tuple[str, ...]]:
    areas = dict(AREA_MAP)
    if path:
        extra = json.loads(Path(path).read_text())
        for k, v in extra.items():
            areas[k] = tuple(v)
    return areas


def is_protected_branch(branch: str) -> bool:
    return branch in PROTECTED_EXACT or fnmatch.fnmatch(branch, "release/*")


def _is_test_file(p: str) -> bool:
    low = p.lower()
    name = low.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{low}"
        or "/test/" in f"/{low}"
        or "__tests__" in low
        or name.startswith("test_")
        or name.endswith(("_test.py", "_test.go", ".test.ts", ".test.js", ".spec.ts", ".spec.js"))
    )


def _is_code_file(p: str) -> bool:
    return Path(p).suffix.lower() in CODE_SUFFIXES and not _is_test_file(p)


def analyze_rows(
    rows: list[tuple[str, str, str]],
    branch: str,
    areas: dict[str, tuple[str, ...]] | None = None,
) -> Impact:
    areas = areas or AREA_MAP
    ins = dele = binary = 0
    paths: list[str] = []
    for a, d, p in rows:
        paths.append(p)
        if a == "-" or d == "-":
            binary += 1
        else:
            ins += int(a)
            dele += int(d)

    touched: list[str] = []
    for area, prefixes in areas.items():
        for p in paths:
            lp = p.lower()
            if any((lp.startswith(pre) or f"/{pre}" in f"/{lp}") for pre in prefixes):
                touched.append(area)
                break

    flags: list[str] = []
    risk = Severity.CLEAN

    def flag(name: str, sev: Severity = Severity.CLEAN) -> None:
        nonlocal risk
        if name not in flags:
            flags.append(name)
        risk = max_severity(risk, sev)

    if any("migrations/" in p.lower() or p.lower().endswith(".sql") for p in paths):
        flag("touches-migrations", Severity.WARN)
    if any(
        p.startswith(".github/workflows/") or ".gitlab-ci" in p or ".circleci/" in p
        for p in paths
    ):
        flag("touches-ci", Severity.WARN)
    if any(
        p.endswith(".tf") or p.rsplit("/", 1)[-1].startswith("Dockerfile")
        for p in paths
    ):
        flag("touches-infra", Severity.WARN)
    if binary:
        flag("binary-change", Severity.WARN)
    if ins + dele > 500 or len(paths) > 20:
        flag("large-diff", Severity.WARN)
    if any(_is_code_file(p) for p in paths) and not any(_is_test_file(p) for p in paths):
        flag("no-tests-changed", Severity.INFO)
    if is_protected_branch(branch) and paths:
        flag("protected-branch", Severity.WARN)

    return Impact(
        files_changed=len(paths),
        insertions=ins,
        deletions=dele,
        binary_files=binary,
        touched_areas=touched,
        flags=flags,
        risk=risk,
    )


def analyze(repo: Path, branch: str, has_upstream: bool,
            areas: dict[str, tuple[str, ...]] | None = None) -> Impact | None:
    """Impact of local work relative to upstream (or HEAD~1 with none)."""
    if has_upstream:
        base = "@{u}...HEAD"
    else:
        code, _ = gitx.run_git(repo, "rev-parse", "--verify", "-q", "HEAD~1", check=False)
        if code != 0:
            return None
        base = "HEAD~1"
    rows = gitx.numstat(repo, base)
    if not rows:
        return None
    return analyze_rows(rows, branch, areas)
