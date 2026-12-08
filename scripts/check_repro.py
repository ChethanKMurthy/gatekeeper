"""Check a reproduction test: it must fail on head and pass on base, in the sandbox.

    uv run python scripts/check_repro.py --base BASE_DIR --head HEAD_DIR --test tests/test_repro_x.py --file my_test.py

Exit code 0 when confirmed, 1 when not, 2 when the sandbox is unavailable.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from gatekeeper.sandbox import run_tests


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", type=Path, required=True, help="checkout of the base revision")
    parser.add_argument("--head", type=Path, required=True, help="checkout of the head revision")
    parser.add_argument("--test", required=True, help="path to write the test at, relative to the repository")
    parser.add_argument("--file", type=Path, required=True, help="local file holding the test code")
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args(argv)
    code = args.file.read_text()
    head = run_tests(args.head, code, args.test, args.timeout, revision="head")
    base = run_tests(args.base, code, args.test, args.timeout, revision="base")
    confirmed = head.outcome == "failed" and not head.blocked and base.outcome == "passed"
    print(json.dumps({
        "confirmed": confirmed,
        "head": {"outcome": head.outcome, "blocked": head.blocked, "evidence_id": head.evidence_id},
        "base": {"outcome": base.outcome, "blocked": base.blocked, "evidence_id": base.evidence_id},
        "test_sha256": head.test_sha256,
    }, indent=2))  # fmt: skip
    if "unavailable" in (head.outcome, base.outcome):
        return 2
    return 0 if confirmed else 1


if __name__ == "__main__":
    raise SystemExit(main())
