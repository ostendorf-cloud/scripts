# SPDX-License-Identifier: Apache-2.0


from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from . import license_files


def check_files(root: Path, files: Sequence[str], expected: str) -> list[str]:
    """Returns one message per file whose header does not name the expected license."""
    problems = []
    for file in files:
        try:
            with (root / file).open(encoding="utf-8", errors="replace") as handle:
                text = handle.read()
                found = license_files.find_identifier(text)
        except OSError as error:
            problems.append(f"{file}: {error}")
            continue
        if found is None:
            problems.append(f"{file}:1: no SPDX-License-Identifier line in the first 5 lines")
        elif found != expected:
            number = next(
                i
                for i, line in enumerate(license_files.head_of(text), 1)
                if license_files.SPDX.search(line)
            )
            problems.append(f"{file}:{number}: names '{found}', LICENSE is {expected}")
    return problems


def main(argv: Sequence[str], root: Path | None = None) -> int:
    if argv:
        print("usage: license-spdx", file=sys.stderr)
        return 2
    base = Path.cwd() if root is None else root
    license_path = base / "LICENSE"
    if not license_path.is_file():
        print(f"LICENSE not found at {license_path}", file=sys.stderr)
        return 2
    expected, first, second = license_files.identify(license_path.read_text(encoding="utf-8"))
    if expected is None:
        print(f"LICENSE is not recognized: opens with '{first}' / '{second}'.", file=sys.stderr)
        print("Add its SPDX identifier to the table in the license rules.", file=sys.stderr)
        return 2

    files = license_files.covered_files(base)
    if not files:
        print("no file matched the license rules, nothing was checked", file=sys.stderr)
        return 1
    problems = check_files(base, files, expected)
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        print(
            f"{len(problems)} of {len(files)} file(s) do not carry"
            f" SPDX-License-Identifier: {expected}",
            file=sys.stderr,
        )
        return 1
    print(f"{len(files)} file(s) carry SPDX-License-Identifier: {expected}")
    return 0
