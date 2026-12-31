# SPDX-License-Identifier: Apache-2.0
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import ExitStack, suppress
from pathlib import Path
from threading import current_thread, main_thread

from . import settings
from .settings import ImageRun

type Runner = Callable[[list[str], float], int]


def reference(engine: str, image: str) -> str:
    host, slash, _ = image.partition("/")
    if engine == "podman" and not (
        slash and ("." in host or ":" in host or host == "localhost" or host.lower() != host)
    ):
        return "localhost/" + image
    return image


def commands(config: ImageRun, engine: str, name: str) -> tuple[list[str], list[str], list[str]]:
    if config.compose:
        base = [engine, "compose", "--file", config.compose, "--project-name", name]
        return (
            [*base, "up", "--detach", "--no-build", "--pull", "never"],
            [*base, "logs", "--tail", "50"],
            [*base, "down", "--volumes", "--remove-orphans"],
        )
    start = [engine, "run", "--detach", "--pull=never", "--name", name]
    for binding in config.publish:
        start.extend(["--publish", binding])
    if config.user:
        start.extend(["--user", config.user])
    for key in config.env:
        start.extend(["--env", key])
    return (
        [*start, reference(engine, config.image or "")],
        [engine, "logs", "--tail", "50", name],
        [engine, "rm", "--force", "--volumes", name],
    )


def execute(
    root: Path,
    args: list[str],
    timeout: float,
    env: dict[str, str],
    logs: tuple[str, ...] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> int:
    if cancelled():
        raise KeyboardInterrupt
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as output:
        child = subprocess.Popen(
            args,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output if logs is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            while not cancelled():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    code = child.wait(timeout=min(remaining, 0.25))
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise KeyboardInterrupt
        finally:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        if logs is not None:
            output.seek(0)
            raw = output.read(16385)
            if len(raw) > 16384:
                print("image-run: logs exceed 16 KiB", file=sys.stderr)
                return code
            for key in logs:
                if env[key]:
                    raw = raw.replace(os.fsencode(env[key]), b"[redacted]")
            print(raw.decode(errors="replace"), file=sys.stderr)
        return code


def wait_ready(
    probe: Runner,
    path: str,
    timeout: int,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    deadline = clock() + timeout
    while (remaining := deadline - clock()) > 0:
        if probe([path], remaining) == 0:
            if clock() <= deadline:
                return
            break
        sleep(max(0, min(1, deadline - clock())))
    raise TimeoutError


def report(stage: str, error: BaseException | None = None) -> None:
    reason = "failed"
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        reason = "timed out"
    elif isinstance(error, KeyboardInterrupt):
        reason = "interrupted"
    print(f"image-run: {stage} {reason}", file=sys.stderr)


ERRORS = (OSError, subprocess.SubprocessError, KeyboardInterrupt, OverflowError)


def lifecycle(
    config: ImageRun,
    root: Path,
    engine: str,
    name: str,
    timeout: int,
    runner: Runner,
    probe: Runner,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    start, logs, cleanup = commands(config, engine, name)
    failed = True
    stage = "startup"
    try:
        if runner(start, timeout):
            report(stage)
        else:
            stage = "readiness"
            wait_ready(probe, str(root / config.ready), timeout, clock, sleep)
            stage = "verification"
            if config.verify and probe([str(root / config.verify)], timeout):
                report(stage)
            else:
                failed = False
    except ERRORS as error:
        report(stage, error)
    finally:
        if failed:
            try:
                if runner(logs, timeout):
                    report("logs")
            except ERRORS as error:
                report("logs", error)
        try:
            if runner(cleanup, timeout):
                report("cleanup")
                failed = True
        except ERRORS as error:
            report("cleanup", error)
            failed = True
    return int(failed)


def run(root: Path, engine: str, timeout: int) -> int:
    config = settings.current.get().image_run
    if config is None:
        raise ValueError("Add [image-run] to checks.toml")
    if timeout <= 0:
        raise ValueError("--timeout needs a positive integer")
    for path, executable in ((config.ready, True), (config.verify, True), (config.compose, False)):
        if path is None:
            continue
        file = (root / path).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            raise ValueError("Expected an image-run file inside the checkout")
        if executable and not os.access(file, os.X_OK):
            raise ValueError("Make the image-run probe executable")
    env = dict(os.environ)
    for key in config.env:
        if key not in env:
            raise ValueError(f"Set {key} before image-run")
    if not shutil.which(engine):
        raise ValueError(f"Install {engine} before image-run")
    name = "oc-checks-" + uuid.uuid4().hex
    probe_env = dict(env, IMAGE_RUN_ENGINE=engine, IMAGE_RUN_NAME=name)

    interrupted = False

    def interrupt(signum: int, frame: object) -> None:
        nonlocal interrupted
        interrupted = True

    _, logs, cleanup = commands(config, engine, name)

    def runner(args: list[str], limit: float) -> int:
        if args == logs:
            return execute(root, args, limit, env, config.env)
        if args == cleanup:
            return execute(root, args, limit, env)
        return execute(root, args, limit, env, cancelled=lambda: interrupted)

    def probe(args: list[str], limit: float) -> int:
        return execute(root, args, limit, probe_env, cancelled=lambda: interrupted)

    if config.compose:
        try:
            if runner([engine, "compose", "version"], timeout):
                raise ValueError(f"Install a Compose provider for {engine}")
        except ERRORS as error:
            report("Compose version check", error)
            return 2
    with ExitStack() as stack:
        if current_thread() is main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous = signal.signal(sig, interrupt)
                stack.callback(signal.signal, sig, previous)
        result = lifecycle(config, root, engine, name, timeout, runner, probe)
    return 1 if interrupted else result
