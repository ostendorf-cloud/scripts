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

## Chart checks

Run `task check:chart-install` with Docker or set `ENGINE=podman`. The task uses `.tmp/helm-plugins` for the unit tests. It needs a disposable host with privileged container access. The fixture generates a sample value, reads it back through a pod and requires a fresh successful test pod before and after upgrade. A second run removes the hook on upgrade and must fail verification. Both runs check that the container, volumes and private configuration are gone.

To refresh helm-unittest, verify the upstream release and compare the SHA-256 of each Linux and macOS archive for amd64 and arm64 with the upstream checksums. Inspect the manifest and executable names. Update `VERSION` and all four entries in `DIGESTS` together in `src/oc_checks/install_helm_plugin.py`. Run `task check:package-test` and `task check:chart-install` with a fresh work directory, then repeat setup offline. Keep the k3s tag and digest together in `K3S_IMAGE` so the custom manager in `renovate.json` can update both.

## Release

Squash merges supply the changelog entries. The owner reviews the version and merges the release pull request that release-me opens on main. Before 1.0, a breaking change raises the minor version. Leave 1.0 to an explicit owner decision.

Keep the `# release-me: version` comment on the editable package version in `uv.lock` when refreshing dependencies. The release updates this line and `project.version` together.

The push workflow builds from the release commit, signs SHA256SUMS with keyless cosign, attests the archive and checksums, and uploads all three files to a draft. Only the publish job makes the draft public. To finish after a failure, rerun failed jobs in that run. Verify the published download using the README before adoption.

## Which release checks can share code

Start with comparisons that need only text. Mistaking a denied lookup for absence can lead to an overwrite. Successful verification skips signing. Treating an ambiguous verification failure as evidence that a digest is unsigned can trigger signing. Keep both decisions with the caller until tests distinguish the evidence below.

### Extraction order

The comparison covers 20 pairs of `scripts/release.py` and `tests/test_release.py`. Test names refer to examples in those files. Follow each `release:*` task in `Taskfile.yaml` to its job in `.github/workflows/release.yaml` to see which paths run in a release.

1. Share the comparison in `check_chart_versions` first. All 20 use `chart_versions` to read `version` and `appVersion` from top-level lines in `Chart.yaml`. Both must equal the version without the leading `v`. Keep the caller's choice of charts, including whether a second chart must exist at an older tag. Test missing fields and quoted values before sharing the reader. See `test_reads_both_versions` and `test_a_chart_without_versions_is_refused`.
2. Share only the matching rules that callers have in common. `version_from_tag` matches the whole tag and strips `v`, as in `test_a_release_tag_gives_its_version`. Most accept three numeric parts and an optional prerelease. One checks numeric and prerelease components more strictly and limits the tag to 129 characters. Another reserves `-main.`. Test leading zeros, the length boundary and reserved versions against each caller before moving any parsing.
3. Next compare recorded lookup results from the same tool and operation. Require one valid digest where the caller expects one. Keep build metadata, registry inspection and Helm output distinct. See `test_the_metadata_needs_a_digest` and `test_a_lookup_without_exactly_one_digest_changes_nothing`. Sixteen scripts narrow the missing result to messages such as a tagged registry reference followed by `not found` or `HTTP 404`. Four also accept bare `not found` or `404`. A missing executable or a connection reset for version `1.2.404` must stop the check. See `test_any_other_error_stops_the_run`. Resolve these differences before sharing a classifier.

### Decisions in the caller

