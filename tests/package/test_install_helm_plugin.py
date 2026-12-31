# SPDX-License-Identifier: Apache-2.0
import hashlib
import io
import tarfile
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from oc_checks import install_helm_plugin as plugin
from oc_checks.cli import main

KEY = "linux-amd64"


@pytest.mark.parametrize(("system", "name"), [("Linux", "linux"), ("Darwin", "macos")])
@pytest.mark.parametrize(
    ("cpu", "arch"),
    [("amd64", "amd64"), ("x86_64", "amd64"), ("arm64", "arm64"), ("aarch64", "arm64")],
)
def test_platforms(system: str, name: str, cpu: str, arch: str) -> None:
    assert plugin.target(system, cpu) == f"{name}-{arch}"
    with pytest.raises(ValueError, match="requires"):
        plugin.target("Windows", cpu)


def archive(monkeypatch: pytest.MonkeyPatch, extra: tarfile.TarInfo | None = None) -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        manifest = f'name: "unittest"\nversion: "{plugin.VERSION}"\n'.encode()
        for name, data in [("plugin.yaml", manifest), ("untt-" + KEY, b"binary")]:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o755
            tar.addfile(member, io.BytesIO(data))
        if extra:
            tar.addfile(extra)
    result = stream.getvalue()
    monkeypatch.setitem(plugin.DIGESTS, KEY, hashlib.sha256(result).hexdigest())
    return result


def test_concurrent_offline_and_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    get = Mock(return_value=archive(monkeypatch))
    directory = tmp_path / "plugins"
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: plugin.install(directory, KEY, get), range(2)))
    plugin.install(directory, KEY, Mock(side_effect=AssertionError))
    get.assert_called_once()
    folder = directory / "unittest"
    (folder / "untt-linux-amd64").chmod(0o600)
    plugin.install(directory, KEY, get)
    (folder / "plugin.yaml").write_text('name: "unittest"\nversion: "1.3.01"', encoding="utf-8")
    plugin.install(directory, KEY, get)
    assert get.call_count == 3
    assert plugin.complete(folder, KEY)


def test_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "unittest"
    folder.mkdir()
    old = folder / "plugin.yaml"
    old.write_bytes(b"old")
    other = tmp_path / "other"
    other.write_bytes(b"user")
    rename = Path.rename

    def fail(source: Path, target: Path) -> Path:
        if source.name == "new":
            raise PermissionError
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(PermissionError):
        plugin.install(tmp_path, KEY, Mock(return_value=archive(monkeypatch)))
    assert old.read_bytes() == b"old"
    assert other.read_bytes() == b"user"
    assert set(tmp_path.iterdir()) == {folder, other}


@pytest.mark.parametrize(
    ("name", "kind"),
    [("/abs", b"0"), ("../bad", b"0"), ("sym", b"2"), ("hard", b"1"), ("fifo", b"6")],
)
def test_unsafe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, kind: bytes) -> None:
    extra = tarfile.TarInfo(name)
    extra.type = kind
    with pytest.raises(plugin.InstallationError, match="unsafe"):
        plugin.install(tmp_path, KEY, Mock(return_value=archive(monkeypatch, extra)))
    assert not list(tmp_path.iterdir())


def test_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    data = archive(monkeypatch)

    def error(code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError("url", code, "failed", None, None)

    get = Mock(side_effect=[error(502), TimeoutError, data])
    assert plugin.download(KEY, get, Mock()) == data
    for exc, count in [(TimeoutError(), 3), (error(404), 1)]:
        get = Mock(side_effect=exc)
        with pytest.raises(plugin.InstallationError, match="download"):
            plugin.download(KEY, get, Mock())
        assert get.call_count == count


def test_digest_before_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin, "unpack", Mock(side_effect=AssertionError))
    get = Mock(return_value=b"bad")
    with pytest.raises(plugin.InstallationError, match="SHA-256"):
        plugin.install(tmp_path, KEY, get)
    get.assert_called_once()


def test_destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HELM_PLUGINS", raising=False)
    assert main(["install-helm-plugin"]) == 2
    work = tmp_path / ".tmp"
    work.mkdir()
    (work / "escape").symlink_to(tmp_path.parent)
    monkeypatch.setenv("HELM_DATA_HOME", str(work))
    for path in (tmp_path, work, work / "escape", work / "plugins", work / "../other"):
        monkeypatch.setenv("HELM_PLUGINS", str(path))
        with pytest.raises(ValueError, match="HELM_PLUGINS"):
            plugin.destination(tmp_path)


def test_no_retry_for_certificate_failure() -> None:
    import ssl

    get = Mock(side_effect=urllib.error.URLError(ssl.SSLCertVerificationError()))
    with pytest.raises(plugin.InstallationError, match="certificate"):
        plugin.download(KEY, get, Mock())
    get.assert_called_once()
