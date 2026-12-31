# SPDX-License-Identifier: Apache-2.0
import http.client
import json
import os
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from unittest.mock import Mock

import pytest

from oc_checks import check_commit_signatures as signatures
from oc_checks import check_lighthouse, settings
from oc_checks.cli import main


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    child = tmp_path / "with spaces"
    child.mkdir()
    monkeypatch.chdir(child)
    return tmp_path


@pytest.mark.parametrize(
    "text",
    [
        "[other]",
        "[license]\nexclude=true",
        "[wording]\nwrong=[]",
        '[license]\nexclude=["../x"]',
        '[spelling]\nexclude=["/tmp"]',
        "[license]\ncopyright=1",
        "[spelling]\nwords=[1]",
        '[wording.formal_keys]\n"de.json"="key"',
        "[broken",
    ],
)
def test_invalid_settings(repo: Path, text: str) -> None:
    (repo / "checks.toml").write_text(text, encoding="utf-8")
    assert main(["spelling"]) == 2


def test_spelling_profile(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "checks.toml").write_text(
        '[spelling]\nwords=["colour"]\nexclude=["docs","lang/de-*"]', encoding="utf-8"
    )
    for path in ["docs/note", "lang/de-at", "docs2/note"]:
        target = repo / path
        target.parent.mkdir()
        target.write_text("colour Deserialise", encoding="utf-8")
    assert main(["spelling"]) == 1
    error = capsys.readouterr().err
    assert 'docs2/note:1:8: "Deserialise" -> "Deserialize"' in error
    assert "docs/note" not in error
    assert "lang/de" not in error
    assert "colour" not in error


def test_formal_key_boundary(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "checks.toml").write_text(
        '[wording.formal_keys]\n"lang/de.json"=["privacy"]', encoding="utf-8"
    )
    (repo / "lang").mkdir()
    file = repo / "lang/de.json"
    file.write_text(json.dumps({"privacy": {"text": "Lesen Sie das."}}), encoding="utf-8")
    assert main(["wording"]) == 0
    file.write_text(
        json.dumps({"privacy": "Lesen Sie das. 🚀", "next": "Sehen Sie das."}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert main(["wording"]) == 1
    error = capsys.readouterr().err
    assert error.count('"Sie"') == 1
    assert "no emoji" in error


def test_holder_and_swift(repo: Path) -> None:
    (repo / "LICENSE").write_text("Elastic License 2.0\n", encoding="utf-8")
    (repo / "checks.toml").write_text(
        '[license]\ncopyright="Copyright Example"\nexclude=["provider","page.sh"]', encoding="utf-8"
    )
    (repo / "page.sh").write_bytes(b"exit 0")
    swift = repo / "Package.swift"
    prefix = b"// swift-tools-version: 6.0\r\n"
    body = b"// SPDX-License-Identifier: Elastic-2.0\r\n\r\nlet a = 1\r\n"
    original = prefix + b"// Copyright Other\r\n" + body
    swift.write_bytes(original)
    assert main(["license-headers"]) == 1
    assert swift.read_bytes() == original
    swift.write_bytes(prefix + body)
    shell = repo / "page2.sh"
    shell.write_bytes(b"#!/bin/sh\nexit 0\n")
    for _ in range(2):
        assert main(["license-headers", "--fix"]) == 0
        assert swift.read_bytes() == prefix + b"// Copyright Example\r\n" + body
        assert shell.read_bytes().startswith(b"#!/bin/sh\n# Copyright Example\n# SPDX-")
    assert main(["license-spdx"]) == 0


@pytest.mark.parametrize("subject", ["feat: add #23 items", "feat: add (23)", "fix: read ( # 1 )"])
def test_relative_message_and_numbers(repo: Path, subject: str) -> None:
    message = Path("message file")
    message.write_text(subject + "\n\nSigned-off-by: Example <a@example.org>\n", encoding="utf-8")
    assert main(["commit-msg", str(message)]) == 1


def test_explicit_missing_base(repo: Path) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Example",
            "-c",
            "user.email=a@example.org",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qs",
            "--allow-empty",
            "-m",
            "feat: begin",
        ],
        check=True,
    )
    assert main(["commit-subjects"]) == 0
    assert main(["commit-subjects", "--base", "origin/main"]) == 1
    worktree = repo.parent / (repo.name + " linked")
    subprocess.run(["git", "worktree", "add", "--detach", str(worktree)], check=True)
    (worktree / "a.md").write_text("colour", encoding="utf-8")
    assert subprocess.run(["oc-checks", "spelling"], cwd=worktree).returncode == 1