| Stage | Caller inputs and operation | Failure or retry evidence |
| --- | --- | --- |
| Release preflight | `release:verify` calls `verify_tag`. Git checks that the tag commit is an ancestor of `origin/main`. Git reads the chart at that tag. Two callers resolve the tag to a commit first. One also compares `package_version` from that commit's `package.json`. | Reject a different version even if the working tree matches. See `test_release_versions_are_read_at_the_validated_commit` and `test_a_tag_off_main_fails`. |
| Manual retry | A new release takes its tag from the release job. Ten workflows also call `release:verify-release` on a manual retry. The separate job can see drafts with contents write access. It checks the exact tag in the release list. | Stop if the required listing fails or lacks the tag. See `test_a_tag_without_a_release_fails`. A helper with an optional check does not imply a manual workflow exists. |
| Main build | One caller's `build_version` accepts a release tag or an explicit main build. `main_version` turns chart version `1.2.3`, run `42` and a full revision starting with `abcdef0` into `1.2.4-main.42.gabcdef0`. It requires a positive run number and 40 lowercase hex digits. | Reject conflicting inputs or a revision other than the main tip. See `test_a_build_with_both_versions_fails_with_one` and `test_a_commit_that_is_not_the_head_of_main_is_refused`. The caller packages a chart copy for this build. |
| Candidate image | In `release-candidate.yaml`, `candidate_tag` requires HEAD to equal the main tip. It prefixes the first 12 hash characters with `candidate-`. `image_tag` checks the workflow before accepting either kind of tag. | Reject a release tag here and a candidate tag in a release. Candidate image jobs have package write access without identity token write access. See `test_the_manifest_of_a_candidate_is_tagged_and_not_signed`. |
| Local build | The caller chooses the image, build file and revision. Local `release_image` builds where available. Without publication, `release_chart` checks the local chart and runs Helm package. | A mismatch stops before packaging. See `test_a_chart_that_does_not_match_the_tag_is_never_packaged` and `test_only_a_local_build_runs`. |
| Platform and manifest | Thirteen workflows split `release_image_platform` and `release_image_manifest`. Platform jobs push by digest with package write access. The manifest job also has identity token write access. It joins the architecture digests under the version tag. See `test_the_manifest_has_both_digests_and_one_tag_and_is_signed`. One more workflow uses `release_image` for the platform step. Five delegate image publication to `common-image.yaml`. One runs a combined image job with `PUBLISH=true`. Count each workflow by its publication job. A caller can keep a local `release:image` task and still delegate publication. | Check for an existing version before building and again before creating the index. Stop on missing or malformed inputs for a new index. See `test_a_missing_empty_or_malformed_digest_stops_before_anything_is_created`. Some callers also inspect the index. See `test_an_index_that_misses_a_platform_is_not_signed`. |
| Chart upload | The chart job has package and identity token write access. `release_chart` tries a versioned Helm pull first. After absence, 18 scripts repeat the lookup after a failed push with a wait of 15 seconds. Two retry `push_chart` directly after 5 seconds. Both allow three push attempts. | A push can create or replace a tag before the caller learns the result. It cannot test for absence. See `test_a_refused_first_push_is_tried_again_after_a_wait`. Before sharing retry logic, test a lost reply followed by a successful pull and forbid a second push. |
| Draft publication | The owner approves by merging the release pull request. The release-me process tags the commit. The publish job waits for the caller's required images, charts and any assets. `publish_release` makes the draft public. Most jobs use contents write access. One uses an App token with a read-only job token. | Leave the draft private on failure. See `test_publish_waits_for_all_indexes_and_chart` and `test_incomplete_or_corrupt_draft_stays_private`. Keep asset comparisons, stable tag promotion and cleanup local. Infrastructure controls rollout. |

`require_workflow` checks GitHub Actions and the workflow name. One guard also checks for a push or manual dispatch on main. Keep job conditions and permissions in each workflow. Selecting all checks for a release pull request grants no release authority.

`registry_path` lowercases the owner and package path. The caller chooses the registry, image names and chart paths such as `charts/sample`. For a denial, `lookup` can ask `package_exists` about the URL-encoded package path in the organization's container package API. The owner controls package visibility. A reader that cannot see a private package cannot establish absence from a hidden result.

