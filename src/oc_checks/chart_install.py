# SPDX-License-Identifier: Apache-2.0
import argparse
import contextlib
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

K3S_IMAGE = (
    "rancher/k3s:v1.37.4-k3s1@"
    "sha256:df13d70f3ae9f8b4fc60516ef6c78d6f7da7367e41016611ed9a7f2e9b804f9a"
)
LABEL = "oc-checks.chart-install"
type Runner = Callable[[list[str], Path, dict[str, str], float], str]


class StageError(Exception):
    pass


@dataclass(frozen=True)
class Plan:
    root: Path
    engine: str
    chart: Path
    release: str
    namespace: str
    timeout: int = 300
    values: tuple[Path, ...] = ()
    images: tuple[str, ...] = ()
    jobs: bool = False
    rollback: bool = False
    setup: Path | None = None
    verify: Path | None = None


def valid_image(ref: str) -> bool:
    name, separator, digest = ref.partition("@")
    if separator and not re.fullmatch(
        r"sha256:[a-f0-9]{64}|sha384:[a-f0-9]{96}|sha512:[a-f0-9]{128}", digest
    ):
        return False
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    registry = rf"{label}(?:\.{label})*(?::[0-9]+)?"
    component = r"[a-z0-9]+(?:(?:[._]|__|-++)[a-z0-9]+)*"
    tag = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
    return (
        re.fullmatch(rf"(?:{registry}/)?{component}(?:/{component})*(?::{tag})?", name) is not None
    )


def validate_chart_tree(
    root: Path, chart: Path, timeout: int, clock: Callable[[], float] = time.monotonic
) -> None:
    deadline = clock() + timeout

    def check_time() -> None:
        if clock() >= deadline:
            raise ValueError("chart validation timed out")

    active: set[Path] = set()
    validated: set[Path] = set()
    try:
        chart = chart.resolve(strict=True)
        if not chart.is_relative_to(root):
            raise ValueError("use a chart inside the repository")
        pending = [(chart, False)]
        while pending:
            check_time()
            directory, leaving = pending.pop()
            if leaving:
                active.remove(directory)
                validated.add(directory)
                continue
            if directory in validated:
                continue
            if directory in active:
                raise ValueError("use chart paths inside the repository without cycles")
            active.add(directory)
            pending.append((directory, True))
            with os.scandir(directory) as entries:
                for entry in entries:
                    check_time()
                    target = Path(entry.path)
                    if entry.is_symlink():
                        target = target.resolve(strict=True)
                        if not target.is_relative_to(root):
                            raise ValueError("use chart paths inside the repository without cycles")
                    if target.is_dir():
                        pending.append((target, False))
    except OSError:
        raise ValueError("check chart paths and permissions") from None


def parse(root: Path, args: argparse.Namespace) -> Plan:
    def local(value: str, *, executable: bool = False) -> Path:
        path = Path(value).resolve()
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or not os.access(path, os.X_OK if executable else os.R_OK)
        ):
            raise ValueError("use readable repository files and executable setup and verify paths")
        return path

    if not args.chart:
        raise ValueError("provide a chart directory")
    chart = Path(args.chart).resolve()
    if not chart.is_relative_to(root) or not (chart / "Chart.yaml").is_file():
        raise ValueError("expected a repository chart with Chart.yaml")
    local(str(chart / "Chart.yaml"))
    for name, limit in [(args.release, 53), (args.namespace, 63)]:
        if len(name) > limit or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", name):
            raise ValueError("use lowercase DNS labels for release and namespace")
    if not 0 < args.timeout <= 2147483647:
        raise ValueError("timeout must be positive seconds")
    validate_chart_tree(root, chart, args.timeout)
    if any(not valid_image(ref) for ref in args.image):
        raise ValueError("use local image references")
    plan = Plan(
        root,
        args.engine,
        chart,
        args.release,
        args.namespace,
        args.timeout,
        tuple(map(local, args.values)),
        tuple(args.image),
        args.wait_for_jobs,
        args.rollback_on_failure,
        local(args.setup, executable=True) if args.setup is not None else None,
        local(args.verify, executable=True) if args.verify is not None else None,
    )
    for tool in (plan.engine, "kubectl", "helm"):
        if not shutil.which(tool):
            raise ValueError(f"install {tool} before running chart-install")
    return plan


def start(engine: str, name: str) -> list[str]:
    return [
        engine,
        "run",
        "--detach",
        "--name",
        name,
        "--label",
        f"{LABEL}={name}",
        "--privileged",
        "--tmpfs",
        "/run",
        "--tmpfs",
        "/var/run",
        "--publish",
        "127.0.0.1::6443",
        K3S_IMAGE,
        "server",
        "--disable=traefik",
        "--disable=servicelb",
        "--disable=metrics-server",
        "--tls-san=127.0.0.1",
    ]


