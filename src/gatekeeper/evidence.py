"""Evidence items: the only facts a finding may stand on.

Every tool result carries an ``evidence_id`` derived from what it says (tool
name, file, line range and rule), not from when or where it ran. Re-running a
tool on the same change yields the same ids, so a finding can be re-checked
later against a fresh run of the tools.
"""

from __future__ import annotations

import hashlib
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

EVIDENCE_PREFIX = "GK-"


def evidence_id(tool: str, file: str | None, start_line: int | None, end_line: int | None,
                rule: str) -> str:  # fmt: skip
    """Stable id for one tool result: a short hash of tool, file, line range and rule."""
    key = "\x1f".join([tool, file or "", str(start_line or 0), str(end_line or start_line or 0), rule])
    return EVIDENCE_PREFIX + hashlib.sha256(key.encode()).hexdigest()[:12]


class EvidenceItem(BaseModel):
    """One result of one tool call."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    tool: str
    file: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    rule: str
    message: str
    data: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def make(
        cls,
        tool: str,
        rule: str,
        message: str,
        *,
        file: str | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> EvidenceItem:
        end = end_line if end_line is not None else start_line
        return cls(
            evidence_id=evidence_id(tool, file, start_line, end, rule),
            tool=tool,
            file=file,
            start_line=start_line,
            end_line=end,
            rule=rule,
            message=message,
            data=data or {},
        )

    def text(self) -> str:
        """Everything this item states, as one string (used to check claims against it)."""
        return " ".join([self.rule, self.message, _flatten(self.data)])


class ToolResponse(BaseModel):
    """What every Gatekeeper tool returns."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    results: list[EvidenceItem]
    warnings: list[str] = Field(default_factory=list)


def _flatten(value: object) -> str:
    if isinstance(value, dict):
        return " ".join(f"{k} {_flatten(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return " ".join(_flatten(v) for v in value)
    return "" if value is None else str(value)


def dedupe(items: list[EvidenceItem]) -> list[EvidenceItem]:
    """Drop repeated evidence ids, keeping the first occurrence."""
    seen: dict[str, EvidenceItem] = {}
    for item in items:
        seen.setdefault(item.evidence_id, item)
    return list(seen.values())
