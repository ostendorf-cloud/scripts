# SPDX-License-Identifier: Apache-2.0


from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

from . import commit_msg

RULES: dict[str, Callable[[str], list[str]]] = {
    "subjects": commit_msg.check_subject,
    "signoff": commit_msg.check_signoff,
}


def git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments], cwd=root, check=True, capture_output=True, text=True
    )
    return result.stdout


def has_commit(root: Path, name: str) -> bool:
    """True when the name resolves to a commit."""
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def check_range(
    root: Path, base: str | None, head: str, rule: Callable[[str], list[str]]
) -> list[str]:
    if base is None:
        base = "origin/main" if has_commit(root, "origin/main") else None
    for label, ref in (("head", head), ("base", base)):
        if ref is not None and not has_commit(root, ref):
            return [
                f"cannot read the range: fetch the {label} or provide an existing {label} commit"
            ]
    spec = f"{base}..{head}" if base else head
    try:
        commits = git(root, "rev-list", "--no-merges", "--end-of-options", spec, "--").split()
    except subprocess.CalledProcessError as error:
        return [f"cannot read the range {spec}: {error.stderr.strip()}"]
    problems = []
    for commit in commits:
        message = git(root, "log", "-1", "--format=%B", commit)
        for problem in rule(message):
            problems.append(f"{commit[:12]}: {problem}")
    return problems
