from __future__ import annotations

import json
from pathlib import Path

from gatekeeper.findings import Finding, ReviewResult, Usage, json_schema
from gatekeeper.output import COMMENT_MARKER, to_markdown, to_sarif, write_all


def _result() -> ReviewResult:
    return ReviewResult(
        repo="/r", base_ref="a" * 40, head_ref="b" * 40,
        findings=[
            Finding(id="F1", file="src/a.py", lines=(3, 4), severity="high", category="breaking_change",
                    claim="`f` | breaks its caller.", evidence_ids=["GK-0123456789ab"], status="verified"),
            Finding(id="F2", file="src/b.py", lines=(9, 9), severity="low", category="test_gap",
                    claim="No test covers `g`.", evidence_ids=["GK-ba9876543210"], status="verified"),
            Finding(id="F3", file="src/c.py", lines=(1, 1), severity="critical", claim="Made up | claim.",
                    status="rejected", rejection_reasons=["unknown_evidence: cites GK-x"]),
        ],
        usage=Usage(cost_usd=0.4321, duration_ms=61000, num_turns=12),
    )  # fmt: skip


def test_sarif_contains_only_verified_findings() -> None:
    sarif = to_sarif(_result())
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "Gatekeeper"
    results = run["results"]
    assert [r["level"] for r in results] == ["error", "note"]
    first = results[0]
    assert first["locations"][0]["physicalLocation"]["region"] == {"startLine": 3, "endLine": 4}
    assert first["properties"]["evidence_ids"] == ["GK-0123456789ab"]
    rule_ids = [r["id"] for r in run["tool"]["driver"]["rules"]]
    assert all(rule_ids[r["ruleIndex"]] == r["ruleId"] for r in results)
    assert len({r["partialFingerprints"]["gatekeeper/v1"] for r in results}) == 2


def test_markdown_lists_verified_and_collapses_rejected() -> None:
    md = to_markdown(_result())
    assert md.startswith(COMMENT_MARKER)
    assert "HIGH" in md and "`src/a.py:3-4`" in md and "`GK-0123456789ab`" in md
    assert "<details>" in md and "1 candidate finding rejected" in md and "unknown_evidence" in md
    assert "Made up \\| claim." in md
    assert md.index("HIGH") < md.index("LOW")
    assert "$0.43" in md


def test_markdown_without_findings() -> None:
    md = to_markdown(ReviewResult(repo="/r", base_ref="a", head_ref="b"))
    assert "No verified findings" in md and "<details>" not in md


def test_write_all(tmp_path: Path) -> None:
    paths = write_all(_result(), tmp_path / "out")
    assert json.loads(paths["json"].read_text())["findings"][0]["id"] == "F1"
    assert json.loads(paths["sarif"].read_text())["version"] == "2.1.0"
    assert paths["markdown"].read_text().startswith(COMMENT_MARKER)


def test_schema_export() -> None:
    schema = json_schema()
    assert schema["title"] == "ReviewResult"
    finding = schema["$defs"]["Finding"]
    assert {"evidence_ids", "severity", "claim", "file", "lines", "status"} <= set(finding["properties"])
