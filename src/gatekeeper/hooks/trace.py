"""PostToolUse trace and the evidence ledger.

``.gatekeeper/trace.jsonl`` gets one line per tool call: timestamp, tool,
input and output size, duration, session id, a short masked preview of the
input, and whether the policy blocked it. ``.gatekeeper/evidence.jsonl``
collects every evidence item a Gatekeeper tool returned during the session,
so the Stop gate and the final verification can check cited ids.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from changeguard.analysis.secrets import redact

from gatekeeper.evidence import EvidenceItem

STATE_DIR = Path(".gatekeeper")
TRACE_FILE = STATE_DIR / "trace.jsonl"
LEDGER_FILE = STATE_DIR / "evidence.jsonl"
PENDING_DIR = STATE_DIR / "pending"
PREVIEW_CHARS = 200

_TOKEN_PATTERNS = [
    re.compile(r"(?i)\b(bearer|token|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        r"(?i)((?:api[_-]?key|secret|token|password|passwd|auth|credential)s?[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]{4,}"
    ),
    re.compile(r"\b(?:sk-ant-|sk-|ghp_|gho_|ghs_|github_pat_|xox[abposr]-|AKIA|ASIA|AIza)[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}\b"),  # long opaque strings: keys, tokens, hashes
]


def mask(text: str) -> str:
    """Mask anything that looks like a credential."""
    out = redact(text)
    for pattern in _TOKEN_PATTERNS:
        out = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "****", out)
    return out


def _size(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode())
    try:
        return len(json.dumps(value, default=str).encode())
    except (TypeError, ValueError):
        return len(str(value).encode())


def _preview(tool_input: object) -> str:
    if isinstance(tool_input, dict):
        for key in ("command", "file_path", "notebook_path", "path", "pattern", "url"):
            if isinstance(tool_input.get(key), str):
                return mask(str(tool_input[key]))[:PREVIEW_CHARS]
    return mask(json.dumps(tool_input, default=str))[:PREVIEW_CHARS]


def _append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(record, default=str) + "\n")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def mark_start(root: Path, tool_use_id: str | None) -> None:
    """Remember when a tool call started (the PreToolUse hook runs in another process)."""
    if not tool_use_id or not re.fullmatch(r"[\w-]{1,128}", tool_use_id):
        return
    pending = root / PENDING_DIR
    pending.mkdir(parents=True, exist_ok=True)
    (pending / tool_use_id).write_text(str(time.time()))


def _take_start(root: Path, tool_use_id: str | None) -> float | None:
    if not tool_use_id or not re.fullmatch(r"[\w-]{1,128}", tool_use_id):
        return None
    marker = root / PENDING_DIR / tool_use_id
    try:
        started = float(marker.read_text())
        marker.unlink()
    except (OSError, ValueError):
        return None
    return started


def trace_record(event: dict[str, Any], *, duration_ms: float | None, blocked: str | None = None) -> dict[str, Any]:
    return {
        "ts": _now(),
        "session_id": event.get("session_id"),
        "agent": event.get("agent_type"),
        "tool": event.get("tool_name"),
        "input_bytes": _size(event.get("tool_input")),
        "output_bytes": _size(event.get("tool_response")),
        "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
        "blocked": blocked is not None,
        "reason": blocked,
        "input_preview": _preview(event.get("tool_input")),
    }


def record_blocked(root: Path, event: dict[str, Any], reason: str) -> None:
    _append(root / TRACE_FILE, trace_record(event, duration_ms=0.0, blocked=mask(reason)))


def record_tool_call(root: Path, event: dict[str, Any], duration_ms: float | None = None) -> dict[str, Any]:
    started = _take_start(root, event.get("tool_use_id"))
    if duration_ms is None and isinstance(event.get("duration_ms"), (int, float)):
        duration_ms = float(event["duration_ms"])
    if duration_ms is None and started is not None:
        duration_ms = (time.time() - started) * 1000
    record = trace_record(event, duration_ms=duration_ms)
    _append(root / TRACE_FILE, record)
    items = evidence_from_response(event.get("tool_response"))
    for item in items:
        _append(root / LEDGER_FILE, {"ts": record["ts"], "session_id": event.get("session_id"), **item.model_dump()})
    return record


def evidence_from_response(response: object) -> list[EvidenceItem]:
    """Evidence items inside a tool response, whatever the transport wrapped them in."""
    found: list[EvidenceItem] = []

    def walk(value: object, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(value, str):
            text = value.strip()
            if text[:1] in "[{" and "evidence_id" in text:
                try:
                    walk(json.loads(text), depth + 1)
                except json.JSONDecodeError:
                    return
            return
        if isinstance(value, dict):
            if "evidence_id" in value and "tool" in value and "rule" in value:
                with contextlib.suppress(ValueError):
                    found.append(
                        EvidenceItem.model_validate({k: value[k] for k in EvidenceItem.model_fields if k in value})
                    )
                return
            if "evidence_id" in value and "outcome" in value and "test_sha256" in value:
                from gatekeeper.sandbox import SandboxResult

                with contextlib.suppress(ValueError):
                    found.append(SandboxResult.model_validate(value).evidence())
                return
            for v in value.values():
                walk(v, depth + 1)
        elif isinstance(value, list):
            for v in value:
                walk(v, depth + 1)

    walk(response)
    return found


def read_ledger(root: Path, *, since: str | None = None, session_id: str | None = None) -> list[EvidenceItem]:
    """Evidence recorded by the trace hook, optionally only from ``since`` (ISO time) or one session."""
    path = root / LEDGER_FILE
    if not path.exists():
        return []
    items: dict[str, EvidenceItem] = {}
    for line in path.read_text().splitlines():
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if session_id is not None and data.get("session_id") != session_id:
            continue
        if since is not None and str(data.get("ts", "")) < since:
            continue
        data.pop("session_id", None)
        data.pop("ts", None)
        try:
            item = EvidenceItem.model_validate(data)
        except ValueError:
            continue
        items.setdefault(item.evidence_id, item)
    return list(items.values())
