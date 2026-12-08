"""The review pipeline on the Claude Agent SDK.

One orchestrating session with the Gatekeeper MCP server attached delegates
to three subagents: risk-scout proposes candidate findings, repro-builder
tries to reproduce the serious ones in the sandbox, and verifier checks each
candidate against tool evidence. The session ends with a JSON list of
candidates; ``verify()`` then accepts or rejects every one of them against
evidence re-derived from the tools, so the model cannot talk a finding into
the result.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AgentDefinition,
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    create_sdk_mcp_server,
    query,
    tool,
)

from gatekeeper.agents import load_agent, load_skill, plugin_dir, sdk_tool_names
from gatekeeper.evidence import EvidenceItem
from gatekeeper.findings import Finding, ReviewResult, Usage
from gatekeeper.hooks.sdk import ReviewHooks
from gatekeeper.hooks.stop_gate import parse_candidates
from gatekeeper.sandbox import SandboxError, run_tests
from gatekeeper.session import RunState, begin, finalize, gather_evidence
from gatekeeper.settings import Settings

ANALYSIS_SERVER = "gatekeeper"
SANDBOX_SERVER = "sandbox"


def orchestrator_prompt(state: RunState, settings: Settings) -> str:
    template = (plugin_dir() / "skills" / "review" / "orchestration.md").read_text()
    steps = []
    if settings.use_repro:
        steps.append("Run the repro-builder step for high and critical candidates.")
    else:
        steps.append("Skip the repro-builder step (disabled for this run).")
    if not settings.use_verifier:
        steps.append("Skip the verifier step (disabled for this run); return the scout's candidates.")
    return template.format(
        repo_path=state.head_dir,
        base_ref=state.base_ref,
        head_ref=state.head_ref,
        patch_path=state.patch_path,
        coverage_path=state.coverage_path or "none",
        run_notes="\n".join(f"- {s}" for s in steps),
    )


def build_agents(settings: Settings) -> dict[str, AgentDefinition]:
    models = {"risk-scout": settings.scout_model, "verifier": settings.verifier_model,
              "repro-builder": settings.repro_model}  # fmt: skip
    skills = {"risk-scout": ["review-rubric"], "verifier": ["review-rubric"], "repro-builder": ["write-repro-test"]}
    agents: dict[str, AgentDefinition] = {}
    for name in ("risk-scout", "verifier", "repro-builder"):
        if name == "verifier" and not settings.use_verifier:
            continue
        if name == "repro-builder" and not settings.use_repro:
            continue
        spec = load_agent(name)
        prompt = spec.body
        if settings.use_skills:
            # Same effect as the `skills:` frontmatter in Claude Code: the full skill text is preloaded.
            prompt += "".join(f'\n\n<skill name="{s}">\n{load_skill(s).body}\n</skill>' for s in skills[name])
        agents[name] = AgentDefinition(
            description=str(spec.meta.get("description", name)),
            prompt=prompt,
            tools=sdk_tool_names(spec.tools),
            model=models[name],
            effort=settings.effort,
        )
    return agents


def sandbox_server(state: RunState) -> Any:
    @tool(
        "run_tests",
        "Run one pytest file on the base or head revision in an isolated container (no network, "
        "read-only filesystem). Returns per-test outcomes and an evidence_id.",
        {"test_code": str, "test_path": str, "revision": str},
    )
    async def run_tests_tool(args: dict[str, Any]) -> dict[str, Any]:
        revision = str(args.get("revision", "head"))
        if revision not in ("base", "head"):
            return {"content": [{"type": "text", "text": "revision must be 'base' or 'head'"}], "is_error": True}
        repo = state.base_dir if revision == "base" else state.head_dir
        try:
            result = await asyncio.to_thread(
                run_tests, repo, str(args["test_code"]), str(args["test_path"]), revision=revision
            )
        except (SandboxError, KeyError) as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "is_error": True}
        return {"content": [{"type": "text", "text": result.model_dump_json()}]}

    return create_sdk_mcp_server(SANDBOX_SERVER, tools=[run_tests_tool])


def build_options(state: RunState, settings: Settings, hooks: ReviewHooks) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        cwd=state.repo,
        model=settings.model,
        max_turns=settings.max_turns,
        max_budget_usd=settings.max_budget_usd,
        effort=settings.effort,
        mcp_servers={
            ANALYSIS_SERVER: {
                "type": "stdio",
                "command": sys.executable,
                "args": ["-m", "gatekeeper.mcp_server.server"],
            },
            SANDBOX_SERVER: sandbox_server(state),
        },
        agents=build_agents(settings),
        hooks=hooks.matchers(),
        allowed_tools=["Read", "Grep", "Glob", "Agent", "Task", f"mcp__{ANALYSIS_SERVER}", f"mcp__{SANDBOX_SERVER}"],
        disallowed_tools=["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "WebFetch", "WebSearch"],
        permission_mode="dontAsk",
        setting_sources=[],
        system_prompt={
            "type": "preset",
            "preset": "claude_code",
            "append": "You are running as Gatekeeper, a pull-request review agent.",
        },
    )


def usage_from(result: ResultMessage | None, elapsed_ms: float) -> Usage:
    if result is None:
        return Usage(duration_ms=elapsed_ms)
    raw = result.usage or {}
    return Usage(
        input_tokens=int(raw.get("input_tokens", 0) or 0),
        output_tokens=int(raw.get("output_tokens", 0) or 0),
        cache_read_input_tokens=int(raw.get("cache_read_input_tokens", 0) or 0),
        cache_creation_input_tokens=int(raw.get("cache_creation_input_tokens", 0) or 0),
        cost_usd=round(float(result.total_cost_usd or 0.0), 6),
        duration_ms=float(result.duration_ms or elapsed_ms),
        duration_api_ms=float(result.duration_api_ms or 0),
        num_turns=int(result.num_turns or 0),
        models=sorted((result.model_usage or {}).keys()),
    )


async def _session(prompt: str, options: ClaudeAgentOptions, hooks: ReviewHooks) -> ResultMessage | None:
    final: ResultMessage | None = None
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage) and message.parent_tool_use_id is None:
            text = "".join(b.text for b in message.content if isinstance(b, TextBlock))
            if text.strip():
                hooks.last_text = text
        elif isinstance(message, ResultMessage):
            final = message
    return final


def _start(repo_path: str | Path, base_ref: str, head_ref: str, coverage_path: str | None) -> tuple[Path, RunState]:
    root = Path(repo_path).resolve()
    return root, begin(root, base_ref, head_ref, coverage_path=coverage_path)


async def review_async(
    repo_path: str | Path,
    base_ref: str,
    head_ref: str = "HEAD",
    settings: Settings | None = None,
    *,
    coverage_path: str | None = None,
) -> ReviewResult:
    settings = settings or Settings()
    root, state = await asyncio.to_thread(_start, repo_path, base_ref, head_ref, coverage_path)
    cache: dict[str, tuple[list[EvidenceItem], set[str]]] = {}

    def evidence() -> tuple[list[EvidenceItem], set[str]]:
        if "v" not in cache:
            cache["v"] = gather_evidence(root, state)
        return cache["v"]

    hooks = ReviewHooks(root, evidence_for_stop=evidence)
    options = build_options(state, settings, hooks)
    started = time.perf_counter()
    warnings: list[str] = []
    final: ResultMessage | None = None
    try:
        final = await asyncio.wait_for(_session(orchestrator_prompt(state, settings), options, hooks),
                                       settings.max_seconds)  # fmt: skip
    except TimeoutError:
        warnings.append(f"review stopped at the {settings.max_seconds:.0f}s time budget")
    elapsed = (time.perf_counter() - started) * 1000
    text = final.result if final is not None and final.result else hooks.last_text
    candidates: list[Finding] = parse_candidates(text) or []
    if final is not None and final.subtype != "success":
        warnings.append(f"session ended with '{final.subtype}' (budget or turn limit)")
    if not candidates and text and parse_candidates(text) is None:
        warnings.append("the session's final message held no findings JSON")
    warnings += [f"blocked: {b}" for b in hooks.blocked_calls]
    return await asyncio.to_thread(
        finalize,
        root, state, candidates, usage=usage_from(final, elapsed), extra_evidence=hooks.captured,
        stop_reason=final.subtype if final is not None else "timeout", warnings=warnings,
    )  # fmt: skip


def review(repo_path: str | Path, base_ref: str, head_ref: str = "HEAD", settings: Settings | None = None,
           *, coverage_path: str | None = None) -> ReviewResult:  # fmt: skip
    """Review ``base_ref...head_ref`` of the repository at ``repo_path``."""
    return asyncio.run(review_async(repo_path, base_ref, head_ref, settings, coverage_path=coverage_path))


def candidates_json(findings: list[Finding]) -> str:
    return json.dumps({"findings": [f.model_dump() for f in findings]}, indent=2)
