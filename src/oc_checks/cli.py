# SPDX-License-Identifier: Apache-2.0
import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path

from . import (
    check_commit_signatures,
    check_commits,
    check_license_headers,
    check_license_spdx,
    check_lighthouse,
    check_spelling,
    check_wording,
    commit_msg,
    settings,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc-checks")
    parser.add_argument("--version", action="version", version=version("oc-checks"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("commit-msg").add_argument("file")
    for rule in check_commits.RULES:
        command = commands.add_parser("commit-" + rule)
        command.add_argument("--base")
        command.add_argument("--head", default="HEAD")
    commands.add_parser("commit-signatures")
    commands.add_parser("license-headers", allow_abbrev=False).add_argument(
        "--fix", action="store_true"
    )
    lighthouse = commands.add_parser("lighthouse", allow_abbrev=False)
    lighthouse.add_argument("--origin", metavar="NAME=URL", action="append", default=[])
    lighthouse.add_argument("--storage-state", metavar="NAME=FILE", action="append", default=[])
    checks = {
        "license-spdx": check_license_spdx.main,
        "spelling": check_spelling.main,
        "wording": check_wording.main,
    }
    for name in checks:
        commands.add_parser(name)
    args = parser.parse_args(argv)
    try:
        root = Path(
            check_commits.git(Path.cwd(), "rev-parse", "--show-toplevel").removesuffix("\n")
        )
        with settings.current.set(settings.read(root)):
            if args.command == "lighthouse":
                return check_lighthouse.run(root, args.origin, args.storage_state)
            if args.command == "commit-msg":
                return commit_msg.main(["commit-msg", args.file])
            if args.command == "commit-signatures":
                return check_commit_signatures.run(os.environ)
            if args.command == "license-headers":
                return check_license_headers.main(["--fix"] if args.fix else [], root)
            if args.command in checks:
                return checks[args.command]([], root)
            problems = check_commits.check_range(
                root,
                args.base,
                args.head,
                check_commits.RULES[args.command.removeprefix("commit-")],
            )
            for problem in problems:
                print(problem, file=sys.stderr)
            return int(bool(problems))
    except subprocess.CalledProcessError:
        print(
            "Cannot read Git history. Run in a checkout with the requested refs.", file=sys.stderr
        )
    except (OSError, ValueError) as error:
        print(f"oc-checks: {error}", file=sys.stderr)
    return 2
