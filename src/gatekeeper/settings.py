"""Run settings, read from environment variables (``GATEKEEPER_*``).

API keys are never read here: the Agent SDK and the Anthropic client take
``ANTHROPIC_API_KEY`` from the environment themselves.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal

Effort = Literal["low", "medium", "high", "xhigh", "max"]


def _env(name: str, default: str) -> str:
    return os.environ.get(f"GATEKEEPER_{name}", default)


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class Settings:
    model: str = field(default_factory=lambda: _env("MODEL", "sonnet"))
    scout_model: str = field(default_factory=lambda: _env("SCOUT_MODEL", "haiku"))
    verifier_model: str = field(default_factory=lambda: _env("VERIFIER_MODEL", "sonnet"))
    repro_model: str = field(default_factory=lambda: _env("REPRO_MODEL", "sonnet"))
    effort: Effort | None = field(default_factory=lambda: _effort(_env("EFFORT", "")))
    max_turns: int = field(default_factory=lambda: int(_float("MAX_TURNS", 30)))
    max_budget_usd: float = field(default_factory=lambda: _float("MAX_BUDGET_USD", 2.0))
    max_seconds: float = field(default_factory=lambda: _float("MAX_SECONDS", 900))
    use_skills: bool = field(default_factory=lambda: _env("SKILLS", "1") != "0")
    use_verifier: bool = field(default_factory=lambda: _env("VERIFIER", "1") != "0")
    use_repro: bool = field(default_factory=lambda: _env("REPRO", "1") != "0")


def _effort(value: str) -> Effort | None:
    if value in ("low", "medium", "high", "xhigh", "max"):
        return value  # type: ignore[return-value]
    return None