def test_bad_pages_and_credentials(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    event = tmp_path / "event"
    sha = "a" * 40
    event.write_text(
        json.dumps({"pull_request": {"head": {"sha": sha}, "commits": 1, "number": 2}}),
        encoding="utf-8",
    )
    secret = tmp_path.name
    env = {
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_TOKEN": secret,
        "GITHUB_REPOSITORY": "example/project",
    }
    entry = {"sha": sha, "commit": {"verification": {"verified": True}}}
    page: object
    for page in [None, {}, [1], [{}], [{"sha": sha, "commit": []}], [entry, entry], [entry] * 101]:
        assert signatures.run(env, Mock(return_value=page)) == 2
    for verdict in [1, "true", None]:
        assert (
            signatures.run(
                env,
                Mock(
                    return_value=[{"sha": sha, "commit": {"verification": {"verified": verdict}}}]
                ),
            )
            == 1
        )
    assert signatures.run(env, Mock(side_effect=OSError(secret))) == 2
    fetch = Mock()
    assert signatures.run(env | {"GITHUB_API_URL": "https://example.org"}, fetch) == 2
    fetch.assert_not_called()
    pause = Mock()
    with pytest.raises(http.client.IncompleteRead):
        signatures.fetch_page(
            "https://api.github.com/",
            secret,
            Mock(side_effect=http.client.IncompleteRead(b"")),
            pause,
        )
    assert pause.call_count == 2
    assert secret not in capsys.readouterr().err


def test_swift_and_fifth_line(repo: Path) -> None:
    (repo / "LICENSE").write_text("Elastic License 2.0\n", encoding="utf-8")
    swift = repo / "Package.swift"
    swift.write_bytes(b"// swift-tools-version:6.0\nlet a = 1\n")
    assert main(["license-headers", "--fix"]) == 0
    assert swift.read_bytes() == (
        b"// swift-tools-version:6.0\n// SPDX-License-Identifier: Elastic-2.0\n\nlet a = 1\n"
    )
    (repo / "checks.toml").write_text('[license]\ncopyright="Copyright Example"', encoding="utf-8")
    edge = repo / "edge.py"
    original = b"\n" * 4 + b"# SPDX-License-Identifier: Elastic-2.0\n"
    edge.write_bytes(original)
    assert main(["license-headers", "--fix"]) == 2
    assert edge.read_bytes() == original


def test_merge_is_skipped(repo: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=a@example.org",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
        )

    git("commit", "--allow-empty", "-sm", "feat: start")
    git("branch", "topic")
    git("commit", "--allow-empty", "-sm", "feat: continue")
    git("branch", "other")
    git("switch", "topic")
    git("commit", "--allow-empty", "-sm", "feat: branch")
    git("merge", "--no-ff", "other", "-m", "invalid merge subject")
    assert main(["commit-signoff"]) == main(["commit-subjects"]) == 0


def test_fix_requires_the_full_option(repo: Path) -> None:
    (repo / "LICENSE").write_text("Elastic License 2.0\n", encoding="utf-8")
    target = repo / "example.py"
    target.write_bytes(b"value = 1\n")
    with pytest.raises(SystemExit) as error:
        main(["license-headers", "--fi"])
    assert error.value.code == 2
    assert target.read_bytes() == b"value = 1\n"


@pytest.mark.parametrize("command", ["license-headers", "license-spdx"])
def test_license_input(repo: Path, command: str, capsys: pytest.CaptureFixture[str]) -> None:
    outside = repo.with_name(repo.name + "-notice")
    notice = repo / "LICENSE"
    outside.write_bytes(b"Neutral sentinel\n")
    notice.symlink_to(outside)
    assert main([command]) == 2
    assert "sentinel" not in capsys.readouterr().err
    outside.write_bytes(b"Elastic License 2.0\n")
    assert main([command]) == 2
    notice.unlink()
    notice.write_bytes(b"Neutral sentinel\n")
    assert main([command]) == 2
    assert "sentinel" not in capsys.readouterr().err


def test_replaced_directory(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = repo / "notes"
    folder.mkdir()
    (folder / "example.md").write_text("Neutral colour 🚀", encoding="utf-8")
    (repo / "control.md").write_bytes(b"Example")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    outside = folder.rename(repo.with_name(repo.name + "-notes"))
    folder.symlink_to(outside)
    for command in ("wording", "spelling"):
        assert main([command]) == 0
        assert "example.md" not in capsys.readouterr().err


@pytest.mark.parametrize("first", [b"# Example", b"", b"# SPDX-License-Identifier: MIT"])
def test_second_line_cookie(repo: Path, first: bytes) -> None:
    (repo / "LICENSE").write_bytes(b"Elastic License 2.0\n")
    (repo / "checks.toml").write_bytes(b'[license]\ncopyright="Copyright Example"')
    cookie = b"# coding: latin-1\r\n"
    body = b"value = 'caf\xe9'\r\n"
    file = repo / "example.py"
    source = first + b"\r\n" + cookie + body
    compile(source, str(file), "exec")
    file.write_bytes(source)
    existing = first.startswith(b"# SPDX-")
    prefix = cookie if existing else first + b"\r\n" + cookie
    license_line = first if existing else b"# SPDX-License-Identifier: Elastic-2.0"
    expected = prefix + b"# Copyright Example\r\n" + license_line + b"\r\n" + body
    for _ in range(2):
        assert main(["license-headers", "--fix"]) == 0
        repaired = file.read_bytes()
        compile(repaired, str(file), "exec")
        assert repaired == expected


def test_literal_carriage_return(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "LICENSE").write_bytes(b"Elastic License 2.0\n")
    control = repo / "control.py"
    header = b"# SPDX-License-Identifier: Elastic-2.0\n"
    control.write_bytes(header)
    source = repo / "a\rb.py"
    source.write_bytes(b"x = 1\n")
    note = repo / "a\rb.md"
    note.write_text("colour 🚀", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    for command in ("spelling", "wording"):
        assert main([command]) == 1
        assert note.name in capsys.readouterr().err
    assert main(["license-headers", "--fix"]) == 0
    assert source.read_bytes() == header + b"x = 1\n"
    assert control.read_bytes() == header


def test_license_exclusion_boundaries(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "LICENSE").write_bytes(b"Elastic License 2.0\n")
    (repo / "checks.toml").write_bytes(b'[license]\nexclude=["pages/Notice.vue", "pages/legal/"]\n')
    skipped = ["pages/Notice.vue", "pages/legal/de/Terms.vue"]
    checked = ["pages/NoticeList.vue", "pages/legalize/Terms.vue"]
    for path in skipped + checked:
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"<template/>\n")
    for command in ("license-headers", "license-spdx"):
        assert main([command]) == 1
        error = capsys.readouterr().err
        for path in skipped:
            assert path not in error
        for path in checked:
            assert path in error
    assert main(["license-headers", "--fix"]) == 0
    assert main(["license-spdx"]) == 0
    for path in skipped:
        assert (repo / path).read_bytes() == b"<template/>\n"


def test_lighthouse_inputs(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / "guide.md").write_text("Welcome", encoding="utf-8")
    assert main(["lighthouse"]) == 2
    assert main(["wording"]) == 0
    floors = "performance=80, accessibility=100, best-practices=90"
    (repo / "checks.toml").write_text(
        f"[lighthouse]\nphone={{{floors}}}\ndesktop={{{floors}}}\n"
        '[lighthouse.pages.docs]\norigin="site"\npath="/"',
        encoding="utf-8",
    )
    assert main(["wording"]) == 0
    assert main(["lighthouse"]) == 2
    args = ["lighthouse", "--origin", "site=http://localhost:42519"]
    assert main([*args, "--origin", args[-1]]) == 2
    assert main([*args, "--storage-state", "site=unrelated"]) == 2
    monkeypatch.delenv("CHROME_PATH", raising=False)
    assert main(args) == 2


@pytest.mark.parametrize(
    ("workers", "performance", "error"),
    [
        ("1", "{phone=75, desktop=85}", ""),
        ("3", "{}", "lighthouse.workers"),
        ("2", "{phone=true}", "lighthouse.pages.docs.performance.phone"),
        (
            "2",
            r'{"bad\nprofile" = 75}',
            r"lighthouse.pages.docs.performance only accepts phone and desktop, got 'bad\nprofile'",
        ),
    ],
)
def test_lighthouse_settings(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workers: str,
    performance: str,
    error: str,
) -> None:
    floors = "performance=80, accessibility=100, best-practices=90"
    (repo / "checks.toml").write_text(
        f"[lighthouse]\nworkers={workers}\nphone={{{floors}}}\ndesktop={{{floors}}}\n"
        '[lighthouse.pages.docs]\norigin="site"\npath="/"\n'
        f"performance={performance}\n",
        encoding="utf-8",
    )

    def dispatch(root: Path, origins: list[str], states: list[str]) -> int:
        config = settings.current.get().lighthouse
        assert config is not None
        assert config.workers == 1
        assert config.pages["docs"].performance == {"phone": 75, "desktop": 85}
        return 0

    run = Mock(side_effect=dispatch)
    monkeypatch.setattr(check_lighthouse, "run", run)
    status = main(["lighthouse", "--origin", "site=http://localhost:42519"])
    if error:
        assert status == 2
        (message,) = capsys.readouterr().err.splitlines()
        assert error in message
        run.assert_not_called()
    else:
        assert status == 0
        run.assert_called_once()


@pytest.mark.parametrize(
    ("args", "status"),
    [
        (["--help"], 0),
        ([], 2),
        (["--eng", "docker"], 2),
        (["--engine", "other"], 2),
        (["--engine", "docker", "--time", "1"], 2),
    ],
)
def test_image_arguments(args: list[str], status: int) -> None:
    with pytest.raises(SystemExit) as result:
        main(["image-run", *args])
    assert result.value.code == status


@pytest.mark.parametrize(
    "section",
    [
        "",
        "ready='probe'",
        "image=true",
        "image=''",
        "image='--help'",
        "image='" + "a" * 64 + ".host/app:dev'",
        "image='bad..host/app:dev'",
        "image='bad-.host:5000/app:dev'",
        "image='[abc]/app:dev'",
        "image='app'\ncompose='file'",
        "compose='file'\nenv=[]",
        "compose='../file'",
        "image='app'\nverify='/outside'",
        "image='app'\nuser=''",
        "image='app'\nunknown=true",
        "image='app'\nenv=['VALUE=x']",
        "image='app'\nenv=['MISSING_FIXTURE_ENV']",
        "image='app'\npublish=['0.0.0.0:80:80']",
        "image='app'\npublish=['127.0.0.1:0:1']",
        "image='app'\npublish=['127.0.0.1:1:65536']",
        "image='app'\nverify='escape'",
    ],
)
def test_image_invalid(repo: Path, section: str, monkeypatch: pytest.MonkeyPatch) -> None:
    execute = Mock()
    monkeypatch.setattr("oc_checks.image_run.execute", execute)
    monkeypatch.setattr("oc_checks.image_run.shutil.which", lambda _: "engine")
    monkeypatch.delenv("MISSING_FIXTURE_ENV", raising=False)
    (repo / "probe").touch(mode=0o700)
    (repo / "escape").symlink_to(Path(__file__).resolve())
    (repo / "checks.toml").write_text("[image-run]\nready='probe'\n" + section, encoding="utf-8")
    assert main(["image-run", "--engine", "docker"]) == 2
    execute.assert_not_called()


def test_image_root_and_names(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    execute = Mock(return_value=0)
    monkeypatch.setattr("oc_checks.image_run.execute", execute)
    args = ["image-run", "--engine", "docker"]
    (repo / "checks.toml").write_text("[image-run]\nimage='app'", encoding="utf-8")
    assert main(args) == 2
    (repo / "checks.toml").unlink()
    assert main(args) == 2
    (repo / "checks.toml").write_text(
        "[image-run]\nready='probe'\nimage='app'\nenv=['VALUE']", encoding="utf-8"
    )
    monkeypatch.setenv("VALUE", "private-value")
    assert main(["spelling"]) == 0
    assert main(args) == 2
    (repo / "probe").touch(mode=0o600)
    assert main(args) == 2
    (repo / "probe").chmod(0o700)
    monkeypatch.setattr("oc_checks.image_run.shutil.which", lambda _: None)
    assert main(args) == 2
    monkeypatch.setattr("oc_checks.image_run.shutil.which", lambda _: "engine")
    assert main([*args, "--timeout", "0"]) == 2
    execute.assert_not_called()
    names = set()
    for _ in range(2):
        assert main(args) == 0
        start, probe, cleanup = execute.call_args_list[-3:]
        assert start.args[2] == 300
        assert probe.args[:2] == (repo, [str(repo / "probe")])
        env = probe.args[3]
        assert env["IMAGE_RUN_ENGINE"] == "docker"
        name = env["IMAGE_RUN_NAME"]
        names.add(name)
        assert name in start.args[1]
        assert name in cleanup.args[1]
        assert start.args[1][-3:] == ["--env", "VALUE", "app"]
    assert len(names) == 2
    execute.side_effect = [1, 0, 0]
    assert main(args) == 1


def test_image_compose_prerequisites(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    execute = Mock(return_value=1)
    monkeypatch.setattr("oc_checks.image_run.execute", execute)
    monkeypatch.setattr("oc_checks.image_run.shutil.which", lambda _: "engine")
    (repo / "checks.toml").write_text(
        "[image-run]\nready='probe'\ncompose='stack.yaml'", encoding="utf-8"
    )
    (repo / "probe").touch(mode=0o700)
    args = ["image-run", "--engine", "podman"]
    assert main(args) == 2
    execute.assert_not_called()
    (repo / "stack.yaml").touch()
    assert main(args) == 2
    execute.assert_called_once()
    assert execute.call_args.args[1] == ["podman", "compose", "version"]


def compose_provider(repo: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    monkeypatch.setenv("PATH", str(repo), prepend=os.pathsep)
    (repo / "checks.toml").write_text(
        "[image-run]\nready='probe'\ncompose='stack.yaml'", encoding="utf-8"
    )
    (repo / "probe").touch(mode=0o700)
    (repo / "stack.yaml").touch()
    engine = repo / "docker"
    engine.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    engine.chmod(0o700)


@pytest.mark.parametrize("status", [0, 1])
def test_compose_logs(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: int
) -> None:
    compose_provider(
        repo,
        monkeypatch,
        f"""
import sys
from pathlib import Path
if "config" in sys.argv:
    import json
    name = sys.argv[sys.argv.index("--project-name") + 1]
    print(json.dumps(dict(volumes=dict(store=dict(name=name + "_store")))))
    sys.exit()
if "version" in sys.argv:
    sys.exit()
assert sys.argv[sys.argv.index("--file") + 1] == "-"
model = sys.stdin.buffer.read()
if "up" in sys.argv:
    Path("saved").write_bytes(model)
    Path("stack.yaml").write_text("changed")
    sys.exit(1)
if model != Path("saved").read_bytes():
    sys.exit(2)
if "logs" in sys.argv:
    print("provider diagnostic", file=sys.stderr)
    print("fixture output")
    sys.exit({status})
if "down" in sys.argv:
    Path("removed").touch()
""",
    )
    assert main(["image-run", "--engine", "docker"]) == 1
    err = capsys.readouterr().err
    assert "startup failed" in err
    assert "provider diagnostic" not in err
    assert ("fixture output" in err) == (status == 0)
    assert ("logs failed" in err) == (status != 0)
    assert (repo / "removed").exists()


def test_compose_version_termination(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    compose_provider(
        repo,
        monkeypatch,
        """
import os, signal, sys, time
from pathlib import Path
if sys.argv[1:] == ["compose", "version"]:
    Path("pid").write_text(str(os.getpid()))
    os.kill(os.getppid(), signal.SIGTERM)
    time.sleep(30)
else:
    Path("started").touch()
""",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from oc_checks.cli import main; raise SystemExit(main())",
            "image-run",
            "--engine",
            "docker",
        ],
        check=False,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
    )
    pid = int((repo / "pid").read_text(encoding="utf-8"))
    try:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    assert result.returncode == 2
    assert "Compose version check interrupted" in result.stderr
    assert not (repo / "started").exists()


@pytest.mark.parametrize("volume", [{"name": "shared"}, {}, {"name": "${SHARED}"}])
def test_unscoped_volume_stops_before_startup(
    repo: Path, monkeypatch: pytest.MonkeyPatch, volume: dict[str, str]
) -> None:
    compose_provider(
        repo,
        monkeypatch,
        f"""
import sys
from pathlib import Path
if sys.argv[-3:] == ["config", "--format", "json"]:
    print({json.dumps({"volumes": {"store": volume}})!r})
    Path("checked").touch()
elif "version" not in sys.argv:
    Path("unexpected").touch()
""",
    )
    assert main(["image-run", "--engine", "docker"]) == 2
    assert (repo / "checked").exists()
    assert not (repo / "unexpected").exists()


@pytest.mark.parametrize(
    ("version", "expected"),
    [("27.5.1", 2), ("28.0.0-beta.1", 2), ("unknown", 2), ("28.0.0", 1), ("29.1.0", 1)],
)
def test_publish_checks_daemon_and_suppresses_forwarded_logs(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    version: str,
    expected: int,
) -> None:
    compose_provider(
        repo,
        monkeypatch,
        """
import os, sys
from pathlib import Path
if sys.argv[1:] == ["version", "--format", "{{.Server.Version}}"]:
    print(os.environ["DAEMON"])
else:
    Path(sys.argv[1]).touch()
    if sys.argv[1] == "run":
        sys.exit(1)
    if sys.argv[1] == "logs":
        print(os.environ["VALUE"])
""",
    )
    monkeypatch.setenv("DAEMON", version)
    monkeypatch.setenv("PREFIX", "first")
    monkeypatch.setenv("VALUE", "first-private")
    (repo / "checks.toml").write_text(
        "[image-run]\nready='probe'\nimage='app'\npublish=['127.0.0.1:8080:80']\n"
        "env=['PREFIX','VALUE']",
        encoding="utf-8",
    )
    assert main(["image-run", "--engine", "docker"]) == expected
    for action in ("run", "logs", "rm"):
        assert (repo / action).exists() == (expected == 1)
    err = capsys.readouterr().err
    assert "private" not in err
    assert ("Docker Engine 28" in err) == (expected == 2)


def test_compose_cleanup_model_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other")
    (repo / ".env").write_text("COMPOSE_PROJECT_NAME=dotenv-project", encoding="utf-8")
    compose_provider(
        repo,
        monkeypatch,
        """
import os, sys
from pathlib import Path
if "version" in sys.argv:
    sys.exit()
key, value = Path(".env").read_text().split("=", 1)
os.environ.setdefault(key, value)
name = sys.argv[sys.argv.index("--project-name") + 1]
if "config" in sys.argv:
    print("{}")
elif "up" in sys.argv:
    Path("started").write_text(name)
elif "down" in sys.argv:
    Path("cleanup").write_text(name)
    if not Path("fixture.env").exists():
        Path("fallback").write_text(os.environ["COMPOSE_PROJECT_NAME"])
""",
    )
    (repo / "fixture.env").touch()
    (repo / "probe").write_text(
        f"#!{sys.executable}\nfrom pathlib import Path\nPath('fixture.env').unlink()\n",
        encoding="utf-8",
    )
    assert main(["image-run", "--engine", "docker"]) == 0
    assert not capsys.readouterr().err
    project = (repo / "started").read_text(encoding="utf-8")
    assert project.startswith("oc-checks-")
    assert (repo / "cleanup").read_text(encoding="utf-8") == project
    assert (repo / "fallback").read_text(encoding="utf-8") == project
    assert os.environ["COMPOSE_PROJECT_NAME"] == "other"


@pytest.mark.parametrize("command", ["chart-install", "install-helm-plugin"])
def test_chart_help(command: str) -> None:
    with pytest.raises(SystemExit) as result:
        main([command, "--help"])
    assert result.value.code == 0


def test_chart_paths(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from oc_checks import chart_install

    run = Mock(return_value=1)
    monkeypatch.setattr(chart_install, "command", run)
    monkeypatch.setattr(chart_install.shutil, "which", lambda _: "tool")
    args = [
        "chart-install",
        "--engine",
        "docker",
        "--release",
        "demo",
        "--namespace",
        "demo",
        "--chart",
        ".",
    ]
    assert main(args) == 2
    Path("Chart.yaml").touch()
    for extra in (
        ["--timeout", "0"],
        ["--values", "missing"],
        ["--setup", "Chart.yaml"],
        ["--verify", "../../outside"],
        ["--image", "https://invalid"],
        ["--image", "app:"],
        ["--image", "app@@"],
        ["--image", "app@sha256:abc"],
        ["--image", "host:port/app"],
        ["--image", "repo//app"],
    ):
        assert main(args + extra) == 2
    run.assert_not_called()
    assert (
        main(
            [
                *args,
                "--image",
                "registry.example:5000/team/app:Test_1",
                "--image",
                "app@sha256:" + "a" * 64,
            ]
        )
        == 1
    )
    assert run.call_args.args[0].root == repo
    assert run.call_args.args[0].chart == Path.cwd()


@pytest.mark.parametrize("target", ["file", "directory", "cycle"])
def test_chart_links(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    from oc_checks import chart_install

    run = Mock(return_value=0)
    monkeypatch.setattr(chart_install, "command", run)
    monkeypatch.setattr(chart_install.shutil, "which", lambda _: "tool")
    Path("Chart.yaml").touch()
    shared = repo / "shared"
    shared.mkdir()
    Path("templates").symlink_to(shared)
    outside = tmp_path_factory.mktemp("outside")
    (outside / "data").touch()
    link = shared / "nested"
    link.symlink_to({"file": outside / "data", "directory": outside, "cycle": shared}[target])
    args = [
        "chart-install",
        "--engine",
        "docker",
        "--release",
        "demo",
        "--namespace",
        "demo",
        "--chart",
        ".",
    ]
    assert main(args) == 2
    run.assert_not_called()
    link.unlink()
    assert main(args) == 0


def test_no_raw_helm_flags(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        main(
            [
                "chart-install",
                "--chart",
                ".",
                "--engine",
                "docker",
                "--release",
                "demo",
                "--namespace",
                "demo",
                "--set",
                "private-value",
            ]
        )
    assert result.value.code == 2
    assert "private-value" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "relative", [".", "unittest", "unittest/nested", "UNITTEST", "UNITTEST/nested"]
)
def test_default_plugin_alias(repo: Path, monkeypatch: pytest.MonkeyPatch, relative: str) -> None:
    directory = repo / ".tmp/helm-plugins"
    default = directory / relative
    plugin = default / "unittest"
    plugin.mkdir(parents=True)
    manifest = plugin / "plugin.yaml"
    manifest.write_bytes(b"user plugin")
    if relative.startswith("UNITTEST"):
        stat = Path.stat

        def case_insensitive_stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
            if path == directory / "unittest":
                path = directory / "UNITTEST"
            return stat(path, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(Path, "stat", case_insensitive_stat)
    home = repo / "data"
    home.mkdir()
    (home / "plugins").symlink_to(default)
    monkeypatch.setenv("HELM_DATA_HOME", str(home))
    monkeypatch.setenv("HELM_PLUGINS", str(directory))
    install = Mock()
    monkeypatch.setattr("oc_checks.install_helm_plugin.install", install)
    assert main(["install-helm-plugin"]) == 2
    install.assert_not_called()
    assert manifest.read_bytes() == b"user plugin"


def test_cli_without_fcntl(repo: Path) -> None:
    (repo / "note.md").write_bytes(b"hello")
    subprocess.run(["git", "add", "note.md"], cwd=repo, check=True)
    script = """
import platform
import sys
sys.modules["fcntl"] = None
platform.system = lambda: "Windows"
from oc_checks.cli import main
sys.exit(main())
"""
    for arg, status in [
        ("--help", 0),
        ("--version", 0),
        ("spelling", 0),
        ("install-helm-plugin", 2),
    ]:
        result = subprocess.run(
            [sys.executable, "-c", script, arg],
            cwd=repo,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == status, result.stderr
        assert b"Traceback" not in result.stderr
        if status == 2:
            assert b"Linux or macOS" in result.stderr
