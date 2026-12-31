# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, local
from unittest.mock import Mock, call

import pytest

from oc_checks import image_run as run
from oc_checks import settings
from oc_checks.settings import ImageRun


@pytest.mark.parametrize(
    ("engine", "ref"), [("docker", "team/app:v1"), ("podman", "localhost/team/app:v1")]
)
def test_commands(engine: str, ref: str) -> None:
    config = ImageRun(
        "ready", image="team/app:v1", env=("VALUE",), user="123", publish=("127.0.0.1:8080:80",)
    )
    assert run.commands(config, engine, "test") == (
        [
            engine,
            "run",
            "--detach",
            "--pull=never",
            "--name",
            "test",
            "--publish",
            "127.0.0.1:8080:80",
            "--user",
            "123",
            "--env",
            "VALUE",
            ref,
        ],
        [engine, "logs", "--tail", "50", "test"],
        [engine, "rm", "--force", "--volumes", "test"],
    )
    for image in (
        "localhost/app:v1",
        "test.invalid/app:v1",
        "host:123/app:v1",
        "[::1]:5000/app:v1",
    ):
        assert settings.parse_image_run({"image": image, "ready": "probe"}).image == image
        assert run.reference(engine, image) == image
    base = [engine, "compose", "--file", "stack.yaml", "--project-name", "test"]
    assert run.commands(ImageRun("ready", compose="stack.yaml"), engine, "test") == (
        [*base, "up", "--detach", "--no-build", "--pull", "never"],
        [*base, "logs", "--tail", "50"],
        [*base, "down", "--volumes", "--remove-orphans"],
    )


@pytest.mark.parametrize(("results", "expected"), [([0], 0), ([1, 0], 0), ([1, 1], 1)])
def test_deadline(tmp_path: Path, results: list[int], expected: int) -> None:
    trace = Mock()
    trace.engine.return_value = 0
    trace.probe.side_effect = [*results, 0]
    now = 0.0

    def sleep(delay: float) -> None:
        nonlocal now
        now += delay

    config = ImageRun("ready", "verify", image="test")
    assert (
        run.lifecycle(
            config, tmp_path, "docker", "a", 2, trace.engine, trace.probe, lambda: now, sleep
        )
        == expected
    )
    start, logs, cleanup = run.commands(config, "docker", "a")
    assert trace.mock_calls == [
        call.engine(start, 2),
        *(call.probe([str(tmp_path / "ready")], 2 - i) for i in range(len(results))),
        call.engine(logs, 2) if expected else call.probe([str(tmp_path / "verify")], 2),
        call.engine(cleanup, 2),
    ]


@pytest.mark.parametrize(
    ("start", "verify", "logs", "cleanup", "messages"),
    [
        (1, 0, 0, 0, ["startup failed"]),
        (
            subprocess.TimeoutExpired("sensitive", 2),
            0,
            1,
            1,
            ["startup timed out", "logs failed", "cleanup failed"],
        ),
        (KeyboardInterrupt(), 0, 0, 0, ["startup interrupted"]),
        (0, 1, OSError("sensitive"), 1, ["verification failed", "logs failed", "cleanup failed"]),
        (0, PermissionError("sensitive"), 0, 0, ["verification failed"]),
        (0, 0, 0, 1, ["cleanup failed"]),
    ],
)
def test_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    start: object,
    verify: object,
    logs: object,
    cleanup: int,
    messages: list[str],
) -> None:
    config = ImageRun("ready", "verify", compose="stack")
    runner = Mock(side_effect=[start, logs, cleanup] if start or verify else [0, cleanup])
    probe = Mock(side_effect=[0, verify])
    assert run.lifecycle(config, tmp_path, "docker", "a", 2, runner, probe) == 1
    up, collect, down = run.commands(config, "docker", "a")
    assert runner.call_args_list == [
        call(up, 2),
        *([call(collect, 2)] if start or verify else []),
        call(down, 2),
    ]
    assert probe.call_count == (0 if start else 2)
    assert capsys.readouterr().err.splitlines() == ["image-run: " + msg for msg in messages]


def test_timeout_reaps_process(tmp_path: Path) -> None:
    pid = tmp_path / "pid"
    with pytest.raises(TimeoutError):
        run.execute(
            tmp_path,
            [
                sys.executable,
                "-c",
                "import os,time,pathlib; "
                "pathlib.Path('pid').write_text(str(os.getpid())); time.sleep(30)",
            ],
            1,
            dict(os.environ),
        )
    with pytest.raises(ChildProcessError):
        os.waitpid(int(pid.read_text(encoding="utf-8")), os.WNOHANG)


def test_log_redaction(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = dict(os.environ, VALUE="sensitive")
    assert (
        run.execute(
            tmp_path,
            [sys.executable, "-c", "import os; print(os.environ['VALUE'])"],
            5,
            env,
            ("VALUE",),
        )
        == 0
    )
    assert capsys.readouterr().err.strip() == "[redacted]"


def test_long_log_line_is_bounded(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    command = [sys.executable, "-c", "print('x' * 1000000)"]
    assert run.execute(tmp_path, command, 5, dict(os.environ), ()) == 1
    assert capsys.readouterr().err == "image-run: logs exceed 16 KiB\n"


def test_concurrent_runs_keep_their_own_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    barrier = Barrier(2)
    (tmp_path / "ready").touch(mode=0o700)
    monkeypatch.setattr(run.shutil, "which", lambda _: "docker")

    state = local()

    def execute(
        root: Path, args: list[str], limit: float, env: dict[str, str], **kwargs: object
    ) -> int:
        if len(args) == 1:
            assert env["IMAGE_RUN_NAME"] == state.name
        elif args[1] == "run":
            state.name = args[args.index("--name") + 1]
            barrier.wait(timeout=5)
        else:
            assert args[-1] == state.name
        return 0

    monkeypatch.setattr(run, "execute", execute)

    def invoke() -> str:
        config = ImageRun("ready", image="sample:dev")
        with settings.current.set(settings.Settings(image_run=config)):
            assert run.run(tmp_path, "docker", 5) == 0
        return str(state.name)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [pool.submit(invoke) for _ in range(2)]
        assert first.result() != second.result()
