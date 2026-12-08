"""Command-line interface.

gatekeeper review --repo PATH --base REF --head REF --out DIR
gatekeeper begin --base origin/main [--head HEAD]
gatekeeper finalize --candidates .gatekeeper/work/candidates.json --out .gatekeeper/work/out
gatekeeper mcp [--sandbox]
gatekeeper hook {pre-tool-use|post-tool-use|stop}
gatekeeper schema
gatekeeper eval ...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gatekeeper import __version__


def cmd_review(args: argparse.Namespace) -> int:
    from gatekeeper.output import write_all
    from gatekeeper.review import review

    result = review(args.repo, args.base, args.head, coverage_path=args.coverage)
    paths = write_all(result, args.out)
    verified = result.verified()
    print(f"{len(verified)} verified, {len(result.rejected())} rejected · ${result.usage.cost_usd:.2f} · "
          f"{result.usage.duration_ms / 1000:.0f}s · {result.usage.num_turns} turns", file=sys.stderr)  # fmt: skip
    for kind, path in paths.items():
        print(f"wrote {kind}: {path}", file=sys.stderr)
    if args.fail_on != "never":
        from gatekeeper.findings import SEVERITY_RANK

        threshold = SEVERITY_RANK[args.fail_on]
        return 1 if any(f.rank >= threshold for f in verified) else 0
    return 0


def cmd_begin(args: argparse.Namespace) -> int:
    from gatekeeper.session import begin

    state = begin(Path(args.repo), args.base, args.head, coverage_path=args.coverage)
    print(state.model_dump_json(indent=2))
    return 0


def cmd_finalize(args: argparse.Namespace) -> int:
    from gatekeeper.hooks import stop_gate
    from gatekeeper.output import write_all
    from gatekeeper.session import finalize, gather_evidence, load_state, mark_finished, read_candidates

    root = Path(args.repo).resolve()
    state = load_state(root)
    if state is None:
        print("error: no active review run; run 'gatekeeper begin' first", file=sys.stderr)
        return 2
    candidates_path = Path(args.candidates)
    candidates = read_candidates(candidates_path) if candidates_path.is_file() else []
    # The same gate as the Stop hook: up to twice, send unsupported serious findings back for evidence.
    evidence, changed = gather_evidence(root, state)
    gate = stop_gate.evaluate(candidates, evidence, changed, stop_gate.read_counter(root, state.started_at))
    if gate.block:
        stop_gate.bump_counter(root, state.started_at)
        print(gate.reason, file=sys.stderr)
        return 3
    result = finalize(root, state, candidates)
    paths = write_all(result, args.out)
    mark_finished(root, state)
    print(paths["markdown"].read_text())
    return 0


def cmd_evidence(args: argparse.Namespace) -> int:
    from gatekeeper.session import gather_evidence, load_state

    root = Path(args.repo).resolve()
    state = load_state(root)
    if state is None:
        print("error: no active review run; run 'gatekeeper begin' first", file=sys.stderr)
        return 2
    items, changed = gather_evidence(root, state)
    print(json.dumps({"changed_files": sorted(changed), "evidence": [i.model_dump() for i in items]}, indent=2))
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from gatekeeper.mcp_server.server import main as mcp_main

    mcp_main(args.rest)
    return 0


def cmd_hook(args: argparse.Namespace) -> int:
    from gatekeeper.hooks.cli import main as hook_main

    return hook_main([args.event])


def cmd_schema(args: argparse.Namespace) -> int:
    from gatekeeper.findings import candidate_schema, json_schema

    print(json.dumps(candidate_schema() if args.candidates else json_schema(), indent=2))
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from gatekeeper.evals.run import main as eval_main

    return eval_main(args.rest)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gatekeeper", description="Evidence-grounded pull-request review.")
    parser.add_argument("--version", action="version", version=f"gatekeeper {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("review", help="review a branch with the agent pipeline")
    p.add_argument("--repo", default=".")
    p.add_argument("--base", required=True)
    p.add_argument("--head", default="HEAD")
    p.add_argument("--out", default=".gatekeeper/out")
    p.add_argument("--coverage", default=None, help="coverage report for the head revision")
    p.add_argument("--fail-on", default="never", choices=["never", "low", "medium", "high", "critical"])
    p.set_defaults(fn=cmd_review)

    p = sub.add_parser("begin", help="prepare a review run (diff and base/head worktrees)")
    p.add_argument("--repo", default=".")
    p.add_argument("--base", required=True)
    p.add_argument("--head", default="HEAD")
    p.add_argument("--coverage", default=None)
    p.set_defaults(fn=cmd_begin)

    p = sub.add_parser("finalize", help="verify candidate findings and write JSON, SARIF and Markdown")
    p.add_argument("--repo", default=".")
    p.add_argument("--candidates", default=".gatekeeper/work/candidates.json")
    p.add_argument("--out", default=".gatekeeper/work/out")
    p.set_defaults(fn=cmd_finalize)

    p = sub.add_parser("evidence", help="print every tool result for the active run")
    p.add_argument("--repo", default=".")
    p.set_defaults(fn=cmd_evidence)

    p = sub.add_parser("mcp", help="run the MCP server over stdio")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_mcp)

    p = sub.add_parser("hook", help="Claude Code hook entry point (reads JSON on stdin)")
    p.add_argument("event", choices=["pre-tool-use", "post-tool-use", "stop"])
    p.set_defaults(fn=cmd_hook)

    p = sub.add_parser("schema", help="print the JSON schema of the review result")
    p.add_argument("--candidates", action="store_true", help="schema of the agent's candidate list instead")
    p.set_defaults(fn=cmd_schema)

    p = sub.add_parser("eval", help="run the evaluation (see 'gatekeeper eval --help')")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_eval)
    return parser


def main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else argv
    # These subcommands own their options; hand them over before argparse sees them.
    if raw[:1] == ["eval"]:
        from gatekeeper.evals.run import main as eval_main

        return eval_main(raw[1:])
    if raw[:1] == ["mcp"]:
        from gatekeeper.mcp_server.server import main as mcp_main

        mcp_main(raw[1:])
        return 0
    args = build_parser().parse_args(raw)
    code: int = args.fn(args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
