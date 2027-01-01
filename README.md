<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/wordmark-dark.svg">
    <img src=".github/assets/wordmark.svg" alt="scripts" height="48">
  </picture>
</h1>

**Check commits, license headers, spelling and wording with one command**

[![License](https://img.shields.io/badge/license-Apache--2.0-00656e?style=flat-square&labelColor=24292f)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/ostendorf-cloud/scripts/check.yaml?label=CI&style=flat-square&labelColor=24292f)](https://github.com/ostendorf-cloud/scripts/actions/workflows/check.yaml)
[![Scorecard](https://img.shields.io/ossf-scorecard/github.com/ostendorf-cloud/scripts?label=scorecard&style=flat-square&labelColor=24292f&color=00656e)](https://scorecard.dev/viewer/?uri=github.com/ostendorf-cloud/scripts)

**[🤝 Contributing](CONTRIBUTING.md)** · **[🔒 Security](SECURITY.md)**

</div>

---

## 📦 Install

Use Git and mise on a Unix system. Choose a [published version](https://github.com/ostendorf-cloud/scripts/releases). The example assumes `v0.1.0`. Download its three files into an empty directory and verify them before trusting the first lockfile.

```sh
gh release download v0.1.0 --repo ostendorf-cloud/scripts
cosign verify-blob --bundle SHA256SUMS.sigstore.json \
  --certificate-identity https://github.com/ostendorf-cloud/scripts/.github/workflows/release.yaml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com SHA256SUMS
sha256sum -c SHA256SUMS
gh attestation verify oc-checks.tar.gz --repo ostendorf-cloud/scripts
```

Add the pins to the project's `mise.toml`. The executable uses `python3` from the environment. The wheel requires Python 3.15 or later.

```toml
[tools]
python = "3.15.3"
"github:ostendorf-cloud/scripts" = { version = "0.1.0", asset_pattern = "oc-checks.tar.gz", filter_bins = "oc-checks" }
```

Run `mise lock` and compare the archive SHA-256 in `mise.lock` with the signed checksum. Commit both files. On each checkout, review the configuration before running these commands.

```sh
mise trust
mise install --locked
mise exec -- oc-checks --version
mise exec -- oc-checks spelling
```

Use the native Renovate mise manager with mise 2026.7.12 or later for safe lock updates. Verify the signed checksum again on each update. Reject an update that changes only the pin or has a different hash. On a checksum error, check the selected version and asset before changing the lock.

## 🔎 Commands

Run `mise exec -- oc-checks` followed by a command below. Use `--help` to list the arguments.

| Command | What it checks |
| --- | --- |
| `affected-checks` | List CI jobs for changed paths. |
| `commit-msg FILE` | Read a message relative to the current directory. Check its subject, body markers and sign-off. |
| `commit-subjects` | Check Conventional Commit subjects up to 72 characters, a blank second line and attribution rules. Omit a final period and task numbers. |
| `commit-signoff` | Require a `Signed-off-by` line. Use `git commit -s -S`. |
| `commit-signatures` | Ask GitHub for every PR commit's verification, including merges. |
| `license-headers` | Look for an SPDX line in the first five lines. Add missing headers only with `--fix`. |
| `license-spdx` | Compare the identifier with the root `LICENSE` for Apache-2.0, Elastic-2.0 or MIT. |
| `spelling` | Suggest American forms in text and identifiers. |
| `chart-install` | Install a chart in a disposable k3s cluster. |
| `install-helm-plugin` | Prepare helm-unittest for the caller. |
| `wording` | Check Markdown, MDX and JSON or YAML locale values below `locales`, `lang` or `i18n`. |
| `image-run` | Start a local container or Compose project, run your checks and remove the resources. |
| `lighthouse` | Check local pages against phone and desktop score floors. |

Both range commands take `--base REF` and `--head REF`. They skip merges and default to `origin/main..HEAD`. Without a default base they check all commits reachable from the head. Fetch missing explicit refs and use full history in CI. Git's merge and autosquash messages have subject exceptions.

Exit 0 means success, including a signature check outside a PR. Exit 1 reports findings, an invalid range or an empty scan. Exit 2 reports incorrect usage, settings or missing evidence such as an unknown license or incomplete GitHub response. Read stderr for the affected file or commit.

## ⛵ Chart checks

Use a version that lists both commands in `oc-checks --help`. The two commands run only when you call them. Neither reads chart options from `checks.toml`.

Use a trusted checkout on a disposable host. You need Docker or Podman with permission to run privileged Linux containers, Helm 4 and kubectl. Docker must support `save --platform`. The engine pulls the pinned k3s image. The cluster needs access to any images you omit from the import list.

```sh
mise exec -- oc-checks chart-install --engine docker --chart charts/example \
  --release example --namespace demo --values ci/base.yaml --values ci/test.yaml \
  --image example:local --timeout 300 --wait-for-jobs --rollback-on-failure \
  --setup ci/setup.py --verify ci/verify.py
```

Supply the engine, chart directory with `Chart.yaml`, release and namespace. Use lowercase DNS labels for both names. Paths start in the caller's directory and must stay inside the checkout. The command starts a privileged k3s container with NetworkPolicy enabled and a loopback API port. It waits for the API and node, then imports each local `--image` in order. Podman adds `localhost/` to unqualified names. Build and tag the images first. Match the chart's image references to the imported names.

The optional setup executable runs once before Helm. Helm creates the namespace if needed, applies repeated `--values` files in order and waits. The job and rollback flags apply only when present. After a successful install the optional verification executable runs once. Each executable runs from the Git root without arguments or a shell. Both inherit the environment with a private `KUBECONFIG`, `CHART_RELEASE` and `CHART_NAMESPACE`. They run with your host permissions. Keep child processes in the same process group. Generate test data locally. Keep services, probes, policy checks, upgrades, additional layouts and expected failures in your own tests.

Each stage gets 300 seconds by default. Set `--timeout` to a positive whole number of seconds. A timeout or nonzero exit fails the check. On failure the command looks for status words in pod state, events and logs for workloads and Jobs. It discards raw output. It stops each process group and removes its labeled container, anonymous volumes and temporary files on exit. Cleanup errors also fail the check. Exit 2 means invalid input or missing prerequisites. Exit 1 means a failed check or installation. Exit 0 means success.

### 🧩 Helm unit tests

```sh
export HELM_PLUGINS="$PWD/.tmp/helm-plugins"
mise exec -- oc-checks install-helm-plugin
mise exec -- helm unittest charts/example
```

Choose a dedicated directory below `.tmp` or `.task` in the repository. The installer refuses symlinks and user plugin directories. It supports Linux and macOS on amd64 and arm64. It locks the directory and reuses a complete matching helm-unittest installation offline. Otherwise it downloads the pinned archive from GitHub, checks SHA-256 and validates the files before replacing the plugin. Other plugins stay in place.

## 🪝 Hook and CI

Save this executable as `hooks/git/commit-msg` and run `git config core.hooksPath hooks/git`. Git needs mise on PATH. Shell activation is optional.

```sh
#!/bin/sh
exec mise exec -- oc-checks commit-msg "$1"
```

Image checks work offline if your fixtures also work offline. Commit and text checks work offline after installation except for `commit-signatures` on a GitHub `pull_request`. Give the job read access to contents and pull requests. Pass the workflow token as `GITHUB_TOKEN` to that step. Actions supplies the event name, event path, repository and API URL. The command accepts only `https://api.github.com`. It checks pages of 100 against the event head and count. Split requests above 250 commits. Transient errors get two retries after 2 and 4 seconds. If the head changed, check the newest run.

## 🗂️ Affected checks

The install example pins 0.1.0, which lacks `affected-checks`. Choose a release that lists the command in `oc-checks --help`. In a source checkout, use `uv run --locked oc-checks affected-checks`.

Run the command from any directory in the caller's Git checkout. It skips `checks.toml` and reads every `.github/affected-checks*.json` at the root in filename order. Each file must contain a UTF-8 JSON object. The selector joins the pattern lists for repeated keys across files.

For example, save this map as `.github/affected-checks.json`.

```json
{
  "always": ["Taskfile.yaml"],
  "docs": ["docs/**"],
  "lint": ["**/*.py", "!vendor/**"]
}
```

Patterns match the whole path from the root. Unlike settings globs, `*` stays within one path component. A `?` matches one character except a slash. A `**` crosses directories and `**/` also matches zero directories. Other characters are literal. A leading `!` excludes a path even if another pattern includes it. Another changed path can still select the job. A match on `always` selects all jobs. The output omits that key.

All six options take strings. You can omit any of them.

| Option | Default | Value |
| --- | --- | --- |
| `--base` | Empty | Base revision |
| `--head` | `HEAD` | Head revision |
| `--event` | `pull_request` | GitHub event name |
| `--repository` | Empty | Target repository as `owner/name` |
| `--head-ref` | Empty | Source branch name |
| `--head-repository` | Empty | Source repository as `owner/name` |

Fetch full history in CI. For a pull request, `oc-checks affected-checks --base origin/main` compares the merge base with `HEAD`. Moving `docs/example.md` to `src/example.py` counts both paths. An empty diff returns `[]`. An unmatched path selects no job. Use `["**"]` for a job that covers every path.

Other events select all jobs. So do a missing base, an unusable revision and a failed diff. If both repository names are present and equal, a pull request from `release-me/main` also selects all jobs. Forks follow the usual path rules.

On success the command exits 0 and prints one sorted JSON array of job IDs followed by a newline. If `GITHUB_OUTPUT` names a file, it appends the same array as a UTF-8 line such as `checks=["docs", "lint"]`. Diagnostics and the release notice go to stderr.

Missing, unreadable or malformed maps produce no selection and exit 1. An output write failure also exits 1. Incorrect usage or failure to locate the checkout exits 2. In this workflow, if selection fails, eligible jobs run regardless of paths. Cancellation and event conditions still apply.

## ⚙️ Settings

The optional root `checks.toml` accepts these keys. Use exact root-relative paths, directories or shell patterns. A directory matches only its subtree. In a glob, `*` can cross a slash. A leading slash and parent paths are invalid.

```toml
[license]
copyright = "Copyright Example" # Exact text immediately above SPDX, without comment marks
exclude = ["third_party/client"] # Separate license

[spelling]
exclude = ["docs/de/", "apps/*/locales/de-*"] # German translations
words = ["Example"] # Exact spelling of a public identifier

[wording]
exclude = ["docs/quotes.md"] # Verbatim transcript

[wording.formal_keys]
"locales/de.json" = ["privacy"] # Formal address only in this top-level value
```

Git supplies tracked and nonignored new files. The checks skip symlinks, generated files and vendor directories. License checks also skip empty files, testdata, node_modules and pnpm locks. They cover Go, TypeScript, JavaScript, MJS, SQL, Python, YAML (`.yaml`), CSS, Vue, tpl, Swift, sh, Containerfile and commit-msg. Helm template YAML uses template comments. Omit license jobs for a project without a license.

Spelling skips license texts and uv and Poetry locks. Wording skips license texts, changelogs, codes of conduct and fenced code. Use a comment with `spelling-ok: public API name` or `wording-ok: direct quotation` on the affected line. A marker without a reason fails.

See [Contributing](CONTRIBUTING.md) for source builds and releases and [LICENSE](LICENSE) for Apache-2.0.

## 🐳 Image runs

Upgrade your pin to a release that lists `image-run` in `oc-checks --help` before you add the table. Versions 0.1.0 and 0.2.0 reject the section on every command.

Run `oc-checks image-run --engine docker` or `oc-checks image-run --engine podman` in a trusted checkout. Use a Unix host with a running engine and local images. Choose one of the following tables in `checks.toml`.

For a single container, supply the image and a readiness check.

```toml
[image-run]
image = "sample:dev"
publish = ["127.0.0.1:8080:80"]
user = "1000"
env = ["SAMPLE_MODE"]
ready = "tests/ready"
verify = "tests/verify"
```

Docker uses `sample:dev`. Podman uses `localhost/sample:dev`. Both keep an explicit registry. The optional `publish` list binds ports to loopback in host then container order. With Docker, `publish` requires Docker Engine 28.0.0 or later with a stable server version. Both ports must be numbers from 1 through 65535. Omit `user` to keep the image default. Set every variable in the optional `env` list before startup. List names only. Keep values out of the file and command line.

For several services, put their images, ports, service order and one-time jobs in a disposable Compose file.

```toml
[image-run]
compose = "tests/compose.yaml"
ready = "tests/ready"
verify = "tests/verify"
```

Use a Compose provider that supports `compose config --format json`, `compose up --detach --no-build --pull never` and `compose down --volumes --remove-orphans` with the selected engine. The command checks the resolved model and passes a private copy to Compose on standard input through cleanup. The model must fit in 4 MiB. Leave volume names at their project defaults. Keep all resources scoped to the generated project. Avoid fixed container names, shared volumes and external resources. Prepare the exact image references in the file in advance. The command neither builds nor pulls images. Offline runs require local dependencies and services and probes that work offline.

Use paths relative to the checkout root. Keep the files inside the checkout. Only `image-run` starts the trusted executables. They inherit your environment and run at the root without arguments. `IMAGE_RUN_ENGINE` names the engine. `IMAGE_RUN_NAME` holds the unique container or Compose project name. Use these to inspect endpoints or check job exit codes.

The command retries `ready` one second after each nonzero exit. After a zero exit it runs the optional `verify` once. Execution errors and timeouts fail the check. Set `--timeout SECONDS` to a positive integer. The default is 300 seconds per stage, with one deadline for all readiness attempts.

On failure the command requests the last 50 log lines per container. It omits output over 16 KiB and suppresses fixture output when you forward environment variables. Use fixtures whose logs are safe to print. Cleanup runs even after partial startup. It force removes the named container and its anonymous volumes or takes down the project with its volumes and orphans. It keeps your images. Exit 0 means the checks and cleanup passed. Exit 1 means a run or cleanup failed. Exit 2 means invalid arguments, invalid settings or a missing prerequisite.

## 🔦 Lighthouse

Upgrade the `oc-checks` pin to a release with `lighthouse` before adding the table. Older releases reject unknown sections even for other commands. Check `oc-checks lighthouse --help` first.

Pin Node 26.15.1 in the caller's `mise.toml`. From the Git root, install the tested packages and commit the package lock. Lighthouse 13.9.1 used Puppeteer Core 26.3.0 in this setup. Playwright 1.58.2 supplies Chrome Headless Shell 145.0.7632.6. Install the browser on each runner.

```sh
mise install
mise exec -- npm install --save-dev --save-exact lighthouse@13.9.1 playwright@1.58.2
mise exec -- node_modules/.bin/playwright install chromium --only-shell
```

Set `CHROME_PATH` to the absolute path of the installed `chrome-headless-shell` executable. The check runs `node` from PATH, resolves Lighthouse from the caller's Git root and uses its Puppeteer client. It downloads nothing.

Add settings like these to `checks.toml`.

```toml
[lighthouse]
workers = 1

[lighthouse.phone]
performance = 80
accessibility = 100
best-practices = 90
seo = 80

[lighthouse.desktop]
performance = 90
accessibility = 100
best-practices = 90
seo = 80

[lighthouse.pages.docs]
origin = "site"
path = "/"
final = "/guide/"
seo = true
performance = { phone = 75, desktop = 85 }

[lighthouse.pages.detail]
origin = "app"
path = "/items/1"
signed_in = true
open = "button.details"
visible = "dialog[open]"
```

Each page can set a performance floor for `phone`, `desktop` or both. Use integers from 0 through 100. Each omitted profile keeps its shared floor. The navigation score line for each page and profile shows the applied floor divided by 100. For example, the phone audit for `docs` prints `floor 0.75`.

`workers` accepts the integers 1 and 2. By default, two workers audit up to two page and profile pairs at once. Parallel audits can lower performance scores. Set `workers = 1` to run audits sequentially.

Start the sites with isolated test data. Save the signed-in Playwright storage state in a private file. Pass each origin once. For public pages alone, omit the detail table, its origin and the state argument.

```sh
mise exec -- oc-checks lighthouse \
  --origin site=http://127.0.0.1:4100 \
  --origin app=http://127.0.0.1:4200 \
  --storage-state app=/tmp/example-state.json
```

Use distinct HTTP or HTTPS loopback origins with optional ports. Leave off the trailing slash. Give each page a unique name. Page and origin names start with an ASCII letter or digit and allow letters, digits, underscores and hyphens up to 64 characters. Use absolute URL paths with letters, digits, dots, slashes, underscores, hyphens and tildes. Leave out query strings, fragments and dot segments. The displayed URL must match the origin and `final` exactly, including the trailing slash. By default `final` equals `path`.

Both profiles require integer floors from 0 to 100 for performance, accessibility and best practices. Add an SEO floor to both if any page sets `seo = true`. Each score must reach the floor divided by 100 before rounding. Both `seo` and `signed_in` default to false.

One origin can use signed-in state. Supply a Playwright JSON file with nonempty `cookies` for the exact host and an empty `origins` array. Local storage and IndexedDB are unsupported. Signed-in loads block requests to other origins, including other ports. Use a protected page with a visible sign-in indicator to detect expired sessions.

Each page gets a fresh Chromium profile for each Lighthouse preset, mobile for phone and desktop for desktop. Each pair has a 60 second time limit. The optional `visible` CSS selector must appear within five seconds on the audited page. With `open`, the check clicks that selector once after navigation, waits for the required `visible` target and takes a separate snapshot. Accessibility, best practices and opted-in SEO apply to both reports. Performance and load metrics come from navigation alone.

The command prints a private temporary directory. Look under `<page>/<profile>/` for `navigation.html` and `navigation.json`, plus `snapshot.html` and `snapshot.json` after a click. Completed reports survive failures. Reports and state can contain private data. Keep them local, exclude them from uploads and delete them after review. Stop the sites when the check finishes.

Exit 0 means every pair passed. Exit 1 means a score, page state, collection or report failed. Exit 2 means invalid usage, settings or missing inputs.
