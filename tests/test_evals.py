from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from changeguard.evaluation.matching import Prediction, match_case

from gatekeeper.evals import ablations, cases, metrics, recordings, run, systems
from gatekeeper.evidence import EvidenceItem
from gatekeeper.findings import Finding, ReviewResult, Usage
from tests.conftest import CASES, run_git

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fixture_cases() -> list:  # type: ignore[type-arg]
    return cases.load_cases(CASES.parent)


def test_dataset_is_vendored_with_67_cases() -> None:
    loaded = cases.load_cases()
    assert len(loaded) == 67
    assert sum(c.negative for c in loaded) == 9


def test_smoke_subset_exists_in_dataset() -> None:
    ids = [ln for ln in run.SMOKE_FILE.read_text().splitlines() if ln and not ln.startswith("#")]
    assert len(ids) == 20
    assert len(cases.load_cases(ids=ids)) == 20


def test_prepare_case_repo(tmp_path: Path) -> None:
    repo = cases.prepare_case_repo(CASES / "py-breaking-001", tmp_path / "r")
    assert run_git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "change"
    assert "insured" in run_git(repo, "diff", "main", "change")
    again = cases.prepare_case_repo(CASES / "py-breaking-001", tmp_path / "r2")
    assert run_git(repo, "rev-parse", "HEAD") == run_git(again, "rev-parse", "HEAD"), "commits are reproducible"


def test_recording_store_replay_and_miss(tmp_path: Path) -> None:
    store = recordings.RecordingStore(tmp_path, "replay")
    key = store.key("sys", {"a": 1}, CASES / "py-neg-001")
    with pytest.raises(recordings.ReplayMissError):
        store.fetch("sys", "py-neg-001", key)
    store.put("sys", "py-neg-001", key, {"x": 1})
    assert store.fetch("sys", "py-neg-001", key) == {"x": 1}
    assert store.key("sys", {"a": 2}, CASES / "py-neg-001") != key
    assert recordings.RecordingStore(tmp_path, "live").fetch("sys", "py-neg-001", key) is None


def test_gatekeeper_system_replays_recorded_result(tmp_path: Path, fixture_cases: list) -> None:  # type: ignore[type-arg]
    case = next(c for c in fixture_cases if c.id == "py-breaking-001")
    store = recordings.RecordingStore(tmp_path, "replay")
    system = systems.GatekeeperSystem(store)
    result = ReviewResult(repo="/r", base_ref="a", head_ref="b", usage=Usage(cost_usd=0.3, duration_ms=5000), findings=[
        Finding(id="F1", file="src/shipping/rates.py", lines=(4, 4), severity="high", category="breaking_change",
                claim="x", evidence_ids=["GK-1"], status="verified"),
        Finding(id="F2", file="src/x.py", lines=(1, 1), severity="low", claim="y", status="rejected"),
    ])  # fmt: skip
    key = store.key(system.name, system.config(), cases.case_dir(case))
    store.put(system.name, case.id, key, {"result": json.loads(result.model_dump_json())})
    out = system.run(case)
    assert out.error is None and out.cost_usd == 0.3 and out.rejected == 1
    assert len(match_case(case, out.predictions).true_positives) == 1


def test_missing_recording_is_an_error_not_a_call(tmp_path: Path, fixture_cases: list) -> None:  # type: ignore[type-arg]
    out = systems.GatekeeperSystem(recordings.RecordingStore(tmp_path)).run(fixture_cases[0])
    assert out.error is not None and "replay_miss" in out.error


def test_parse_builtin_findings() -> None:
    text = """## Findings

1. **High**: `src/shipping/checkout.py:5` still passes `insured=` to `shipping_cost`, raising TypeError.

2. Possible SQL injection in src/db/users.py line 12-14 via an f-string query.

Summary: two issues."""
    preds = systems.parse_builtin_findings(text)
    assert [(p.file, p.start_line, p.end_line, p.category) for p in preds] == [
        ("src/shipping/checkout.py", 5, 5, "breaking_change"),
        ("src/db/users.py", 12, 14, "security"),
    ]


