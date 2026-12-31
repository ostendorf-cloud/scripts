# SPDX-License-Identifier: Apache-2.0
import fnmatch
import json
import os
import re
import stat
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

ALWAYS = "always"
RELEASE_BRANCH = "release-me/main"


class MapError(Exception):
    """A map file cannot be read."""


def glob_regex(pattern: str) -> re.Pattern[str]:
    """Returns the regular expression of a path glob."""
    out = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def matches(path: str, patterns: Sequence[str]) -> bool:
    """True when a positive glob matches the path and no negative glob does."""
    positive = [glob_regex(p) for p in patterns if not p.startswith("!")]
    negative = [glob_regex(p[1:]) for p in patterns if p.startswith("!")]
    return any(r.match(path) for r in positive) and not any(r.match(path) for r in negative)


def _read_map(directory: int, name: str) -> dict[str, list[str]]:
    try:
        if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
            raise MapError(f"{name}: expected a regular file")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags, dir_fd=directory)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise MapError(f"{name}: expected a regular file")
            with os.fdopen(fd, encoding="utf-8", closefd=False) as stream:
                data = json.load(stream)
        finally:
            os.close(fd)
    except (OSError, ValueError, RecursionError) as error:
        raise MapError(f"{name}: {error}") from error
    if not isinstance(data, dict) or not all(
        isinstance(v, list) and all(isinstance(p, str) for p in v) for v in data.values()
    ):
        raise MapError(f"{name}: must be an object of lists of strings")
    return data


def load_map(root: Path) -> dict[str, list[str]]:
    """Merges every .github/affected-checks*.json. Entries of the same key are joined."""
    merged: dict[str, list[str]] = {}
    try:
        directory = os.open(root / ".github", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            entries = os.listdir(directory)  # noqa: PTH208 - Path.iterdir cannot use a directory fd.
            files = sorted(fnmatch.filter(entries, "affected-checks*.json"))
            if not files:
                raise MapError("no file .github/affected-checks*.json")
            for name in files:
                for key, patterns in _read_map(directory, name).items():
                    merged.setdefault(key, []).extend(patterns)
        finally:
            os.close(directory)
    except OSError as error:
        raise MapError(f".github: {error}") from error
    return merged


def affected(checks: Mapping[str, list[str]], changed: Sequence[str] | None) -> list[str]:
    """Returns the names of the affected checks, sorted. None for changed means all of them."""
    names = sorted(name for name in checks if name != ALWAYS)
    if changed is None:
        return names
    always = checks.get(ALWAYS, [])
    if any(matches(path, always) for path in changed):
        return names
    return [n for n in names if any(matches(path, checks[n]) for path in changed)]


def resolve_commit(root: Path, revision: str) -> str | None:
    if not revision or revision.startswith("-"):
        return None
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"],
        cwd=root,
        capture_output=True,
    )
    if result.returncode:
        return None
    return result.stdout.strip().decode("ascii")


def changed_files(root: Path, base: str, head: str) -> list[str] | None:
    """Returns the files that differ between base and head, or None when git cannot say."""
    start = resolve_commit(root, base)
    end = resolve_commit(root, head)
    if start is None or end is None:
        return None
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{start}...{end}", "--"],
        cwd=root,
        capture_output=True,
    )
    if result.returncode != 0:
        return None
    return [os.fsdecode(path) for path in result.stdout.split(b"\0") if path]


def is_release_pull_request(
    event: str, head_ref: str, head_repository: str, repository: str
) -> bool:
    """True for a pull request from the branch of release-me in this repository, not a fork."""
    return (
        event == "pull_request"
        and head_ref == RELEASE_BRANCH
        and head_repository != ""
        and head_repository == repository
    )
