# Results

Generated from `eval/reports/latest.json` (main comparison) and
`eval/reports/ablations.json` (ablations). Intervals are 95% bootstrap
intervals over cases (1,000 resamples). "Not run" means no recordings exist
yet. Those rows are filled by a live run (`gatekeeper eval --live`,
`python -m gatekeeper.evals.ablations --live`), not estimated.

## Does Gatekeeper beat the deterministic analyser and the built-in review?

| System | Precision | Recall | FP / negative case | Unsupported claims | Cost / case | p50 / p95 time | Cases |
|---|---|---|---|---|---|---|---|
| changeguard | 100.0% [100.0%, 100.0%] | 93.8% [87.3%, 98.6%] | 0.00 [0.00, 0.00] | 0.0% [0.0%, 0.0%] | $0.000 | 12 ms / 15 ms | 67 of 67 |
| builtin-review | not run | | | | | | 0 of 67 |
| gatekeeper | not run | | | | | | 0 of 67 |

ChangeGuard's rules were developed on the dev split of this dataset, so its
figures are an upper bound. Cost per pull request for Gatekeeper is the "Cost /
case" column. Each case is one pull request.

## Do the skills help? (rubric on vs off)

| Variant | Precision | Recall | FP / negative case | Cost / case |
|---|---|---|---|---|
| gatekeeper (skills on) | not run | | | |
| gatekeeper-no-skills | not run | | | |
| single-base (rubric on, Batches API) | not run | | | |
| single-no-skills (rubric off) | not run | | | |

## Does verification help? (verifier and `verify()` on vs off)

| Variant | Precision | Recall | Unsupported claims | Rejected candidates |
|---|---|---|---|---|
| gatekeeper | not run | | | |
| gatekeeper-no-verifier | not run | | | |
| single-base (verify() on) | not run | | | |
| single-base-no-verify | not run | | | |

## How much effort is worth paying for?

| Variant | Precision | Recall | Cost / case | p50 time |
|---|---|---|---|---|
| gatekeeper-effort-low | not run | | | |
| gatekeeper-effort-medium | not run | | | |
| gatekeeper-effort-high | not run | | | |

## Can the scout run on the cheaper model?

| Variant | Precision | Recall | Cost / case |
|---|---|---|---|
| gatekeeper (scout: haiku) | not run | | |
| gatekeeper-scout-default (scout: sonnet) | not run | | |
| single-haiku | not run | | |

## Where Gatekeeper loses

To be written from the per-case details in `latest.json` after the live run.
Look at:

- labels ChangeGuard finds that Gatekeeper misses;
- labels the built-in review finds that Gatekeeper rejects for lack of evidence;
- the cost and latency gap against ChangeGuard on negative controls.

Expected weak spots to check first:

- risks no tool reports (pure semantic bugs with no caller, coverage or rule
  signal), which `verify()` rejects even when they are right;
- reproduction tests blocked by third-party imports.

Estimated cost of filling every row: main comparison $17–74
(`gatekeeper eval --estimate`); ablations $4 for the single-call family plus
$70–281 for the seven pipeline variants
(`python -m gatekeeper.evals.ablations --estimate`).
