# SPDX-License-Identifier: Apache-2.0
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from oc_checks import check_commits, settings
from oc_checks import check_lighthouse as lh
from oc_checks.cli import main

URL = "http://127.0.0.1:47391"
FLOORS = {"performance": 80, "accessibility": 100, "best-practices": 90, "seo": 100}
PAGE = {"path": "/", "origin": "site", "final": "/guide/"}
COOKIE = {
    "name": "demo",
    "value": "example",
    "domain": "127.0.0.1",
    "path": "/",
    "httpOnly": True,
    "secure": False,
    "sameSite": "Lax",
    "expires": -1,
}


def config(pages: object, phone: object = FLOORS) -> settings.Lighthouse:
    return settings.parse_lighthouse({"phone": phone, "desktop": FLOORS, "pages": pages})


@pytest.mark.parametrize(
    "pages",
    [
        {},
        {"../name": PAGE},
        {"a": PAGE, "A": PAGE},
        {"a": {}},
        *[
            {"a": PAGE | bad}
            for bad in (
                {"seo": 1},
                {"signed_in": "yes"},
                {"path": "//other"},
                {"path": "/a/../b"},
                {"final": "https://other"},
                {"path": "/%2e%2e/"},
                {"path": "/a?b"},
                {"origin": "."},
                {"unknown": True},
                {"open": "button"},
                {"visible": ""},
            )
        ],
    ],
)
def test_bad_pages(pages: object) -> None:
    with pytest.raises(ValueError, match=r"Lighthouse|boolean|selector|visible"):
        config(pages)


@pytest.mark.parametrize("floor", [True, -1, 101, 80.0, "80"])
def test_bad_floors(floor: object) -> None:
    with pytest.raises(ValueError, match="floors"):
        config({"p": PAGE}, FLOORS | {"performance": floor})


@pytest.mark.parametrize("value", [True, False, "80", 80.0, -1, 101])
def test_bad_page_floor(value: object) -> None:
    with pytest.raises(ValueError, match=r"docs\.performance\.desktop.*integer.*0 to 100"):
        config({"docs": PAGE | {"performance": {"desktop": value}}})


@pytest.mark.parametrize("value", [75, [], {"tablet": 75}])
def test_bad_performance_table(value: object) -> None:
    with pytest.raises(ValueError, match=r"docs\.performance.*phone.*desktop"):
        config({"docs": PAGE | {"performance": value}})


@pytest.mark.parametrize("workers", [0, 3, True, False, "1", 2.0])
def test_bad_workers(workers: object) -> None:
    with pytest.raises(ValueError, match=r"lighthouse\.workers.*integer.*1 or 2"):
        settings.parse_lighthouse(
            {"pages": {"docs": PAGE}, "phone": FLOORS, "desktop": FLOORS, "workers": workers}
        )


def test_profiles() -> None:
    floors = {"performance": 0, "accessibility": 100, "best-practices": 50}
    assert not config({"p": PAGE}, floors).pages["p"].seo
    with pytest.raises(ValueError, match="floors"):
        config({"p": PAGE | {"seo": True}}, floors)
    with pytest.raises(ValueError, match="floors"):
        config({"p": PAGE}, {"performance": 0})
    with pytest.raises(ValueError, match="requires"):
        settings.parse_lighthouse({"pages": {"p": PAGE}, "phone": floors})


@pytest.mark.parametrize(
    "value",
    [
        "https://example.org",
        "file:///tmp",
        "http://127.0.0.256",
        "http://127.00.0.1",
        "http://user@localhost",
        "http://localhost:0",
        "http://[::1]:65536",
        URL + "/",
        URL + "?",
        URL + "#",
        URL + "@other",
    ],
)
def test_bad_origin(value: str) -> None:
    with pytest.raises(ValueError, match=r"loopback|Port"):
        lh.loopback(value)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"cookies": [], "origins": []},
        {"cookies": [COOKIE], "origins": [{"localStorage": []}]},
        {"cookies": [COOKIE, COOKIE], "origins": []},
        *[
            {"cookies": [COOKIE | bad], "origins": []}
            for bad in (
                {"domain": "localhost"},
                {"expires": 1},
                {"expires": True},
                {"name": "a=b"},
                {"secure": 1},
                {"sameSite": "None"},
                {"value": "bad;field"},
                {"partitionKey": "other"},
                {"path": "x"},
            )
        ],
    ],
)
def test_bad_state(tmp_path: Path, data: object) -> None:
    path = tmp_path / "state"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="cookie-only"):
        lh.read_state(path, URL)


