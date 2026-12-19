"""TypeSafe Jev provider — interface-complete, access-gated stub."""
from __future__ import annotations

from ..model import Decision, DecisionResult


class JevProvider:
    name = "jev"

    def __init__(self, *_, **__):
        pass

    def decide(self, d: Decision) -> DecisionResult:
        raise NotImplementedError("Jev access is not configured; use --decision-provider openrouter|none")
