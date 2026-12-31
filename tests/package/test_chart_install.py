# SPDX-License-Identifier: Apache-2.0
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from oc_checks import chart_install as chart


class Engine:
    def __init__(self, fail: str = "") -> None:
        self.commands: list[list[str]] = []
        self.fail = fail
        self.now = 0.0
        self.ready = 0
        self.timeout = 300

    def sleep(self, delay: float) -> None:
        self.now += delay

    def __call__(self, args: list[str], root: Path, env: dict[str, str], timeout: float) -> str:
        self.commands.append(args)
        assert 0 < timeout <= self.timeout
        assert env["CHART_RELEASE"] == "example"
        assert env["CHART_NAMESPACE"] == "demo"
        assert "HELM_KUBEAPISERVER" not in env
        assert env["KUBERC"] == "off"
        assert env["HELM_DRIVER"] == "secret"
        assert "HELM_DRIVER_SQL_CONNECTION_STRING" not in env
        self.config = Path(env["KUBECONFIG"])
        if self.fail in args:
            raise OSError("private")
        if "run" in args:
            self.name = args[args.index("--name") + 1]
            assert args == chart.start(args[0], self.name)
        if "port" in args:
            return "127.0.0.1:4141"
        if "cat" in args:
            return "server: https://127.0.0.1:6443"
        if "ps" in args:
            assert args[-1] == f"label={chart.LABEL}={self.commands[0][4]}"
            return "a" * 64
        if args[0] in ("kubectl", "helm") or len(args) == 1:
            assert self.config.read_text() == "server: https://127.0.0.1:4141\n"
            assert self.config.stat().st_mode & 0o077 == 0
        if "--raw=/readyz" in args:
            self.ready += 1
            if self.fail == "interrupt":
                raise KeyboardInterrupt
            if self.ready == 1 or self.fail == "expiry":
                raise TimeoutError
            return "ok"
        if "nodes" in args:
            return "True"
        if args[1:2] == ["-n"]:
            raise OSError("private diagnostics")
        return ""


@pytest.mark.parametrize(
    ("engine", "ref", "platform"),
    [("docker", "app:local", ["--platform", "linux/amd64"]), ("podman", "localhost/app:local", [])],
)
def test_import_and_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str, ref: str, platform: list[str]
) -> None:
    monkeypatch.setenv("KUBECONFIG", "host")
    monkeypatch.setenv("HELM_KUBEAPISERVER", "host")
    monkeypatch.setenv("HELM_DRIVER", "sql")
    monkeypatch.setenv("HELM_DRIVER_SQL_CONNECTION_STRING", "host")
    monkeypatch.setenv("KUBERC", "host")
    monkeypatch.setattr(chart.platform, "machine", lambda: "x86_64")
    fake = Engine()
    plan = chart.Plan(
        tmp_path,
        engine,
        tmp_path,
        "example",
        "demo",
        images=("app:local",),
        values=(Path("base"), Path("override")),
        jobs=True,
        rollback=True,
        setup=Path("setup"),
        verify=Path("verify"),
    )
    assert chart.run(plan, fake, lambda: fake.now, fake.sleep) == 0
    assert fake.ready == 2
    assert "127.0.0.1::6443" in fake.commands[0]
    assert "--privileged" in fake.commands[0]
    path = str(fake.config.parent / "0.tar")
    assert fake.commands[6:] == [
        [engine, "save", "--output", path, *platform, ref],
        [engine, "cp", path, f"{fake.name}:/tmp/0.tar"],
        [
            engine,
            "exec",
            fake.name,
            "ctr",
            "--namespace",
            "k8s.io",
            "images",
            "import",
            "/tmp/0.tar",  # noqa: S108 - path in disposable container.
        ],
        ["setup"],
        [
            "helm",
            "install",
            "example",
            str(tmp_path),
            "--namespace",
            "demo",
            "--create-namespace",
            "--wait",
            "--timeout",
            "300s",
            "--wait-for-jobs",
            "--rollback-on-failure",
            "--values",
            "base",
            "--values",
            "override",
        ],
        ["verify"],
        [engine, "ps", "-aq", "--no-trunc", "--filter", f"label={chart.LABEL}={fake.name}"],
        [engine, "rm", "-fv", "a" * 64],
    ]
    assert os.environ["KUBECONFIG"] == "host"
    assert os.environ["KUBERC"] == "host"
    assert os.environ["HELM_DRIVER"] == "sql"
    assert os.environ["HELM_DRIVER_SQL_CONNECTION_STRING"] == "host"
    assert not fake.config.parent.exists()
    assert (
        chart.save(engine, "localhost/app:local", Path(path), "arm64")[-1] == "localhost/app:local"
    )


