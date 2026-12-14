"""The one way a file that holds a secret is written: owner-only, whole, and into nothing somebody left ready."""

import os
import stat
from pathlib import Path

import pytest

from pacific_cli.files import PacificCliFileService


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_file_is_created_with_the_mode_asked_for_and_replaced_whole(
    tmp_path: Path,
) -> None:
    path = tmp_path / "credentials.json"

    PacificCliFileService.replace(path, text="first\n", mode=0o600)
    PacificCliFileService.replace(path, text="second\n", mode=0o600)

    assert path.read_text(encoding="utf-8") == "second\n"
    assert _mode(path) == 0o600
    assert [entry.name for entry in tmp_path.iterdir()] == ["credentials.json"]


def test_a_file_that_was_readable_by_others_is_owner_only_once_replaced(
    tmp_path: Path,
) -> None:
    path = tmp_path / "credentials.json"
    path.write_text("old", encoding="utf-8")
    path.chmod(0o644)

    PacificCliFileService.replace(path, text="new", mode=0o600)

    assert _mode(path) == 0o600
    assert path.read_text(encoding="utf-8") == "new"


def test_a_write_that_fails_leaves_the_old_file_and_no_copy_of_the_new_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "credentials.json"
    PacificCliFileService.replace(path, text="old", mode=0o600)

    def refuse(source: Path, target: Path) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="the disk is full"):
        PacificCliFileService.replace(path, text="sk_new_secret", mode=0o600)
    monkeypatch.undo()

    assert path.read_text(encoding="utf-8") == "old"
    assert [entry.name for entry in tmp_path.iterdir()] == ["credentials.json"]


def test_two_writes_do_not_stage_under_the_same_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name is random, not the process id: nobody can leave something ready under it."""
    staged: list[str] = []
    replace = os.replace

    def recording(source: Path, target: Path) -> None:
        staged.append(Path(source).name)
        replace(source, target)

    monkeypatch.setattr(os, "replace", recording)
    path = tmp_path / "credentials.json"

    PacificCliFileService.replace(path, text="one", mode=0o600)
    PacificCliFileService.replace(path, text="two", mode=0o600)

    assert len(set(staged)) == 2
    assert all(str(os.getpid()) not in name for name in staged)
    assert all(
        name.startswith(".credentials.json.") and name.endswith(".tmp")
        for name in staged
    )


def test_nothing_is_written_into_a_file_or_link_left_under_the_staging_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("secrets.token_hex", lambda size: "00" * size)
    elsewhere = tmp_path / "somebody-elses.txt"
    elsewhere.write_text("", encoding="utf-8")
    (tmp_path / ".credentials.json.0000000000000000.tmp").symlink_to(elsewhere)
    path = tmp_path / "credentials.json"

    with pytest.raises(FileExistsError):
        PacificCliFileService.replace(path, text="sk_secret", mode=0o600)

    assert elsewhere.read_text(encoding="utf-8") == ""
    assert not path.exists()
