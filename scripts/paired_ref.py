"""The ref of another Pacific repository a branch here is paired with.

A pull request on branch B pairs with branch B of the other repository when
that repository has it, else with its main. A release that changes the server
and the CLI together is one branch name in each, so CI here checks the CLI
against the server's matching work rather than against a main that does not
have it yet. pacific-server carries the same rule in
``scripts/ci/paired_ref.py``; this is its copy, standard library only.

    python scripts/paired_ref.py --repo pacific-server [--branch B]

B defaults to ``GITHUB_HEAD_REF`` (a pull request's head branch in Actions),
then to the checkout's current branch. ``PAIRED_REPO_TOKEN``, when set, reads a
private repository; otherwise git's own credentials do. Prints the ref. A
remote that cannot be read is an error, never "no such branch".
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

PAIRED_DEFAULT_REF = "main"
PAIRED_OWNER_URL = "https://github.com/pacific-ai-team"
PAIRED_TOKEN_ENV = "PAIRED_REPO_TOKEN"
PAIRED_BRANCH_ENV = "GITHUB_HEAD_REF"
PAIRED_GIT_TIMEOUT_SECONDS = 60


def remote_url(repo: str, *, token: str | None) -> str:
    """The repository's https URL, carrying the token when there is one."""
    if token:
        return f"https://x-access-token:{token}@github.com/pacific-ai-team/{repo}.git"
    return f"{PAIRED_OWNER_URL}/{repo}.git"


def git_environment() -> dict[str, str]:
    """This process's environment, with git never stopping to ask for a password."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def current_branch() -> str | None:
    """The checkout's branch; None when detached."""
    out = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        timeout=PAIRED_GIT_TIMEOUT_SECONDS,
    ).stdout.strip()
    return None if out in ("", "HEAD") else out


def paired_ref(*, url: str, branch: str | None) -> str:
    """``branch`` when the repository at ``url`` has it, else main.

    A failed ``ls-remote`` raises: reading "unreachable" as "no such branch"
    would check a release against main and pass or fail for the wrong reason.
    The error never repeats ``url``, which may carry a token, nor the command
    holding it: a timeout's own exception quotes both, so it is not chained.
    """
    if not branch or branch == PAIRED_DEFAULT_REF:
        return PAIRED_DEFAULT_REF
    try:
        listed = subprocess.run(
            ["git", "ls-remote", "--heads", url, f"refs/heads/{branch}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=PAIRED_GIT_TIMEOUT_SECONDS,
            env=git_environment(),
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            "git ls-remote did not answer from the paired repository within "
            f"{PAIRED_GIT_TIMEOUT_SECONDS}s"
        ) from None
    except OSError as error:
        raise RuntimeError(
            f"git ls-remote could not be run ({type(error).__name__})"
        ) from None
    if listed.returncode != 0:
        raise RuntimeError(
            f"git ls-remote could not read the paired repository (exit {listed.returncode})"
        )
    return branch if listed.stdout.strip() else PAIRED_DEFAULT_REF


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="e.g. pacific-server")
    parser.add_argument("--branch", default=None, help="Defaults to GITHUB_HEAD_REF")
    parser.add_argument(
        "--url", default=None, help="Read this remote instead (tests, mirrors)"
    )
    args = parser.parse_args()
    branch = args.branch or os.environ.get(PAIRED_BRANCH_ENV) or current_branch()
    url = args.url or remote_url(args.repo, token=os.environ.get(PAIRED_TOKEN_ENV))
    try:
        print(paired_ref(url=url, branch=branch))
    except RuntimeError as error:
        print(f"{args.repo}: {error}", file=sys.stderr)
        sys.exit(1)
    except (subprocess.SubprocessError, OSError) as error:
        # Its text quotes the command, which may hold the token-bearing URL.
        print(f"{args.repo}: git failed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
