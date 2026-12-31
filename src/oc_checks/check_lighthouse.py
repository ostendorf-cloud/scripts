# SPDX-License-Identifier: Apache-2.0
import contextlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import settings

TIMEOUT = 60

AUDIT = r"""
async function audit(tab) {
  let blocked = false;
  if (page.signed_in) {
    await tab.setBypassServiceWorker(true);
    await tab.setRequestInterception(true);
    tab.on('request', request => {
      const url = new URL(request.url());
      if (url.origin === origin || ['data:', 'about:', 'blob:'].includes(url.protocol)) {
        return request.continue();
      }
      if (request.isNavigationRequest()) blocked = true;
      return request.abort();
    });
    const context = tab.browserContext();
    await context.setCookie(...cookies);
    if ((await context.cookies()).length !== cookies.length) throw Error();
    if (!(await tab.cookies(origin + page.path)).length) throw Error();
  }

  const options = {
    // The zero-weight BFCache diagnostic navigates away and may reload the audited page.
    flags: {
      disableStorageReset: page.signed_in, output: ['html', 'json'], skipAudits: ['bf-cache'],
    },
    config: profile === 'desktop' ? desktopConfig : undefined,
  };
  let documents = 0;
  tab.on('framenavigatednewdocument', frame => {
    // Lighthouse prepares about:blank before the first committed document.
    if (frame === tab.mainFrame() && (documents || frame.url() !== 'about:blank')) documents++;
  });
  function verify() {
    if (documents !== 1 || blocked || tab.url() !== origin + page.final) throw Error();
  }
  function save(mode, result) {
    const base = dir + '/' + mode;
    writeFileSync(base + '.html', result.report[0]);
    writeFileSync(base + '.json', result.report[1]);
    verify();
    if (result.lhr.finalDisplayedUrl !== tab.url() || result.lhr.runtimeError) throw Error();
  }
  save('navigation', await navigation(tab, origin + page.path, options));
  const visible = selector => {
    const element = document.querySelector(selector);
    if (!element?.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const wait = selector => tab.waitForFunction(visible, {timeout: 5000}, selector);
  if (page.open) {
    await wait(page.open);
    verify();
    await tab.click(page.open);
  }
  if (page.visible) {
    await wait(page.visible);
    verify();
    if (page.open) save('snapshot', await snapshot(tab, options));
    if (!await tab.evaluate(visible, page.visible)) throw Error();
  }
  verify();
}
"""

ADAPTER = (
    r"""
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {writeFileSync, readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';

const {origin, page, profile, cookies, dir, storage} = JSON.parse(readFileSync(0, 'utf8'));
const lighthouse = import.meta.resolve('lighthouse');
const {navigation, snapshot, desktopConfig} = await import(lighthouse);
const resolve = createRequire(lighthouse).resolve;
const client = resolve('puppeteer-core');
const pipe = resolve('puppeteer-core/internal/node/PipeTransport.js');
const {PipeTransport} = await import(pathToFileURL(pipe));
const {default: puppeteer} = await import(pathToFileURL(client));

const args = [
  '--headless', '--remote-debugging-pipe', '--user-data-dir=' + storage,
  '--disable-background-networking', '--no-first-run', '--disable-dev-shm-usage',
];
if (page.signed_in) {
  // Cookies ignore ports. Cover workers and popups outside the intercepted tab too.
  const url = new URL(origin);
  const target = url.port ? origin : origin + (url.protocol === 'https:' ? ':443' : ':80');
  args.push('--proxy-server=http://blocked.invalid',
            '--host-resolver-rules=MAP blocked.invalid ~NOTFOUND',
            '--proxy-bypass-list=<-loopback>;' + target);
}

"""
    + AUDIT
    + r"""
// A detached browser would escape Python's process group on timeout.
const chrome = spawn(process.env.CHROME_PATH, args, {
  stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'],
});
try {
  const transport = new PipeTransport(chrome.stdio[3], chrome.stdio[4]);
  const browser = await puppeteer.connect({transport});
  await audit(await browser.newPage());
  await browser.close();
} finally {
  if (chrome.exitCode === null && !chrome.signalCode) {
    const closed = once(chrome, 'exit');
    chrome.kill();
    await closed;
  }
}
"""
)


def mappings(items: list[str], names: set[str]) -> dict[str, str]:
    result = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep or not value or name in result or name not in names:
            raise ValueError("Expected one name=value for each Lighthouse input")
        result[name] = value
    if result.keys() != names:
        raise ValueError("Missing Lighthouse input")
    return result


def loopback(value: str) -> str:
    if not re.fullmatch(
        r"https?://(?:localhost|127(?:\.[0-9]{1,3}){3}|\[::1\])(?::[1-9][0-9]{0,4})?", value
    ):
        raise ValueError("Expected a loopback HTTP or HTTPS origin")
    url = urlsplit(value)
    host = url.hostname or ""
    if host.startswith("127.") and any(str(int(n)) != n or int(n) > 255 for n in host.split(".")):
        raise ValueError("Invalid loopback address")
    if url.port == (443 if url.scheme == "https" else 80):
        return value.rsplit(":", 1)[0]
    return value


