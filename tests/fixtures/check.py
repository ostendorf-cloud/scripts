# SPDX-License-Identifier: Apache-2.0
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def check_cleanup(engine: str, record: Path) -> None:
    resources = json.loads(record.read_text(encoding="utf-8"))
    if Path(resources["config"]).exists():
        raise SystemExit("Private kubeconfig remains")
    for command, ids in [
        (["ps", "-aq", "--no-trunc"], [resources["id"]]),
        (["volume", "ls", "-q"], resources["volumes"]),
    ]:
        remaining = subprocess.check_output([engine, *command], text=True, timeout=30).split()
        if set(ids).intersection(remaining):
            raise SystemExit("The fixture left a container or volume behind")


def main() -> None:
    engine = os.environ["ENGINE"]
    if engine not in {"docker", "podman"} or not shutil.which(engine):
        raise SystemExit("Set ENGINE to an installed docker or podman")
    args = [
        "uv",
        "run",
        "--locked",
        "oc-checks",
        "chart-install",
        "--engine",
        engine,
        "--chart",
        "tests/fixtures/chart",
        "--release",
        "fixture",
        "--namespace",
        "demo",
        "--setup",
        "tests/fixtures/setup.py",
        "--verify",
        "tests/fixtures/verify.py",
        "--wait-for-jobs",
        "--rollback-on-failure",
    ]
    with tempfile.TemporaryDirectory() as work:
        marker = Path(work) / "missing"
        for negative in ("no", "yes"):
            record = Path(work) / negative
            env = dict(
                os.environ,
                FIXTURE_RECORD=str(record),
                FIXTURE_NEGATIVE=negative,
                FIXTURE_MARKER=str(marker),
            )
            result = subprocess.run(args, env=env, check=False)
            if record.exists():
                check_cleanup(engine, record)
            else:
                raise SystemExit("The fixture failed before recording its resources")
            if negative == "yes":
                if result.returncode != 1 or not marker.exists():
                    raise SystemExit("Expected the missing hook to fail verification")
            else:
                result.check_returncode()


if __name__ == "__main__":
    main()
