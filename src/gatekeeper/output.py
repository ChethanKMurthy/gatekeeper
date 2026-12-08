"""Write a review result as JSON, SARIF 2.1.0 and a Markdown pull-request comment."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from gatekeeper import __version__
from gatekeeper.findings import Finding, ReviewResult

INFORMATION_URI = "https://github.com/ChethanKMurthy/gatekeeper"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_LEVEL = {"critical": "error", "high": "error", "medium": "warning", "low": "note"}
# GitHub code scanning reads this property to rank security alerts.
_SECURITY_SEVERITY = {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "2.0"}
_BADGE = {"critical": "🔴 CRITICAL", "high": "🟠 HIGH", "medium": "🟡 MEDIUM", "low": "⚪ LOW"}
COMMENT_MARKER = "<!-- gatekeeper-review -->"


def to_json(result: ReviewResult) -> str:
    return result.model_dump_json(indent=2) + "\n"


def _fingerprint(f: Finding) -> str:
    key = f"{f.file}\x1f{f.category}\x1f{' '.join(f.claim.split()).lower()}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def to_sarif(result: ReviewResult) -> dict[str, Any]:
    findings = result.verified()
    categories = sorted({f.category for f in findings})
    rules = [
        {
            "id": f"gatekeeper/{c}",
            "name": c.replace("_", " ").title().replace(" ", ""),
            "shortDescription": {"text": c.replace("_", " ")},
            "helpUri": INFORMATION_URI,
        }
        for c in categories
    ]
    index = {c: i for i, c in enumerate(categories)}
    results = []
    for f in findings:
        start, end = min(f.lines), max(f.lines)
        results.append(
            {
                "ruleId": f"gatekeeper/{f.category}",
                "ruleIndex": index[f.category],
                "level": _LEVEL[f.severity],
                "message": {"text": f.claim},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": f.file, "uriBaseId": "%SRCROOT%"},
                            "region": {"startLine": max(start, 1), "endLine": max(end, 1)},
                        }
                    }
                ],
                "partialFingerprints": {"gatekeeper/v1": _fingerprint(f)},
                "properties": {
                    "severity": f.severity,
                    "security-severity": _SECURITY_SEVERITY[f.severity],
                    "evidence_ids": f.evidence_ids,
                    "reproduced": bool(f.repro and f.repro.confirmed),
                },
            }
        )
    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "Gatekeeper",
                        "version": __version__,
                        "semanticVersion": __version__,
                        "informationUri": INFORMATION_URI,
                        "rules": rules,
                    }
                },
                "originalUriBaseIds": {"%SRCROOT%": {"uri": "file:///"}},
                "results": results,
                "properties": {"base_ref": result.base_ref, "head_ref": result.head_ref},
            }
        ],
    }


def to_sarif_json(result: ReviewResult) -> str:
    return json.dumps(to_sarif(result), indent=2) + "\n"


def _escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _location(f: Finding) -> str:
    start, end = min(f.lines), max(f.lines)
    return f"`{f.file}:{start}`" if start == end else f"`{f.file}:{start}-{end}`"


def to_markdown(result: ReviewResult) -> str:
    verified = result.verified()
    rejected = result.rejected()
    lines = [COMMENT_MARKER, "## Gatekeeper review", ""]
    if verified:
        worst = verified[0].severity
        lines.append(
            f"**{len(verified)} verified finding{'s' if len(verified) != 1 else ''}** "
            f"(highest severity: {worst}). Every finding below cites tool evidence or a reproducing test."
        )
    else:
        lines.append("**No verified findings.** Nothing in this change is backed by tool evidence as a risk.")
    lines.append("")
    for f in verified:
        lines.append(f"### {_BADGE[f.severity]} · {f.category.replace('_', ' ')} · {_location(f)}")
        lines.append("")
        lines.append(f.claim.strip())
        lines.append("")
        details = [f"Evidence: {', '.join(f'`{e}`' for e in f.evidence_ids)}"]
        if f.repro is not None and f.repro.confirmed:
            details.append(f"Reproduced by `{f.repro.test_path}` (fails on head, passes on base)")
        if f.downgraded_from:
            details.append(f"Downgraded from {f.downgraded_from}: {f.repro.note if f.repro else 'not reproduced'}")
        lines += [f"<sub>{' · '.join(details)}</sub>", ""]
    if rejected:
        lines += [
            "<details>",
            f"<summary>{len(rejected)} candidate finding{'s' if len(rejected) != 1 else ''} rejected by verification</summary>",
            "",
            "| Location | Severity | Claim | Why rejected |",
            "|---|---|---|---|",
        ]
        for f in rejected:
            reasons = "; ".join(r.split(":", 1)[0] for r in f.rejection_reasons) or "rejected"
            lines.append(f"| {_location(f)} | {f.severity} | {_escape(f.claim)[:200]} | {_escape(reasons)} |")
        lines += ["", "</details>", ""]
    u = result.usage
    footer = [f"Gatekeeper {result.gatekeeper_version}", f"{result.base_ref[:12]}…{result.head_ref[:12]}"]
    if u.num_turns:
        footer += [f"{u.num_turns} turns", f"{u.duration_ms / 1000:.0f}s", f"${u.cost_usd:.2f}"]
    lines.append(f"<sub>{' · '.join(footer)}</sub>")
    return "\n".join(lines) + "\n"


def write_all(result: ReviewResult, out_dir: str | Path) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {
        "json": out / "gatekeeper.json",
        "sarif": out / "gatekeeper.sarif",
        "markdown": out / "gatekeeper.md",
    }
    paths["json"].write_text(to_json(result))
    paths["sarif"].write_text(to_sarif_json(result))
    paths["markdown"].write_text(to_markdown(result))
    return paths
