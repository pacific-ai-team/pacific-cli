"""Copy the pacific-server files the CLI pairs against, at the paired server ref.

    python scripts/paired_server_files.py --out DIR [--ref REF]

Writes each file under ``DIR`` at its path in pacific-server, so ``DIR`` reads
like a checkout of it: the customer API spec the CLI's contract is trimmed
from, the policy schema the server validates with, and the request fixtures
the CLI's own request builders must reproduce. ``REF`` defaults to the paired
ref (``paired_ref.py``). With ``PACIFIC_SERVER_DIR`` set, the files are read
from that working tree instead of fetched, which is how a change not yet
pushed to pacific-server is checked. A file missing at the ref is an error
that names the file and the ref. Standard library only; the token in
``PAIRED_REPO_TOKEN`` is never printed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from paired_ref import (
    PAIRED_BRANCH_ENV,
    PAIRED_GIT_TIMEOUT_SECONDS,
    PAIRED_TOKEN_ENV,
    current_branch,
    git_environment,
    paired_ref,
    remote_url,
)

SERVER_REPO = "pacific-server"
SERVER_DIR_ENV = "PACIFIC_SERVER_DIR"
#: Each file the CLI pairs against, at its path in pacific-server.
SERVER_FILES = (
    "docs/api/public_api_openapi.json",
    "docs/api/policy.v1alpha1.schema.json",
)
#: Each directory copied whole: the requests this CLI's releases send.
SERVER_DIRECTORIES = ("pacific/testing/client_contract/requests/cli",)


class PairedFilesError(RuntimeError):
    """A file the CLI pairs against is not where it should be."""


def _redacted(text: str) -> str:
    token = os.environ.get(PAIRED_TOKEN_ENV)
    return text.replace(token, "[token]") if token else text


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """One git command; a timeout or a git that cannot run names neither the
    command nor its URL, which may carry the token."""
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            check=False,
            timeout=PAIRED_GIT_TIMEOUT_SECONDS,
            env=git_environment(),
        )
    except subprocess.TimeoutExpired:
        raise PairedFilesError(
            f"git {args[0]} did not finish within {PAIRED_GIT_TIMEOUT_SECONDS}s"
        ) from None
    except OSError as error:
        raise PairedFilesError(
            f"git {args[0]} could not be run ({type(error).__name__})"
        ) from None


def copy_from_checkout(checkout: Path, *, out: Path) -> list[str]:
    """Each paired file from a pacific-server working tree; the paths copied."""
    copied: list[str] = []
    for relative in SERVER_FILES:
        source = checkout / relative
        if not source.is_file():
            raise PairedFilesError(f"{relative} is not in {checkout}")
        copied.append(relative)
    for directory in SERVER_DIRECTORIES:
        found = sorted(
            path.relative_to(checkout).as_posix()
            for path in (checkout / directory).rglob("*")
            if path.is_file()
        )
        if not found:
            raise PairedFilesError(f"{directory}/ is empty or missing in {checkout}")
        copied.extend(found)
    for relative in copied:
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkout / relative, target)
    return copied


def fetch_at_ref(*, url: str, ref: str, out: Path) -> list[str]:
    """Each paired file of the repository at ``url``, at ``ref``; the paths copied.

    A shallow, blob-less fetch: only the files read are downloaded.
    """
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        for args in (
            ("init", "-q"),
            ("remote", "add", "origin", url),
            ("fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", ref),
        ):
            done = _git(work, *args)
            if done.returncode != 0:
                raise PairedFilesError(
                    f"git {args[0]} failed for {SERVER_REPO} at {ref} "
                    f"(exit {done.returncode}): "
                    + _redacted(done.stderr.decode(errors="replace").strip())
                )
        wanted = list(SERVER_FILES)
        for directory in SERVER_DIRECTORIES:
            listed = _git(
                work, "ls-tree", "-r", "--name-only", "FETCH_HEAD", "--", directory
            )
            found = listed.stdout.decode().split()
            if listed.returncode != 0 or not found:
                raise PairedFilesError(
                    f"{directory}/ is empty or missing in {SERVER_REPO} at {ref}"
                )
            wanted.extend(found)
        for relative in wanted:
            shown = _git(work, "show", f"FETCH_HEAD:{relative}")
            if shown.returncode != 0:
                raise PairedFilesError(f"{relative} is not in {SERVER_REPO} at {ref}")
            target = out / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(shown.stdout)
        return wanted


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="Where to write")
    parser.add_argument("--ref", default=None, help="Defaults to the paired ref")
    args = parser.parse_args()
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    checkout = os.environ.get(SERVER_DIR_ENV)
    try:
        if checkout:
            copied = copy_from_checkout(Path(checkout), out=out)
            source = f"{checkout} ({SERVER_DIR_ENV})"
        else:
            url = remote_url(SERVER_REPO, token=os.environ.get(PAIRED_TOKEN_ENV))
            ref = args.ref or paired_ref(
                url=url,
                branch=os.environ.get(PAIRED_BRANCH_ENV) or current_branch(),
            )
            copied = fetch_at_ref(url=url, ref=ref, out=out)
            source = f"{SERVER_REPO} at {ref}"
    except (PairedFilesError, RuntimeError) as error:
        print(f"{SERVER_REPO}: {error}", file=sys.stderr)
        sys.exit(1)
    except (subprocess.SubprocessError, OSError) as error:
        # Its text quotes the command, which may hold the token-bearing URL.
        print(f"{SERVER_REPO}: git failed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)
    print(f"Copied {len(copied)} files from {source} to {out}")


if __name__ == "__main__":
    main()
