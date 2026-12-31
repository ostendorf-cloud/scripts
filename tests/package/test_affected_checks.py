# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
from pathlib import Path

import pytest

from oc_checks import affected_checks as selector

ALL = '["code", "docs", "other"]\n'


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("GIT_") or key == "GITHUB_OUTPUT":
            monkeypatch.delenv(key)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "commit.gpgsign", "false")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.org")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/affected-checks.json").write_text(
        '{"always":["config"],"docs":["docs/**"],"other":[],"code":["**/*.py"]}',
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/a").touch()
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["oc-checks", "affected-checks", *args],
        cwd=root / "docs",
        capture_output=True,
        text=True,
        timeout=10,
    )


def expect(root: Path, output: str, *args: str, notice: str = "") -> None:
    result = run(root, *args)
    assert (result.returncode, result.stdout, result.stderr) == (0, output, notice)


def test_patterns() -> None:
    checks = {
        "always": ["Taskfile.yaml"],
        "lint": ["**/*.py"],
        "docs": ["docs/**"],
        "site": ["**", "!docs/**", "!*.md"],
    }
    assert selector.affected(checks, None) == ["docs", "lint", "site"]
    assert selector.affected(checks, ["Taskfile.yaml"]) == ["docs", "lint", "site"]
    assert selector.affected(checks, ["scripts/a.py"]) == ["lint", "site"]
    assert selector.affected(checks, ["docs/a.md"]) == ["docs"]
    assert selector.affected(checks, ["docs/a.md", "src/a"]) == ["docs", "site"]
    assert selector.affected(checks, []) == []


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("a/b/c.py", "**/*.py", True),
        ("c.py", "**/*.py", True),
        ("docs/a\nb.md", "docs/*.md", True),
        ("docs/a\nb/c.md", "docs/*.md", False),
        ("a\nb/c.py", "**/*.py", True),
        ("a\nb.py", "**", True),
        ("aXpy", "a.py", False),
        ("[a].py", "[?].py", True),
        ("a/b", "a?b", False),
        ("dir/a.py", "a.py", False),
    ],
)
def test_glob(path: str, pattern: str, expected: bool) -> None:
    assert selector.matches(path, [pattern]) is expected


def test_rename_and_diverged_base(repo: Path) -> None:
    git(repo, "branch", "base")
    git(repo, "mv", "docs/a", "a.py")
    git(repo, "commit", "-m", "move")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-c", "upstream", "base")
    (repo / "config").touch()
    git(repo, "add", "config")
    git(repo, "commit", "-m", "upstream")
    expect(repo, '["code", "docs"]\n', "--base", "HEAD", "--head", head)


def test_path_bytes(repo: Path) -> None:
    name = os.fsdecode(b"a\n\xff.py")
    (repo / name).touch()
    git(repo, "add", ".")
    git(repo, "commit", "-m", "path")
    assert selector.changed_files(repo, "HEAD~", "HEAD") == [name]
    expect(repo, '["code"]\n', "--base", "HEAD~")


def test_unknown_path_and_local_map(repo: Path) -> None:
    (repo / "unknown").touch()
    git(repo, "add", ".")
    git(repo, "commit", "-m", "new")
    expect(repo, "[]\n", "--base", "HEAD~")
    (repo / ".github/affected-checks-extra.json").write_text(
        '{"docs":["unknown"],"other":["**"],"code":["!unknown"]}', encoding="utf-8"
    )
    assert selector.load_map(repo)["docs"] == ["unknown", "docs/**"]
    expect(repo, '["docs", "other"]\n', "--base", "HEAD~")


@pytest.mark.parametrize("branch", ["feat/x", "release-me/other"])
def test_same_repository_non_release_pr(repo: Path, branch: str) -> None:
    expect(
        repo,
        "[]\n",
        "--base",
        "HEAD",
        "--head-ref",
        branch,
        "--repository",
        "a/b",
        "--head-repository",
        "a/b",
    )


def test_events_and_output(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    expect(repo, ALL)
    (repo / "checks.toml").write_text("[broken", encoding="utf-8")
    args = ("--base", "HEAD")
    expect(repo, "[]\n", *args)
    release = (*args, "--head-ref", "release-me/main")
    expect(repo, "[]\n", *release)
    expect(repo, "[]\n", *release, "--repository", "a/b", "--head-repository", "c/b")
    expect(
        repo,
        ALL,
        *release,
        "--repository",
        "a/b",
        "--head-repository",
        "a/b",
        notice="affected checks: every check runs: the release pull request\n",
    )
    output = repo / "out"
    output.write_bytes(b"old=value\n")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    expect(repo, ALL, *args, "--event", "push")
    assert output.read_bytes() == b"old=value\nchecks=" + ALL.encode()


@pytest.mark.parametrize(
    "args",
    [
        ("--base", ""),
        ("--base", "missing"),
        ("--base=--stat",),
        ("--base", "HEAD", "--head", ""),
        ("--base", "HEAD", "--head=--help"),
        ("--base", "HEAD", "--head", "missing"),
    ],
)
def test_unknown_history(repo: Path, args: tuple[str, ...]) -> None:
    expect(repo, ALL, *args)


def test_no_merge_base(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--orphan", "new")
    git(repo, "commit", "-m", "unrelated")
    expect(repo, ALL, "--base", base)


@pytest.mark.parametrize("data", [None, b"{", b"[]", b'{"a":1}', b'{"a":[1]}', b"\xff", b""])
def test_bad_map(repo: Path, monkeypatch: pytest.MonkeyPatch, data: bytes | None) -> None:
    path = repo / ".github/affected-checks.json"
    if data is None:
        path.unlink()
    elif data:
        path.write_bytes(data)
    else:
        (repo / ".github/affected-checks-extra.json").mkdir()
    output = repo / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    result = run(repo)
    assert (result.returncode, result.stdout) == (1, "")
    assert result.stderr.startswith("affected checks: ")
    assert not output.exists()


@pytest.mark.parametrize("entry", ["directory-link", "map-link", "fifo"])
def test_invalid_map_entry(repo: Path, monkeypatch: pytest.MonkeyPatch, entry: str) -> None:
    directory = repo / ".github"
    extra = directory / "affected-checks-extra.json"
    if entry == "fifo":
        os.mkfifo(extra)
    else:
        path = directory if entry == "directory-link" else directory / "affected-checks.json"
        target = path.rename(repo.parent / f"{repo.name}-outside")
        path.symlink_to(target, target_is_directory=target.is_dir())

    output = repo / "out"
    output.write_bytes(b"old=value\n")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    result = run(repo)
    assert (result.returncode, result.stdout) == (1, "")
    assert result.stderr.startswith("affected checks: ")
    assert output.read_bytes() == b"old=value\n"


def test_output_failure(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_OUTPUT", str(repo))
    result = run(repo)
    assert result.returncode == 1
    assert result.stderr.startswith("affected checks: ")


def test_usage_and_checkout(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    result = run(tmp_path, "--unknown")
    assert (result.returncode, result.stdout) == (2, "")
    assert "usage:" in result.stderr
    result = run(tmp_path)
    assert (result.returncode, result.stdout) == (2, "")
    assert "Cannot read Git history" in result.stderr
