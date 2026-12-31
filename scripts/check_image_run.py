# SPDX-License-Identifier: Apache-2.0
"""Exercise the installed command against disposable Docker resources."""

import argparse
import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path

BASE = "redis:7.4-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"

READY = """#!/usr/bin/env python3
import os
import subprocess
from pathlib import Path

name = os.environ["IMAGE_RUN_NAME"]
Path("name").write_text(name, encoding="utf-8")
def docker(*args):
    return subprocess.check_output([os.environ["IMAGE_RUN_ENGINE"], *args],
                                   text=True, timeout=5).strip()

container = name
if Path("stack.yaml").exists():
    container = docker("compose", "-f", "stack.yaml", "-p", name, "ps", "-q", "cache")
volume = docker("inspect", "--format", '{{(index .Mounts 0).Name}}', container)
if not volume or docker("exec", container, "redis-cli", "ping") != "PONG":
    raise SystemExit(1)
Path("volume").write_text(volume, encoding="utf-8")
"""

VERIFY = """#!/usr/bin/env python3
import os
from pathlib import Path

if (Path("volume").is_file() and os.environ["IMAGE_RUN_ENGINE"] == "docker"
        and Path("name").read_text(encoding="utf-8") == os.environ["IMAGE_RUN_NAME"]):
    Path("verified").touch(exist_ok=False)
    raise SystemExit(int(Path("fail").exists()))
raise SystemExit(2)
"""


def environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def docker(*args: str) -> list[str]:
    return subprocess.run(
        ["docker", *args],
        env=environment(),
        capture_output=True,
        text=True,
        check=True,
        timeout=90,
    ).stdout.splitlines()


def prepare(root: Path, tag: str, compose: bool, fail: bool) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, env=environment(), check=True, timeout=10)
    setting = f'image = "{tag}"'
    if compose:
        setting = 'compose = "stack.yaml"'
        (root / "stack.yaml").write_text(
            f"services:\n  cache:\n    image: {tag}\n    volumes: [store:/data]\n"
            f"volumes:\n  store:\n    labels:\n      oc.fixture: {tag}\n"
            f"networks:\n  default:\n    labels:\n      oc.fixture: {tag}\n",
            encoding="utf-8",
        )
    (root / "checks.toml").write_text(
        f'[image-run]\n{setting}\nready = "ready"\nverify = "verify"\n', encoding="utf-8"
    )
    for name, script in (("ready", READY), ("verify", VERIFY)):
        path = root / name
        path.write_text(script, encoding="utf-8")
        path.chmod(0o700)
    if fail:
        (root / "fail").touch()


def inspect_resources(root: Path, tag: str) -> dict[str, list[str]]:
    # Other tags can point to the same image ID. Match the exact fixture tag.
    containers = docker("ps", "-aq", "--filter", f"ancestor={tag}")
    found = {
        "container": [
            cid
            for cid in containers
            if docker("inspect", "--format", "{{.Config.Image}}", cid) == [tag]
        ]
    }
    if (root / "stack.yaml").exists():
        label = "label=oc.fixture=" + tag
        for kind in ("network", "volume"):
            found[kind] = docker(kind, "ls", "-q", "--filter", label)
    elif (root / "volume").exists():
        volume = (root / "volume").read_text(encoding="utf-8")
        if volume in docker("volume", "ls", "-q"):
            found["volume"] = [volume]
    return {kind: ids for kind, ids in found.items() if ids}


def case(root: Path, tag: str, compose: bool, fail: bool) -> None:
    prepare(root, tag, compose, fail)
    try:
        result = subprocess.run(
            ["oc-checks", "image-run", "--engine", "docker", "--timeout", "30"],
            cwd=root,
            env=environment(),
            capture_output=True,
            text=True,
            timeout=165,
            check=False,
        )
    finally:
        leftovers = inspect_resources(root, tag)
        for kind, ids in leftovers.items():
            if kind == "volume" and "container" in leftovers and not compose:
                continue
            options = ["--force", "--volumes"] if kind == "container" else []
            docker(kind, "rm", *options, *ids)
    if leftovers:
        raise RuntimeError(f"image-run left resources: {', '.join(leftovers)}")
    if (
        result.returncode != int(fail)
        or not (root / "verified").is_file()
        or (fail and "image-run: verification failed" not in result.stderr)
        or "image-run: cleanup" in result.stderr
    ):
        raise RuntimeError(f"Unexpected image-run result {result.returncode}: {result.stderr}")
    print(f"{'Compose' if compose else 'Direct'} exit {result.returncode}, no resources left")


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    tag = "oc-checks-fixture:" + uuid.uuid4().hex
    try:
        docker("pull", BASE)
        docker("tag", BASE, tag)
        try:
            for compose in (False, True):
                for fail in (False, True):
                    with tempfile.TemporaryDirectory() as directory:
                        case(Path(directory), tag, compose, fail)
        finally:
            docker("image", "rm", tag)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"image-run fixture: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
