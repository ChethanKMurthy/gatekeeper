"""The same three hooks, as Agent SDK callbacks for the review pipeline."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from claude_agent_sdk import HookContext, HookInput, HookJSONOutput, HookMatcher

from gatekeeper.evidence import EvidenceItem
from gatekeeper.findings import Finding
from gatekeeper.hooks import stop_gate, trace
from gatekeeper.hooks.policy import decide


@dataclass
class ReviewHooks:
    """Hook state for one pipeline run.

    ``evidence_for_stop`` returns the deterministic evidence and changed files
    for the change; test runs captured by the trace hook are added to it.
    """

    root: Path
    evidence_for_stop: Callable[[], tuple[list[EvidenceItem], set[str]]]
    captured: list[EvidenceItem] = field(default_factory=list)
    blocks: int = 0
    last_text: str = ""
    blocked_calls: list[str] = field(default_factory=list)

    async def pre_tool_use(self, data: HookInput, tool_use_id: str | None, context: HookContext) -> HookJSONOutput:
        event: dict[str, Any] = dict(data)
        tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
        decision = decide(str(event.get("tool_name", "")), tool_input or {}, root=self.root)
        if decision.allowed:
            return {}
        trace.record_blocked(self.root, event, decision.reason)
        self.blocked_calls.append(f"{event.get('tool_name')}: {decision.reason}")
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": f"Gatekeeper policy ({decision.rule}): {decision.reason}",
            }
        }

    async def post_tool_use(self, data: HookInput, tool_use_id: str | None, context: HookContext) -> HookJSONOutput:
        event: dict[str, Any] = dict(data)
        duration = event.get("duration_ms")
        trace.record_tool_call(self.root, event, float(duration) if isinstance(duration, (int, float)) else None)
        self.captured += trace.evidence_from_response(event.get("tool_response"))
        return {}

    def candidates(self, message: str | None) -> list[Finding] | None:
        found = stop_gate.parse_candidates(message)
        if found is None:
            found = stop_gate.parse_candidates(self.last_text)
        return found

    async def stop(self, data: HookInput, tool_use_id: str | None, context: HookContext) -> HookJSONOutput:
        event: dict[str, Any] = dict(data)
        message = event.get("last_assistant_message")
        findings = self.candidates(message if isinstance(message, str) else None)
        evidence, changed = self.evidence_for_stop()
        decision = stop_gate.evaluate(findings, evidence + self.captured, changed, self.blocks)
        if not decision.block:
            return {}
        self.blocks += 1
        return {"decision": "block", "reason": decision.reason}

    def matchers(self) -> dict[Any, list[HookMatcher]]:
        return {
            "PreToolUse": [HookMatcher(matcher=None, hooks=[self.pre_tool_use])],
            "PostToolUse": [HookMatcher(matcher=None, hooks=[self.post_tool_use])],
            "Stop": [HookMatcher(matcher=None, hooks=[self.stop])],
        }
