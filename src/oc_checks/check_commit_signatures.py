# SPDX-License-Identifier: Apache-2.0


from __future__ import annotations

import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, cast

PAGE = 100
# The most commits of a pull request that GitHub lists.
LIMIT = 250
# Tries of the request for one page. The pause between them starts here and doubles: 2, 4 seconds.
ATTEMPTS = 3
PAUSE_SECONDS = 2.0
Fetch = Callable[[str], object]
SHA = re.compile("[0-9a-f]{40}")


@dataclass(frozen=True)
class Commit:
    sha: str
    verified: bool
    reason: str


def parse(entry: object) -> Commit:
    if not isinstance(entry, dict):
        raise ValueError
    sha = entry.get("sha")
    commit = entry.get("commit")
    if not isinstance(sha, str) or not SHA.fullmatch(sha) or not isinstance(commit, dict):
        raise ValueError
    verification = commit.get("verification")
    if verification is None:
        return Commit(sha, False, "missing verification")
    if not isinstance(verification, dict):
        raise ValueError
    reason = verification.get("reason")
    return Commit(
        sha,
        verification.get("verified") is True,
        reason
        if reason in ("unsigned", "invalid", "expired_key", "unknown_key", "gpgverify_error")
        else "unknown",
    )


def github(request: urllib.request.Request, timeout: int) -> BinaryIO:
    # Redirects must never forward the authorization header.
    return cast(BinaryIO, urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def retryable(error: OSError | http.client.HTTPException) -> bool:
    """Whether a failed request may work on another try: a 5xx answer or a network error."""
    # HTTPError is a URLError and an OSError, so it is checked first: a 4xx is not tried again.
    if isinstance(error, urllib.error.HTTPError):
        return 500 <= error.code < 600
    return True


def fetch_page(
    url: str,
    token: str,
    open_url: Callable[..., BinaryIO] = github,
    sleep: Callable[[float], None] = time.sleep,
) -> object:
    request = urllib.request.Request(  # noqa: S310 - run restricts the API host and scheme.
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    pause = PAUSE_SECONDS
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with open_url(request, timeout=30) as response:
                return json.load(response)
        except (OSError, http.client.HTTPException) as error:
            if attempt == ATTEMPTS or not retryable(error):
                raise
            print(
                f"check commit signatures: request failed, "
                f"attempt {attempt} of {ATTEMPTS}, next one in {pause:g} seconds",
                file=sys.stderr,
            )
            sleep(pause)
            pause *= 2
    raise AssertionError("unreachable")


def list_commits(api: str, repository: str, number: int, fetch: Fetch) -> list[Commit]:
    """Returns every commit of the pull request, page by page."""
    commits: list[Commit] = []
    page = 1
    while True:
        url = f"{api}/repos/{repository}/pulls/{number}/commits?per_page={PAGE}&page={page}"
        batch = fetch(url)
        if not isinstance(batch, list) or len(batch) > PAGE or len(commits) + len(batch) > LIMIT:
            raise ValueError
        commits.extend(parse(item) for item in batch)
        if len(batch) < PAGE:
            return commits
        page += 1


def unverified(commits: list[Commit]) -> list[str]:
    """Returns one line per commit GitHub does not report as verified."""
    return [
        f"{c.sha[:12]}: not verified, GitHub says {c.reason}. Sign and push again."
        for c in commits
        if not c.verified
    ]


def mismatch(commits: list[Commit], head: str, count: int) -> str:
    """Why the listed commits are not those of the event, or an empty string."""
    if count > LIMIT:
        return (
            f"the pull request has {count} commits and GitHub lists only {LIMIT}: "
            "squash commits or split the pull request"
        )
    if len(commits) != count or len({c.sha for c in commits}) != count or commits[-1].sha != head:
        return (
            f"GitHub lists {len(commits)} commits, the event has {count} with the head "
            f"{head[:12]}: the pull request changed, see the run of its newest commit or "
            "push again"
        )
    return ""


def read_event(path: str) -> tuple[int, str, int] | None:
    """The number, the head and the commit count of the pull request of the event, or None."""
    try:
        pull_request = json.loads(Path(path).read_text(encoding="utf-8"))["pull_request"]
        number, head, count = (
            pull_request["number"],
            pull_request["head"]["sha"],
            pull_request["commits"],
        )
        if (
            type(number) is int
            and number > 0
            and type(count) is int
            and count > 0
            and isinstance(head, str)
            and SHA.fullmatch(head)
        ):
            return number, head, count
        return None
    except OSError, ValueError, KeyError, TypeError, RecursionError:
        return None


def cannot_check(reason: str) -> int:
    print(f"check commit signatures: {reason}", file=sys.stderr)
    return 2


def run(environment: Mapping[str, str], fetch: Fetch | None = None) -> int:
    if environment.get("GITHUB_EVENT_NAME") != "pull_request":
        print("check commit signatures: skipped, this is not a pull request run")
        return 0
    event = read_event(environment.get("GITHUB_EVENT_PATH", ""))
    if event is None:
        return cannot_check("cannot read the pull request from the event")
    number, head, count = event
    token = environment.get("GITHUB_TOKEN", "")
    repository = environment.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        return cannot_check("GITHUB_TOKEN or GITHUB_REPOSITORY is not set")
    api = environment.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if api != "https://api.github.com" or not re.fullmatch(
        r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", repository
    ):
        return cannot_check("use https://api.github.com and owner/repository")
    if count > LIMIT:
        return cannot_check(mismatch([], head, count))
    if fetch is None:

        def fetch(url: str) -> object:
            return fetch_page(url, token)

    try:
        commits = list_commits(api, repository, number, fetch)
    except OSError, http.client.HTTPException, ValueError, RecursionError:
        return cannot_check("cannot read the commits: check API access and retry")
    reason = mismatch(commits, head, count)
    if reason:
        return cannot_check(reason)
    problems = unverified(commits)
    for problem in problems:
        print(f"check commit signatures: {problem}", file=sys.stderr)
    return 1 if problems else 0
