"""Recorded model runs, so evaluation re-runs are free and reproducible.

A recording is keyed by the system's name and configuration, the case's file
contents and the prompt files the system sends. Any change to those makes the
replay miss, which the runner reports instead of silently calling the API.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from gatekeeper.agents import plugin_dir
from gatekeeper.evals.cases import REPO_ROOT

DEFAULT_DIR = REPO_ROOT / "eval" / "recordings"
Mode = Literal["replay", "live"]


class ReplayMissError(LookupError):
    """No recording for this key and live calls are off."""


def case_fingerprint(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        digest.update(path.relative_to(directory).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def prompt_fingerprint() -> str:
    digest = hashlib.sha256()
    root = plugin_dir()
    for path in sorted(p for p in (root / "agents").glob("*.md")) + sorted((root / "skills").rglob("*.md")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class RecordingStore:
    root: Path = DEFAULT_DIR
    mode: Mode = "replay"

    def key(self, system: str, config: dict[str, Any], case_dir: Path, *, prompts: bool = True) -> str:
        payload = json.dumps({"system": system, "config": config, "case": case_fingerprint(case_dir),
                              "prompts": prompt_fingerprint() if prompts else ""}, sort_keys=True)  # fmt: skip
        return hashlib.sha256(payload.encode()).hexdigest()[:20]

    def path(self, system: str, case_id: str, key: str) -> Path:
        return self.root / system / f"{case_id}.{key}.json"

    def get(self, system: str, case_id: str, key: str) -> dict[str, Any] | None:
        path = self.path(system, case_id, key)
        if not path.is_file():
            return None
        data: dict[str, Any] = json.loads(path.read_text())
        return data

    def put(self, system: str, case_id: str, key: str, data: dict[str, Any]) -> Path:
        path = self.path(system, case_id, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        return path

    def fetch(self, system: str, case_id: str, key: str) -> dict[str, Any] | None:
        """The recording, or None when a live call should be made. Raises on a replay miss."""
        found = None if self.mode == "live" else self.get(system, case_id, key)
        if found is not None:
            return found
        if self.mode == "replay":
            raise ReplayMissError(f"replay_miss: no recording for {system}/{case_id} ({key}); run with --live")
        return None
