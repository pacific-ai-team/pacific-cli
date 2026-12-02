"""What the MCP commands share: the agent service, wired to the terminal."""

from __future__ import annotations

import webbrowser

import click

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.mcp.service import PacificCliAgentService


def pacific_cli_agent_service(
    runtime: PacificCliRuntime, *, no_browser: bool
) -> PacificCliAgentService:
    """The agent service for ``runtime``'s profile, showing approval links on stderr."""

    def show(*, url: str) -> None:
        click.echo(f"Approve it at:\n\n  {url}\n", err=True)
        if not no_browser and not webbrowser.open(url):
            click.echo("Could not open a browser; open the link above.", err=True)

    return PacificCliAgentService(
        runtime.mcp_client(),
        settings=runtime.settings,
        open_browser=show,
        notify=lambda message: click.echo(message, err=True),
    )
