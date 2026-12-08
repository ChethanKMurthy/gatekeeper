from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from gatekeeper.changes import ChangeInputError, load_change
from gatekeeper.evidence import EvidenceItem, evidence_id
from gatekeeper.mcp_server import adapters
from tests.conftest import CASES, case_change

ID = re.compile(r"^GK-[0-9a-f]{12}$")
ALL_TOOLS = [*adapters.TOOLS.items(), ("find_callers", adapters.find_callers)]


def _shape(item: EvidenceItem, tool: str) -> None:
    assert ID.match(item.evidence_id)
    assert item.tool == tool
    assert item.rule and item.message
    assert item.evidence_id == evidence_id(tool, item.file, item.start_line, item.end_line, item.rule)
    if item.start_line is not None:
        assert item.end_line is not None and item.end_line >= item.start_line >= 1


@pytest.mark.parametrize(("name", "fn"), ALL_TOOLS)
def test_result_shape(any_case: str, name: str, fn: object) -> None:
    items = fn(case_change(any_case))  # type: ignore[operator]
    for item in items:
        _shape(item, name)
    assert len({i.evidence_id for i in items}) == len(items), "evidence ids must be unique per tool call"


def test_evidence_ids_are_stable_across_runs(any_case: str) -> None:
    first = [i.evidence_id for i in adapters.all_evidence(case_change(any_case))]
    adapters._report_cache.clear()
    adapters._context_cache.clear()
    second = [i.evidence_id for i in adapters.all_evidence(case_change(any_case))]
    assert first == second


def test_evidence_ids_do_not_depend_on_location_on_disk(tmp_path: Path) -> None:
    copy = tmp_path / "elsewhere"
    shutil.copytree(CASES / "py-breaking-001", copy)
    here = {i.evidence_id for i in adapters.all_evidence(case_change("py-breaking-001"))}
    there = {i.evidence_id for i in adapters.all_evidence(
        load_change(copy / "base", patch_path=str(copy / "change.patch")))}  # fmt: skip
    assert here == there


def test_breaking_change_reports_the_stale_caller() -> None:
    change = case_change("py-breaking-001")
    findings = adapters.analyze_change(change)
    assert any(f.rule == "CG-API-001" and f.file == "src/shipping/rates.py" for f in findings)
    callers = adapters.find_callers(change, "shipping_cost")
    assert {(c.file, c.start_line) for c in callers} >= {("src/shipping/checkout.py", 5)}
    assert adapters.find_callers(change, "no_such_function") == []


def test_coverage_splits_covered_and_uncovered_ranges() -> None:
    items = adapters.changed_line_coverage(case_change("py-coverage-001"))
    states = {(i.rule, i.start_line) for i in items}
    assert ("coverage:uncovered", 5) in states
    assert ("coverage:covered", 4) in states


def test_coverage_without_report_is_empty() -> None:
    d = CASES / "py-coverage-001"
    change = load_change(d / "base", patch_path=str(d / "change.patch"))
    assert adapters.changed_line_coverage(change) == []


def test_secrets_are_masked() -> None:
    items = adapters.scan_secrets(case_change("py-secret-001"))
    assert items
    patch = (CASES / "py-secret-001" / "change.patch").read_text()
    secret = re.search(r"PAYMENTS_API_KEY = \"([^\"]+)\"", patch)
    assert secret is not None
    for item in items:
        assert secret.group(1) not in item.model_dump_json()
        assert "*" in item.data["masked"]


def test_migrations_only_reports_data_migrations() -> None:
    assert [i.rule for i in adapters.check_migrations(case_change("py-migration-001"))] == ["CG-MIG-001"]
    assert adapters.check_migrations(case_change("py-breaking-001")) == []


def test_negative_control_has_no_findings() -> None:
    change = case_change("py-neg-001")
    assert adapters.analyze_change(change) == []
    assert adapters.scan_secrets(change) == []


def _mini_repo(tmp_path: Path, base: str, head: str, name: str = "app.py") -> tuple[Path, str]:
    import difflib

    repo = tmp_path / "base"
    repo.mkdir()
    (repo / name).write_text(base)
    diff = "".join(difflib.unified_diff(base.splitlines(True), head.splitlines(True), f"a/{name}", f"b/{name}"))
    return repo, f"diff --git a/{name} b/{name}\n{diff}"


def test_new_lint_issues_ignores_pre_existing_problems(tmp_path: Path) -> None:
    base = "def f():\n    try:\n        return 1\n    except:\n        pass\n"
    head = "def g():\n    return 0\n\n\ndef f():\n    try:\n        return 1\n    except:\n        pass\n\n\ndef h(x):\n    try:\n        return x\n    except:\n        pass\n"
    repo, diff = _mini_repo(tmp_path, base, head)
    items = adapters.new_lint_issues(load_change(repo, diff=diff))
    # Only the new bare except (in h, line 15) is reported; the shifted one in f is pre-existing.
    assert [i.start_line for i in items if i.rule == "ruff:E722"] == [15]


def test_deleted_file_is_handled(tmp_path: Path) -> None:
    repo, diff = _mini_repo(tmp_path, "x = 1\n", "")
    diff = diff.replace("+++ b/app.py", "+++ /dev/null").replace("diff --git a/app.py b/app.py\n",
                                                                   "diff --git a/app.py b/app.py\ndeleted file mode 100644\n")  # fmt: skip
    change = load_change(repo, diff=diff)
    for _, fn in ALL_TOOLS:
        fn(change)  # type: ignore[operator]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"diff": ""}, "empty"),
        ({"diff": None}, "exactly one"),
        ({"diff": "x", "patch_path": "y"}, "exactly one"),
        ({"patch_path": "/no/such.patch"}, "not found"),
        ({"diff": "+" * 1_000_001}, "larger than"),
    ],
)
def test_bad_inputs(tmp_path: Path, kwargs: dict[str, str | None], message: str) -> None:
    with pytest.raises(ChangeInputError, match=message):
        load_change(tmp_path, **kwargs)  # type: ignore[arg-type]


def test_bad_repo_path() -> None:
    with pytest.raises(ChangeInputError, match="does not exist"):
        load_change("/definitely/not/here", diff="x")


def test_base_ref_reads_the_base_revision_from_git(case_repo: Path) -> None:
    patch = (CASES / "py-breaking-001" / "change.patch").read_text()
    change = load_change(case_repo, diff=patch, base_ref="main")
    assert any(i.rule == "CG-API-001" for i in adapters.analyze_change(change))
