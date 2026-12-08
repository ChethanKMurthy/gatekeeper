# Contributing

## Goal

Gatekeeper is a pull-request review agent built on Claude. It wraps the
deterministic ChangeGuard analyser (`changeguard`, installed from its git
repository) as an MCP server, runs an Agent SDK pipeline with three subagents
(risk-scout, repro-builder, verifier), uses skills and hooks, ships as a
Claude Code plugin and runs in GitHub Actions. Every finding must be backed by
evidence ids from tools or by a failing test.

## Commands

```bash
uv sync                      # install (Python 3.12)
uv run ruff check .          # lint
uv run ruff format .         # format
uv run mypy src              # type-check (strict)
uv run pytest                # tests; container tests need Docker (-m docker)
```

## Folder layout

- `src/gatekeeper/`: the package (MCP server, pipeline, hooks, sandbox, evals)
- `plugin/`: the Claude Code plugin; the single source for agents and skills
- `.claude/`: project configuration, linked to `plugin/`
- `tests/`: unit and integration tests; `tests/fixtures/cases/` holds 5 dataset cases
- `eval/`: dataset, recordings, reports and baselines
- `scripts/`: case preparation, reproduction checks, benchmark mining, README update
- `demo/`: the demo application and its pull-request branches
- `docs/`: trial sheet, demo script, write-up outline

## Rules

- Type hints everywhere; `mypy --strict` passes for `src/`.
- Small, pure functions where possible; side effects at the edges (CLI, hooks, sandbox).
- No network calls in tests. Model behaviour is tested with recorded fixtures.
- Every new behaviour gets a test.
- Never commit secrets. API keys are read only from environment variables.
- Generated files (`eval/reports/*`, `eval/baselines/*`, the README results table)
  are regenerated with the commands in the README, never edited by hand.
- Existing dataset cases are never modified; new cases are added unlabelled and
  labelled with `scripts/label_helper.py`.
