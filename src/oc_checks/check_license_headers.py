# SPDX-License-Identifier: Apache-2.0


from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from . import license_files
from .settings import current


def missing_header(root: Path, files: Sequence[str]) -> list[str]:
    """Returns the files without an SPDX line in their first lines."""
    missing = []
    for file in files:
        with (root / file).open(encoding="utf-8", errors="replace", newline="") as handle:
            text = handle.read()
        if license_files.find_identifier(text) is None:
            missing.append(file)
        elif holder := current.get().copyright_line:
            lines = license_files.head_of(text)
            index = next(i for i, line in enumerate(lines) if license_files.SPDX.search(line))
            expected = license_files.copyright_text(license_files.style_of(file) or "#", holder)
            if not index or lines[index - 1] != expected.rstrip():
                missing.append(file)
    return missing


def add_headers(root: Path, files: Sequence[str], identifier: str) -> None:
    for file in files:
        path = root / file
        with path.open(encoding="utf-8", errors="surrogateescape", newline="") as handle:
            text = handle.read()
        style = license_files.style_of(file)
        if style is None:
            continue
        updated = license_files.with_header(text, style, identifier)
        if license_files.find_identifier(updated) is None:
            raise ValueError(f"{file}:1: make room for the header in the first five lines")
        with path.open("w", encoding="utf-8", errors="surrogateescape", newline="") as handle:
            handle.write(updated)


def main(argv: Sequence[str], root: Path | None = None) -> int:
    if list(argv) not in ([], ["--fix"]):
        print("usage: license-headers [--fix]", file=sys.stderr)
        return 2
    base = Path.cwd() if root is None else root
    license_path = base / "LICENSE"
    if not license_files.regular_file(license_path):
        print(f"Expected a regular LICENSE at {license_path}", file=sys.stderr)
        return 2
    identifier, _, _ = license_files.identify(license_path.read_text(encoding="utf-8"))
    if identifier is None:
        print("LICENSE is not recognized.", file=sys.stderr)
        return 2

    files = license_files.covered_files(base)
    if not files:
        print("no file matched the license rules, nothing was checked", file=sys.stderr)
        return 1
    missing = missing_header(base, files)
    if argv:
        add_headers(base, missing, identifier)
        print(f"{len(missing)} of {len(files)} file(s) got SPDX-License-Identifier: {identifier}")
        missing = missing_header(base, files)
    for file in missing:
        print(
            f"{file}:1: no SPDX-License-Identifier or required copyright in first 5 lines",
            file=sys.stderr,
        )
    if missing:
        print(
            f"{len(missing)} files lack the header. Run oc-checks license-headers --fix",
            file=sys.stderr,
        )
        return 1
    print(f"{len(files)} file(s) carry an SPDX line")
    return 0