`is_signed` checks the immutable digest with cosign. `signer_identity` names the caller's repository and `.github/workflows/release.yaml` on `refs/heads/main`. The issuer must be the GitHub Actions OIDC issuer. All 20 scripts group `no matching signatures` with `no signatures found`. The former alone cannot distinguish a wrong identity from an unsigned digest. Keep signing local. Some callers sign an existing unsigned digest on retry. One requires evidence that this run built the index or packaged the chart. See `test_an_index_that_this_run_did_not_build_is_not_signed` and `test_a_chart_this_run_did_not_package_stops`.

### Worked examples

These examples use fictional inputs and recorded answers. No example or shared check signs, pushes or publishes. The last column names existing caller tests or a gap to cover before extraction.

| Input and fake response | Expected decision | Forbidden effect | Evidence |
| --- | --- | --- | --- |
| `v1.2.3` on main, tagged package and both chart fields equal `1.2.3` | Pass validation | Start a build from the check | `test_a_tag_on_main_with_a_matching_chart_passes`, `test_release_versions_are_read_at_the_validated_commit` |
| Same tag, package or chart says `1.2.2` | Stop | Package the chart | `test_a_package_that_does_not_match_the_tag_is_refused`, `test_a_chart_with_one_wrong_version_is_refused` |
| Release tag and explicit main version together | Stop | Choose one and build | `test_a_build_with_both_versions_fails_with_one` |
| Manual retry requires a release, list lacks the tag | Stop | Create a release | `test_a_manual_run_needs_a_release_for_the_tag` |
| Version lookup returns one digest | Keep the digest for verification | Overwrite the version | `test_a_published_chart_is_never_pushed_again` |
| Registry reports `manifest unknown` | Report missing | Probe by pushing | `test_only_not_found_counts_as_absent` |
| Registry denies access, API confirms package absence with HTTP 404 and known visibility | Follow the caller's missing path | Create the package from the check | `test_denied_counts_as_absent_only_when_the_package_does_not_exist` |
| Registry denies access, API finds the package | Stop | Retry as a write | `test_a_denied_answer_for_an_existing_package_pushes_nothing` |
| Denial with no API check, API failure or uncertain visibility | Stop | Infer absence | `test_denied_without_a_check_is_an_error`. Gap for API failure and hidden packages |
| Helm connection fails | Stop | Upload the chart | `test_an_unclear_lookup_pushes_nothing` |
| Digest verifies for the expected identity and issuer | Skip signing | Sign again | `test_a_signed_digest_is_left_alone` |
| Verifier explicitly reports no signatures | Report unsigned to the caller | Authorize signing | `test_an_unsigned_digest_is_signed` covers the caller's action |
| Wrong identity or issuer, ambiguous match failure or unavailable verification service | Stop | Treat as unsigned | `test_another_signature_error_stops_the_run` covers service failure. Gap for identity, issuer and ambiguous results |

### Package prerequisites

Use only the Python standard library at runtime in `oc-checks`. `pyproject.toml` supplies one version. `scripts/build_archive.py` builds the executable archive from the tested wheel and checks its version. Follow the README to verify and pin a compatible release before adding settings. Older versions can reject an unknown section in `src/oc_checks/settings.py` even when another check reads the file.

Keep consumer paths in the caller's `checks.toml`. `src/oc_checks/cli.py` finds the Git root from the caller's working directory. Reuse the temporary checkout and fake commands from `test_image_root_and_names` and `test_image_invalid` in `tests/package/test_cli.py`. Assert that failures start no write commands. Container cleanup and the image run timeout belong to that check alone. Any new public interface needs separate approval.

## Workflow inputs

Set the App client ID in the organization variable `GH_APP_RELEASE_CLIENT_ID` and its private key in the organization secret `GH_APP_RELEASE_PRIVATE_KEY`. Repository settings can override them. The App needs write access to contents, issues and pull requests. Without the variable the release job skips. The first run creates missing release labels. GitHub provides the workflow token and the event inputs described in the README. The assets job needs permission to mint an identity token and write attestations.