@pytest.fixture
def pair(tmp_path: Path) -> lh.Pair:
    return lh.Pair("docs", "phone", settings.parse_page(PAGE, "docs"), FLOORS, URL, [], tmp_path)


def report(mode: str = "navigation", score: object = 0.8, dom: float = 1) -> dict[str, object]:
    return {
        "gatherMode": mode,
        "finalDisplayedUrl": URL + "/guide/",
        "requestedUrl": URL + "/",
        "configSettings": {"formFactor": "mobile", "disableStorageReset": False},
        "categories": {
            key: {
                "id": key,
                "score": score if key == "performance" else dom,
                "auditRefs": [{"id": "image-alt"}, {"id": "latency"}, {"id": "request-size"}],
            }
            for key in FLOORS
            if key != "seo"
        },
        "audits": {
            "image-alt": {
                "id": "image-alt",
                "score": 0,
                "details": {
                    "items": [
                        {
                            "node": {
                                "selector": "main > img[data-name=private]#private",
                                "snippet": "private",
                            }
                        }
                    ]
                },
            },
            "latency": {"id": "latency", "score": 0.5, "numericValue": 123},
            "request-size": {
                "id": "request-size",
                "score": 0,
                "details": {"url": "https://private:private@example.org/private.js?private"},
            },
        },
    }


