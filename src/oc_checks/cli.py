# SPDX-License-Identifier: Apache-2.0
import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path
from typing import Never

from . import (
    affected_checks,
    chart_install,
    check_commit_signatures,
    check_commits,
    check_license_headers,
    check_license_spdx,
    check_lighthouse,
    check_spelling,
    check_wording,
    commit_msg,
    image_run,
    install_helm_plugin,
    settings,
)


def select_checks(root: Path, args: argparse.Namespace) -> int:
    try:
        checks = affected_checks.load_map(root)
        changed = None
        if affected_checks.is_release_pull_request(
            args.event, args.head_ref, args.head_repository, args.repository
        ):
            print("affected checks: every check runs: the release pull request", file=sys.stderr)
        elif args.event == "pull_request" and args.base:
            changed = affected_checks.changed_files(root, args.base, args.head)
        text = json.dumps(affected_checks.affected(checks, changed))
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as handle:
                handle.write(f"checks={text}\n")
        print(text, flush=True)
    except (affected_checks.MapError, OSError) as error:
        print(f"affected checks: {error}", file=sys.stderr)
        return 1
    return 0


class ChartParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        super().error("Invalid chart or plugin arguments. See the command's --help.")


def main(argv: Sequence[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    chart_command = bool(args_in and args_in[0] in {"chart-install", "install-helm-plugin"})
    parser_type = ChartParser if chart_command else argparse.ArgumentParser
    parser = parser_type(prog="oc-checks")
    parser.add_argument("--version", action="version", version=version("oc-checks"))
    commands = parser.add_subparsers(dest="command", required=True)
    selector = commands.add_parser("affected-checks", allow_abbrev=False)
    selector.add_argument("--base", default="")
    selector.add_argument("--head", default="HEAD")
    selector.add_argument("--event", default="pull_request")
    selector.add_argument("--repository", default="")
    selector.add_argument("--head-ref", default="")
    selector.add_argument("--head-repository", default="")
    commands.add_parser("commit-msg").add_argument("file")
    for rule in check_commits.RULES:
        command = commands.add_parser("commit-" + rule)
        command.add_argument("--base")
        command.add_argument("--head", default="HEAD")
    commands.add_parser("commit-signatures")
    commands.add_parser("license-headers", allow_abbrev=False).add_argument(
        "--fix", action="store_true"
    )
    image = commands.add_parser("image-run", allow_abbrev=False)
    image.add_argument("--engine", choices=("docker", "podman"), required=True)
    image.add_argument("--timeout", type=int, default=300, metavar="SECONDS")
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
    commands.add_parser(
        "install-helm-plugin",
        help="Install pinned helm-unittest in HELM_PLUGINS",
        description="Set HELM_PLUGINS to a directory under .tmp or .task in this checkout.",
    )
    chart = commands.add_parser(
        "chart-install",
        allow_abbrev=False,
        help="Install a chart in a disposable privileged k3s container",
    )
    chart.add_argument("--engine", choices=("docker", "podman"), required=True)
    for name in ("chart", "release", "namespace"):
        chart.add_argument("--" + name, required=True)
    for name in ("values", "image"):
        chart.add_argument("--" + name, action="append", default=[])
    for name in ("setup", "verify"):
        chart.add_argument("--" + name, help="trusted repository executable")
    chart.add_argument("--timeout", type=int, default=300, help="seconds per stage (default 300)")
    chart.add_argument("--wait-for-jobs", action="store_true")
    chart.add_argument("--rollback-on-failure", action="store_true")
    args = parser.parse_args(argv)
    try:
        root = Path(
            check_commits.git(Path.cwd(), "rev-parse", "--show-toplevel").removesuffix("\n")
        )
        if args.command == "affected-checks":
            return select_checks(root, args)
        with settings.current.set(settings.read(root)):
            if args.command == "image-run":
                return image_run.run(root, args.engine, args.timeout)
            if args.command == "lighthouse":
                return check_lighthouse.run(root, args.origin, args.storage_state)
            if args.command == "chart-install":
                return chart_install.command(chart_install.parse(root, args))
            if args.command == "install-helm-plugin":
                return install_helm_plugin.run(root)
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
