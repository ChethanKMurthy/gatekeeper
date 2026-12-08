from __future__ import annotations

import json
from pathlib import Path

import pytest

from gatekeeper.agents import load_agent, load_skill, plugin_dir, sdk_tool_names
from gatekeeper.review import build_agents, orchestrator_prompt
from gatekeeper.session import RunState
from gatekeeper.settings import Settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["risk-scout", "verifier", "repro-builder"])
def test_agent_files(name: str) -> None:
    spec = load_agent(name)
    assert spec.meta["name"] == name and spec.meta["description"]
    assert "Bash" not in spec.tools and "Write" not in spec.tools and "Edit" not in spec.tools
    assert spec.body.strip()


def test_tool_limits() -> None:
    assert set(load_agent("verifier").tools) <= {"Read", "Grep", "Glob", "mcp__gatekeeper__*",
                                                  "mcp__plugin_gatekeeper_gatekeeper__*"}  # fmt: skip
    assert sdk_tool_names(load_agent("repro-builder").tools) == ["Read", "mcp__sandbox__run_tests"]


@pytest.mark.parametrize("name", ["review-rubric", "write-repro-test", "review"])
def test_skills(name: str) -> None:
    spec = load_skill(name)
    assert spec.meta["name"] == name and spec.meta["description"]


def test_rubric_is_short_and_complete() -> None:
    text = (plugin_dir() / "skills" / "review-rubric" / "SKILL.md").read_text()
    assert len(text.splitlines()) < 150
    for word in ("critical", "high", "medium", "low", "evidence_id", "Never flag", "evidence_ids"):
        assert word in text


def test_build_agents_applies_settings() -> None:
    agents = build_agents(Settings(scout_model="haiku", use_skills=True))
    assert agents["risk-scout"].model == "haiku"
    assert '<skill name="review-rubric">' in agents["risk-scout"].prompt
    lean = build_agents(Settings(use_skills=False, use_verifier=False, use_repro=False))
    assert set(lean) == {"risk-scout"} and "<skill" not in lean["risk-scout"].prompt


def test_orchestrator_prompt_fills_every_placeholder() -> None:
    state = RunState(started_at="2026-01-01T00:00:00+00:00", repo="/r", base_ref="abc", head_ref="def",
                     patch_path="/r/p.patch", base_dir="/r/b", head_dir="/r/h")  # fmt: skip
    prompt = orchestrator_prompt(state, Settings())
    assert "/r/p.patch" in prompt and "abc" in prompt and "{" in prompt  # the literal JSON braces survive
    assert "{repo_path}" not in prompt


def test_plugin_and_marketplace_manifests() -> None:
    plugin = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert plugin["name"] == "gatekeeper" == market["plugins"][0]["name"]
    assert market["plugins"][0]["source"] == "./plugin"
    hooks = json.loads((ROOT / "plugin" / "hooks" / "hooks.json").read_text())["hooks"]
    assert set(hooks) == {"PreToolUse", "PostToolUse", "Stop"}
    servers = json.loads((ROOT / "plugin" / ".mcp.json").read_text())["mcpServers"]
    assert set(servers) == {"gatekeeper", "sandbox"}


def test_project_config_points_at_plugin_sources() -> None:
    assert (ROOT / ".claude" / "agents" / "risk-scout.md").resolve() == (ROOT / "plugin" / "agents" / "risk-scout.md")
    assert (ROOT / ".claude" / "skills" / "review-rubric" / "SKILL.md").exists()
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
    assert set(settings["hooks"]) == {"PreToolUse", "PostToolUse", "Stop"}
    assert set(json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]) == {"gatekeeper", "sandbox"}
