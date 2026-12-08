"""The demo repository: the three bug branches are flagged by the tools, the refactors are not."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

from gatekeeper.changes import load_change
from gatekeeper.mcp_server import adapters

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {
    "bug/bulk-discount-off-by-one": {"CG-LOG-001"},
    "bug/drop-currency-param": {"CG-API-001"},
    "bug/customer-search": {"RUFF-S608"},
    "refactor/rename-round-helper": set(),
    "refactor/extract-discount": set(),
}


@pytest.fixture(scope="module")
def demo_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    spec = importlib.util.spec_from_file_location("make_demo_repo", ROOT / "demo" / "make_demo_repo.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return Path(mod.build(tmp_path_factory.mktemp("demo") / "repo"))


@pytest.mark.parametrize(("branch", "rules"), EXPECTED.items())
def test_branch_findings(demo_repo: Path, branch: str, rules: set[str]) -> None:
    diff = subprocess.run(["git", "diff", "main", branch], cwd=demo_repo, capture_output=True, text=True, check=True)
    change = load_change(demo_repo, diff=diff.stdout, base_ref="main")
    found = {i.rule for i in adapters.analyze_change(change) if i.data["severity"] in ("high", "critical", "medium")}
    assert rules <= found
    if not rules:
        assert adapters.analyze_change(change) == []
