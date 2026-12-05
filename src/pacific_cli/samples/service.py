"""Listing the sample documents shipped in the package, and copying them out."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from pacific_cli.auth.types import PacificCliError
from pacific_cli.samples.config import (
    PACIFIC_CLI_SAMPLES,
    PACIFIC_CLI_SAMPLES_PACKAGE,
    PACIFIC_CLI_SAMPLES_RESOURCE_DIR,
)
from pacific_cli.samples.types import PacificCliSample, PacificCliSamplesCopied


class PacificCliSampleService:
    """The sample catalog, read from the installed package."""

    def list_samples(self) -> tuple[PacificCliSample, ...]:
        return PACIFIC_CLI_SAMPLES

    def copy(self, directory: Path, *, overwrite: bool) -> PacificCliSamplesCopied:
        """Write every sample into ``directory``, creating it.

        Refuses before writing anything when a sample's file is already there,
        unless ``overwrite``.
        """
        targets = [directory / sample.file_name for sample in PACIFIC_CLI_SAMPLES]
        existing = [target for target in targets if target.exists()]
        if existing and not overwrite:
            raise PacificCliError(
                f"Already there: {', '.join(map(str, existing))}. "
                "Pass --overwrite to replace them."
            )
        directory.mkdir(parents=True, exist_ok=True)
        source = files(PACIFIC_CLI_SAMPLES_PACKAGE) / PACIFIC_CLI_SAMPLES_RESOURCE_DIR
        for sample, target in zip(PACIFIC_CLI_SAMPLES, targets, strict=True):
            target.write_bytes((source / sample.file_name).read_bytes())
        return PacificCliSamplesCopied(directory=directory, files=targets)
