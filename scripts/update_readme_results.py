"""Copy the results table from eval/reports/latest.md into README.md (between the results markers)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START, END = "<!-- results:start -->", "<!-- results:end -->"


def update(readme: str, table: str) -> str:
    if START not in readme or END not in readme:
        raise ValueError(f"README.md has no {START} … {END} block")
    head, rest = readme.split(START, 1)
    _, tail = rest.split(END, 1)
    return f"{head}{START}\n{table.strip()}\n{END}{tail}"


def main() -> int:
    table = (ROOT / "eval" / "reports" / "latest.md").read_text()
    path = ROOT / "README.md"
    new = update(path.read_text(), table)
    if "--check" in sys.argv:
        if new != path.read_text():
            print("README results table is out of date; run scripts/update_readme_results.py", file=sys.stderr)
            return 1
        return 0
    path.write_text(new)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
