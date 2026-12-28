"""The pairing rule and the paired-file fetch, against a local repository standing in for the remote."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import paired_ref as paired_ref_module
import paired_server_files as paired_server_files_module
import pytest
from paired_ref import PAIRED_TOKEN_ENV, paired_ref, remote_url
from paired_server_files import (
    SERVER_DIRECTORIES,
    SERVER_FILES,
    PairedFilesError,
    copy_from_checkout,
    fetch_at_ref,
)

_GIT_TIMEOUT_SECONDS = 30
_FIXTURE = "mint_api_key.json"
_TOKEN = "ghs_paired_token_never_printed"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=_GIT_TIMEOUT_SECONDS,
    )


def _commit(repo: Path, message: str) -> None:
    _git(
        repo,
        "-c",
        "user.email=ci@example.invalid",
        "-c",
        "user.name=ci",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        message,
    )


def _server_tree(root: Path) -> None:
    """Every file the CLI pairs against, as pacific-server lays them out."""
    for relative in SERVER_FILES:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("{}\n", encoding="utf-8")
    for directory in SERVER_DIRECTORIES:
        (root / directory / "r2").mkdir(parents=True)
        (root / directory / "r2" / _FIXTURE).write_text("{}\n", encoding="utf-8")


@pytest.fixture
def server(tmp_path: Path) -> Path:
    """main without the paired files; matt/release-2 with them.

    Served as GitHub serves it: a blob-less fetch arrives without file
    contents, and each one read is fetched by its id.
    """
    repo = tmp_path / "pacific-server"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "uploadpack.allowFilter", "true")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    _commit(repo, "seed")
    _git(repo, "switch", "-q", "-c", "matt/release-2")
    _server_tree(repo)
    _git(repo, "add", ".")
    _commit(repo, "contract")
    _git(repo, "switch", "-q", "main")
    return repo


def test_a_branch_the_other_repository_has_pairs_with_itself(server: Path) -> None:
    assert paired_ref(url=server.as_uri(), branch="matt/release-2") == "matt/release-2"


def test_a_branch_it_lacks_pairs_with_main(server: Path) -> None:
    assert paired_ref(url=server.as_uri(), branch="matt/only-here") == "main"


def test_no_branch_and_main_pair_with_main(server: Path) -> None:
    assert paired_ref(url=server.as_uri(), branch=None) == "main"
    assert paired_ref(url=server.as_uri(), branch="main") == "main"


def test_an_unreadable_remote_raises_rather_than_answering_main(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        paired_ref(url=(tmp_path / "missing").as_uri(), branch="matt/release-2")


def test_the_token_goes_in_the_url_only_when_set() -> None:
    assert remote_url("pacific-server", token=None) == (
        "https://github.com/pacific-ai-team/pacific-server.git"
    )
    assert remote_url("pacific-server", token="t0k").startswith(
        "https://x-access-token:t0k@github.com/"
    )


def test_the_paired_files_are_fetched_at_the_ref(server: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"

    copied = fetch_at_ref(url=server.as_uri(), ref="matt/release-2", out=out)

    fixture = f"{SERVER_DIRECTORIES[0]}/r2/{_FIXTURE}"
    assert sorted(copied) == sorted([*SERVER_FILES, fixture])
    assert all((out / relative).is_file() for relative in copied)


def test_a_file_missing_at_the_ref_names_the_ref(server: Path, tmp_path: Path) -> None:
    with pytest.raises(PairedFilesError, match="at main"):
        fetch_at_ref(url=server.as_uri(), ref="main", out=tmp_path / "out")


def test_a_checkout_is_copied_as_it_stands(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    _server_tree(checkout)

    copied = copy_from_checkout(checkout, out=tmp_path / "out")

    assert len(copied) == len(SERVER_FILES) + 1
    (checkout / SERVER_FILES[1]).unlink()
    with pytest.raises(PairedFilesError, match="policy.v1alpha1"):
        copy_from_checkout(checkout, out=tmp_path / "again")


def _timing_out(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
    raise subprocess.TimeoutExpired(command, timeout=60)


def test_a_timed_out_ls_remote_never_prints_the_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(PAIRED_TOKEN_ENV, _TOKEN)
    monkeypatch.setattr(paired_ref_module.subprocess, "run", _timing_out)
    monkeypatch.setattr(
        sys,
        "argv",
        ["paired_ref.py", "--repo", "pacific-server", "--branch", "matt/release-2"],
    )

    with pytest.raises(SystemExit) as exited:
        paired_ref_module.main()

    printed = capsys.readouterr()
    assert exited.value.code == 1
    assert "did not answer" in printed.err
    assert _TOKEN not in printed.err + printed.out
    assert "ls-remote --heads" not in printed.err


def test_a_timed_out_fetch_never_names_the_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paired_server_files_module.subprocess, "run", _timing_out)
    url = remote_url("pacific-server", token=_TOKEN)

    with pytest.raises(PairedFilesError) as refused:
        fetch_at_ref(url=url, ref="main", out=tmp_path / "out")

    assert _TOKEN not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__
