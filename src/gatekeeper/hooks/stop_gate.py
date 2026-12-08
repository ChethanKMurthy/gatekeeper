"""Stop gate: the review may not finish while a high or critical finding lacks support.

A high or critical candidate counts as supported when ``verify()`` accepts it
against the evidence gathered so far: it cites tool evidence anchored at its
location, or a confirmed reproduction test (fails on head, passes on base).
The gate blocks at most ``MAX_BLOCKS`` times per run, then lets the agent stop;
anything still unsupported is rejected by the final verification anyway.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from gatekeeper.evidence import EvidenceItem
from gatekeeper.findings import CandidateList, Finding
from gatekeeper.verify import verify

MAX_BLOCKS = 2
COUNTER_FILE = Path(".gatekeeper") / "stop_gate.json"
CANDIDATES_FILE = Path(".gatekeeper") / "work" / "candidates.json"
_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


@dataclass(frozen=True, slots=True)
class StopDecision:
    block: bool
    reason: str = ""


def parse_candidates(text: str | None) -> list[Finding] | None:
    """Findings from the agent's final message (a JSON object with a ``findings`` list), if any."""
    if not text:
        return None
    blobs = [m.group(1) for m in _JSON_BLOCK.finditer(text)]
    stripped = text.strip()
    if stripped.startswith("{"):
        blobs.append(stripped)
    for blob in reversed(blobs):
        try:
            data = json.loads(blob)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and isinstance(data.get("findings"), list):
            try:
                return CandidateList.model_validate(data).findings
            except ValidationError:
                continue
    return None


def load_candidates_file(root: Path) -> list[Finding] | None:
    path = root / CANDIDATES_FILE
    if not path.is_file():
        return None
    try:
        return CandidateList.model_validate_json(path.read_text()).findings
    except (ValidationError, ValueError):
        return None


def unsupported_blocking(
    findings: list[Finding], evidence: list[EvidenceItem], changed_files: set[str]
) -> list[Finding]:
    """High or critical findings that ``verify()`` would reject."""
    serious = [f for f in findings if f.severity in ("high", "critical") and f.status != "rejected"]
    checked = verify(serious, evidence, changed_files=changed_files)
    return [f for f in checked if f.status != "verified"]


def message_for(unsupported: list[Finding]) -> str:
    lines = ["These high or critical findings still need evidence before the review can finish:"]
    for f in unsupported:
        why = "; ".join(r.split(":", 1)[0] for r in f.rejection_reasons)
        lines.append(f"- {f.id} {f.file}:{f.lines[0]} ({f.severity}): {why}")
    lines.append(
        "For each one: cite an evidence_id from a Gatekeeper tool result at that location, or have "
        "repro-builder confirm a reproduction test (fails on head, passes on base), or downgrade it to "
        "medium with the reason, or drop it."
    )
    return "\n".join(lines)


def evaluate(
    findings: list[Finding] | None, evidence: list[EvidenceItem], changed_files: set[str], blocks_so_far: int
) -> StopDecision:
    if findings is None or blocks_so_far >= MAX_BLOCKS:
        return StopDecision(False)
    unsupported = unsupported_blocking(findings, evidence, changed_files)
    if not unsupported:
        return StopDecision(False)
    return StopDecision(True, message_for(unsupported))


def read_counter(root: Path, run_key: str) -> int:
    path = root / COUNTER_FILE
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return 0
    value = data.get(run_key, 0) if isinstance(data, dict) else 0
    return int(value) if isinstance(value, int) else 0


def bump_counter(root: Path, run_key: str) -> int:
    path = root / COUNTER_FILE
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, json.JSONDecodeError):
        data = {}
    data[run_key] = int(data.get(run_key, 0)) + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return int(data[run_key])