def save(directory: Path, data: object, mode: str = "navigation") -> None:
    (directory / f"{mode}.html").write_text("<html></html>", encoding="utf-8")
    (directory / f"{mode}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("score", [None, True, -1, 1.1, float("inf"), float("nan"), 0.799999])
def test_invalid_or_low_score(
    pair: lh.Pair, score: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    def collect(root: Path, job: lh.Pair) -> bool:
        save(job.directory, report(score=score))
        return True

    monkeypatch.setattr(lh, "collect", collect)
    assert not lh.audit(pair.directory, replace(pair, directory=pair.directory / "pair"))


@pytest.mark.parametrize(
    "change",
    [
        {"runtimeError": {"code": "failure"}},
        {"requestedUrl": URL + "/other"},
        {"finalDisplayedUrl": URL + "/guide"},
        {"finalDisplayedUrl": "http://127.0.0.1:47392/guide/"},
        {"gatherMode": "snapshot"},
        {"configSettings": {"formFactor": "desktop", "disableStorageReset": False}},
        {"configSettings": {"formFactor": "mobile", "disableStorageReset": True}},
    ],
)
def test_wrong_report(pair: lh.Pair, change: dict[str, object]) -> None:
    save(pair.directory, report() | change)
    assert not lh.evaluate(pair, "navigation")


def test_equality_redirect_and_redaction(pair: lh.Pair, capsys: pytest.CaptureFixture[str]) -> None:
    save(pair.directory, report())
    assert lh.evaluate(pair, "navigation")
    output = capsys.readouterr().out
    assert "private" not in output
    assert "image-alt node main > img" in output
    assert "latency 123" in output
    assert "request-size https request .js" in output
    with pytest.raises(KeyError):
        lh.evaluate(replace(pair, page=replace(pair.page, seo=True)), "navigation")


@pytest.mark.parametrize("case", ["missing", "malformed", "incomplete", "low", "hidden", "ok"])
def test_snapshot(pair: lh.Pair, case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def collect(root: Path, job: lh.Pair) -> bool:
        save(job.directory, report())
        data = report("snapshot", None, 0.99 if case == "low" else 1)
        if case == "malformed":
            (job.directory / "snapshot.json").write_text("{", encoding="utf-8")
            (job.directory / "snapshot.html").write_text("html", encoding="utf-8")
        elif case != "missing":
            if case == "incomplete":
                del data["audits"]
            save(job.directory, data, "snapshot")
        return case != "hidden"

    monkeypatch.setattr(lh, "collect", collect)
    job = replace(
        pair,
        page=replace(pair.page, open="button", visible="dialog"),
        directory=pair.directory / "pair",
    )
    assert lh.audit(pair.directory, job) == (case == "ok")
    assert (job.directory / "navigation.json").exists()


def test_timeout_cleanup(pair: lh.Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "monotonic", Mock(side_effect=[0, 0, lh.TIMEOUT]))
    process = Mock(pid=321)
    process.communicate.side_effect = subprocess.TimeoutExpired("node", lh.TIMEOUT)
    popen = Mock()
    popen.return_value.__enter__ = Mock(return_value=process)
    popen.return_value.__exit__ = Mock(return_value=False)
    kill = Mock()
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(os, "killpg", kill)
    with pytest.raises(subprocess.TimeoutExpired):
        lh.collect(pair.directory, pair)
    kill.assert_called_once_with(321, signal.SIGKILL)
    assert popen.call_args.kwargs["start_new_session"]
    assert not Path(json.loads(process.communicate.call_args.args[0])["storage"]).exists()


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHROME_PATH", sys.executable)
    monkeypatch.setattr(shutil, "which", Mock(return_value="node"))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))
    monkeypatch.setattr(tempfile, "mkdtemp", Mock(return_value=str(tmp_path)))


@pytest.mark.usefixtures("runner")
def test_page_performance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = {
        "docs": PAGE | {"performance": {"phone": 75}},
        "limits": PAGE | {"performance": {"phone": 0, "desktop": 100}},
        "empty": PAGE | {"performance": {}},
        "shared": PAGE,
    }
    lighthouse = config(pages)

    def collect(root: Path, job: lh.Pair) -> bool:
        score = 0.78 if job.profile == "phone" else 0.8
        if job.name == "limits":
            score = 0.0 if job.profile == "phone" else 0.99
        data = report(score=score)
        if job.profile == "desktop":
            data["configSettings"] = {"formFactor": "desktop", "disableStorageReset": False}
        save(job.directory, data)
        return True

    monkeypatch.setattr(lh, "collect", collect)
    with settings.current.set(settings.Settings(lighthouse=lighthouse)):
        assert lh.run(tmp_path, ["site=" + URL], []) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "docs/phone/navigation performance 0.78 floor 0.75" in lines
    assert "docs/desktop/navigation performance 0.8 floor 0.8" in lines
    assert "limits/phone/navigation performance 0.0 floor 0.0" in lines
    assert "limits/desktop/navigation performance 0.99 floor 1.0" in lines
    assert "shared/phone/navigation performance 0.78 floor 0.8" in lines
    assert "empty/phone/navigation performance 0.78 floor 0.8" in lines
    assert sorted(line for line in lines if line.endswith("navigation failed")) == [
        "empty/phone/navigation failed",
        "limits/desktop/navigation failed",
        "shared/phone/navigation failed",
    ]
    assert "5/8 passed" in lines
    assert all(floors["performance"] == 80 for floors in lighthouse.profiles.values())


@pytest.mark.usefixtures("runner")
@pytest.mark.parametrize(
    ("options", "expected"), [({}, 2), ({"workers": 1}, 1), ({"workers": 2}, 2)]
)
def test_matrix_and_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, int], expected: int
) -> None:
    pages = {"public": PAGE, "detail": PAGE | {"signed_in": True, "visible": "dialog"}}
    state = tmp_path / "state"
    state.write_text(json.dumps({"origins": [], "cookies": [COOKIE]}), encoding="utf-8")
    lighthouse = settings.parse_lighthouse(
        {"pages": pages, "phone": FLOORS, "desktop": FLOORS, **options}
    )
    seen = []
    gate = threading.Barrier(2, timeout=5) if expected == 2 else None
    lock = threading.Lock()
    overlap = threading.Event()
    active = peak = 0

    def collect(root: Path, job: lh.Pair) -> bool:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active > 1:
                overlap.set()
        if gate:
            gate.wait()
        elif job.name == "public" and job.profile == "phone":
            overlap.wait(timeout=0.2)
        with lock:
            active -= 1
            seen.append((job.name, job.profile))
        assert job.cookies == ([COOKIE] if job.page.signed_in else [])
        assert root == tmp_path
        if job.name == "detail" and job.profile == "desktop":
            return True
        data = report()
        data["configSettings"] = {
            "formFactor": "desktop" if job.profile == "desktop" else "mobile",
            "disableStorageReset": job.page.signed_in,
        }
        save(job.directory, data)
        return True

    monkeypatch.setattr(lh, "collect", collect)
    with settings.current.set(settings.Settings(lighthouse=lighthouse)):
        assert lh.run(tmp_path, ["site=" + URL], ["site=" + str(state)]) == 1
    assert peak == expected
    assert sorted(seen) == [(p, f) for p in ("detail", "public") for f in ("desktop", "phone")]
    assert len(list(tmp_path.glob("*/*/navigation.json"))) == 3


