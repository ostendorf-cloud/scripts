# SPDX-License-Identifier: Apache-2.0


from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from .settings import current, excluded

HEAD_LINES = 5

STYLE_BY_SUFFIX = {
    ".swift": "//",
    ".sh": "#",
    ".go": "//",
    ".ts": "//",
    ".js": "//",
    ".mjs": "//",
    ".sql": "--",
    ".py": "#",
    ".yaml": "#",
    ".css": "/*",
    ".vue": "<!--",
    ".tpl": "{{/*",
}
STYLE_BY_NAME = {"Containerfile": "#", "commit-msg": "#"}
NOT_COVERED_NAMES = ("pnpm-lock.yaml",)
SKIPPED_DIRECTORIES = ("testdata", "node_modules", "vendor")

SPDX = re.compile(r"SPDX-License-Identifier:[ \t]*([A-Za-z0-9.+-]+)")
GENERATED = re.compile(r"code generated|do not edit|@generated|auto-?generated", re.IGNORECASE)
CODING_COOKIE = re.compile(r"^[ \t\f]*#.*?coding[:=]")
DIRECTIVE = re.compile(r"^#[ \t]*(syntax|escape|check)[ \t]*=", re.IGNORECASE)

PERMISSION = "Permission is hereby granted, free of charge, to any person obtaining a copy"
CONDITION = "the above copyright notice and this permission notice shall be included"


def exempt(path: str) -> bool:
    return excluded("license", path)


def style_of(path: str) -> str | None:
    """Returns the comment style of the file type, or None when the type is not covered."""
    parts = path.split("/")
    name = parts[-1]
    if name in NOT_COVERED_NAMES or any(part in SKIPPED_DIRECTORIES for part in parts[:-1]):
        return None
    if exempt(path):
        return None
    if name in STYLE_BY_NAME:
        return STYLE_BY_NAME[name]
    style = STYLE_BY_SUFFIX.get(Path(name).suffix)
    directories = parts[:-1]
    if (
        style == "#"
        and name.endswith(".yaml")
        and "charts" in directories
        and "templates" in directories[directories.index("charts") :]
    ):
        return "helm"
    return style


def head_of(text: str) -> list[str]:
    return text.splitlines()[:HEAD_LINES]


def find_identifier(text: str) -> str | None:
    """Returns the identifier of the first SPDX line in the first lines, or None."""
    for line in head_of(text):
        match = SPDX.search(line)
        if match:
            return match[1]
    return None


def is_generated(text: str) -> bool:
    return any(GENERATED.search(line) for line in head_of(text))


def header_text(style: str, identifier: str) -> str:
    """Returns the header lines for a style, with the blank line that line comments need."""
    line = f"SPDX-License-Identifier: {identifier}"
    return {
        "#": f"# {line}\n",
        "//": f"// {line}\n\n",
        "--": f"-- {line}\n\n",
        "/*": f"/* {line} */\n",
        "<!--": f"<!-- {line} -->\n",
        "{{/*": f"{{{{/* {line} */}}}}\n",
        "helm": f"{{{{- /* {line} */ -}}}}\n",
    }[style]


def with_header(text: str, style: str, identifier: str) -> str:
    """Returns the text with the header on its first line the file type allows.

    A shebang, a Python coding line and the parser directives of a Containerfile have to
    stay first, so the header goes after them.
    """
    lines = text.splitlines(keepends=True)
    index = 0
    if lines and lines[0].startswith(("#!", "// swift-tools-version:")):
        index = 1
    if style == "#" and index < len(lines):
        if (
            len(lines) > 1
            and CODING_COOKIE.match(lines[1])
            and (not lines[0].strip() or lines[0].lstrip().startswith("#"))
        ):
            if SPDX.search(lines[0]):
                lines[0], lines[1] = lines[1], lines[0]
            index = 2
        elif CODING_COOKIE.match(lines[index]):
            index += 1
        while index < len(lines) and DIRECTIVE.match(lines[index]):
            index += 1
    header = header_text(style, identifier)
    if holder := current.get().copyright_line:
        copyright_header = copyright_text(style, holder)
        if find_identifier(text):
            index = next(i for i, line in enumerate(lines) if SPDX.search(line))
            header = copyright_header
        elif index >= len(lines) or lines[index].rstrip("\r\n") != copyright_header.rstrip():
            header = copyright_header + header
        else:
            index += 1
    if index and not lines[index - 1].endswith("\n"):
        lines[index - 1] += "\n"
    if "\r\n" in text:
        header = header.replace("\n", "\r\n")
    return "".join(lines[:index]) + header + "".join(lines[index:])


def listed_files(root: Path) -> list[str]:
    """Returns the files git lists: tracked ones and new ones that are not ignored."""
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    return sorted({os.fsdecode(path) for path in result.stdout.split(b"\0") if path})


def regular_file(path: Path) -> bool:
    return path.is_file() and path.resolve() == path.absolute()


def covered_files(root: Path) -> list[str]:
    """Returns the files that have to carry the header, as paths relative to root."""
    found = []
    for path in listed_files(root):
        full = root / path
        if style_of(path) is None or not regular_file(full):
            continue
        text = full.read_text(encoding="utf-8", errors="replace")
        if text.strip() and not is_generated(text):
            found.append(path)
    return found


def flatten(text: str) -> str:
    """Whitespace squeezed to single spaces, so a wrapped sentence still matches."""
    return re.sub(r" +", " ", re.sub(r"[\n\t]", " ", text))


def is_mit(text: str, first: str) -> bool:
    """True for the MIT text in its common forms, false for look-alikes."""
    if first in {"MIT No Attribution", "MIT-0"}:
        return False
    top = flatten("\n".join(text.split("\n")[:10]))
    everything = flatten(text).lower()
    return PERMISSION in top and CONDITION in everything and "good, not evil" not in everything


def identify(license_text: str) -> tuple[str | None, str, str]:
    """Returns the SPDX identifier of a license text, or None, and its two opening lines.

    The table is pinned. A text that is not in it is an error, never a guess, so a new
    license in a repository means a new row here.
    """
    text = license_text.replace("\r", "")
    opening = [line.strip() for line in text.split("\n") if line.strip()][:2]
    first = opening[0] if opening else ""
    second = opening[1] if len(opening) > 1 else ""
    if first == "Apache License":
        return ("Apache-2.0" if second == "Version 2.0, January 2004" else None), first, second
    if first == "Elastic License 2.0":
        return "Elastic-2.0", first, second
    return ("MIT" if is_mit(text, first) else None), first, second


def copyright_text(style: str, holder: str) -> str:
    return header_text(style, "").replace("SPDX-License-Identifier: ", holder).rstrip() + "\n"
