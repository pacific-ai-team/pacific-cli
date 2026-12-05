"""The sample catalog matches the files the package ships, and copying them never clobbers by surprise."""

from importlib.resources import files
from pathlib import Path

import pytest

from pacific_cli.auth.types import PacificCliError
from pacific_cli.samples.config import (
    PACIFIC_CLI_SAMPLES_PACKAGE,
    PACIFIC_CLI_SAMPLES_RESOURCE_DIR,
)
from pacific_cli.samples.service import PacificCliSampleService

PACKAGED = files(PACIFIC_CLI_SAMPLES_PACKAGE) / PACIFIC_CLI_SAMPLES_RESOURCE_DIR


def test_the_catalog_lists_exactly_the_packaged_files() -> None:
    listed = [sample.file_name for sample in PacificCliSampleService().list_samples()]
    assert sorted(listed) == sorted(entry.name for entry in PACKAGED.iterdir())


def test_copy_writes_every_sample_byte_for_byte(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "pacific-samples"
    copied = PacificCliSampleService().copy(target, overwrite=False)
    assert copied.directory == target
    assert [path.name for path in copied.files] == [
        sample.file_name for sample in PacificCliSampleService().list_samples()
    ]
    for path in copied.files:
        assert path.read_bytes() == (PACKAGED / path.name).read_bytes()
        assert path.read_bytes().startswith(b"%PDF-")


def test_copy_refuses_before_writing_when_a_sample_is_already_there(
    tmp_path: Path,
) -> None:
    (tmp_path / "acme-vendor-agreement.pdf").write_bytes(b"mine")
    with pytest.raises(PacificCliError, match="acme-vendor-agreement.pdf.*--overwrite"):
        PacificCliSampleService().copy(tmp_path, overwrite=False)
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "acme-vendor-agreement.pdf"
    ]
    assert (tmp_path / "acme-vendor-agreement.pdf").read_bytes() == b"mine"


def test_overwrite_replaces_what_is_there(tmp_path: Path) -> None:
    (tmp_path / "acme-vendor-agreement.pdf").write_bytes(b"mine")
    PacificCliSampleService().copy(tmp_path, overwrite=True)
    assert (tmp_path / "acme-vendor-agreement.pdf").read_bytes() == (
        PACKAGED / "acme-vendor-agreement.pdf"
    ).read_bytes()


def test_copy_missing_keeps_what_is_there_and_writes_the_rest(tmp_path: Path) -> None:
    (tmp_path / "acme-vendor-agreement.pdf").write_bytes(b"mine")
    copied = PacificCliSampleService().copy_missing(tmp_path)
    assert copied.kept == [tmp_path / "acme-vendor-agreement.pdf"]
    assert len(copied.files) == 4
    assert all(path.is_file() for path in copied.files)
    assert (tmp_path / "acme-vendor-agreement.pdf").read_bytes() == b"mine"