def test_metrics_on_changeguard_fixture_cases(fixture_cases: list) -> None:  # type: ignore[type-arg]
    records, spent = run.run_system(systems.ChangeGuardOnly(), fixture_cases, max_spend=0, spent=0, progress=False)
    summary = metrics.summarise("changeguard", "d", records, samples=200)
    assert summary["cases_scored"] == 5 and spent == 0
    assert summary["overall"]["recall"] is not None
    assert summary["fp_per_negative_case"] == 0.0
    lo, hi = summary["ci95"]["recall"]
    assert lo is not None and hi is not None and lo <= summary["overall"]["recall"] <= hi


def test_spend_cap_skips_model_cases(tmp_path: Path, fixture_cases: list) -> None:  # type: ignore[type-arg]
    system = systems.GatekeeperSystem(recordings.RecordingStore(tmp_path))
    records, _ = run.run_system(system, fixture_cases, max_spend=1.0, spent=1.0, progress=False)
    assert all(r.error and "spend cap" in r.error for r in records)


def test_supported_uses_location() -> None:
    e = EvidenceItem.make("analyze_change", "R", "m", file="a.py", start_line=10, end_line=12)
    near = Prediction("1", "r", "security", "ai", "high", "high", "a.py", 14, 14, "t")
    far = Prediction("2", "r", "security", "ai", "high", "high", "a.py", 40, 40, "t")
    other = Prediction("3", "r", "security", "ai", "high", "high", "b.py", 10, 10, "t")
    assert metrics.supported(near, [e]) and not metrics.supported(far, [e]) and not metrics.supported(other, [e])


def test_eval_cli_writes_reports_and_checks_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "BASELINE", tmp_path / "baseline.json")
    args = ["--systems", "changeguard", "--cases", "py-breaking-001,py-neg-001", "--out", str(tmp_path), "--quiet",
            "--bootstrap", "50"]  # fmt: skip
    assert run.main([*args, "--update-baseline"]) == 0
    report = json.loads((tmp_path / "latest.json").read_text())
    assert report["manifest"]["cases"] == 2 and report["systems"][0]["system"] == "changeguard"
    assert "| changeguard |" in (tmp_path / "latest.md").read_text()
    assert run.main([*args, "--check-baseline"]) == 0
    (tmp_path / "baseline.json").write_text(json.dumps({"changeguard": {"precision": 2.0}}))
    assert run.main([*args, "--check-baseline"]) == 1


