"""Ablations: which parts of Gatekeeper matter, and what they cost.

Two families:

* **Pipeline ablations** run the Agent SDK pipeline with one setting changed
  (skills, verifier, effort, scout model). Each variant has its own recordings.
* **Single-call ablations** isolate the model's judgement from the agent loop:
  one Messages API request per case with the deterministic evidence pack in the
  prompt, sent through the Message Batches API (half price) with the shared
  rubric marked for prompt caching. The verifier on/off comparison reuses the
  same responses, with and without ``verify()``.

    python -m gatekeeper.evals.ablations --estimate
    python -m gatekeeper.evals.ablations --family single --live --max-spend 5
    python -m gatekeeper.evals.ablations --family pipeline        # replay only
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from changeguard.evaluation.dataset import Case
from changeguard.evaluation.matching import match_case

from gatekeeper.agents import load_skill
from gatekeeper.evals.cases import REPO_ROOT, case_dir, load_cases
from gatekeeper.evals.metrics import CaseRecord, summarise, supported
from gatekeeper.evals.recordings import RecordingStore
from gatekeeper.evals.run import case_evidence
from gatekeeper.evals.systems import GatekeeperSystem, prediction_from_finding
from gatekeeper.hooks.stop_gate import parse_candidates
from gatekeeper.settings import Settings
from gatekeeper.verify import verify

REPORT = REPO_ROOT / "eval" / "reports" / "ablations.json"
# List prices per million tokens (input, output). Cache reads bill at 0.1x input and 5-minute
# cache writes at 1.25x input; the Batches API halves everything.
PRICES = {"claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.00, 20.00)}
MAX_TOKENS = 8000
SYSTEM = """You review one code change for risk. You get the unified diff and every result the Gatekeeper \
analysis tools produced for it, each with an evidence_id. Report only risks the results support, citing their \
evidence_ids exactly. End with one JSON object {"findings": [...], "summary": "..."} in a ```json block; each \
finding has id, file, lines [start, end], severity, category, claim and evidence_ids."""


@dataclass(frozen=True, slots=True)
class SingleConfig:
    name: str
    model: str
    effort: str
    rubric: bool


SINGLE_CONFIGS = [
    SingleConfig("base", "claude-sonnet-5-5", "medium", True),
    SingleConfig("no-skills", "claude-sonnet-5-5", "medium", False),
    SingleConfig("effort-low", "claude-sonnet-5-5", "low", True),
    SingleConfig("effort-high", "claude-sonnet-5-5", "high", True),
    SingleConfig("haiku", "claude-haiku-5-5", "medium", True),
]


def pipeline_variants(base: Settings) -> dict[str, Settings]:
    return {
        "gatekeeper": base,
        "gatekeeper-no-skills": replace(base, use_skills=False),
        "gatekeeper-no-verifier": replace(base, use_verifier=False),
        "gatekeeper-effort-low": replace(base, effort="low"),
        "gatekeeper-effort-medium": replace(base, effort="medium"),
        "gatekeeper-effort-high": replace(base, effort="high"),
        "gatekeeper-scout-default": replace(base, scout_model=base.model),
    }


def request_params(config: SingleConfig, case: Case) -> dict[str, Any]:
    system: list[dict[str, Any]] = [{"type": "text", "text": SYSTEM}]
    if config.rubric:
        system.append({"type": "text", "text": load_skill("review-rubric").body})
    # The breakpoint on the last stable block caches the instructions (and rubric) across all cases.
    system[-1]["cache_control"] = {"type": "ephemeral"}
    evidence = [e.model_dump() for e in case_evidence(case)]
    user = (f"<diff>\n{case.patch_text()}\n</diff>\n\n<tool_results>\n{json.dumps(evidence, indent=1)}\n"
            "</tool_results>")  # fmt: skip
    return {
        "model": config.model,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "output_config": {"effort": config.effort},
    }


def cost(model: str, usage: dict[str, Any], *, batch: bool = True) -> float:
    price_in, price_out = PRICES[model]
    total = (
        usage.get("input_tokens", 0) * price_in
        + usage.get("cache_read_input_tokens", 0) * price_in * 0.1
        + usage.get("cache_creation_input_tokens", 0) * price_in * 1.25
        + usage.get("output_tokens", 0) * price_out
    ) / 1_000_000
    return round(float(total) * (0.5 if batch else 1.0), 6)


def _custom_id(config: SingleConfig, case: Case) -> str:
    return f"{config.name}__{case.id}"[:64]


def run_batch(store: RecordingStore, configs: list[SingleConfig], cases: list[Case], max_spend: float,
              poll_seconds: float = 30) -> None:  # fmt: skip
    """Submit every request without a recording as one batch, wait, and record the results."""
    import anthropic
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    pending: dict[str, tuple[SingleConfig, Case, str]] = {}
    requests = []
    for config in configs:
        for case in cases:
            key = store.key(f"single-{config.name}", {"config": config.name}, case_dir(case))
            if store.get(f"single-{config.name}", case.id, key) is not None:
                continue
            cid = _custom_id(config, case)
            pending[cid] = (config, case, key)
            params = MessageCreateParamsNonStreaming(**request_params(config, case))  # type: ignore[typeddict-item]
            requests.append(Request(custom_id=cid, params=params))
    if not requests:
        return
    worst = (
        sum(PRICES[c.model][0] * 30_000 / 1e6 + PRICES[c.model][1] * MAX_TOKENS / 1e6 for c, _, _ in pending.values())
        * 0.5
    )
    if worst > max_spend:
        raise SystemExit(f"{len(requests)} requests could cost up to ${worst:.2f}, above --max-spend ${max_spend:.2f}")
    client = anthropic.Anthropic()
    batch = client.messages.batches.create(requests=requests)
    print(f"submitted batch {batch.id} with {len(requests)} requests", file=sys.stderr)
    while (batch := client.messages.batches.retrieve(batch.id)).processing_status != "ended":
        time.sleep(poll_seconds)
    for item in client.messages.batches.results(batch.id):
        config, case, key = pending[item.custom_id]
        if item.result.type == "succeeded":
            msg = item.result.message
            text = "".join(b.text for b in msg.content if b.type == "text")
            usage = msg.usage.model_dump()
            record = {"text": text, "usage": usage, "stop_reason": msg.stop_reason,
                      "cost_usd": cost(config.model, usage), "batch_id": batch.id}  # fmt: skip
        else:
            record = {"error": item.result.type, "batch_id": batch.id}
        store.put(f"single-{config.name}", case.id, key, record)


def score_single(
    store: RecordingStore, config: SingleConfig, cases: list[Case], *, use_verify: bool
) -> list[CaseRecord]:
    records: list[CaseRecord] = []
    for case in cases:
        key = store.key(f"single-{config.name}", {"config": config.name}, case_dir(case))
        rec = store.get(f"single-{config.name}", case.id, key)
        if rec is None or rec.get("error"):
            error = "replay_miss: no recording" if rec is None else str(rec["error"])
            records.append(CaseRecord(case.id, case.negative, match_case(case, []), error=error))
            continue
        evidence = case_evidence(case)
        findings = parse_candidates(rec.get("text")) or []
        rejected = 0
        if use_verify:
            checked = verify(findings, evidence)
            rejected = sum(1 for f in checked if f.status == "rejected")
            findings = [f for f in checked if f.status == "verified"]
        preds = [prediction_from_finding(f, i) for i, f in enumerate(findings, start=1)]
        records.append(CaseRecord(
            case.id, case.negative, match_case(case, preds), cost_usd=float(rec.get("cost_usd", 0.0)),
            unsupported=sum(1 for p in preds if not supported(p, evidence)), reported=len(preds),
            claims=len(findings) + rejected, rejected=rejected,
        ))  # fmt: skip
    return records


def estimate(cases: list[Case]) -> str:
    n = len(cases)
    lines = ["| Family | Requests | Estimated cost |", "|---|---|---|"]
    single = 0.0
    for c in SINGLE_CONFIGS:
        # ~6k uncached input per case, the rubric read from cache, ~2k output; batch price.
        single += n * cost(c.model, {"input_tokens": 6000, "cache_read_input_tokens": 1500, "output_tokens": 2000})
    lines.append(f"| single-call (Batches API) | {n * len(SINGLE_CONFIGS):,} | ${single:.2f} |")
    lines.append(f"| pipeline variants (Agent SDK) | {n * 7 * 20:,}–{n * 7 * 45:,} model requests "
                 f"| ${n * 7 * 0.15:.0f}–${n * 7 * 0.60:.0f} (minus cases already recorded) |")  # fmt: skip
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--family", choices=["single", "pipeline", "all"], default="all")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--max-spend", type=float, default=10.0)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--estimate", action="store_true")
    args = parser.parse_args(argv)
    cases = load_cases(limit=args.limit)
    if args.estimate:
        print(estimate(cases))
        return 0
    store = RecordingStore(mode="live" if args.live else "replay")
    summaries: list[dict[str, Any]] = []
    if args.family in ("single", "all"):
        if args.live:
            run_batch(store, SINGLE_CONFIGS, cases, args.max_spend)
        for config in SINGLE_CONFIGS:
            for use_verify in (True, False):
                name = f"single-{config.name}" + ("" if use_verify else "-no-verify")
                summaries.append(summarise(name, f"{config.model}, effort {config.effort}, rubric "
                                           f"{'on' if config.rubric else 'off'}, verify() {'on' if use_verify else 'off'}",
                                           score_single(store, config, cases, use_verify=use_verify)))  # fmt: skip
    if args.family in ("pipeline", "all"):
        from gatekeeper.evals.run import run_system

        spent = 0.0
        for name, settings in pipeline_variants(Settings()).items():
            system = GatekeeperSystem(store, settings, name=name, description=name)
            records, spent = run_system(system, cases, max_spend=args.max_spend, spent=spent, progress=False)
            summaries.append(summarise(name, name, records))
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps({"generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                                  "cases": len(cases), "systems": summaries}, indent=2) + "\n")  # fmt: skip
    for s in summaries:
        o = s["overall"]
        print(
            f"{s['system']:<32} precision={o['precision']} recall={o['recall']} scored={s['cases_scored']}/{s['cases']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
