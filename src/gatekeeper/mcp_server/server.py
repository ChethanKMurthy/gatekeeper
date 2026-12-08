"""Gatekeeper MCP server (stdio).

Six read-only analysis tools backed by ChangeGuard. With ``--sandbox`` the
server instead exposes ``run_tests``, which runs a pytest file against the
base or head checkout inside the container sandbox.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from changeguard.errors import ChangeGuardError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from gatekeeper import __version__
from gatekeeper.changes import ChangeInputError, LoadedChange, load_change
from gatekeeper.evidence import EvidenceItem, ToolResponse
from gatekeeper.mcp_server import adapters
from gatekeeper.mcp_server.models import CallersInput, ChangeInput, CoverageInput, RunTestsInput
from gatekeeper.sandbox import SandboxError, SandboxResult, run_tests

TOOL_TIMEOUT_SECONDS = float(os.environ.get("GATEKEEPER_TOOL_TIMEOUT", "30"))
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

RepoPath = Annotated[str, Field(description="Path to the repository checkout.")]
Diff = Annotated[str | None, Field(description="Unified diff text (git diff output).")]
PatchPath = Annotated[str | None, Field(description="Path to a patch file, instead of `diff`.")]
BaseRef = Annotated[
    str | None,
    Field(description="Git ref of the base revision. Without it, repo_path must hold the base revision."),
]

INSTRUCTIONS = """\
Gatekeeper analysis tools. Every result has an evidence_id; cite these ids for
every claim you make about the change. Ids are stable: the same change always
yields the same ids. Pass the repository path and either the diff text or a
patch file path; pass base_ref when the checkout is at the head revision."""


async def _run[T](fn: Callable[[], T]) -> T:
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn), TOOL_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise ToolError(f"tool call exceeded {TOOL_TIMEOUT_SECONDS:.0f} seconds") from exc
    except (ChangeInputError, ChangeGuardError, SandboxError, ValidationError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


def _load(inp: ChangeInput, coverage_path: str | None = None) -> LoadedChange:
    return load_change(
        inp.repo_path, diff=inp.diff, patch_path=inp.patch_path, base_ref=inp.base_ref,
        coverage_path=coverage_path,
    )  # fmt: skip


def _respond(tool: str, items: list[EvidenceItem], warnings: list[str] | None = None) -> ToolResponse:
    return ToolResponse(tool=tool, results=items, warnings=warnings or [])


def build_server() -> MCPServer:
    server: MCPServer = MCPServer("gatekeeper", version=__version__, instructions=INSTRUCTIONS)

    @server.tool(annotations=READ_ONLY)
    async def analyze_change(
        repo_path: RepoPath, diff: Diff = None, patch_path: PatchPath = None, base_ref: BaseRef = None
    ) -> ToolResponse:
        """All ChangeGuard findings for the change: breaking calls, security patterns, test gaps, logic changes and more."""

        def work() -> ToolResponse:
            inp = ChangeInput(repo_path=repo_path, diff=diff, patch_path=patch_path, base_ref=base_ref)
            return _respond("analyze_change", adapters.analyze_change(_load(inp)))

        return await _run(work)

    @server.tool(annotations=READ_ONLY)
    async def find_callers(
        repo_path: RepoPath,
        diff: Diff = None,
        patch_path: PatchPath = None,
        base_ref: BaseRef = None,
        symbol: Annotated[
            str | None, Field(description="One changed function (name or qualified name); omit for all.")
        ] = None,
    ) -> ToolResponse:
        """Call sites, across the repository, of functions and methods the change modifies or removes."""

        def work() -> ToolResponse:
            inp = CallersInput(repo_path=repo_path, diff=diff, patch_path=patch_path, base_ref=base_ref, symbol=symbol)
            return _respond("find_callers", adapters.find_callers(_load(inp), inp.symbol))

        return await _run(work)

    @server.tool(annotations=READ_ONLY)
    async def changed_line_coverage(
        repo_path: RepoPath,
        diff: Diff = None,
        patch_path: PatchPath = None,
        base_ref: BaseRef = None,
        coverage_path: Annotated[str | None, Field(description="Coverage report for the head revision.")] = None,
    ) -> ToolResponse:
        """Which changed executable lines a coverage report says ran, and which never ran."""

        def work() -> ToolResponse:
            inp = CoverageInput(
                repo_path=repo_path, diff=diff, patch_path=patch_path, base_ref=base_ref, coverage_path=coverage_path
            )
            if inp.coverage_path is None:
                return _respond("changed_line_coverage", [], ["no coverage_path given; nothing to report"])
            return _respond("changed_line_coverage", adapters.changed_line_coverage(_load(inp, inp.coverage_path)))

        return await _run(work)

    @server.tool(annotations=READ_ONLY)
    async def new_lint_issues(
        repo_path: RepoPath, diff: Diff = None, patch_path: PatchPath = None, base_ref: BaseRef = None
    ) -> ToolResponse:
        """Lint issues (Ruff) that the change introduced in Python files. Pre-existing issues are excluded."""

        def work() -> ToolResponse:
            inp = ChangeInput(repo_path=repo_path, diff=diff, patch_path=patch_path, base_ref=base_ref)
            return _respond("new_lint_issues", adapters.new_lint_issues(_load(inp)))

        return await _run(work)

    @server.tool(annotations=READ_ONLY)
    async def scan_secrets(
        repo_path: RepoPath, diff: Diff = None, patch_path: PatchPath = None, base_ref: BaseRef = None
    ) -> ToolResponse:
        """Hard-coded credentials on lines the change adds. Values are masked."""

        def work() -> ToolResponse:
            inp = ChangeInput(repo_path=repo_path, diff=diff, patch_path=patch_path, base_ref=base_ref)
            return _respond("scan_secrets", adapters.scan_secrets(_load(inp)))

        return await _run(work)

    @server.tool(annotations=READ_ONLY)
    async def check_migrations(
        repo_path: RepoPath, diff: Diff = None, patch_path: PatchPath = None, base_ref: BaseRef = None
    ) -> ToolResponse:
        """Destructive database migrations: dropped or rewritten tables and columns, and dropped columns still in use."""

        def work() -> ToolResponse:
            inp = ChangeInput(repo_path=repo_path, diff=diff, patch_path=patch_path, base_ref=base_ref)
            return _respond("check_migrations", adapters.check_migrations(_load(inp)))

        return await _run(work)

    return server


def build_sandbox_server(base_dir: Path, head_dir: Path) -> MCPServer:
    server: MCPServer = MCPServer(
        "gatekeeper-sandbox",
        version=__version__,
        instructions="run_tests runs one pytest file against the base or head revision in an isolated container.",
    )

    async def run_tests_tool(
        test_code: Annotated[str, Field(description="Complete pytest file contents.")],
        test_path: Annotated[str, Field(description="Relative path for the test file, e.g. tests/test_repro_x.py.")],
        revision: Annotated[str, Field(description="'base' or 'head'.")] = "head",
    ) -> SandboxResult:
        """Run a pytest file in the sandbox (no network, read-only filesystem) on the base or head revision."""
        inp = RunTestsInput(test_code=test_code, test_path=test_path, revision=revision)
        if inp.revision not in ("base", "head"):
            raise ToolError("revision must be 'base' or 'head'")
        repo = base_dir if inp.revision == "base" else head_dir
        try:
            return await asyncio.to_thread(run_tests, repo, inp.test_code, inp.test_path, revision=inp.revision)
        except SandboxError as exc:
            raise ToolError(str(exc)) from exc

    # Registered under the public name; the function name avoids shadowing the import.
    server.add_tool(run_tests_tool, name="run_tests")
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="gatekeeper-mcp", description=__doc__)
    parser.add_argument("--sandbox", action="store_true", help="serve run_tests instead of the analysis tools")
    parser.add_argument("--base-dir", default=os.environ.get("GATEKEEPER_BASE_DIR", ".gatekeeper/work/base"))
    parser.add_argument("--head-dir", default=os.environ.get("GATEKEEPER_HEAD_DIR", "."))
    args = parser.parse_args(argv)
    if args.sandbox:
        build_sandbox_server(Path(args.base_dir).resolve(), Path(args.head_dir).resolve()).run()
    else:
        build_server().run()


if __name__ == "__main__":
    main()