def test_readme_updater() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("upd", ROOT / "scripts" / "update_readme_results.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = "intro\n<!-- results:start -->\nold\n<!-- results:end -->\nrest\n"
    assert mod.update(text, "| new |\n") == "intro\n<!-- results:start -->\n| new |\n<!-- results:end -->\nrest\n"


def test_ablation_requests_cache_the_rubric(fixture_cases: list) -> None:  # type: ignore[type-arg]
    params = ablations.request_params(ablations.SINGLE_CONFIGS[0], fixture_cases[0])
    assert params["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "review rubric" in params["system"][-1]["text"].lower()
    assert params["output_config"] == {"effort": "medium"}
    no_rubric = ablations.request_params(ablations.SINGLE_CONFIGS[1], fixture_cases[0])
    assert len(no_rubric["system"]) == 1
    assert ablations.cost("claude-sonnet-5-5", {"input_tokens": 1_000_000}, batch=True) == 1.0


def test_ablation_scoring_with_and_without_verify(tmp_path: Path, fixture_cases: list) -> None:  # type: ignore[type-arg]
    case = next(c for c in fixture_cases if c.id == "py-breaking-001")
    config = ablations.SINGLE_CONFIGS[0]
    store = recordings.RecordingStore(tmp_path)
    key = store.key(f"single-{config.name}", {"config": config.name}, cases.case_dir(case))
    invented = {"findings": [{"id": "F1", "file": "src/shipping/rates.py", "lines": [4, 4], "severity": "high",
                              "category": "breaking_change", "claim": "breaks", "evidence_ids": ["GK-ffffffffffff"]}]}  # fmt: skip
    store.put(
        f"single-{config.name}", case.id, key, {"text": f"```json\n{json.dumps(invented)}\n```", "cost_usd": 0.01}
    )
    with_verify = ablations.score_single(store, config, [case], use_verify=True)[0]
    without = ablations.score_single(store, config, [case], use_verify=False)[0]
    assert with_verify.reported == 0 and with_verify.rejected == 1
    assert without.reported == 1 and len(without.match.true_positives) == 1


# -- mining -------------------------------------------------------------------------------------

MIT = "MIT License\n\nPermission is hereby granted, free of charge, to any person obtaining a copy\n"


def _commit(repo: Path, message: str) -> str:
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", message)
    return run_git(repo, "rev-parse", "HEAD").strip()


def test_mining_finds_the_introducing_commit(tmp_path: Path) -> None:
    from gatekeeper import mining

    repo = tmp_path / "upstream"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "LICENSE").write_text(MIT)
    (repo / "tests" / "test_calc.py").write_text("def test_x():\n    pass\n")
    (repo / "pkg" / "calc.py").write_text("def limit(n):\n    return n < 10\n")
    run_git(repo, "init", "-q", "-b", "main")
    _commit(repo, "initial")
    (repo / "pkg" / "calc.py").write_text("def limit(n):\n    return n <= 10\n")
    intro = _commit(repo, "Allow the limit itself")
    (repo / "pkg" / "util.py").write_text("def helper():\n    return 1\n")
    _commit(repo, "Add helper")
    (repo / "pkg" / "calc.py").write_text("def limit(n):\n    return n < 10\n")
    fix = _commit(repo, "Fix off-by-one in limit")
    (repo / "pkg" / "util.py").write_text("def helper_value():\n    return 1\n")
    refactor = _commit(repo, "Rename helper for clarity")

    found = mining.mine_repo(repo, "acme/calc")
    assert [(c.introducing_commit, c.fixing_commit, c.kind) for c in found] == [(intro, fix, "bug")]
    negatives = mining.mine_negatives(repo, "acme/calc")
    assert [c.introducing_commit for c in negatives] == [refactor]

    cases_dir = tmp_path / "cases"
    directory = mining.make_case(found[0], repo, cases_dir)
    meta = yaml.safe_load((directory / "case.yaml").read_text())
    assert meta["expected"] == [] and "unlabelled" in meta["tags"]
    assert (directory / "base" / "pkg" / "calc.py").read_text().count("< 10") == 1
    assert (directory / "head" / "pkg" / "calc.py").read_text().count("<= 10") == 1
    assert "<= 10" in (directory / "change.patch").read_text()
    assert (directory / "UPSTREAM_LICENSE").read_text() == MIT
    with pytest.raises(FileExistsError):
        mining.make_case(found[0], repo, cases_dir)
    # Unlabelled cases load, but the evaluation skips them until they are labelled.
    assert cases.load_cases(tmp_path) == []
    assert len(cases.load_cases(tmp_path, include_unlabelled=True)) == 1


def test_mining_skips_disallowed_licences(tmp_path: Path) -> None:
    from gatekeeper import mining

    repo = tmp_path / "gpl"
    repo.mkdir()
    (repo / "LICENSE").write_text("GNU GENERAL PUBLIC LICENSE Version 3\n")
    (repo / "test_a.py").write_text("")
    run_git(repo, "init", "-q", "-b", "main")
    _commit(repo, "init")
    assert mining.detect_license(repo) == "other"
    assert mining.mine_repo(repo, "x/gpl") == []