def test_unrelated_cookie_path(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.write_text(
        json.dumps({"origins": [], "cookies": [COOKIE | {"path": "/app"}]}), encoding="utf-8"
    )
    pages = {"detail": PAGE | {"path": "/apple", "signed_in": True}}
    with (
        settings.current.set(settings.Settings(lighthouse=config(pages))),
        pytest.raises(ValueError, match="matching cookie"),
    ):
        lh.run(tmp_path, ["site=" + URL], ["site=" + str(state)])
    assert lh.cookie_matches("/app", "/app/detail")
    assert lh.cookie_matches("/app/", "/app/detail")


def test_ambiguous_origins(tmp_path: Path) -> None:
    pages = {"one": PAGE, "two": PAGE | {"origin": "app"}}
    with (
        settings.current.set(settings.Settings(lighthouse=config(pages))),
        pytest.raises(ValueError, match="distinct"),
    ):
        lh.run(tmp_path, ["site=http://localhost", "app=http://localhost:80"], [])


def test_duplicate_state_fields(tmp_path: Path) -> None:
    path = tmp_path / "state"
    path.write_text(
        '{"origins":[{}],"origins":[],"cookies":[' + json.dumps(COOKIE) + "]}", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Cannot read"):
        lh.read_state(path, URL)


def test_cookie_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_commits, "git", Mock(return_value=str(tmp_path)))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=0)))
    state = tmp_path / "state"
    args = ["lighthouse", "--origin", "site=" + URL, "--storage-state", f"site={state}"]
    floors = "performance=80, accessibility=100, best-practices=90"
    config_file = tmp_path / "checks.toml"
    base = f"[lighthouse]\nphone={{{floors}}}\ndesktop={{{floors}}}\n"
    detail = '[lighthouse.pages.items]\norigin="site"\npath="/items/1"\nsigned_in=true\n'
    admin = '[lighthouse.pages.admin]\norigin="site"\npath="/admin"\nsigned_in=true\n'
    config_file.write_text(base + detail, encoding="utf-8")
    jar = [COOKIE, COOKIE | {"path": "/admin"}]
    state.write_text(json.dumps({"origins": [], "cookies": jar}), encoding="utf-8")
    monkeypatch.setenv("CHROME_PATH", sys.executable)
    monkeypatch.setattr(shutil, "which", Mock(return_value="node"))
    monkeypatch.setattr(tempfile, "mkdtemp", Mock(return_value=str(tmp_path)))
    inspect_pair = Mock(return_value=True)
    monkeypatch.setattr(lh, "audit", inspect_pair)
    assert main(args) == 2
    jar[0] = COOKIE | {"path": "/items"}
    state.write_text(json.dumps({"origins": [], "cookies": jar}), encoding="utf-8")
    config_file.write_text(base + detail + admin, encoding="utf-8")
    assert main(args) == 0
    assert inspect_pair.call_count == 4
    for call in inspect_pair.call_args_list:
        job = call.args[1]
        assert job.cookies == [COOKIE | {"path": "/" + job.name}]


@pytest.mark.skipif(not shutil.which("node"), reason="Adapter test needs Node")
def test_audited_document_and_visibility() -> None:
    script = r"""
import assert from 'node:assert/strict';
const origin = 'http://localhost';
const page = {path:'/start', final:'/end', open:'button', visible:'dialog'};
const profile = 'phone', dir = '.';
const frame = {url: () => origin + page.final};
import {EventEmitter} from 'node:events';
let mode, transparent, revealed, snapshots;
function commit(tab) {
  tab.emit('framenavigated', frame);
  tab.emit('framenavigatednewdocument', frame);
}
const writeFileSync = () => {};
const result = {report:['',''], lhr:{finalDisplayedUrl:frame.url()}};
async function navigation(tab, url, options) {
  assert.ok(options.flags.skipAudits.includes('bf-cache'));
  assert.equal(url, origin + page.path);
  tab.emit('framenavigatednewdocument', {url: () => 'about:blank'});
  commit(tab);
  if (mode === 'history') tab.emit('framenavigated', frame);
  if (mode === 'reload') commit(tab);
  return result;
}
async function snapshot() {
  snapshots++;
  assert.ok(revealed);
  return result;
}
globalThis.document = {querySelector: selector => ({
  checkVisibility: options => selector === 'button' || !options.checkOpacity || revealed,
  getBoundingClientRect: () => ({width:10, height:10}),
})};
const methods = {
  mainFrame: () => frame, url: frame.url, click() {},
  waitForFunction(predicate, options, selector) {
    assert.equal(options.timeout, 5000);
    if (!predicate(selector)) revealed = !transparent;
    if (!predicate(selector)) throw Error('hidden');
  },
  evaluate: (fn, selector) => fn(selector),
};
for (mode of ['history', 'reload', 'transparent', 'delayed', 'fade']) {
  const tab = Object.assign(new EventEmitter(), methods);
  const reload = mode === 'reload';
  transparent = mode === 'transparent';
  revealed = reload;
  snapshots = 0;
  if (mode === 'fade') page.open = null;
  if (reload || transparent) await assert.rejects(audit(tab));
  else await audit(tab);
  assert.equal(snapshots, ['history', 'delayed'].includes(mode) ? 1 : 0);
}
"""
    subprocess.run(["node", "--input-type=module", "-e", lh.AUDIT + script], check=True, timeout=10)


