# Contributing

## Set up

```sh
task setup
```

`task setup` installs the tools that `mise.toml` pins and sets `core.hooksPath` to `hooks/git`. The commit hook needs `python3` on the path. Turn on commit signing with `git config commit.gpgsign true`: the check `commit-signatures` fails for a commit that GitHub does not report as verified.

## Checks

```sh
task check
```

`task --list` names every check. CI runs one job per check, named like the check, and each job runs the task of that name. The `commit-signatures` job runs independently on every workflow run. The `affected` job selects the other checks by matching changed paths against `.github/affected-checks.json`. On pushes to `main` and release pull requests from `release-me/main` in this repository, `affected` selects all mapped checks. If `affected` fails, jobs ignore the path filter. Event conditions still apply. The `commit-signoff` and `commit-subjects` jobs run only on pull requests.

## Commits and pull requests

The rules are the skills `commit` and `pull-request`: Conventional Commit, signed, signed off, squash merge. The checks `commit-subjects`, `commit-signoff` and `commit-signatures` enforce the first three.

## Package

Keep mise and python3 on PATH. Setup installs the locked uv environment. The producer runs `uv run --locked oc-checks` from source. Run `task check:commit-subjects BASE=origin/main HEAD=HEAD` to select a range. The sign-off task accepts the same variables.

Run `task check:package-lint` for Ruff, `task check:package-types` for strict mypy and `task check:package-test` for pytest. The scripts keep their own lint and unittest tasks. Dependency review runs on pull requests.

Use `task check:release-build` to check the lock, build the wheel and source distribution, start the wheel through uvx and test the executable archive in `dist/`. For a local wheel installation, run `uv build` then `uv tool install dist/*.whl` with one wheel in that directory.

## Release

Squash merges supply the changelog entries. The owner reviews the version and merges the release pull request that release-me opens on main. Before 1.0, a breaking change raises the minor version. Leave 1.0 to an explicit owner decision.

Keep the `# release-me: version` comment on the editable package version in `uv.lock` when refreshing dependencies. The release updates this line and `project.version` together.

The push workflow builds from the release commit, signs SHA256SUMS with keyless cosign, attests the archive and checksums, and uploads all three files to a draft. Only the publish job makes the draft public. To finish after a failure, rerun failed jobs in that run. Verify the published download using the README before adoption.

## Workflow inputs

Set the App client ID in the organization variable `GH_APP_RELEASE_CLIENT_ID` and its private key in the organization secret `GH_APP_RELEASE_PRIVATE_KEY`. Repository settings can override them. The App needs write access to contents, issues and pull requests. Without the variable the release job skips. The first run creates missing release labels. GitHub provides the workflow token and the event inputs described in the README. The assets job needs permission to mint an identity token and write attestations.