def save(engine: str, ref: str, path: Path, cpu: str) -> list[str]:
    cmd = [engine, "save", "--output", str(path)]
    if engine == "docker":
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(cpu, cpu)
        cmd += ["--platform", f"linux/{arch}"]
    elif "/" not in ref or not re.search(r"[.:]|^localhost$", ref.split("/")[0]):
        ref = "localhost/" + ref
    return [*cmd, ref]


def helm(plan: Plan) -> list[str]:
    args = [
        "helm",
        "install",
        plan.release,
        str(plan.chart),
        "--namespace",
        plan.namespace,
        "--create-namespace",
        "--wait",
        "--timeout",
        f"{plan.timeout}s",
    ]
    if plan.jobs:
        args.append("--wait-for-jobs")
    if plan.rollback:
        args.append("--rollback-on-failure")
    for path in plan.values:
        args += ["--values", str(path)]
    return args


class HelmError(StageError):
    pass


def execute(cmd: list[str], root: Path, env: dict[str, str], timeout: float) -> str:
    with (
        tempfile.TemporaryFile() as output,
        subprocess.Popen(
            cmd,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output if cmd[:2] == ["helm", "install"] else subprocess.DEVNULL,
            start_new_session=True,
        ) as child,
    ):
        try:
            status = child.wait(timeout)
        except subprocess.TimeoutExpired:
            raise TimeoutError from None
        finally:
            # A successful hook may still have a port forward in its process group.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
        output.seek(0)
        result = output.read(65536).decode("utf-8", "replace")
        if status:
            if cmd[:2] == ["helm", "install"]:
                for fragment, reason in (
                    ('serviceaccount "default" not found', "missing service account"),
                    ("already exists", "resource already exists"),
                    ("is invalid", "invalid resource"),
                    ("forbidden", "access forbidden"),
                    ("cluster unreachable", "cluster unreachable"),
                    ("conflict", "resource conflict"),
                    ("failed to pull image", "image pull failed"),
                    ("deadline exceeded", "deadline exceeded"),
                    ("failed to create", "resource creation failed"),
                ):
                    if fragment in result.lower():
                        raise HelmError(reason)
            raise StageError(f"exit {status}")
        return result


