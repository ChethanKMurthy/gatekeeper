from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from gatekeeper.mcp_server import server as srv
from tests.conftest import CASES

EXPECTED = {"analyze_change", "find_callers", "changed_line_coverage", "new_lint_issues", "scan_secrets",
            "check_migrations"}  # fmt: skip


def _args(case_id: str, **extra: Any) -> dict[str, Any]:
    d = CASES / case_id
    return {"repo_path": str(d / "base"), "patch_path": str(d / "change.patch"), **extra}


async def _call(name: str, args: dict[str, Any]) -> Any:
    return await srv.build_server().call_tool(name, args)


async def _error_text(name: str, args: dict[str, Any]) -> str:
    """The error a failing call reports, whether the SDK raises it or wraps it in the result."""
    try:
        result = await _call(name, args)
    except ToolError as exc:
        return str(exc)
    assert result.is_error
    return json.dumps(result.model_dump(mode="json"))


async def test_lists_six_read_only_tools() -> None:
    tools = await srv.build_server().list_tools()
    assert {t.name for t in tools} == EXPECTED
    for t in tools:
        assert t.description
        assert "repo_path" in t.input_schema["properties"]
        assert t.annotations is not None and t.annotations.read_only_hint is True


async def test_sandbox_server_lists_run_tests(tmp_path: Path) -> None:
    tools = await srv.build_sandbox_server(tmp_path, tmp_path).list_tools()
    assert [t.name for t in tools] == ["run_tests"]


async def test_call_returns_structured_results() -> None:
    result = await _call("find_callers", _args("py-breaking-001", symbol="shipping_cost"))
    assert not result.is_error
    payload = result.structured_content
    assert payload["tool"] == "find_callers"
    assert {(r["file"], r["start_line"]) for r in payload["results"]} >= {("src/shipping/checkout.py", 5)}


async def test_coverage_tool_without_report_warns() -> None:
    result = await _call("changed_line_coverage", _args("py-coverage-001"))
    assert result.structured_content["results"] == []
    assert result.structured_content["warnings"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"repo_path": "/no/such/dir", "diff": "x"}, "does not exist"),
        ({"repo_path": str(CASES), "diff": "+" * 1_000_001}, "larger than"),
        ({"repo_path": str(CASES)}, "exactly one"),
    ],
)
async def test_errors_are_reported_not_raised(args: dict[str, Any], message: str) -> None:
    assert message in await _error_text("analyze_change", args)


async def test_timeout_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setattr(srv, "TOOL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(srv.adapters, "scan_secrets", lambda change: time.sleep(0.5) or [])
    assert "exceeded" in await _error_text("scan_secrets", _args("py-secret-001"))


def test_stdio_server_starts_and_lists_tools() -> None:
    import asyncio

    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def run() -> set[str]:
        params = StdioServerParameters(command=sys.executable, args=["-m", "gatekeeper.mcp_server.server"])
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            return {t.name for t in (await session.list_tools()).tools}

    assert asyncio.run(run()) == EXPECTED
