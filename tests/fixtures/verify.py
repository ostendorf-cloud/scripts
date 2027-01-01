#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
from pathlib import Path


def output(*args: str) -> str:
    return subprocess.check_output(args, text=True).strip()


def main() -> None:
    release = os.environ["CHART_RELEASE"]
    namespace = os.environ["CHART_NAMESPACE"]
    kubectl = ["kubectl", "-n", namespace]
    helm = ["helm", "-n", namespace]
    negative = os.environ["FIXTURE_NEGATIVE"] == "yes"
    for upgrade in (False, True):
        if upgrade:
            flags = ["--set", "testEnabled=false"] if negative else []
            output(*helm, "upgrade", release, "tests/fixtures/chart", "--wait", *flags)
        expected = output(*kubectl, "get", "configmap", "sample", "-o=jsonpath={.data.SAMPLE}")
        if (
            not expected
            or output(*kubectl, "exec", release, "--", "printenv", "SAMPLE") != expected
        ):
            raise SystemExit("probe failed")
        pod = release + "-test"
        output(*kubectl, "delete", "pod", pod, "--ignore-not-found", "--wait=true")
        output(*helm, "test", release)
        phase = output(
            *kubectl, "get", "pod", pod, "--ignore-not-found", "-o=jsonpath={.status.phase}"
        )
        if phase != "Succeeded":
            if negative and upgrade and not phase:
                Path(os.environ["FIXTURE_MARKER"]).touch()
            raise SystemExit("missing successful test pod")


if __name__ == "__main__":
    main()
