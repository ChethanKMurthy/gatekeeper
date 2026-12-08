"""Label a mined case: shows the introducing diff next to the fix, then records your labels.

    uv run python scripts/label_helper.py mn-requests-1a2b3c4d

Labels follow eval/LABELING.md. Nothing is written until you confirm.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from itertools import zip_longest
from pathlib import Path

import yaml

from gatekeeper.findings import CATEGORIES
from gatekeeper.mining import UNLABELLED

ROOT = Path(__file__).resolve().parents[1]
SEVERITIES = ("critical", "high", "medium", "low", "info")


def side_by_side(left: str, right: str, width: int) -> str:
    col = max(30, (width - 3) // 2)
    rows = [f"{'INTRODUCING CHANGE (change.patch)':<{col}} | FIX (fix.patch)", "-" * col + "-+-" + "-" * col]
    for a, b in zip_longest(left.splitlines(), right.splitlines(), fillvalue=""):
        rows.append(f"{a[:col]:<{col}} | {b[:col]}")
    return "\n".join(rows)


def ask(prompt: str, choices: tuple[str, ...] | None = None, default: str | None = None) -> str:
    hint = f" [{'/'.join(choices)}]" if choices and len(choices) <= 6 else ""
    while True:
        value = input(f"{prompt}{hint}{f' ({default})' if default else ''}: ").strip() or (default or "")
        if not choices or value in choices:
            return value
        print(f"  choose one of: {', '.join(choices)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("case_id")
    parser.add_argument("--cases", type=Path, default=ROOT / "eval" / "dataset" / "cases")
    args = parser.parse_args(argv)
    directory = args.cases / args.case_id
    meta_path = directory / "case.yaml"
    meta = yaml.safe_load(meta_path.read_text())
    if UNLABELLED not in meta.get("tags", []):
        print("this case is already labelled; existing labels are never modified here", file=sys.stderr)
        return 1
    fix = (
        (directory / "fix.patch").read_text() if (directory / "fix.patch").exists() else "(negative candidate: no fix)"
    )
    print(side_by_side((directory / "change.patch").read_text(), fix, shutil.get_terminal_size().columns))
    print(f"\n{meta['title']}\n{meta['source']}\n")
    if ask("Is this a negative control (a safe change, no labels)?", ("y", "n"), "n") == "y":
        meta["negative"], meta["expected"] = True, []
        meta["tags"] = [t for t in meta["tags"] if t != UNLABELLED] + ["negative-control"]
    else:
        labels = []
        while True:
            print(f"\nLabel L{len(labels) + 1} (categories: {', '.join(CATEGORIES)})")
            category = ask("category", CATEGORIES)
            file = ask("file (path in head/)")
            start = int(ask("first line"))
            end = int(ask("last line", default=str(start)))
            severity = ask("severity", SEVERITIES, "medium")
            note = ask("note (what breaks, for whom)")
            labels.append({"id": f"L{len(labels) + 1}", "category": category, "file": file,
                           "lines": [start, end], "severity": severity, "note": note})  # fmt: skip
            if ask("Another label?", ("y", "n"), "n") != "y":
                break
        meta["expected"] = labels
        meta["difficulty"] = ask("difficulty", ("easy", "medium", "hard"), meta.get("difficulty", "medium"))
        meta["tags"] = [t for t in meta["tags"] if t != UNLABELLED]
    print("\n" + yaml.safe_dump(meta, sort_keys=False))
    if ask("Write this to case.yaml?", ("y", "n"), "y") == "y":
        meta_path.write_text(yaml.safe_dump(meta, sort_keys=False, allow_unicode=True))
        print(f"wrote {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