@pytest.mark.parametrize(
    "failure", ["run", "import", "setup", "install", "verify", "rm", "expiry", "interrupt"]
)
def test_failed_stage(
    tmp_path: Path,
    failure: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KUBERC", raising=False)
    fake = Engine(failure)
    fake.timeout = 3
    plan = chart.Plan(
        tmp_path,
        "docker",
        tmp_path,
        "example",
        "demo",
        timeout=3,
        images=("a",),
        setup=Path("setup"),
        verify=Path("verify"),
    )
    assert chart.run(plan, fake, lambda: fake.now, fake.sleep) == 1
    assert fake.commands[-1] == ["docker", "rm", "-fv", "a" * 64]
    if failure not in {"verify", "rm"}:
        assert ["verify"] not in fake.commands
    assert not fake.config.exists()
    error = capsys.readouterr().err
    assert "private" not in error
    if failure == "expiry":
        assert fake.now == 3
        assert "API readiness timed out" in error
    if failure == "install":
        assert "Helm install failed" in error


def test_concurrent_layouts(tmp_path: Path) -> None:
    def layout(timeout: int) -> Engine:
        fake = Engine()
        plan = chart.Plan(
            tmp_path,
            "docker",
            tmp_path,
            "example",
            "demo",
            timeout=timeout,
            rollback=timeout == 300,
        )
        assert chart.run(plan, fake, lambda: fake.now, fake.sleep) == 0
        assert fake.commands[-3] == [
            "helm",
            "install",
            "example",
            str(tmp_path),
            "--namespace",
            "demo",
            "--create-namespace",
            "--wait",
            "--timeout",
            f"{timeout}s",
            *(["--rollback-on-failure"] if timeout == 300 else []),
        ]
        return fake

    with ThreadPoolExecutor(3) as pool:
        runs = list(pool.map(layout, [300, 180, 180]))
    assert len({r.name for r in runs}) == len({r.config for r in runs}) == 3


def test_child_timeout(tmp_path: Path) -> None:
    with pytest.raises(TimeoutError):
        chart.execute([sys.executable, "-c", "import time; time.sleep(20)"], tmp_path, {}, 0.1)


def test_unknown_owner(tmp_path: Path) -> None:
    runner = Mock(side_effect=[OSError(), "a" * 64 + "\n" + "b" * 64])
    assert chart.run(chart.Plan(tmp_path, "docker", tmp_path, "example", "demo"), runner) == 1
    assert runner.call_count == 2


def test_config_separator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host_config = tmp_path / "host"
    host_config.write_bytes(b"host config")
    parent = tmp_path / "host:" / "tmp"
    parent.mkdir(parents=True)
    monkeypatch.setattr(chart.tempfile, "tempdir", str(parent))
    engine = Engine()
    assert (
        chart.run(
            chart.Plan(tmp_path, "docker", tmp_path, "example", "demo"),
            engine,
            lambda: engine.now,
            engine.sleep,
        )
        == 2
    )
    assert not engine.commands
    assert host_config.read_bytes() == b"host config"
    assert not list(parent.iterdir())


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_interrupt_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signum: int) -> None:
    fake = Engine()
    original = chart.run
    plan = chart.Plan(tmp_path, "docker", tmp_path, "example", "demo")

    def lookup(args: list[str], root: Path, env: dict[str, str], timeout: float) -> str:
        result = fake(args, root, env, timeout)
        if "ps" in args:
            signal.raise_signal(signum)
        return result

    def simulate(plan: chart.Plan, interrupts: chart.Interrupts) -> int:
        return original(plan, lookup, lambda: fake.now, fake.sleep, interrupts)

    monkeypatch.setattr(chart, "run", simulate)
    assert chart.command(plan) == 1
    assert fake.commands[-1] == ["docker", "rm", "-fv", "a" * 64]
    assert not fake.config.parent.exists()


