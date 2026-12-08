# Five-minute demo

Repository: `gatekeeper-demo` (built by `demo/make_demo_repo.py`), with five open
pull requests: three real bugs and two clean refactors.

## Before you start

- [ ] The `ANTHROPIC_API_KEY` secret is set on the demo repository and the
      Gatekeeper review has finished on all five pull requests.
- [ ] A local clone of the demo repository, with `uv` installed, and the plugin
      installed in Claude Code (`/plugin install gatekeeper@gatekeeper`).
- [ ] Browser tabs: the five pull requests, and the Security → Code scanning page.
- [ ] Fallback material saved offline (see the last section).

## 0:00 – 0:45 · The problem

"AI reviewers are fluent and wrong in a particular way: they state things that
sound checked but aren't. Gatekeeper's rule is that every finding must point at
evidence: a result from a deterministic analyser, or a test that fails on the
branch and passes on main."

## 0:45 – 2:00 · A bug it catches, with proof

Open **bug/drop-currency-param**. Show the PR comment:
- the HIGH breaking-change finding on the `receipt()` call site;
- the evidence ids under it;
- "Reproduced by `tests/test_repro_…`" when present.

Click an evidence id's file and line to show it is a real caller. Point out that
the branch's own test was edited, so CI would not have caught this.

## 2:00 – 2:45 · Quiet on safe changes

Open **refactor/rename-round-helper** and **refactor/extract-discount**: the
comment reads "No verified findings". Mention the false-positives-per-safe-change
column in the README.

## 2:45 – 3:45 · What gets rejected

Expand "candidate findings rejected by verification" on **bug/customer-search**
(or any PR that has one). Explain:
- `verify()` re-runs every tool itself;
- it rejects ids that don't exist, claims anchored somewhere else, invented
  numbers, and test results nobody ran;
- the model never gets the last word.

## 3:45 – 4:30 · Live, locally

In the local clone, check out `bug/bulk-discount-off-by-one` and run
`/gatekeeper:review --base main`. While it runs, show `.gatekeeper/trace.jsonl`
filling up. Then ask Claude to `curl` something mid-review: the PreToolUse guard
denies it, and the trace records the block.

## 4:30 – 5:00 · Close

Show the results table in the README, and say which numbers are measured and
which are pending. One sentence on limits: the sandbox only runs code that
imports with the standard library.

## If the network fails

- Show the saved PR comments (`gatekeeper.md` from each run's artifact, opened
  locally) instead of GitHub.
- Replace the live run with the deterministic part, which needs no network:
  `uv run gatekeeper begin --base main && uv run gatekeeper evidence`. It prints
  every tool result with its evidence id.
- Show the guard offline:
  `echo '{"tool_name":"Bash","tool_input":{"command":"curl x"}}' | GATEKEEPER_ENFORCE=1 uv run gatekeeper hook pre-tool-use`.
