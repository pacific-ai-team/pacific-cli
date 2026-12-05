"""The sample catalog and where its files live in the package."""

from __future__ import annotations

from pathlib import Path

from pacific_cli.samples.types import PacificCliSample

#: The package directory holding the sample files (read with importlib.resources).
PACIFIC_CLI_SAMPLES_PACKAGE = "pacific_cli.samples"
PACIFIC_CLI_SAMPLES_RESOURCE_DIR = "files"

#: Where ``pacific samples copy`` writes when no directory is given.
PACIFIC_CLI_SAMPLES_DEFAULT_DIR = Path("pacific-samples")

#: The documents docs.pacific.app uses (its public/samples, also offered there as
#: pacific-samples.zip). Every file in ``files/`` is listed here, and only those.
PACIFIC_CLI_SAMPLES: tuple[PacificCliSample, ...] = (
    PacificCliSample(
        file_name="helios-ridge-q3-2026-update.pdf",
        description="Helios Ridge's Q3 2026 update to lenders (1 page; the Quickstart's document)",
    ),
    PacificCliSample(
        file_name="northwind-freight-q3-2026-update.pdf",
        description="Northwind Freight's Q3 2026 update to lenders (1 page; Covenant watch)",
    ),
    PacificCliSample(
        file_name="helios-ridge-q3-2026-compliance-certificate.pdf",
        description="Helios Ridge's Q3 2026 compliance certificate (1 page; Covenant watch, Monitors)",
    ),
    PacificCliSample(
        file_name="acme-vendor-agreement.pdf",
        description="A master services agreement between Acme and Northwind Freight (2 pages; Model quickstart)",
    ),
)
