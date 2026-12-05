"""``pacific agents``: the agents you can act as."""

from __future__ import annotations

import click
from pydantic import TypeAdapter
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.mcp.commands import pacific_cli_agent_service
from pacific_cli.mcp.types import PacificCliAssumableAgent

_AGENTS = TypeAdapter(list[PacificCliAssumableAgent])


@click.group("agents")
def agents_group() -> None:
    """Agents you can act as.

    Through the profile's MCP sign-in (`pacific login --mcp`). Create one with
    `pacific policy apply -f agent.yaml`; act as it with
    `pacific search --as AGENT_ID`.
    """


@agents_group.command("list")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def agents_list(runtime: PacificCliRuntime, as_json: bool) -> None:
    """List the agents you may act as.

    Your own self agent is among them.
    """
    agents = pacific_cli_agent_service(runtime, no_browser=True).agents()
    if as_json:
        click.echo(_AGENTS.dump_json(agents, indent=2).decode())
        return
    table = Table(
        Column("agent_id", overflow="fold"),
        "name",
        "acts as",
        Column("scopes", overflow="fold"),
        box=None,
    )
    for agent in agents:
        table.add_row(
            agent.agent_id,
            agent.name + (" (you)" if agent.is_self_agent else ""),
            agent.acts_as or "",
            ", ".join(agent.scopes) or "none",
        )
    Console().print(table)
