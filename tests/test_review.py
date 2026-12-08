"""The review pipeline against a recorded session (no API calls)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock

from gatekeeper import review as review_mod
from gatekeeper.settings import Settings

FIXTURE = Path(__file__).parent / "fixtures" / "recorded_session.json"


def _recorded_messages(caller_id: str) -> list[Any]:
    data = json.loads(FIXTURE.read_text())
    text = data["final_text"].replace("{CALLER_ID}", caller_id)
    return [
        AssistantMessage(content=[TextBlock(text=text)], model=data["model"]),
        ResultMessage(subtype="success", duration_ms=data["duration_ms"], duration_api_ms=data["duration_api_ms"],
                      is_error=False, num_turns=data["num_turns"], session_id="recorded",
                      total_cost_usd=data["total_cost_usd"], usage=data["usage"], result=text,
                      model_usage={data["model"]: {}}),  # type: ignore[dict-item]
    ]  # fmt: skip


def test_review_with_recorded_session(case_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gatekeeper.changes import load_change
    from gatekeeper.mcp_server import adapters

    patch = (Path(__file__).parent / "fixtures/cases/py-breaking-001/change.patch").read_text()
    caller = next(e for e in adapters.find_callers(load_change(case_repo, diff=patch, base_ref="main"))
                  if e.file == "src/shipping/checkout.py")  # fmt: skip
    seen: dict[str, Any] = {}

    async def fake_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        seen["prompt"], seen["options"] = prompt, options
        for message in _recorded_messages(caller.evidence_id):
            yield message

    monkeypatch.setattr(review_mod, "query", fake_query)
    result = review_mod.review(case_repo, "main", "change", Settings(max_turns=30, max_budget_usd=1.5))

    options: ClaudeAgentOptions = seen["options"]
    assert options.max_turns == 30 and options.max_budget_usd == 1.5
    assert set(options.mcp_servers) == {"gatekeeper", "sandbox"}  # type: ignore[arg-type]
    assert options.agents is not None and set(options.agents) == {"risk-scout", "verifier", "repro-builder"}
    assert "Bash" in options.disallowed_tools and options.hooks is not None
    assert set(options.hooks) == {"PreToolUse", "PostToolUse", "Stop"}
    assert "change.patch" in seen["prompt"]

    status = {f.id: f.status for f in result.findings}
    assert status == {"F1": "verified", "F2": "rejected"}
    assert result.usage.cost_usd == pytest.approx(0.4123) and result.usage.num_turns == 14
    assert result.usage.input_tokens == 52000
    assert result.stop_reason == "success"


def test_review_reports_missing_findings_json(case_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        yield AssistantMessage(content=[TextBlock(text="I could not finish.")], model="m")

    monkeypatch.setattr(review_mod, "query", fake_query)
    result = review_mod.review(case_repo, "main", "change")
    assert result.findings == []
    assert result.stop_reason == "timeout" or result.warnings
