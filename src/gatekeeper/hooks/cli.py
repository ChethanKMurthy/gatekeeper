"""Claude Code hook entry point: ``gatekeeper hook <event>`` reads the hook JSON on stdin.

* ``pre-tool-use``: applies the policy; denies with a reason, and records the
  block in the trace.
* ``post-tool-use``: appends the trace line and collects evidence.
* ``stop``: the Stop gate for an active review run.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from gatekeeper.hooks import stop_gate, trace
from gatekeeper.hooks.policy import decide


def _root(event: dict[str, Any]) -> Path:
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        return Path(project)
    cwd = event.get("cwd")
    return Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd()


def active(root: Path) -> bool:
    """Hooks enforce during a review run, or always with GATEKEEPER_ENFORCE=1 (CI)."""
    if os.environ.get("GATEKEEPER_ENFORCE") == "1":
        return True
    from gatekeeper.session import load_state

    return load_state(root) is not None


def pre_tool_use(event: dict[str, Any]) -> dict[str, Any] | None:
    root = _root(event)
    if not active(root):
        return None
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    decision = decide(str(event.get("tool_name", "")), tool_input or {}, root=root)
    if decision.allowed:
        trace.mark_start(root, event.get("tool_use_id"))
        return None
    trace.record_blocked(root, event, decision.reason)
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"Gatekeeper policy ({decision.rule}): {decision.reason}",
        }
    }


def post_tool_use(event: dict[str, Any]) -> dict[str, Any] | None:
    root = _root(event)
    if active(root):
        trace.record_tool_call(root, event)
    return None


def stop(event: dict[str, Any]) -> dict[str, Any] | None:
    from gatekeeper.session import gather_evidence, load_state

    root = _root(event)
    state = load_state(root)
    if state is None:
        return None
    findings = stop_gate.parse_candidates(event.get("last_assistant_message"))
    if findings is None:
        findings = stop_gate.load_candidates_file(root)
    if findings is None:
        return None
    evidence, changed = gather_evidence(root, state)
    decision = stop_gate.evaluate(findings, evidence, changed, stop_gate.read_counter(root, state.started_at))
    if not decision.block:
        return None
    stop_gate.bump_counter(root, state.started_at)
    return {"decision": "block", "reason": decision.reason}


HANDLERS = {"pre-tool-use": pre_tool_use, "post-tool-use": post_tool_use, "stop": stop}


def run(event_name: str, stdin_text: str) -> tuple[int, str]:
    handler = HANDLERS.get(event_name)
    if handler is None:
        return 1, f"unknown hook event '{event_name}'; expected one of {', '.join(HANDLERS)}"
    try:
        event = json.loads(stdin_text or "{}")
    except json.JSONDecodeError:
        # A guard that cannot read its input must not silently allow.
        if event_name == "pre-tool-use":
            return 2, "Gatekeeper policy: hook input was not valid JSON"
        return 0, ""
    if not isinstance(event, dict):
        return (2, "Gatekeeper policy: hook input was not a JSON object") if event_name == "pre-tool-use" else (0, "")
    out = handler(event)
    return 0, json.dumps(out) if out else ""


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: gatekeeper-hook {pre-tool-use|post-tool-use|stop} < event.json", file=sys.stderr)
        return 1
    code, text = run(args[0], sys.stdin.read())
    if text:
        print(text, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