@dataclass
class Cluster:
    plan: Plan
    name: str
    env: dict[str, str]
    runner: Runner
    clock: Callable[[], float]
    sleep: Callable[[float], None]

    def call(self, stage: str, cmd: list[str], timeout: float | None = None) -> str:
        try:
            return self.runner(cmd, self.plan.root, self.env, timeout or self.plan.timeout)
        except TimeoutError:
            raise StageError(f"{stage} timed out") from None
        except HelmError as error:
            raise StageError(f"{stage} failed: {error}") from None
        except StageError, OSError:
            raise StageError(f"{stage} failed") from None

    def poll(self, stage: str, cmd: list[str], pattern: str) -> str:
        deadline = self.clock() + self.plan.timeout
        while (remaining := deadline - self.clock()) > 0:
            try:
                value = self.call(stage, cmd, min(10, remaining)).strip()
            except StageError:
                value = ""
            if re.search(pattern, value) and self.clock() <= deadline:
                return value
            self.sleep(max(0, min(1, deadline - self.clock())))
        raise StageError(f"{stage} timed out")

    def install(self, folder: Path) -> None:
        p = self.plan
        engine = p.engine
        self.call("k3s startup", start(engine, self.name))
        endpoint = self.poll(
            "API port", [engine, "port", self.name, "6443/tcp"], r"^127\.0\.0\.1:[1-9][0-9]{0,4}$"
        )
        if int(endpoint.split(":")[1]) > 65535:
            raise StageError("invalid API port")
        raw = self.poll(
            "kubeconfig",
            [engine, "exec", self.name, "cat", "/etc/rancher/k3s/k3s.yaml"],
            r"server: https://127\.0\.0\.1:6443",
        )
        origin = "https://127.0.0.1:6443"
        if re.findall(r"(?m)^\s*server:\s*(.*)$", raw) != [origin]:
            raise StageError("unexpected API endpoint")
        config = Path(self.env["KUBECONFIG"])
        config.touch(mode=0o600)
        config.write_text(raw.replace(origin, "https://" + endpoint) + "\n", encoding="utf-8")
        self.poll("API readiness", ["kubectl", "get", "--raw=/readyz"], "^ok$")
        self.poll(
            "node readiness",
            [
                "kubectl",
                "get",
                "nodes",
                "-o=jsonpath={.items[*].status.conditions[?(@.type=='Ready')].status}",
            ],
            "^True$",
        )
        for index, ref in enumerate(p.images):
            path = folder / f"{index}.tar"
            remote = f"/tmp/{index}.tar"  # noqa: S108 - inside the private container.
            self.call("image save", save(engine, ref, path, platform.machine()))
            self.call("image copy", [engine, "cp", str(path), f"{self.name}:{remote}"])
            self.call(
                "image import",
                [
                    engine,
                    "exec",
                    self.name,
                    "ctr",
                    "--namespace",
                    "k8s.io",
                    "images",
                    "import",
                    remote,
                ],
            )
            path.unlink(missing_ok=True)
        if p.setup:
            self.call("setup", [str(p.setup)])
            try:
                validate_chart_tree(p.root, p.chart, p.timeout, self.clock)
            except ValueError as error:
                raise StageError(str(error)) from error
        self.call("Helm install", helm(p))
        if p.verify:
            self.call("verify", [str(p.verify)])

    def diagnostics(self) -> None:
        if not Path(self.env["KUBECONFIG"]).is_file():
            return
        base = ["kubectl", "-n", self.plan.namespace]
        for kind, cmd in [
            ("pods", ["get", "pods", "-o=jsonpath={.items[*].status.phase}"]),
            ("events", ["get", "events", "-o=jsonpath={.items[*].reason}"]),
            ("jobs", ["logs", "-l", "job-name", "--tail=20", "--limit-bytes=4096"]),
            ("workloads", ["logs", "-l", "!job-name", "--tail=20", "--limit-bytes=4096"]),
        ]:
            with contextlib.suppress(StageError):
                output = self.call(kind, base + cmd, min(5, self.plan.timeout))
                # Events and application logs can contain credentials. Emit only known tokens.
                tokens = re.findall(
                    r"(?i)\b(?:pending|running|failed|succeeded|backoff|"
                    r"failedscheduling|unhealthy|error|timeout|fatal|warning)\b",
                    output,
                )
                print(kind, ", ".join(tokens[:20]) or "no known status", file=sys.stderr)

    def cleanup(self) -> None:
        engine = self.plan.engine
        ids = self.call(
            "container lookup",
            [engine, "ps", "-aq", "--no-trunc", "--filter", f"label={LABEL}={self.name}"],
        ).split()
        if not ids:
            return
        if len(ids) != 1 or not re.fullmatch("[a-f0-9]{64}", ids[0]):
            raise StageError("cannot confirm container ownership")
        self.call("container cleanup", [engine, "rm", "-fv", ids[0]])


@dataclass
class Interrupts:
    cleaning: bool = False
    pending: bool = False

    def handle(self, signum: int, frame: FrameType | None) -> None:
        if not self.cleaning:
            raise KeyboardInterrupt
        self.pending = True


def command(plan: Plan) -> int:
    interrupts = Interrupts()
    previous = {
        sig: signal.signal(sig, interrupts.handle) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        status = run(plan, interrupts=interrupts)
    except OSError, KeyboardInterrupt:
        print("Chart check interrupted or temporary directory unavailable.", file=sys.stderr)
        return 1
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if interrupts.pending:
        print("Chart check interrupted during cleanup.", file=sys.stderr)
        return 1
    return status


def run(
    plan: Plan,
    runner: Runner = execute,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    interrupts: Interrupts | None = None,
) -> int:
    failed = False
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HELM_KUBE", "KUBERNETES_"))}
    with tempfile.TemporaryDirectory() as tmp:
        if os.pathsep in tmp:
            print("Choose a TMPDIR without the path list separator.", file=sys.stderr)
            return 2
        env.pop("HELM_DRIVER_SQL_CONNECTION_STRING", None)
        env.update(
            KUBERC="off",
            HELM_DRIVER="secret",
            KUBECONFIG=str(Path(tmp) / "config"),
            CHART_RELEASE=plan.release,
            CHART_NAMESPACE=plan.namespace,
        )
        cluster = Cluster(plan, "oc-" + uuid.uuid4().hex, env, runner, clock, sleep)
        try:
            cluster.install(Path(tmp))
        except (StageError, OSError, KeyboardInterrupt) as error:
            failed = True
            print(
                error if isinstance(error, StageError) else "chart check interrupted or I/O failed",
                file=sys.stderr,
            )
            cluster.diagnostics()
        finally:
            if interrupts is not None:
                interrupts.cleaning = True
            try:
                cluster.cleanup()
            except StageError as error:
                print(f"Cleanup failed for {cluster.name}: {error}", file=sys.stderr)
                failed = True
    return int(failed)
