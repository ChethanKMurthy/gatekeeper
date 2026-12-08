from __future__ import annotations

import json
from pathlib import Path

import pytest

from gatekeeper import cli
from gatekeeper.findings import Finding
from gatekeeper.mcp_server import adapters
from gatekeeper.session import begin, finalize, gather_evidence, load_state


def _caller_id(repo: Path) -> str:
    state = load_state(repo)
    assert state is not None
    evidence, _ = gather_evidence(repo, state)
    return next(e.evidence_id for e in evidence if e.tool == "find_callers" and e.file == "src/shipping/checkout.py")


def test_begin_prepares_worktrees_and_diff(case_repo: Path) -> None:
    state = begin(case_repo, "main", "change")
    assert Path(state.patch_path).read_text().startswith("diff --git")
    assert (Path(state.base_dir) / "src/shipping/rates.py").read_text().count("insured") > 0
    assert "insured" not in (Path(state.head_dir) / "src/shipping/rates.py").read_text()
    assert load_state(case_repo) == state


def test_begin_rejects_an_empty_change(case_repo: Path) -> None:
    from gatekeeper.changes import ChangeInputError

    with pytest.raises(ChangeInputError, match="no changes"):
        begin(case_repo, "change", "change")


def test_finalize_verifies_against_fresh_evidence(case_repo: Path) -> None:
    state = begin(case_repo, "main", "change")
    good = Finding(id="F1", file="src/shipping/checkout.py", lines=(5, 5), severity="high",
                   category="breaking_change", claim="`checkout_total` passes the removed `insured` keyword.",
                   evidence_ids=[_caller_id(case_repo)])  # fmt: skip
    invented = Finding(id="F2", file="src/shipping/rates.py", lines=(4, 4), severity="critical",
                       claim="Prices are wrong for 40 orders.", evidence_ids=["GK-aaaaaaaaaaaa"])  # fmt: skip
    result = finalize(case_repo, state, [good, invented])
    status = {f.id: f.status for f in result.findings}
    assert status == {"F1": "verified", "F2": "rejected"}
    assert {e.evidence_id for e in result.evidence} == set(good.evidence_ids)


def test_duplicate_ids_are_renumbered(case_repo: Path) -> None:
    state = begin(case_repo, "main", "change")
    f = Finding(id="F1", file="src/shipping/checkout.py", lines=(5, 5), severity="low", claim="x", evidence_ids=[])
    result = finalize(case_repo, state, [f, f])
    assert [x.id for x in result.findings] == ["F1", "F2"]


def test_cli_finalize_gate_then_outputs(case_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(case_repo)
    assert cli.main(["begin", "--base", "main", "--head", "change"]) == 0
    work = case_repo / ".gatekeeper" / "work"
    unsupported = {"findings": [{"id": "F1", "file": "src/shipping/rates.py", "lines": [4, 4], "severity": "high",
                                 "claim": "Breaks callers.", "evidence_ids": []}]}  # fmt: skip
    (work / "candidates.json").write_text(json.dumps(unsupported))
    # The gate sends the unsupported high finding back twice, then lets finalize through.
    assert cli.main(["finalize"]) == 3
    assert cli.main(["finalize"]) == 3
    assert cli.main(["finalize"]) == 0
    out = json.loads((work / "out" / "gatekeeper.json").read_text())
    assert out["findings"][0]["status"] == "rejected"
    assert (work / "out" / "gatekeeper.sarif").exists()
    assert load_state(case_repo) is None  # the run is finished; hooks go quiet


def test_cli_finalize_without_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["finalize"]) == 2


def test_evidence_for_run_matches_adapters(case_repo: Path) -> None:
    state = begin(case_repo, "main", "change")
    evidence, changed = gather_evidence(case_repo, state)
    assert changed == {"src/shipping/rates.py"}
    assert any(e.rule == "CG-API-001" for e in evidence)
    assert len(adapters.TOOLS) == 5
