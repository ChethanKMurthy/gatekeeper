"""Load the subagent and skill definitions shipped in ``plugin/``.

The Markdown files are the single source of truth: Claude Code reads them
through the plugin (or ``.claude/``), and the Agent SDK pipeline reads the
same files here and turns them into ``AgentDefinition`` objects.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = REPO_ROOT / "plugin"


@dataclass(frozen=True, slots=True)
class MarkdownSpec:
    meta: dict[str, Any]
    body: str

    @property
    def tools(self) -> list[str]:
        raw = self.meta.get("tools", [])
        items = raw.split(",") if isinstance(raw, str) else list(raw or [])
        return [str(t).strip() for t in items if str(t).strip()]


def plugin_dir() -> Path:
    """The plugin directory: the repository copy, or the copy bundled in the wheel."""
    if PLUGIN_DIR.is_dir():
        return PLUGIN_DIR
    return Path(str(resources.files("gatekeeper") / "plugin"))


def parse_markdown(text: str) -> MarkdownSpec:
    if not text.startswith("---"):
        return MarkdownSpec({}, text)
    _, front, body = text.split("---", 2)
    meta = yaml.safe_load(front) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter must be a mapping")
    return MarkdownSpec(meta, body.lstrip("\n"))


def load_agent(name: str) -> MarkdownSpec:
    return parse_markdown((plugin_dir() / "agents" / f"{name}.md").read_text())


def load_skill(name: str) -> MarkdownSpec:
    return parse_markdown((plugin_dir() / "skills" / name / "SKILL.md").read_text())


def sdk_tool_names(tools: list[str]) -> list[str]:
    """Keep the tool names that exist in the SDK pipeline (plugin-scoped MCP names do not)."""
    return [t for t in tools if not t.startswith("mcp__plugin_")]
