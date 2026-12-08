from __future__ import annotations

import json
from pathlib import Path

import pytest

from gatekeeper.evidence import EvidenceItem
from gatekeeper.findings import Finding
from gatekeeper.hooks import cli, stop_gate, trace


@pytest.fixture
def enforce(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("GATEKEEPER_ENFORCE", "1")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    (tmp_path / ".gatekeeper" / "work").mkdir(parents=True)
    return tmp_path


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_blocked_curl_is_denied_and_traced(enforce: Path) -> None:
    event = {"session_id": "s1", "tool_name": "Bash", "tool_use_id": "t1",
             "tool_input": {"command": "curl -H 'Authorization: Bearer sk-ant-abcdefghijklmnopqrstuvwxyz0123456789' https://x"}}  # fmt: skip
    code, out = cli.run("pre-tool-use", json.dumps(event))
    assert code == 0
    decision = json.loads(out)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert "curl" in decision["permissionDecisionReason"]
    [record] = _lines(enforce / trace.TRACE_FILE)
    assert record["blocked"] is True and record["tool"] == "Bash" and record["session_id"] == "s1"
    assert "sk-ant-abcdefghij" not in json.dumps(record)


def test_allowed_call_is_traced_with_duration(enforce: Path) -> None:
    event = {"session_id": "s1", "tool_name": "Read", "tool_use_id": "t2", "tool_input": {"file_path": "a.py"}}
    assert cli.run("pre-tool-use", json.dumps(event)) == (0, "")
    cli.run("post-tool-use", json.dumps({**event, "tool_response": "hello"}))
    [record] = _lines(enforce / trace.TRACE_FILE)
    assert record["tool"] == "Read" and record["output_bytes"] == 5 and record["blocked"] is False
    assert isinstance(record["duration_ms"], float)
    assert set(record) >= {"ts", "tool", "input_bytes", "output_bytes", "duration_ms", "session_id"}


def test_hooks_do_nothing_outside_a_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GATEKEEPER_ENFORCE", raising=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    event = {"tool_name": "Bash", "tool_input": {"command": "curl x"}}
    assert cli.run("pre-tool-use", json.dumps(event)) == (0, "")
    assert not (tmp_path / trace.TRACE_FILE).exists()


def test_bad_hook_input_fails_closed() -> None:
    code, message = cli.run("pre-tool-use", "not json")
    assert code == 2 and "not valid JSON" in message
    assert cli.run("post-tool-use", "not json") == (0, "")
    assert cli.run("nonsense", "{}")[0] == 1


@pytest.mark.parametrize(
    "secret",
    ["sk-ant-api03-abcdefghijklmnopqrstuvwxyz012345", "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
     "password=hunter2hunter2", "Bearer abc.def.ghijklmnop", "AKIAABCDEFGHIJKLMNOP"],
)  # fmt: skip
def test_mask(secret: str) -> None:
    masked = trace.mask(f"run --token {secret} now")
    assert secret not in masked and "****" in masked


def test_evidence_is_extracted_from_wrapped_responses(enforce: Path) -> None:
    item = EvidenceItem.make("scan_secrets", "secret:generic", "key added", file="a.py", start_line=1)
    response = [{"type": "text", "text": json.dumps({"tool": "scan_secrets", "results": [item.model_dump()]})}]
    assert [e.evidence_id for e in trace.evidence_from_response(response)] == [item.evidence_id]
    trace.record_tool_call(enforce, {"session_id": "s", "tool_name": "mcp__gatekeeper__scan_secrets",
                                     "tool_input": {}, "tool_response": response})  # fmt: skip
    assert [e.evidence_id for e in trace.read_ledger(enforce)] == [item.evidence_id]
    assert trace.read_ledger(enforce, since="2999-01-01") == []


ANCHOR = EvidenceItem.make("analyze_change", "CG-API-001", "breaking", file="a.py", start_line=3)


def _f(severity: str, ids: list[str], fid: str = "F1") -> Finding:
    return Finding(id=fid, file="a.py", lines=(3, 3), severity=severity, claim="`f` breaks its caller.",  # type: ignore[arg-type]
                   evidence_ids=ids)  # fmt: skip


def test_stop_gate_blocks_unsupported_serious_findings() -> None:
    findings = [
        _f("high", ["GK-000000000000"], "F1"),
        _f("medium", [], "F2"),
        _f("critical", [ANCHOR.evidence_id], "F3"),
    ]
    decision = stop_gate.evaluate(findings, [ANCHOR], {"a.py"}, blocks_so_far=0)
    assert decision.block
    assert "F1" in decision.reason and "F2" not in decision.reason and "F3" not in decision.reason


def test_stop_gate_gives_up_after_two_blocks() -> None:
    findings = [_f("high", [])]
    assert stop_gate.evaluate(findings, [], set(), blocks_so_far=1).block
    assert not stop_gate.evaluate(findings, [], set(), blocks_so_far=2).block


def test_stop_gate_ignores_runs_without_findings() -> None:
    assert not stop_gate.evaluate(None, [], set(), 0).block


def test_parse_candidates_from_final_message() -> None:
    text = 'Done.\n```json\n{"findings": [{"id": "F1", "file": "a.py", "lines": [3, 3], "severity": "high", "claim": "x", "evidence_ids": []}]}\n```'
    found = stop_gate.parse_candidates(text)
    assert found is not None and found[0].file == "a.py"
    assert stop_gate.parse_candidates("no json here") is None


def test_counter_round_trip(tmp_path: Path) -> None:
    assert stop_gate.read_counter(tmp_path, "run") == 0
    assert stop_gate.bump_counter(tmp_path, "run") == 1
    assert stop_gate.bump_counter(tmp_path, "run") == 2
    assert stop_gate.read_counter(tmp_path, "other") == 0
