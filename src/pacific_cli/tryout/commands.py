"""``pacific try``: upload the sample documents and search them."""

from __future__ import annotations

import shlex
from pathlib import Path

import click

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.documents.config import PacificCliDocumentSettings
from pacific_cli.samples.config import PACIFIC_CLI_SAMPLES_DEFAULT_DIR
from pacific_cli.search.commands import pacific_cli_print_chunks
from pacific_cli.tryout.service import PacificCliTryService


@click.command("try")
@click.argument(
    "directory",
    type=click.Path(file_okay=False, path_type=Path),
    default=PACIFIC_CLI_SAMPLES_DEFAULT_DIR,
)
@click.pass_obj
def try_command(runtime: PacificCliRuntime, directory: Path) -> None:
    """Upload samples and run a first search.

    Copies the sample documents to DIRECTORY (default: ./pacific-samples),
    uploads them and waits until they are searchable, then searches them.
    Safe to rerun: samples already there or already uploaded are reused.
    """
    outcome = PacificCliTryService(
        runtime.client(), settings=PacificCliDocumentSettings()
    ).run(directory)
    kept = len(outcome.samples.kept)
    click.echo(
        f"Samples in {outcome.samples.directory}: "
        f"{len(outcome.samples.files) - kept} copied, {kept} already there"
    )
    for item in outcome.uploaded:
        click.echo(f"Uploaded {item.file_name}")
    for item in outcome.skipped:
        click.echo(f"Already uploaded {item.file_name} (document {item.document_id})")
    search = f"pacific search {shlex.quote(outcome.query)}"
    if outcome.hits:
        click.echo(f"\n$ {search}")
        pacific_cli_print_chunks(outcome.hits)
    else:
        click.echo(
            f"\nThe search found nothing in the samples yet; indexing may still be "
            f"running. Try again in a minute:\n\n  {search}"
        )
    click.echo(
        "\nNext:\n"
        "  pacific upload <file> --wait             upload your own documents\n"
        "  pacific policy apply -f policy.yaml      write an access policy\n"
        "  pacific access user <email>              see what someone can do"
    )
