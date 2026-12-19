"""Decision layer: calibrated classification via OpenRouter Decisions API v1.

Composition rule (architectural, not configurable):
    final_severity = max(deterministic_floor, commit_escalation, push_escalation)
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ..model import Decision, DecisionResult, RepoReport, RepoState, Severity
from ..prompts import PROMPT_VERSION
from . import cache as cache_mod
from .redact import redact_path

if TYPE_CHECKING:
    from ..context import RepoContext

MIN_CONFIDENCE = 0.6
FALLBACK_NOTE = "[decision: unavailable, using deterministic]"

QUESTIONS: dict[str, dict[str, Any]] = {
    "commit_risk": {
        "type": "choice",
        "instructions": (
            "Classify the risk of committing the staged or pending changes described in state, "
            "considering code completeness, debug leftovers, secrets (including inline_redactions > 0 "
            "or [REDACTED_SECRET] placeholders), and alignment with the README."
        ),
        "criteria": {
            "safe": "Coherent, complete change with inline_redactions == 0, no redacted secret files, and no obvious breakage.",
            "caution": "Incomplete work, debug leftovers, risky config edits, or unclear intent worth warning about.",
            "block": "Severe risk: leaked credentials (inline_redactions > 0, [REDACTED_SECRET], or redacted_files), broken/corrupted state, or clearly unsafe/destructive change.",
        },
    },
    "safe_to_commit": {
        "type": "noul",
        "instructions": (
            "Is it safe to commit these changes right now based on the diff, README, "
            "redaction counts, and repository state?"
        ),
        "criteria": {
            "true": "Changes are coherent, non-secret (inline_redactions == 0 and no redacted secret files), and safe to commit.",
            "false": "Changes contain hazards, secrets/redactions, broken code, or unfinished debug leftovers.",
        },
    },
    "push_risk": {
        "type": "choice",
        "instructions": (
            "Classify the risk of pushing this repository now based on unpushed commits, "
            "branch state, diff, redaction counts, and README."
        ),
        "criteria": {
            "safe": "Clean, coherent commits with inline_redactions == 0 ready to push safely.",
            "caution": "Minor hazards such as dirty working tree, diverging branch, or unverified edits worth warning about.",
            "block": "Severe risk: protected branch hazard, broken repo state, leaked secrets (inline_redactions > 0 or [REDACTED_SECRET]), or unsafe commits.",
        },
    },
    "safe_to_push": {
        "type": "noul",
        "instructions": "Is it safe to push this repository to its remote right now?",
        "criteria": {
            "true": "Commits and branch state are non-secret and safe to push.",
            "false": "Pushing now risks breaking remote, leaking secrets/redactions, or pushing unsafe/unfinished work.",
        },
    },
}

_CHOICE_ESCALATION = {"safe": Severity.CLEAN, "caution": Severity.WARN, "block": Severity.CRITICAL}


class DecisionProvider(Protocol):
    name: str

    def decide(self, d: Decision) -> DecisionResult: ...


class BatchDecisionProvider(Protocol):
    name: str

    def decide_many(self, state: str, questions: dict[str, dict[str, Any]]) -> dict[str, DecisionResult]: ...


def is_blocked(result: DecisionResult | None, threshold: float = 0.85) -> bool:
    """True when a decision blocks commit/push by choice or high-confidence False noul."""
    if result is None:
        return False
    if result.choice == "block":
        return True
    if result.bool_ is False:
        bool_conf = result.bool_confidence if result.bool_confidence is not None else result.confidence
        return bool_conf >= threshold
    return False


def build_state(report: RepoReport, hash_paths: bool = False) -> str:
    """Sanitized structured metadata summary (backward-compatible helper)."""
    d = report.model_dump(
        mode="json",
        include={
            "branch", "state", "staged", "unstaged", "untracked", "ahead", "behind",
            "stash_count", "oldest_stash_seconds", "secret_files", "severity", "issues", "impact",
        },
    )
    d["repo"] = redact_path(report.path, hash_paths)
    return json.dumps(d, sort_keys=True)


def build_context_state(report: RepoReport, ctx: RepoContext, hash_paths: bool = False) -> str:
    """Build sanitized JSON state string combining metadata, README, diff, and redaction counts."""
    metadata = dict(ctx.metadata)
    metadata["repo"] = redact_path(report.path, hash_paths)
    payload = {
        "metadata": metadata,
        "readme": ctx.readme,
        "diff_stat": ctx.diff_stat,
        "diff": ctx.diff,
        "redacted_files": ctx.redacted_files,
        "inline_redactions": ctx.inline_redactions,
    }
    return json.dumps(payload, sort_keys=True)


def select_questions(report: RepoReport, mode: Literal["scan", "commit", "push"]) -> dict[str, dict[str, Any]]:
    """Return the OpenRouter Decisions v1 questions map applicable for mode + repo state."""
    if mode == "commit":
        return {"commit_risk": QUESTIONS["commit_risk"], "safe_to_commit": QUESTIONS["safe_to_commit"]}
    if mode == "push":
        return {"push_risk": QUESTIONS["push_risk"], "safe_to_push": QUESTIONS["safe_to_push"]}
    qs: dict[str, dict[str, Any]] = {}
    if report.staged > 0 or report.unstaged > 0 or report.untracked > 0:
        qs["commit_risk"] = QUESTIONS["commit_risk"]
        qs["safe_to_commit"] = QUESTIONS["safe_to_commit"]
    if report.ahead > 0 or (report.state == RepoState.NO_UPSTREAM and report.state != RepoState.EMPTY):
        qs["push_risk"] = QUESTIONS["push_risk"]
        qs["safe_to_push"] = QUESTIONS["safe_to_push"]
    return qs


def has_questions(report: RepoReport, mode: Literal["scan", "commit", "push"] = "scan") -> bool:
    return bool(select_questions(report, mode))


def _merge_pair(
    risk: DecisionResult | None,
    safe: DecisionResult | None,
    threshold: float,
) -> DecisionResult | None:
    if risk is None or risk.confidence < MIN_CONFIDENCE:
        return None
    escalation = _CHOICE_ESCALATION.get(risk.choice or "", Severity.CLEAN)
    bool_val: bool | None = None
    bool_conf: float | None = None
    if safe is not None:
        bool_val = safe.bool_
        bool_conf = safe.bool_confidence if safe.bool_confidence is not None else safe.confidence
        if bool_val is False and bool_conf >= threshold:
            escalation = Severity.CRITICAL if escalation == Severity.CRITICAL else max(
                escalation, Severity.WARN, key=lambda s: s.rank
            )
    return risk.model_copy(
        update={"bool_": bool_val, "bool_confidence": bool_conf, "escalation": escalation}
    )


def _call_provider(
    provider: Any,
    state_str: str,
    questions: dict[str, dict[str, Any]],
) -> dict[str, DecisionResult]:
    decide_many = getattr(provider, "decide_many", None)
    if callable(decide_many):
        return decide_many(state_str, questions)
    out: dict[str, DecisionResult] = {}
    for qkey, qdef in questions.items():
        opts = list(qdef["criteria"].keys()) if qdef.get("type") == "choice" else []
        out[qkey] = provider.decide(
            Decision(
                kind=qkey.replace("_", "-"),
                state=state_str,
                question=qdef["instructions"],
                options=opts,
            )
        )
    return out


def _format_decision_error(exc: Exception) -> str:
    resp = getattr(exc, "response", None)
    if resp is not None:
        code = getattr(resp, "status_code", "?")
        try:
            body = resp.json()
            msg = (body.get("error") or {}).get("message") if isinstance(body, dict) else None
            if msg:
                compact = " ".join(str(msg).split())
                return f"HTTP {code}: {compact[:220]}"
        except Exception:
            pass
        return f"HTTP {code}"
    msg = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {msg[:180]}" if msg else type(exc).__name__


def assess(
    report: RepoReport,
    provider: Any,
    *,
    mode: Literal["scan", "commit", "push"] = "scan",
    context: RepoContext | None = None,
    threshold: float = 0.85,
    cache=None,
    hash_paths: bool = False,
    secret_globs: list[str] | None = None,
) -> RepoReport:
    """Attach commit/push DecisionResults; may raise final_severity, never lower it."""
    questions = select_questions(report, mode)
    if not questions:
        return report

    cache = cache or cache_mod.NullCache()
    if context is not None:
        state_str = build_context_state(report, context, hash_paths=hash_paths)
    elif Path(report.path).exists():
        from .. import context as context_mod

        ctx = context_mod.build_context(
            Path(report.path), report, mode=mode, hash_paths=hash_paths, secret_globs=secret_globs
        )
        state_str = build_context_state(report, ctx, hash_paths=hash_paths)
    else:
        state_str = build_state(report, hash_paths=hash_paths)

    digest = hashlib.sha256(state_str.encode("utf-8")).hexdigest()
    prov_name = getattr(provider, "name", "provider")
    model_name = getattr(provider, "model", prov_name)
    k = cache_mod.key(prov_name, model_name, PROMPT_VERSION, mode, f"t={threshold:.4f}", digest)

    hit = cache.get(k)
    if hit and isinstance(hit, dict):
        commit_dec = DecisionResult.model_validate(hit["commit_decision"]) if hit.get("commit_decision") else None
        push_dec = DecisionResult.model_validate(hit["push_decision"]) if hit.get("push_decision") else None
    else:
        try:
            answers = _call_provider(provider, state_str, questions)
        except Exception as exc:
            report.decision_error = _format_decision_error(exc)
            return report  # fallback: deterministic stands

        commit_dec = (
            _merge_pair(answers.get("commit_risk"), answers.get("safe_to_commit"), threshold)
            if "commit_risk" in questions
            else None
        )
        push_dec = (
            _merge_pair(answers.get("push_risk"), answers.get("safe_to_push"), threshold)
            if "push_risk" in questions
            else None
        )
        if commit_dec is not None or push_dec is not None:
            report.decision_error = None
            cache.put(
                k,
                {
                    "commit_decision": commit_dec.model_dump(mode="json", by_alias=True) if commit_dec else None,
                    "push_decision": push_dec.model_dump(mode="json", by_alias=True) if push_dec else None,
                },
            )
        else:
            report.decision_error = "inconclusive (confidence below minimum threshold)"

    if commit_dec is not None:
        report.commit_decision = commit_dec
    if push_dec is not None:
        report.push_decision = push_dec

    primary = push_dec if (mode in ("push", "scan") and push_dec is not None) else commit_dec
    if primary is not None:
        report.decision = primary

    candidates = [report.final_severity]
    if commit_dec is not None:
        candidates.append(commit_dec.escalation)
    if push_dec is not None:
        candidates.append(push_dec.escalation)
    report.final_severity = max(candidates, key=lambda s: s.rank)
    return report
