"""``pacific upload``, ``ls`` and ``job``: upload with policy metadata, follow the jobs, list what you can read."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliError
from pacific_cli.documents.config import (
    PACIFIC_CLI_NO_DOCUMENTS,
    PacificCliDocumentSettings,
)
from pacific_cli.documents.service import PacificCliDocumentService
from pacific_cli.documents.types import PacificCliJobId


@click.group("documents", hidden=True)
def documents_group() -> None:
    """Renamed: use `pacific upload`, `pacific ls` and `pacific job`."""


@click.command("upload")
@click.argument(
    "files",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--label",
    "-l",
    "labels",
    multiple=True,
    help="A label (repeatable); policies match it as resource.metadata.labels, lower-cased",
)
@click.option(
    "--attr",
    "-a",
    "attributes",
    multiple=True,
    metavar="KEY=VALUE",
    help="An attribute (repeatable; a key given twice keeps both values); "
    "policies match it as resource.metadata.<KEY>",
)
@click.option(
    "--wait",
    is_flag=True,
    help="Wait until each document is searchable, and print its id",
)
@click.option(
    "--skip-existing",
    is_flag=True,
    help="Skip a file already uploaded with the same name and labels, and stop "
    "before sending anything if one was uploaded with other labels (attributes "
    "are not compared: the documents list does not return them)",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def upload_command(
    runtime: PacificCliRuntime,
    files: tuple[Path, ...],
    labels: tuple[str, ...],
    attributes: tuple[str, ...],
    wait: bool,
    skip_existing: bool,
    as_json: bool,
) -> None:
    """Upload files with labels and attributes.

    Every file carries the same labels and attributes, which access policies
    check.

    \b
    pacific upload deck.pdf -l board -l refcode:r100 -a deal_stage=diligence --wait
    pacific upload *.pdf -l demo --skip-existing --wait   # safe to rerun
    """
    service = PacificCliDocumentService(
        runtime.client(), settings=PacificCliDocumentSettings()
    )
    metadata = service.metadata(labels=labels, attributes=attributes)
    to_upload = list(files)
    if skip_existing:
        plan = service.skip_existing(to_upload, metadata=metadata)
        # On stderr, so --json stays the jobs this run started.
        for item in plan.skipped:
            click.echo(
                f"Skipped {item.file_name}: already uploaded as document "
                f"{item.document_id}",
                err=True,
            )
        if plan.skipped and metadata.attributes.root:
            click.echo(
                "Attributes were not compared: the documents list does not return them.",
                err=True,
            )
        to_upload = plan.to_upload
        if not to_upload:
            click.echo("Nothing to upload.", err=True)
            if as_json:
                click.echo("[]")
            return
    started = service.upload(to_upload, metadata=metadata)
    if not wait:
        if as_json:
            click.echo(
                json.dumps([item.model_dump(mode="json") for item in started], indent=2)
            )
            return
        table = Table("file", "job", box=None)
        for item in started:
            table.add_row(item.file_name, item.job_id)
        Console().print(table)
        click.echo("Follow one with: pacific job JOB_ID")
        return
    jobs = service.wait_until_searchable([item.job_id for item in started])
    if as_json:
        click.echo(json.dumps([job.model_dump(mode="json") for job in jobs], indent=2))
    else:
        table = Table("file", "document", "status", "stage", "error", box=None)
        for item, job in zip(started, jobs, strict=True):
            table.add_row(
                item.file_name,
                str(job.resource_id) if job.resource_id is not None else "-",
                job.status.value,
                job.stage.value if job.stage is not None else "-",
                job.error or "",
            )
        Console().print(table)
    # Every result is printed first; then a script must not carry on as though
    # these documents were searchable.
    stopped = [
        item.file_name
        for item, job in zip(started, jobs, strict=True)
        if job.status.stopped_short
    ]
    if stopped:
        raise PacificCliError(
            f"{len(stopped)} of {len(jobs)} upload(s) failed or were cancelled: "
            f"{', '.join(stopped)}"
        )


@click.command("job")
@click.argument("job_id")
@click.pass_obj
def job_command(runtime: PacificCliRuntime, job_id: str) -> None:
    """Show where one upload job is."""
    service = PacificCliDocumentService(
        runtime.client(), settings=PacificCliDocumentSettings()
    )
    click.echo(service.job(PacificCliJobId(job_id)).model_dump_json(indent=2))


@click.command("ls")
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    help="At most this many (default 50, or $PACIFIC_CLI_DOCUMENTS_LIST_LIMIT)",
)
@click.option(
    "--all", "every", is_flag=True, help="Every one, printed a page at a time"
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def ls_command(
    runtime: PacificCliRuntime, limit: int | None, every: bool, as_json: bool
) -> None:
    """List the documents you can read.

    Oldest first (the order the server pages them in), with their labels.
    """
    if every and limit is not None:
        raise click.UsageError("Pass --limit or --all, not both")
    settings = PacificCliDocumentSettings()
    service = PacificCliDocumentService(runtime.client(), settings=settings)
    shown = settings.documents_list_limit if limit is None else limit
    pages = service.document_pages(limit=None if every else shown)
    more = False
    separator = "["
    for index, page in enumerate(pages):
        more = page.has_more
        if as_json:
            # One valid array, written as the pages arrive.
            for document in page.data:
                click.echo(separator + document.model_dump_json(indent=2))
                separator = ","
            continue
        if index == 0 and not page.data:
            click.echo(PACIFIC_CLI_NO_DOCUMENTS)
            return
        table = Table(
            Column("id", overflow="fold"),
            Column("file", overflow="fold"),
            "source",
            "labels",
            box=None,
            show_header=index == 0,
        )
        for document in page.data:
            table.add_row(
                str(document.document_id),
                document.file_name or "",
                document.source,
                ", ".join(document.metadata.labels),
            )
        Console().print(table)
    if as_json:
        click.echo("[]" if separator == "[" else "]")
    if more and not every:
        click.echo(
            f"Showing the oldest {shown}; more exist. Pass --limit N or --all.",
            err=True,
        )
