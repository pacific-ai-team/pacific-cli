"""``pacific samples``: list the sample documents, and copy them out to upload."""

from __future__ import annotations

import shlex
from pathlib import Path

import click
from pydantic import TypeAdapter
from rich.console import Console
from rich.table import Table

from pacific_cli.samples.config import PACIFIC_CLI_SAMPLES_DEFAULT_DIR
from pacific_cli.samples.service import PacificCliSampleService
from pacific_cli.samples.types import PacificCliSample

_SAMPLE_LIST = TypeAdapter(tuple[PacificCliSample, ...])


@click.group("samples")
def samples_group() -> None:
    """Sample documents to try Pacific with, shipped with the CLI.

    The same files the docs at docs.pacific.app use; they need no sign-in.
    """


@samples_group.command("list")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
def samples_list(as_json: bool) -> None:
    """The sample documents and what each one is."""
    samples = PacificCliSampleService().list_samples()
    if as_json:
        click.echo(_SAMPLE_LIST.dump_json(samples, indent=2))
        return
    table = Table(box=None)
    table.add_column("file", no_wrap=True)
    table.add_column("what it is")
    for sample in samples:
        table.add_row(sample.file_name, sample.description)
    Console().print(table)


@samples_group.command("copy")
@click.argument(
    "directory",
    type=click.Path(file_okay=False, path_type=Path),
    default=PACIFIC_CLI_SAMPLES_DEFAULT_DIR,
)
@click.option("--overwrite", is_flag=True, help="Replace sample files already there")
def samples_copy(directory: Path, overwrite: bool) -> None:
    """Write the sample documents to DIRECTORY (default: ./pacific-samples).

    Prints each file written, then the command that uploads them.
    """
    copied = PacificCliSampleService().copy(directory, overwrite=overwrite)
    for path in copied.files:
        click.echo(path)
    upload = (
        f"pacific documents upload {shlex.quote(str(copied.directory))}/*.pdf "
        "-l board -a deal_stage=diligence --wait"
    )
    click.echo(f"\nUpload them with:\n\n  {upload}", err=True)
