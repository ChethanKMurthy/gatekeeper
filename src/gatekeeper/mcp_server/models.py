"""Input models for the Gatekeeper MCP tools."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChangeInput(BaseModel):
    """A change to analyse: a repository checkout plus a unified diff."""

    model_config = ConfigDict(extra="forbid")

    repo_path: str = Field(description="Path to the repository checkout.")
    diff: str | None = Field(default=None, description="Unified diff text (git diff output).")
    patch_path: str | None = Field(default=None, description="Path to a patch file instead of `diff`.")
    base_ref: str | None = Field(
        default=None,
        description="Git ref of the base revision. Without it, repo_path must hold the base revision.",
    )

    @model_validator(mode="after")
    def _one_diff(self) -> ChangeInput:
        if (self.diff is None) == (self.patch_path is None):
            raise ValueError("provide exactly one of 'diff' and 'patch_path'")
        return self


class CoverageInput(ChangeInput):
    coverage_path: str | None = Field(
        default=None, description="Coverage report for the head revision (Cobertura XML, LCOV or coverage.py JSON)."
    )


class CallersInput(ChangeInput):
    symbol: str | None = Field(
        default=None, description="Name or qualified name of one changed function; omit for all."
    )


class RunTestsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_code: str = Field(description="Complete pytest file contents.")
    test_path: str = Field(
        description="Where to write it, relative to the repository root, e.g. tests/test_repro_x.py."
    )
    revision: str = Field(default="head", description="'base' or 'head'.")