def test_terminate_collection(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    floors = "performance=0, accessibility=0, best-practices=0"
    (tmp_path / "checks.toml").write_text(
        f"[lighthouse]\nphone={{{floors}}}\ndesktop={{{floors}}}\n"
        '[lighthouse.pages.first]\norigin="site"\npath="/"\n'
        '[lighthouse.pages.queued]\norigin="site"\npath="/next"\n',
        encoding="utf-8",
    )
    node = tmp_path / "node"
    node.write_text(
        f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path
if 'import {{spawn}}' in sys.argv[-1]:
    job = json.load(sys.stdin)
    directory = Path(job['dir'])
    (directory / 'navigation.json').write_text('{{}}')
    (directory / 'active').write_text(json.dumps([os.getpid(),job['storage']]))
    time.sleep(20)
""",
        encoding="utf-8",
    )
    node.chmod(0o700)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CHROME_PATH": sys.executable,
        "TMPDIR": str(tmp_path),
    }
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from oc_checks.cli import main; raise SystemExit(main())",
            "lighthouse",
            "--origin",
            "site=" + URL,
        ],
        cwd=tmp_path,
        env=env,
    ) as process:
        try:
            deadline = time.monotonic() + 10
            while len(list(tmp_path.glob("lighthouse-*/first/*/active"))) < 2:
                assert process.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.02)
        finally:
            process.terminate()
        assert process.wait(timeout=5) == 1
    (reports,) = tmp_path.glob("lighthouse-*")
    assert not (reports / "queued").exists()
    for active in reports.glob("first/*/active"):
        pid, storage = json.loads(active.read_text(encoding="utf-8"))
        assert not Path(storage).exists()
        assert (active.parent / "navigation.json").is_file()
        with pytest.raises(ProcessLookupError):
            os.killpg(pid, 0)


@pytest.mark.skipif(not shutil.which("node"), reason="Adapter test needs Node")
def test_private_browser_pipe(pair: lh.Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    root = pair.directory
    modules = root / "node_modules"
    client = modules / "puppeteer-core"
    (client / "internal/node").mkdir(parents=True)
    (modules / "lighthouse").mkdir()
    (modules / "lighthouse/index.js").write_text("", encoding="utf-8")
    (client / "internal/node/PipeTransport.js").write_text(
        "exports.PipeTransport = class { constructor(tx, rx) { this.tx = tx; this.rx = rx; } };",
        encoding="utf-8",
    )
    (client / "index.js").write_text(
        """
exports.connect = async ({transport}) => {
  transport.tx.write('ping');
  const [data] = await require('node:events').once(transport.rx, 'data');
  require('node:fs').writeFileSync('reply', data);
  throw Error('stop before audit');
};
""",
        encoding="utf-8",
    )
    chrome = root / "chrome"
    chrome.write_text(
        f"""#!{sys.executable}
import os, sys
flags = [arg for arg in sys.argv if arg.startswith('--remote-debugging')]
assert flags == ['--remote-debugging-pipe']
assert os.getpgrp() == os.getppid()
assert os.read(3, 4) == b'ping'
os.write(4, b'pong')
""",
        encoding="utf-8",
    )
    chrome.chmod(0o700)
    monkeypatch.setenv("CHROME_PATH", str(chrome))
    monkeypatch.setattr(lh, "TIMEOUT", 5)
    assert not lh.collect(root, replace(pair, page=replace(pair.page, signed_in=True)))
    assert (root / "reply").read_bytes() == b"pong"
