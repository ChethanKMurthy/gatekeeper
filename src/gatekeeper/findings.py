"""Finding and review-result models, and their JSON schema."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from gatekeeper import __version__
from gatekeeper.evidence import EvidenceItem

SCHEMA_VERSION = "1"
Severity = Literal["critical", "high", "medium", "low"]
Status = Literal["candidate", "verified", "rejected"]
SEVERITY_RANK: dict[str, int] = {"critical": 3, "high": 2, "medium": 1, "low": 0}
Category = Literal[
    "breaking_change", "behavior_change", "logic_change", "correctness", "syntax_error", "security",
    "secret_exposure", "error_handling", "concurrency", "test_gap", "coverage_gap", "test_integrity",
    "data_migration", "dependency", "complexity", "debug_artifact", "configuration", "type_safety",
    "prompt_injection",
]  # fmt: skip
CATEGORIES: tuple[str, ...] = get_args(Category)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Repro(_Model):
    """A reproduction test: fails on the head revision and passes on base."""

    test_path: str
    test_sha256: str = ""
    head_evidence_id: str | None = None
    base_evidence_id: str | None = None
    attempts: int = 1
    confirmed: bool = False
    note: str = ""


class Finding(_Model):
    id: str = Field(description="Short id unique within one review, e.g. F1.")
    file: str
    lines: tuple[int, int]
    severity: Severity
    category: Category = "correctness"
    claim: str = Field(description="One or two sentences: what breaks, for whom, and why.")
    evidence_ids: list[str] = Field(default_factory=list)
    status: Status = "candidate"
    rejection_reasons: list[str] = Field(default_factory=list)
    downgraded_from: Severity | None = None
    repro: Repro | None = None

    @property
    def rank(self) -> int:
        return SEVERITY_RANK[self.severity]


class Usage(_Model):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: float = 0.0
    duration_api_ms: float = 0.0
    num_turns: int = 0
    models: list[str] = Field(default_factory=list)

    def add(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
            cache_creation_input_tokens=self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            cost_usd=round(self.cost_usd + other.cost_usd, 6),
            duration_ms=self.duration_ms + other.duration_ms,
            duration_api_ms=self.duration_api_ms + other.duration_api_ms,
            num_turns=self.num_turns + other.num_turns,
            models=sorted(set(self.models) | set(other.models)),
        )


class ReviewResult(_Model):
    schema_version: str = SCHEMA_VERSION
    gatekeeper_version: str = __version__
    repo: str
    base_ref: str
    head_ref: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    findings: list[Finding] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    stop_reason: str | None = None
    warnings: list[str] = Field(default_factory=list)

    def verified(self) -> list[Finding]:
        return sorted((f for f in self.findings if f.status == "verified"), key=lambda f: (-f.rank, f.file, f.lines))

    def rejected(self) -> list[Finding]:
        return [f for f in self.findings if f.status == "rejected"]


class CandidateList(_Model):
    """What the agent returns at the end of a review."""

    findings: list[Finding]
    summary: str = ""


def json_schema() -> dict[str, Any]:
    return ReviewResult.model_json_schema()


def candidate_schema() -> dict[str, Any]:
    return CandidateList.model_json_schema()


def write_schema(path: str) -> None:
    with open(path, "w") as fh:
        json.dump(json_schema(), fh, indent=2)
        fh.write("\n")
