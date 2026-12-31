# SPDX-License-Identifier: Apache-2.0
import hashlib
import http.client
import io
import os
import platform
import re
import shutil
import ssl
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

NAME = "unittest"
VERSION = "1.3.0"
URL = (
    "https://github.com/helm-unittest/helm-unittest/releases/download/"
    "v{version}/helm-unittest-{target}-{version}.tgz"
)
DIGESTS = {
    "linux-amd64": "086174ce86e866266a70d1144764a8eac7dc04b9825141df09df0900773b040a",
    "linux-arm64": "166bb056a03bd3d06bd7621157c01a3d386b17461a0a0f776311fe2670346e52",
    "macos-amd64": "e2d5c73ee7d09b26676ea4470777ee2aeaa59d12600551a20fef14a1a5d8de08",
    "macos-arm64": "8935d30523bcfe29775ea0a42aa2a3947cc409a5a9037a92b2aaaa2430bfd5c4",
}
LIMIT = 64 * 1024**2


class InstallationError(Exception):
    pass


def target(system: str, machine: str) -> str:
    os_name = {"Linux": "linux", "Darwin": "macos"}.get(system)
    cpu = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(
        machine.lower()
    )
    key = f"{os_name}-{cpu}"
    if key not in DIGESTS:
        raise ValueError("helm-unittest requires Linux or macOS on amd64 or arm64")
    return key


def within(path: Path, directory: Path) -> bool:
    if path.is_relative_to(directory):
        return True
    try:
        identity = directory.stat()
    except FileNotFoundError:
        return False
    for ancestor in (path, *path.parents):
        try:
            if os.path.samestat(identity, ancestor.stat()):
                return True
        except FileNotFoundError:
            continue
    return False


def destination(root: Path) -> Path:
    raw = os.environ.get("HELM_PLUGINS", "")
    path = Path(raw).absolute()
    work = path.relative_to(root) if path.is_relative_to(root) else Path()
    defaults = [Path.home() / ".local/share/helm", Path.home() / "Library/helm"]
    if data := os.environ.get("XDG_DATA_HOME"):
        defaults.append(Path(data) / "helm")
    if home := os.environ.get("HELM_DATA_HOME"):
        defaults.append(Path(home))
    plugin_dirs = ((base / "plugins").resolve() for base in defaults)
    if (
        not raw
        or len(work.parts) < 2
        or work.parts[0] not in {".tmp", ".task"}
        or ".." in work.parts
        or path.resolve() != path
        or any(within(path, default) or within(default, path / NAME) for default in plugin_dirs)
        or (path.exists() and not path.is_dir())
    ):
        raise ValueError("set HELM_PLUGINS to a dedicated directory under .tmp or .task")
    return path


def fetch(url: str) -> bytes:
    deadline = time.monotonic() + 60
    data = bytearray()
    with urllib.request.urlopen(url, timeout=15) as response:  # noqa: S310 - fixed HTTPS release URL
        while chunk := response.read1(65536):
            if time.monotonic() > deadline:
                raise TimeoutError
            data.extend(chunk)
            if len(data) > LIMIT:
                raise InstallationError("download exceeds 64 MiB")
    return bytes(data)


def download(key: str, get: Callable[[str], bytes], sleep: Callable[[float], None]) -> bytes:
    for delay in (1, 2, 0):
        try:
            data = get(URL.format(version=VERSION, target=key))
        except urllib.error.HTTPError as error:
            error.close()
            if error.code not in {408, 429, 500, 502, 503, 504}:
                raise InstallationError(f"download returned HTTP {error.code}") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, ssl.SSLError):
                raise InstallationError(
                    "check the TLS certificate for the release download"
                ) from None
            if not isinstance(error.reason, OSError):
                raise InstallationError("cannot open the release URL") from None
        except ConnectionError, TimeoutError, http.client.IncompleteRead:
            pass
        else:
            if hashlib.sha256(data).hexdigest() != DIGESTS[key]:
                raise InstallationError("SHA-256 mismatch for helm-unittest")
            return data
        if delay:
            sleep(delay)
    raise InstallationError("download failed after three attempts")


def complete(folder: Path, key: str) -> bool:
    manifest = folder / "plugin.yaml"
    binary = folder / f"untt-{key}"
    if any(p.is_symlink() for p in (folder, manifest, binary)) or not (
        manifest.is_file()
        and binary.is_file()
        and binary.stat().st_size
        and os.access(binary, os.X_OK)
    ):
        return False
    text = manifest.read_bytes().decode("utf-8", "replace")
    return all(
        re.findall(rf"^{field}:(.*)$", text, re.M) == [f' "{value}"']
        for field, value in (("name", NAME), ("version", VERSION))
    )


def unpack(data: bytes, folder: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
                raise InstallationError("unsafe helm-unittest archive member")
        archive.extractall(folder, members=members, filter="data")


def install(
    directory: Path,
    key: str,
    get: Callable[[str], bytes] = fetch,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    import fcntl

    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        plugin = directory / NAME
        if plugin.is_symlink() or (plugin.exists() and not plugin.is_dir()):
            raise ValueError("expected a regular unittest plugin directory")
        if complete(plugin, key):
            return
        data = download(key, get, sleep)
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            stage = Path(tmp) / "new"
            previous = Path(tmp).with_suffix(".previous")
            unpack(data, stage)
            if not complete(stage, key):
                raise InstallationError("incomplete helm-unittest archive")
            if previous.exists():
                raise InstallationError("backup destination already exists")
            if plugin.exists():
                plugin.rename(previous)
            try:
                stage.rename(plugin)
            except BaseException:
                if previous.exists():
                    previous.rename(plugin)
                raise
            if previous.exists():
                shutil.rmtree(previous)
    finally:
        os.close(fd)


def run(root: Path) -> int:
    key = target(platform.system(), platform.machine())
    directory = destination(root)
    try:
        install(directory, key)
    except InstallationError as error:
        print(f"helm-unittest: {error}", file=sys.stderr)
    except OSError, tarfile.TarError, http.client.HTTPException:
        print("Cannot install helm-unittest. Check network and directory access.", file=sys.stderr)
    else:
        return 0
    return 1
