# Gatekeeper

Pull-request review where every finding has to be backed by evidence: a result
from a deterministic analysis tool, or a test that fails on the branch and
passes on its base. Gatekeeper wraps the [ChangeGuard](https://github.com/ChethanKMurthy/changeguard)
analyser as an MCP server, reviews with three Claude subagents (risk scout,
reproduction builder, verifier), and runs a final, non-model check
(`verify()`) that rejects any claim the evidence does not support. It ships as a
Claude Code plugin, a Python CLI and a GitHub Action.

## Results

The three numbers that matter for a reviewer are **precision** (how much of what
it says is right), **recall** (how much of what matters it finds) and **false
positives on safe changes** (how often it cries wolf).

<!-- results:start -->
| System | Precision | Recall | FP / negative case | Unsupported claims | Cost / case | p50 / p95 time | Cases |
|---|---|---|---|---|---|---|---|
| changeguard | 100.0% [100.0%, 100.0%] | 93.8% [87.3%, 98.6%] | 0.00 [0.00, 0.00] | 0.0% [0.0%, 0.0%] | $0.000 | 12 ms / 15 ms | 67 of 67 |
| builtin-review | not run | | | | | | 0 of 67 (67 without recordings) |
| gatekeeper | not run | | | | | | 0 of 67 (67 without recordings) |

<sub>67 cases (9 negative controls), 65 labels · 95% bootstrap intervals over cases, 1000 resamples · Gatekeeper 0.1.0 · 2026-12-08T14:16:43+00:00</sub>
<!-- results:end -->

**Status.** The deterministic baseline is measured. The Gatekeeper and built-in
`/code-review` rows need a live run with an API key (estimated $10–40 and
$7–34 for all 67 cases, `gatekeeper eval --estimate`). Recordings are committed
after the first run, so later runs replay for free. ChangeGuard's figures are
optimistic: its rules were written against the dev split of this same
dataset by the same author (see [eval/DATASHEET.md](eval/DATASHEET.md)). The
held-out and mined cases are the fairer test. Per-question tables, including
ablations, are in [eval/reports/results.md](eval/reports/results.md).

## How it works

```mermaid
flowchart LR
    PR[Pull request] --> Begin["gatekeeper begin<br/>diff + base/head worktrees"]
    Begin --> Orch[Orchestrator session]
    subgraph Agents[Claude subagents]
        Scout["risk-scout<br/>(cheap model)"]
        Repro["repro-builder<br/>Read + run_tests"]
        Ver["verifier<br/>Read + MCP, no Bash/Write"]
    end
    Orch --> Scout --> Repro --> Ver --> Cand[Candidate findings JSON]
    subgraph MCP[Gatekeeper MCP server]
        T1[analyze_change]
        T2[find_callers]
        T3[changed_line_coverage]
        T4[new_lint_issues]
        T5[scan_secrets]
        T6[check_migrations]
    end
    Scout -. evidence_ids .-> MCP
    Ver -. re-checks .-> MCP
    MCP --> CG[(ChangeGuard engine)]
    Repro --> Sandbox["Docker sandbox<br/>no network, read-only, 1 CPU / 1 GB"]
    Cand --> Verify["verify()<br/>re-derives evidence, rejects unsupported claims"]
    Verify --> Out["JSON · SARIF · PR comment"]
    Hooks["Hooks: PreToolUse guard · PostToolUse trace · Stop gate"] -.-> Orch
```

1. **Evidence first.** Each MCP tool returns results with a stable
   `evidence_id`: a hash of the tool, file, line range and rule. The same
   change always gives the same ids, so a claim can be re-checked later.
2. **Agents propose, code decides.** The scout proposes candidate findings
   that cite ids. For high and critical findings, the repro builder writes the
   smallest pytest that fails on head and passes on base, and runs it in the
   sandbox. The verifier re-checks each candidate. Then `verify()` re-runs every
   tool itself and rejects claims that cite unknown ids, point away from their
   evidence, state numbers the evidence does not contain, or assert test
   outcomes without a test run.
3. **Hooks keep the run honest.** During a review the PreToolUse guard denies
   network access (curl, pip, git push, `/dev/tcp`, base64-decoded payloads
   and more) and writes outside `.gatekeeper/work/`. The PostToolUse hook
   traces every call with secrets masked. The Stop gate (and `gatekeeper
   finalize`) sends unsupported high and critical findings back for evidence,
   at most twice.

## Install the plugin

```
/plugin marketplace add ChethanKMurthy/gatekeeper
/plugin install gatekeeper@gatekeeper
```

Then run `/gatekeeper:review` on a branch (or `/gatekeeper:review --base origin/develop`).
The plugin needs [uv](https://docs.astral.sh/uv/) on the PATH; it fetches the
Gatekeeper CLI on first use. Reproduction tests need Docker; without it the
review still runs and serious findings rely on tool evidence alone.

## Run locally

```bash
uv sync
uv run gatekeeper review --repo /path/to/repo --base origin/main --head HEAD --out out/
```

This runs the Agent SDK pipeline and writes `gatekeeper.json`, `gatekeeper.sarif`
and `gatekeeper.md`. It needs `ANTHROPIC_API_KEY` in the environment (or a
logged-in Claude Code). Settings come from `GATEKEEPER_*` variables:

| Variable | Default | Meaning |
|---|---|---|
| `GATEKEEPER_MODEL` | `sonnet` | orchestrator model |
| `GATEKEEPER_SCOUT_MODEL` | `haiku` | risk-scout model |
| `GATEKEEPER_VERIFIER_MODEL`, `GATEKEEPER_REPRO_MODEL` | `sonnet` | other subagents |
| `GATEKEEPER_EFFORT` | model default | `low` … `max` |
| `GATEKEEPER_MAX_TURNS` | `30` | turn limit for the session |
| `GATEKEEPER_MAX_BUDGET_USD` | `2.0` | cost cap per review |
| `GATEKEEPER_MAX_SECONDS` | `900` | time cap per review |
| `GATEKEEPER_SKILLS`, `GATEKEEPER_VERIFIER`, `GATEKEEPER_REPRO` | `1` | ablation switches |

Other entry points: `gatekeeper-mcp` (the MCP server over stdio; `--sandbox`
for `run_tests`), `gatekeeper eval`, `gatekeeper schema`. Inside this
repository, Claude Code picks up `.mcp.json`, the skills and subagents in
`.claude/`, and the hooks in `.claude/settings.json`.

## Run in CI

Copy [`demo/workflow/gatekeeper-review.yml`](demo/workflow/gatekeeper-review.yml)
to `.github/workflows/` in your repository. On every pull request it runs
`anthropics/claude-code-action@v1` with the plugin installed, posts the review
as a PR comment, and uploads the SARIF file to code scanning. It is limited to
30 turns, 15 minutes and one run per pull request.

**Required secret:** `ANTHROPIC_API_KEY` (Settings → Secrets and variables →
Actions). The workflow reads it only from repository secrets. It also needs the
`pull-requests: write` and `security-events: write` permissions, which the
workflow file declares.

## Evaluate

```bash
uv run gatekeeper eval --systems changeguard           # free, deterministic
uv run gatekeeper eval --estimate                      # API calls and cost for a full run
uv run gatekeeper eval --live --max-spend 25           # record model runs (asks nothing, spends)
uv run python -m gatekeeper.evals.ablations --estimate # ablation plan and cost
uv run python scripts/update_readme_results.py         # refresh the table above
```

The dataset is ChangeGuard's 67 labelled cases (`eval/dataset/`). Matching uses
ChangeGuard's rules: same category and file, lines within ±3, one to one.
Intervals are 95% bootstrap intervals over cases. Model responses are cached in
`eval/recordings/`; `--live` is the only way to make new calls, and
`--max-spend` stops the run at a hard cap. Tooling to grow the benchmark from
mined bug fixes is in `scripts/` (see [eval/DATASHEET.md](eval/DATASHEET.md)).

## Design decisions

- **Deterministic evidence instead of model-only review.** A model-only review
  ("read the diff, list bugs") was rejected: on ChangeGuard's benchmark the
  model-only baseline it measured (a small local model, llama3.2 3B) reached 12%
  precision. Gatekeeper lets the model judge, but only over facts the tools
  established; the built-in `/code-review` row above is the stronger comparison.
- **Content-hashed evidence ids instead of per-run counters.** ChangeGuard's
  ids (`E1`, `E2`) depend on pipeline order. Hashing tool, file, lines and rule
  lets `verify()` re-derive the evidence independently and catch invented ids.
- **A final check in code instead of trusting the verifier agent.** The
  verifier subagent improves candidates, but a model checking a model is not a
  guarantee. `verify()` is plain Python and has the last word.
- **Reproduction in a container instead of the host.** Running generated
  tests on the host was rejected outright. The sandbox has no network, a
  read-only root, a 64 MB `/tmp`, 1 CPU, 1 GB, 128 processes, no capabilities
  and no host environment. Escape attempts (sockets, host files, fork bombs,
  writes) are tested in CI.
- **Hooks that are inert outside a review.** Project-wide hooks that always
  enforce would break normal development in the repository. They enforce only
  while a review run is active, or always with `GATEKEEPER_ENFORCE=1` (set in CI).
- **One set of prompts for both runtimes.** The subagents and skills in
  `plugin/` are read by Claude Code and by the Agent SDK pipeline, so the plugin
  and the CLI cannot drift apart.

## Known limits

- Reproduction tests run only for code that imports with the standard
  library and pytest; nothing is installed in the sandbox.
- Analysis depth follows ChangeGuard: Python, JavaScript and TypeScript, with
  cross-file call resolution for Python and JS/TS only.
- The benchmark is small and synthetic, with one labeller. Intervals are wide.
- The built-in `/code-review` comparison parses its free-text report, which
  maps findings to categories by keyword and can under-count it.
- The policy guard is a static check of commands. It blocks known network
  clients, installers and write paths, but it is not a sandbox; the container
  is the real boundary for executing code.

## Layout

```
src/gatekeeper/
  mcp_server/   MCP server, input models, ChangeGuard adapters
  hooks/        policy (PreToolUse), trace (PostToolUse), stop gate, CLI and SDK bindings
  evals/        systems, recordings, metrics, runner, ablations
  review.py     Agent SDK pipeline        verify.py   grounding check
  session.py    begin / gather / finalize  output.py   JSON, SARIF, Markdown
  sandbox.py    Docker test runner         mining.py   benchmark growth
plugin/         Claude Code plugin: agents, skills, hooks, MCP config
.claude/        project config (links into plugin/), settings with hooks
eval/           dataset, recordings, reports, baselines, datasheet
demo/           shopcart demo app and its five pull-request branches
docs/           manual trial sheet, demo script, write-up outline
```

## Licence

MIT. The evaluation dataset comes from ChangeGuard (MIT). Mined cases keep
their upstream licence file.
