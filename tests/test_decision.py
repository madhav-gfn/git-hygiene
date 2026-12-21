from __future__ import annotations

import json
from pathlib import Path

import httpx

from conftest import commit, git
from git_hygiene import context, scan
from git_hygiene.decision import assess, build_state, is_blocked
from git_hygiene.decision.cache import DiskCache
from git_hygiene.decision.fake import FakeProvider
from git_hygiene.decision.openrouter import DEFAULT_MODEL, URL, OpenRouterProvider
from git_hygiene.model import Decision, DecisionResult, Severity


def dirty_report(repo):
    (repo / "README.md").write_text("# Demo Repo\nKeep commits clean.\n", encoding="utf-8")
    (repo / "a.txt").write_text("harmless change\nAPI='sk-abcdefghijklmnopqrstuvwxyz1234'\n", encoding="utf-8")
    git(repo, "add", "a.txt")
    return scan.scan_one(repo)


def test_context_includes_readme_and_scrubbed_diff_not_secrets(with_remote):
    r = dirty_report(with_remote)
    p = FakeProvider()
    assess(r, p, mode="commit")
    assert p.calls
    for c in p.calls:
        payload = json.loads(c.state)
        assert "Demo Repo" in payload["readme"]
        assert "harmless change" in payload["diff"]
        assert "sk-abcdefghijklmnopqrstuvwxyz1234" not in c.state
        assert payload["inline_redactions"] == 1


def test_build_state_remains_sanitized_metadata(with_remote):
    r = dirty_report(with_remote)
    s = build_state(r)
    data = json.loads(s)
    assert "branch" in data
    assert "sk-abcdefghijklmnopqrstuvwxyz1234" not in s


def test_can_raise_never_lower(with_remote):
    r = dirty_report(with_remote)
    assert r.severity == Severity.WARN
    assess(r, FakeProvider(choice="block", commit_choice="block"))
    assert r.final_severity == Severity.CRITICAL
    r2 = dirty_report(with_remote)
    assess(r2, FakeProvider(choice="safe", safe=True))
    assert r2.final_severity == Severity.WARN  # model says safe; floor stands


def test_critical_floor_not_suppressed(with_remote):
    git(with_remote, "checkout", "-q", "--detach")
    r = dirty_report(with_remote)
    assert r.severity == Severity.CRITICAL
    assess(r, FakeProvider(choice="safe", safe=True))
    assert r.final_severity == Severity.CRITICAL


def test_fallback_on_error_and_low_confidence(with_remote):
    r = dirty_report(with_remote)
    assess(r, FakeProvider(raises=TimeoutError("timed out")))
    assert r.decision is None and r.commit_decision is None and r.final_severity == Severity.WARN
    assert r.decision_error is not None and "TimeoutError" in r.decision_error
    r = dirty_report(with_remote)
    assess(r, FakeProvider(choice="block", confidence=0.4))
    assert r.decision is None and r.commit_decision is None and r.final_severity == Severity.WARN
    assert r.decision_error is not None and "inconclusive" in r.decision_error


def test_cache_hit_and_bust_on_diff_change(with_remote, tmp_path):
    cache = DiskCache("t", tmp_path / "c")
    r = dirty_report(with_remote)
    p = FakeProvider()
    assess(r, p, mode="commit", cache=cache)
    n = len(p.calls)
    assess(scan.scan_one(with_remote), p, mode="commit", cache=cache)
    assert len(p.calls) == n

    # Changing diff busts cache
    (with_remote / "a.txt").write_text("different content\n", encoding="utf-8")
    git(with_remote, "add", "a.txt")
    assess(scan.scan_one(with_remote), p, mode="commit", cache=cache)
    assert len(p.calls) > n


def test_is_blocked_uses_bool_confidence():
    low_bool = DecisionResult(choice="safe", bool=False, confidence=0.92, bool_confidence=0.70)
    high_bool = DecisionResult(choice="safe", bool=False, confidence=0.92, bool_confidence=0.90)
    blocked_choice = DecisionResult(choice="block", bool=True, confidence=0.80, bool_confidence=0.95)
    assert is_blocked(low_bool, threshold=0.85) is False
    assert is_blocked(high_bool, threshold=0.85) is True
    assert is_blocked(blocked_choice, threshold=0.85) is True
    assert is_blocked(None, threshold=0.85) is False


def test_threshold_gating(with_remote):
    r = dirty_report(with_remote)
    assess(
        r,
        FakeProvider(choice="safe", safe=False, confidence=0.9, bool_confidence=0.9),
        mode="commit",
        threshold=0.85,
    )
    assert r.commit_decision is not None
    assert r.commit_decision.bool_ is False
    assert r.commit_decision.bool_confidence == 0.9
    assert is_blocked(r.commit_decision, 0.85) is True

    r2 = dirty_report(with_remote)
    assess(
        r2,
        FakeProvider(choice="safe", safe=False, confidence=0.9, bool_confidence=0.7),
        mode="commit",
        threshold=0.85,
    )
    assert r2.commit_decision is not None
    assert r2.commit_decision.bool_ is False
    assert r2.commit_decision.bool_confidence == 0.7
    assert is_blocked(r2.commit_decision, 0.85) is False


