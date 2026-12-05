"""``pacific search``: the documents you, or an agent you act as, can find."""

from __future__ import annotations

from collections.abc import Sequence

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.mcp.commands import pacific_cli_agent_service
from pacific_cli.mcp.types import PacificCliAgentId
from pacific_cli.search.config import (
    PACIFIC_CLI_SEARCH_DEFAULT_TOP,
    PACIFIC_CLI_SEARCH_SNIPPET_CHARS,
)
from pacific_cli.search.service import PacificCliSearchService
from pacific_cli.search.types import PacificCliSearchChunk


@click.command("search")
@click.argument("query")
@click.option(
    "--as",
    "as_agent",
    metavar="AGENT_ID",
    help="Search as this agent, through the profile's MCP sign-in (see `pacific agents list`)",
)
@click.option("--as-agent", "as_agent", metavar="AGENT_ID", hidden=True)
@click.option(
    "--top",
    type=click.IntRange(min=1),
    default=PACIFIC_CLI_SEARCH_DEFAULT_TOP,
    show_default=True,
    help="How many result chunks",
)
@click.option(
    "--no-browser", is_flag=True, help="Print an approval link instead of opening it"
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def search_command(
    runtime: PacificCliRuntime,
    query: str,
    as_agent: str | None,
    top: int,
    no_browser: bool,
    as_json: bool,
) -> None:
    """Search documents, as you or an agent.

    As you, it uses this profile's API key or browser session. As an agent
    (--as), it goes through the profile's MCP sign-in (`pacific login --mcp`),
    and the agent's rules decide what it finds. The first search
    as an agent asks you to approve it in the browser.

    \b
    pacific search "board deck budget"
    pacific search "board deck budget" --as demo_reader --json
    """
    service = (
        PacificCliSearchService(api=runtime.client(), agents=None)
        if as_agent is None
        else PacificCliSearchService(
            api=None, agents=pacific_cli_agent_service(runtime, no_browser=no_browser)
        )
    )
    outcome = service.search(
        query,
        top=top,
        as_agent=None if as_agent is None else PacificCliAgentId(as_agent),
    )
    if as_json:
        click.echo(outcome.model_dump_json(indent=2))
        return
    who = f"as agent {as_agent}" if as_agent is not None else "as you"
    if not outcome.chunks:
        click.echo(f"No results {who}.")
        return
    click.echo(f"{len(outcome.files)} file(s) {who}: {', '.join(outcome.files)}")
    pacific_cli_print_chunks(outcome.chunks)


def pacific_cli_print_chunks(chunks: Sequence[PacificCliSearchChunk]) -> None:
    """Each chunk's place, file and the start of its text, best first."""
    table = Table("#", Column("file", overflow="fold"), "text", box=None)
    for place, chunk in enumerate(chunks, start=1):
        text = " ".join(chunk.citation.content.split())
        if len(text) > PACIFIC_CLI_SEARCH_SNIPPET_CHARS:
            text = text[:PACIFIC_CLI_SEARCH_SNIPPET_CHARS].rstrip() + "..."
        table.add_row(str(place), chunk.citation.metadata.file_name, text)
    Console().print(table)
