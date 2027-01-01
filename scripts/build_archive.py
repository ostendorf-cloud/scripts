# SPDX-License-Identifier: Apache-2.0
"""Build a portable command from the wheel tested in this run."""

import hashlib
import os
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipapp
import zipfile
from pathlib import Path


def archive(wheel: Path, output: Path) -> Path:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "source"
        with zipfile.ZipFile(wheel) as package:
            package.extractall(source)  # noqa: S202 - wheel built locally above.
        command = root / "oc-checks"
        # zipapp's generated launcher discards the return code.
        (source / "__main__.py").write_text(
            "from oc_checks.cli import main\nraise SystemExit(main())\n", encoding="utf-8"
        )
        zipapp.create_archive(source, command, interpreter="/usr/bin/env python3")
        output.mkdir(exist_ok=True)
        asset = output / "oc-checks.tar.gz"
        with tarfile.open(asset, "w:gz") as bundle:
            bundle.add(command, arcname=command.name)
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        (output / "SHA256SUMS").write_text(f"{digest}  {asset.name}\n", encoding="utf-8")
        return asset


def check_selectors(root: Path, wheel: Path, command: Path) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_") and key != "GITHUB_OUTPUT"
    }
    checkout = root / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=checkout, env=env, check=True)
    (checkout / ".github").mkdir()
    (checkout / ".github/affected-checks.json").write_text(
        '{"docs":["docs/**"],"code":["src/**"]}', encoding="utf-8"
    )
    for tool in (["uvx", "--from", str(wheel), "oc-checks"], [str(command)]):
        result = subprocess.run(
            [*tool, "affected-checks"], cwd=checkout, env=env, check=True, stdout=subprocess.PIPE
        )
        if result.stdout != b'["code", "docs"]\n':
            sys.exit(f"{tool[0]} returned unexpected affected checks: {result.stdout!r}")


def check_help(command: list[str]) -> None:
    subprocess.run([*command, "image-run", "--help"], check=True, timeout=60)


def main() -> int:
    version = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        subprocess.run(["uv", "build", "--out-dir", directory], check=True)
        (wheel,) = root.glob("*.whl")
        check_help(["uvx", "--from", str(wheel), "oc-checks"])
        subprocess.run(["uvx", "--from", str(wheel), "oc-checks", "--version"], check=True)
        subprocess.run(["uvx", "--from", str(wheel), "oc-checks", "license-spdx"], check=True)
        asset = archive(wheel, Path("dist"))
        with tarfile.open(asset) as bundle:
            bundle.extractall(root, filter="data")
        command = root / "oc-checks"
        check_selectors(root, wheel, command)
        check_help([str(command)])
        for launcher in (["uvx", "--from", str(wheel), "oc-checks"], [str(command)]):
            for name in ("chart-install", "install-helm-plugin"):
                subprocess.run([*launcher, name, "--help"], check=True, capture_output=True)
        result = subprocess.run([command, "--version"], capture_output=True, text=True, check=True)
        if (
            result.stdout.strip() != version
            or subprocess.run([command], capture_output=True).returncode != 2
        ):
            sys.exit("archive version or exit code differs from the wheel")
    return 0


if __name__ == "__main__":
    sys.exit(main())
