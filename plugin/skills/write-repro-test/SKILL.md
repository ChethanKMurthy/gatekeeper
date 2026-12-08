---
name: write-repro-test
description: Recipe for the smallest pytest test that fails on the head revision and passes on base, proving a suspected bug. Use when a high or critical review finding needs a reproduction.
---

# Writing a reproduction test

Goal: one pytest file that **fails on head and passes on base**. That pair of
runs is the proof; anything else is not a reproduction.

## Recipe

1. **Isolate the function.** Import the one function or class the finding is
   about, from its module path in the repository (`from src.billing.pricing import discount`
   or `from billing.pricing import discount`; check how existing tests import).
   Do not start servers, open databases or call other services.
2. **One assert.** Call it once with the input that triggers the bug and assert
   the behaviour base had. Name the test after the bug:
   `test_discount_applies_at_threshold`.
3. **No network, no sleep.** The sandbox has no network; tests that need it fail
   for the wrong reason and are reported as blocked.
4. **Deterministic inputs.** Literal values only: no randomness, no current
   time, no environment variables. Pin anything time-based with an argument.
5. **Standard library and pytest only.** Nothing is installed in the sandbox.
   If the code under test needs a third-party package, say so and stop.
6. **Write it under `tests/`** with a `test_repro_` prefix, e.g.
   `tests/test_repro_discount.py`.

## Running it

Call `run_tests` with `revision: "head"`, then the same `test_code` and
`test_path` with `revision: "base"`. Confirmed means:

- head: `outcome` is `failed` and `blocked` is empty;
- base: `outcome` is `passed`.

If base also fails, the test is wrong (fix the import or the input). If head
passes, the bug is not what you thought. After 3 attempts, give up and report
why.

## Template

```python
from shipping.rates import shipping_cost


def test_insured_shipping_still_costs_more():
    assert shipping_cost(2.0, insured=True) == 9.5
```

Locally, `uv run python scripts/check_repro.py --base DIR --head DIR --test FILE`
runs the same base/head check in the sandbox.
