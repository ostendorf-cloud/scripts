#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import json
import os
import secrets
import subprocess
from pathlib import Path


def main() -> None:
    engine = os.environ["ENGINE"]
    config = Path(os.environ["KUBECONFIG"])
    ids = subprocess.check_output(
        [engine, "ps", "-q", "--filter", "label=oc-checks.chart-install"], text=True
    ).split()
    for identifier in ids:
        endpoint = subprocess.check_output(
            [engine, "port", identifier, "6443/tcp"], text=True
        ).strip()
        if f"server: https://{endpoint}\n" in config.read_text(encoding="utf-8"):
            info = json.loads(subprocess.check_output([engine, "inspect", identifier]))[0]
            record = {
                "config": str(config),
                "id": info["Id"],
                "volumes": [m["Name"] for m in info["Mounts"] if m["Type"] == "volume"],
            }
            Path(os.environ["FIXTURE_RECORD"]).write_text(json.dumps(record), encoding="utf-8")
            break
    namespace = os.environ["CHART_NAMESPACE"]
    subprocess.run(["kubectl", "create", "namespace", namespace], check=True)
    subprocess.run(
        [
            "kubectl",
            "-n",
            namespace,
            "wait",
            "--for=create",
            "serviceaccount/default",
            "--timeout=60s",
        ],
        check=True,
        timeout=65,
    )
    subprocess.run(
        [
            "kubectl",
            "-n",
            namespace,
            "create",
            "configmap",
            "sample",
            "--from-literal=SAMPLE=" + secrets.token_hex(16),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
