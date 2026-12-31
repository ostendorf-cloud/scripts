# SPDX-License-Identifier: Apache-2.0
import json
import os
import re
import select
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
from typing import BinaryIO

from . import settings
from .settings import ImageRun

type Runner = Callable[[list[str], float], int]


def reference(engine: str, image: str) -> str:
    if engine == "podman" and not settings.has_registry(image):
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
    logs: bool = False,
    canceled: Callable[[], bool] = lambda: False,
    capture: bytearray | None = None,
    model: BinaryIO | None = None,
) -> int:
    if canceled():
        raise KeyboardInterrupt
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        args,
        cwd=root,
        env=env,
        stdin=model if model is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE if logs or capture is not None else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as child:
        try:
            raw = bytearray() if capture is None else capture
            if child.stdout is not None:
                while True:
                    if canceled():
                        raise KeyboardInterrupt
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    if not select.select([child.stdout], [], [], min(remaining, 0.25))[0]:
                        continue
                    chunk = os.read(child.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    raw.extend(chunk)
                    if capture is not None:
                        if len(raw) > 4 * 1024 * 1024:
                            raise ValueError
                    elif len(raw) > 16384:
                        print("image-run: logs exceed 16 KiB", file=sys.stderr)
                        return 1
            while not canceled():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    status = child.wait(timeout=min(remaining, 0.25))
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise KeyboardInterrupt
            if status == 0 and logs:
                print(raw.decode(errors="replace"), file=sys.stderr)
            return status
        finally:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)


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


ERRORS = (OSError, subprocess.SubprocessError, KeyboardInterrupt, OverflowError, ValueError)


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


def validate_volumes(data: bytearray, name: str) -> None:
    model = json.loads(data)
    if not isinstance(model, dict) or not isinstance(model.get("volumes", {}), dict):
        raise ValueError
    for key, volume in model.get("volumes", {}).items():
        if not isinstance(volume, dict):
            raise ValueError
        if volume.get("external") is True:
            continue
        if "$" in key or volume.get("name") != f"{name}_{key}":
            raise ValueError


def supports_publish(version: bytearray) -> bool:
    match = re.fullmatch(rb"([0-9]+)\.[0-9]+\.[0-9]+(?:\+[\w.-]+)?", version.strip())
    return match is not None and int(match[1]) >= 28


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
    if config.compose:
        env.pop("COMPOSE_PROJECT_NAME", None)

    interrupted = False

    def interrupt(signum: int, frame: object) -> None:
        nonlocal interrupted
        interrupted = True

    _, logs, cleanup = commands(config, engine, name)

    snapshot: BinaryIO | None = None

    def runner(args: list[str], limit: float) -> int:
        command = args
        if snapshot is not None and config.compose:
            snapshot.seek(0)
            directory = (root / config.compose).parent
            command = [
                engine,
                "compose",
                "--project-directory",
                str(directory),
                "--file",
                "-",
                *args[4:],
            ]
        if args == logs:
            return execute(root, command, limit, env, logs=not config.env, model=snapshot)
        if args == cleanup:
            return execute(root, command, limit, env, model=snapshot)
        return execute(root, command, limit, env, canceled=lambda: interrupted, model=snapshot)

    def probe(args: list[str], limit: float) -> int:
        return execute(root, args, limit, probe_env, canceled=lambda: interrupted)

    with ExitStack() as stack:
        if current_thread() is main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous = signal.signal(sig, interrupt)
                stack.callback(signal.signal, sig, previous)
        if config.compose:
            try:
                missing = runner([engine, "compose", "version"], timeout)
            except ERRORS as error:
                report("Compose version check", error)
                return 2
            if missing:
                raise ValueError(f"Install a Compose provider for {engine}")
        if config.compose or (engine == "docker" and config.publish):
            output = bytearray()
            if config.compose:
                check = [
                    engine,
                    "compose",
                    "--file",
                    config.compose,
                    "--project-name",
                    name,
                    "config",
                    "--format",
                    "json",
                ]
                requirement = "Compose config with project-scoped volumes"
            else:
                check = [engine, "version", "--format", "{{.Server.Version}}"]
                requirement = "Docker Engine 28.0.0 or later for publish"
            try:
                if execute(root, check, timeout, env, canceled=lambda: interrupted, capture=output):
                    raise ValueError
                if config.compose:
                    validate_volumes(output, name)
                    snapshot = stack.enter_context(tempfile.TemporaryFile())
                    snapshot.write(output)
                elif not supports_publish(output):
                    raise ValueError
            except (*ERRORS, RecursionError):
                print(f"image-run: expected {requirement}", file=sys.stderr)
                return 2
        result = lifecycle(config, root, engine, name, timeout, runner, probe)
    return 1 if interrupted else result