def test_openrouter_decisions_v1_batched(with_remote, monkeypatch):
    seen = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "model": None,  # guard against null model in response
                "answers": {
                    "commit_risk": {
                        "type": "choice",
                        "choice": "block",
                        "probabilities": {"safe": 0.05, "caution": 0.15, "block": 0.80},
                    },
                    "safe_to_commit": {"type": "noul", "noul": 0.08},
                    "push_risk": {
                        "type": "choice",
                        "choice": "caution",
                        "probabilities": {"safe": 0.20, "caution": 0.72, "block": 0.08},
                    },
                    "safe_to_push": {"type": "noul", "noul": 0.65},
                },
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers
        seen["payload"] = json
        return FakeResp()

    monkeypatch.setattr(httpx, "post", fake_post)
    commit(with_remote, "b.txt", "local commit\n", "feat: add b")
    r = dirty_report(with_remote)
    prov = OpenRouterProvider(api_key="or-test")
    assess(r, prov, mode="scan")

    assert seen["url"] == URL
    assert seen["payload"]["model"] == DEFAULT_MODEL
    assert seen["headers"]["Authorization"] == "Bearer or-test"
    qs = seen["payload"]["questions"]
    assert set(qs) == {"commit_risk", "safe_to_commit", "push_risk", "safe_to_push"}
    for q in qs.values():
        assert "instructions" in q and "criteria" in q and "options" not in q
    state_obj = json.loads(seen["payload"]["state"])
    assert state_obj["inline_redactions"] == 1

    assert r.commit_decision is not None and r.commit_decision.choice == "block"
    assert r.commit_decision.bool_ is False and r.commit_decision.bool_confidence == 0.92
    assert r.commit_decision.model == DEFAULT_MODEL
    assert r.push_decision is not None and r.push_decision.choice == "caution"
    assert r.push_decision.bool_ is True and r.push_decision.bool_confidence == 0.65
    assert r.decision == r.push_decision
    assert r.final_severity == Severity.CRITICAL


def test_openrouter_429_and_single_decide_impact(monkeypatch):
    def rate_limit(*a, **kw):
        raise httpx.HTTPStatusError(
            "429",
            request=httpx.Request("POST", URL),
            response=httpx.Response(429),
        )

    monkeypatch.setattr(httpx, "post", rate_limit)
    prov = OpenRouterProvider(api_key="or-test")
    try:
        prov.decide(Decision(kind="impact-class", state="{}", question="Rate impact", rubric=["low", "high"]))
        assert False, "expected HTTPStatusError"
    except httpx.HTTPStatusError:
        pass

    class ScoreResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"model": DEFAULT_MODEL, "answers": {"impact_class": {"type": "score", "score": 6.5, "confidence": 0.8}}}

    monkeypatch.setattr(httpx, "post", lambda *a, **kw: ScoreResp())
    res = prov.decide(Decision(kind="impact-class", state="{}", question="Rate impact", rubric=["low", "high"]))
    assert res.score == 6.5 and res.confidence == 0.8


def test_openrouter_falls_back_on_degraded_or_timeout(monkeypatch):
    seen_models = []

    class FallbackResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "model": "perplexity/pplx-decider-flash-v1.3",
                "answers": {
                    "safe_to_commit": {"type": "noul", "noul": 0.91},
                },
            }

    def fake_post(url, headers=None, json=None, timeout=None):
        seen_models.append(json["model"])
        if json["model"] == DEFAULT_MODEL:
            req = httpx.Request("POST", URL)
            resp = httpx.Response(400, json={"error": {"message": "DEGRADED function cannot be invoked"}}, request=req)
            raise httpx.HTTPStatusError("400", request=req, response=resp)
        return FallbackResp()

    monkeypatch.setattr(httpx, "post", fake_post)
    prov = OpenRouterProvider(api_key="or-test")
    res = prov.decide(Decision(kind="safe-to-commit", state="{}", question="Safe?"))
    assert seen_models == [DEFAULT_MODEL, "perplexity/pplx-decider-flash-v1.3:free"]
    assert res.bool_ is True and res.model == "perplexity/pplx-decider-flash-v1.3"


def test_legacy_single_question_provider_fallback(with_remote):
    class LegacyOnly:
        name = "legacy"

        def __init__(self):
            self.kinds = []

        def decide(self, d: Decision) -> DecisionResult:
            self.kinds.append(d.kind)
            if d.kind.startswith("safe-to-"):
                return DecisionResult(bool=True, bool_confidence=0.9, confidence=0.9, model="legacy")
            return DecisionResult(choice="caution", probs={"caution": 0.85}, confidence=0.85, model="legacy")

    r = dirty_report(with_remote)
    p = LegacyOnly()
    assess(r, p, mode="commit")
    assert set(p.kinds) == {"commit-risk", "safe-to-commit"}
    assert r.commit_decision is not None and r.commit_decision.choice == "caution"


def test_scan_skips_when_nothing_to_commit_or_push(with_remote):
    (with_remote / "temp.txt").write_text("stash me\n", encoding="utf-8")
    git(with_remote, "stash", "push", "-u", "-m", "old")
    r = scan.scan_one(with_remote)
    p = FakeProvider()
    assess(r, p, mode="scan")
    assert p.calls == []


def test_scan_only_queries_applicable_pair(with_remote):
    r_dirty = dirty_report(with_remote)
    p1 = FakeProvider()
    assess(r_dirty, p1, mode="scan")
    assert {c.kind for c in p1.calls} == {"commit-risk", "safe-to-commit"}

    git(with_remote, "add", "README.md")
    git(with_remote, "commit", "-q", "-m", "committed")
    r_ahead = scan.scan_one(with_remote)
    assert r_ahead.staged == 0 and r_ahead.unstaged == 0 and r_ahead.untracked == 0 and r_ahead.ahead == 1
    p2 = FakeProvider()
    assess(r_ahead, p2, mode="scan")
    assert {c.kind for c in p2.calls} == {"push-risk", "safe-to-push"}


def test_redaction():
    from git_hygiene.decision.redact import redact_path
    home = str(Path.home())
    assert redact_path(home + "/code/x") == "~/code/x"
    h = redact_path(home + "/code/x", hash_paths=True)
    assert "code" not in h and h.startswith("~/")