def valid_cookie(cookie: object, origin: str) -> bool:
    if not isinstance(cookie, dict) or cookie.keys() != {
        "name",
        "value",
        "domain",
        "path",
        "expires",
        "httpOnly",
        "secure",
        "sameSite",
    }:
        return False
    url = urlsplit(origin)
    expires = cookie["expires"]
    secure = cookie["secure"]
    name = cookie["name"]
    return (
        isinstance(name, str)
        and bool(re.fullmatch(r"[\w!#$%&'*+.^`|~-]+", name, re.ASCII))
        and isinstance(cookie["value"], str)
        and bool(re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*", cookie["value"]))
        and cookie["domain"] == ("[::1]" if url.hostname == "::1" else url.hostname)
        and isinstance(cookie["path"], str)
        and bool(re.fullmatch(r"/[\x21-\x3a\x3c-\x7e]*", cookie["path"]))
        and type(expires) in (float, int)
        and (expires == -1 or time.time() < expires < 1e12)
        and isinstance(cookie["httpOnly"], bool)
        and isinstance(secure, bool)
        and cookie["sameSite"] in ("Strict", "Lax", "None")
        and (
            secure
            or (cookie["sameSite"] != "None" and not name.startswith(("__Secure-", "__Host-")))
        )
        and (not name.startswith("__Host-") or cookie["path"] == "/")
    )


def cookie_matches(path: str, request: str) -> bool:
    return request == path or request.startswith(path if path.endswith("/") else path + "/")


def unique_keys(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key")
    return result


def read_state(path: Path, origin: str) -> list[dict[str, object]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except OSError, ValueError, RecursionError:
        raise ValueError("Cannot read Playwright storage state") from None
    if isinstance(data, dict) and data.keys() == {"origins", "cookies"} and data["origins"] == []:
        cookies = data["cookies"]
        if (
            isinstance(cookies, list)
            and cookies
            and all(valid_cookie(c, origin) for c in cookies)
            and len({(c["name"], c["path"]) for c in cookies}) == len(cookies)
        ):
            return cookies
    raise ValueError("Expected cookie-only Playwright state for the signed-in origin")


@dataclass
class Cancellation:
    requested: bool = False

    def request(self, signum: int, frame: object) -> None:
        self.requested = True


@dataclass(frozen=True)
class Pair:
    name: str
    profile: str
    page: settings.Page
    floors: dict[str, int]
    origin: str
    cookies: list[dict[str, object]]
    directory: Path
    cancellation: Cancellation = field(default_factory=Cancellation)


def collect(root: Path, pair: Pair) -> bool:
    with tempfile.TemporaryDirectory() as storage:
        payload = json.dumps(
            {
                "page": asdict(pair.page),
                "profile": pair.profile,
                "origin": pair.origin,
                "cookies": pair.cookies,
                "dir": str(pair.directory),
                "storage": storage,
            }
        )
        with subprocess.Popen(
            ["node", "--input-type=module", "-e", ADAPTER],
            cwd=root,
            start_new_session=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as process:
            try:
                deadline = time.monotonic() + TIMEOUT
                data: bytes | None = payload.encode()
                while not pair.cancellation.requested:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired("node", TIMEOUT)
                    try:
                        process.communicate(data, timeout=min(remaining, 0.25))
                    except subprocess.TimeoutExpired:
                        data = None
                    else:
                        return process.returncode == 0
                return False
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)


def number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def evidence(items: object) -> str:
    if isinstance(items, dict):
        node = items.get("node")
        if isinstance(node, dict) and isinstance(node.get("selector"), str):
            tags = re.findall(r"(?:^| > )([a-z]+)\b", node["selector"])
            safe = {
                "main",
                "body",
                "div",
                "section",
                "button",
                "a",
                "img",
                "span",
                "input",
                "form",
                "p",
            }
            return " node " + " > ".join(tag if tag in safe else "*" for tag in tags)[:100]
        if isinstance(items.get("url"), str):
            url = urlsplit(items["url"])
            scheme = url.scheme if url.scheme in {"http", "https"} else "other"
            suffix = Path(url.path).suffix.lower()
            if suffix not in {".js", ".css", ".png", ".jpg", ".svg", ".woff2", ".html", ".json"}:
                suffix = ""
            return f" {scheme} request {suffix}".rstrip()
        return evidence(list(items.values()))
    if isinstance(items, list):
        for item in items:
            if result := evidence(item):
                return result
    return ""


def evaluate(pair: Pair, mode: str) -> bool:
    base = pair.directory / mode
    with base.with_suffix(".html").open("rb") as html:
        if not html.read(1024).strip():
            return False
    report = json.loads(
        base.with_suffix(".json").read_text(encoding="utf-8"), object_pairs_hook=unique_keys
    )
    if (
        not isinstance(report, dict)
        or report.get("runtimeError") is not None
        or report["gatherMode"] != mode
        or report["finalDisplayedUrl"] != pair.origin + pair.page.final
        or report["configSettings"]["disableStorageReset"] is not pair.page.signed_in
        or report["configSettings"]["formFactor"]
        != ("mobile" if pair.profile == "phone" else "desktop")
        or (mode == "navigation" and report["requestedUrl"] != pair.origin + pair.page.path)
    ):
        return False
    ok = True
    label = f"{pair.name}/{pair.profile}/{mode}"
    for category, floor in pair.floors.items():
        if (category == "seo" and not pair.page.seo) or (
            category == "performance" and mode == "snapshot"
        ):
            continue
        entry = report["categories"][category]
        score = entry["score"]
        if entry["id"] != category or not number(score) or not 0 <= score <= 1:
            raise ValueError
        print(f"{label} {category} {score} floor {floor / 100}")
        ok &= score >= floor / 100
        refs = entry["auditRefs"]
        if not isinstance(refs, list) or not refs:
            raise ValueError
        for ref in refs:
            key = ref["id"]
            audit = report["audits"][key]
            if not re.fullmatch("[a-z0-9-]+", key) or audit["id"] != key:
                raise ValueError
            value = audit["score"]
            if value is None:
                if audit.get("scoreDisplayMode") not in ("manual", "notApplicable", "informative"):
                    print(f"{label} {key} error")
                    ok = False
                continue
            if not number(value) or not 0 <= value <= 1:
                raise ValueError
            if value < 1:
                metric = audit.get("numericValue")
                detail = f" {metric}" if number(metric) else evidence(audit.get("details"))
                print(f"{label} {key}{detail}")
    return ok


def audit(root: Path, pair: Pair) -> bool:
    try:
        pair.directory.mkdir(parents=True)
        ok = collect(root, pair)
    except subprocess.TimeoutExpired:
        print(f"{pair.name}/{pair.profile} timed out after {TIMEOUT} seconds")
        ok = False
    except OSError:
        ok = False
    if not ok:
        print(f"{pair.name}/{pair.profile} collection or page state failed")
    for mode in ["navigation", "snapshot"] if pair.page.open else ["navigation"]:
        try:
            valid = evaluate(pair, mode)
        except OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError:
            valid = False
        if not valid:
            print(f"{pair.name}/{pair.profile}/{mode} failed")
            ok = False
    return ok


def run(root: Path, origins: list[str], states: list[str]) -> int:
    config = settings.current.get().lighthouse
    if not config:
        raise ValueError("Missing Lighthouse settings")
    names = {page.origin for page in config.pages.values()}
    urls = {name: loopback(value) for name, value in mappings(origins, names).items()}
    signed = {page.origin for page in config.pages.values() if page.signed_in}
    if len(set(urls.values())) != len(names) or len(signed) > 1:
        raise ValueError("Expected distinct origins and at most one signed-in origin")
    cookies = {
        name: read_state(Path(path), urls[name]) for name, path in mappings(states, signed).items()
    }
    page_cookies = {
        name: [
            cookie
            for cookie in cookies[page.origin]
            if cookie_matches(str(cookie["path"]), page.path)
        ]
        for name, page in config.pages.items()
        if page.signed_in
    }
    if not all(page_cookies.values()):
        raise ValueError("No matching cookie for a signed-in page")
    matched = {cookie["path"] for group in page_cookies.values() for cookie in group}
    if any(cookie["path"] not in matched for jar in cookies.values() for cookie in jar):
        raise ValueError("Cookie unrelated to signed-in pages")
    chrome = os.environ.get("CHROME_PATH")
    if (
        not chrome
        or not Path(chrome).is_absolute()
        or not Path(chrome).is_file()
        or not os.access(chrome, os.X_OK)
        or not shutil.which("node")
    ):
        raise ValueError("Set CHROME_PATH to an absolute executable and put Node on PATH")
    try:
        check = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                "import {createRequire} from 'node:module';"
                "const resolve = createRequire(import.meta.resolve('lighthouse')).resolve;"
                "resolve('puppeteer-core');resolve('puppeteer-core/internal/node/PipeTransport.js')",
            ],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Node dependency lookup timed out") from None
    if check.returncode:
        raise ValueError("Install Lighthouse and its Puppeteer client in the checkout")
    directory = Path(tempfile.mkdtemp(prefix="lighthouse-"))
    print(f"Lighthouse reports in {directory}", flush=True)
    cancellation = Cancellation()
    pairs = [
        Pair(
            name,
            profile,
            page,
            floors | {"performance": page.performance.get(profile, floors["performance"])},
            urls[page.origin],
            page_cookies.get(name, []),
            directory / name / profile,
            cancellation,
        )
        for name, page in config.pages.items()
        for profile, floors in config.profiles.items()
    ]
    with contextlib.ExitStack() as stack:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous = signal.signal(sig, cancellation.request)
            stack.callback(signal.signal, sig, previous)
        with ThreadPoolExecutor(max_workers=config.workers) as pool:
            results = list(
                pool.map(lambda pair: not cancellation.requested and audit(root, pair), pairs)
            )
    if cancellation.requested:
        return 1
    print(f"{sum(results)}/{len(pairs)} passed")
    return int(len(results) != len(pairs) or not all(results))
