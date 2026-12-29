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

Use Git and mise on a Unix system. After the first release, choose a [published version](https://github.com/ostendorf-cloud/scripts/releases). The example assumes `v0.1.0`. Download its three files into an empty directory and verify them before trusting the first lockfile.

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
| `commit-msg FILE` | Read a message relative to the current directory. Check its subject, body markers and sign-off. |
| `commit-subjects` | Check Conventional Commit subjects up to 72 characters, a blank second line and attribution rules. Omit a final period and task numbers. |
| `commit-signoff` | Require a `Signed-off-by` line. Use `git commit -s -S`. |
| `commit-signatures` | Ask GitHub for every PR commit's verification, including merges. |
| `license-headers` | Look for an SPDX line in the first five lines. Add missing headers only with `--fix`. |
| `license-spdx` | Compare the identifier with the root `LICENSE` for Apache-2.0, Elastic-2.0 or MIT. |
| `spelling` | Suggest American forms in text and identifiers. |
| `wording` | Check Markdown, MDX and JSON or YAML locale values below `locales`, `lang` or `i18n`. |

Both range commands take `--base REF` and `--head REF`. They skip merges and default to `origin/main..HEAD`. Without a default base they check all commits reachable from the head. Fetch missing explicit refs and use full history in CI. Git's merge and autosquash messages have subject exceptions.

Exit 0 means success, including a signature check outside a PR. Exit 1 reports findings, an invalid range or an empty scan. Exit 2 reports incorrect usage, settings or missing evidence such as an unknown license or incomplete GitHub response. Read stderr for the affected file or commit.

## 🪝 Hook and CI

Save this executable as `hooks/git/commit-msg` and run `git config core.hooksPath hooks/git`. Git needs mise on PATH. Shell activation is optional.

```sh
#!/bin/sh
exec mise exec -- oc-checks commit-msg "$1"
```

Local checks work offline after installation. Only `commit-signatures` on a GitHub `pull_request` needs the network. Give the job read access to contents and pull requests. Pass the workflow token as `GITHUB_TOKEN` to that step. Actions supplies the event name, event path, repository and API URL. The command accepts only `https://api.github.com`. It checks pages of 100 against the event head and count. Split requests above 250 commits. Transient errors get two retries after 2 and 4 seconds. If the head changed, check the newest run.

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