def test_hook_background_child(tmp_path: Path) -> None:
    import fcntl

    hook = """
import fcntl, subprocess, sys
with open("child.lock", "w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    child = [sys.executable, "-c", "import time; time.sleep(20)"]
    subprocess.Popen(child, pass_fds=(lock.fileno(),))
"""
    chart.execute([sys.executable, "-c", hook], tmp_path, {}, 5)
    deadline = time.monotonic() + 3
    with (tmp_path / "child.lock").open() as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    pytest.fail("background child still holds the lock")
                time.sleep(0.01)


def test_setup_changes_chart(tmp_path: Path) -> None:
    fake = Engine()
    plan = chart.Plan(tmp_path, "docker", tmp_path, "example", "demo", setup=Path("setup"))

    def runner(args: list[str], root: Path, env: dict[str, str], timeout: float) -> str:
        if args == ["setup"]:
            (root / "templates").symlink_to(root.parent)
        return fake(args, root, env, timeout)

    assert chart.run(plan, runner, lambda: fake.now, fake.sleep) == 1
    assert all(cmd[0] != "helm" for cmd in fake.commands)
    assert fake.commands[-1][1] == "rm"
    assert not fake.config.parent.exists()


def test_chart_aliases_and_cycles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    for alias in ("first", "second"):
        (tmp_path / alias).symlink_to(shared)
    scans = Mock(wraps=os.scandir)
    monkeypatch.setattr(os, "scandir", scans)
    chart.validate_chart_tree(tmp_path, tmp_path, 300)
    assert [call.args[0] for call in scans.call_args_list] == [tmp_path, shared]

    (shared / "back").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="cycles"):
        chart.validate_chart_tree(tmp_path, tmp_path, 300)


def test_chart_validation_timeout_after_setup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Engine()
    plan = chart.Plan(tmp_path, "docker", tmp_path, "example", "demo", setup=Path("setup"))

    def clock() -> float:
        if fake.commands and fake.commands[-1] == ["setup"]:
            fake.sleep(plan.timeout)
        return fake.now

    assert chart.run(plan, fake, clock, fake.sleep) == 1
    assert "chart validation timed out" in capsys.readouterr().err
    assert all(cmd[0] != "helm" for cmd in fake.commands)
    assert fake.commands[-1][1] == "rm"
    assert not fake.config.parent.exists()


def test_fixture_waits_for_default_account(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    monkeypatch.setenv("ENGINE", "docker")
    monkeypatch.setenv("KUBECONFIG", "unused")
    monkeypatch.setenv("CHART_NAMESPACE", "demo")
    monkeypatch.setattr("subprocess.check_output", Mock(return_value=""))
    run = Mock()
    monkeypatch.setattr("subprocess.run", run)
    setup = Path(__file__).parents[1] / "fixtures" / "setup.py"
    runpy.run_path(str(setup), run_name="__main__")
    commands = [call.args[0] for call in run.call_args_list]
    assert commands[0] == ["kubectl", "create", "namespace", "demo"]
    assert commands[1] == [
        "kubectl",
        "-n",
        "demo",
        "wait",
        "--for=create",
        "serviceaccount/default",
        "--timeout=60s",
    ]
    assert run.call_args_list[1].kwargs["check"]


def test_helm_error_hides_server_message(tmp_path: Path) -> None:
    binary = tmp_path / "helm"
    binary.write_text(
        "#!/bin/sh\necho 'private: serviceaccount \"default\" not found' >&2\nexit 1\n",
        encoding="utf-8",
    )
    binary.chmod(0o700)
    plan = chart.Plan(tmp_path, "docker", tmp_path, "example", "demo")
    cluster = chart.Cluster(
        plan, "test", {"PATH": str(tmp_path)}, chart.execute, time.monotonic, time.sleep
    )
    with pytest.raises(chart.StageError, match=r"^Helm install failed: missing service account$"):
        cluster.call("Helm install", chart.helm(plan))
