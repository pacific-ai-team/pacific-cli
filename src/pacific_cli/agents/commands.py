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


def _tool_classes(classes: list[str] | None) -> str:
    """What the agent's default allowlist allows; blank once its policy says instead."""
    if classes is None:
        return ""
    return ", ".join(name.lower() for name in classes) or "none"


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

    Your own self agent is among them. Tool classes are what each agent's
    default allowlist lets it call on other sources (read, write, destructive);
    its policies decide the rest.
    """
    agents = pacific_cli_agent_service(runtime, no_browser=True).agents()
    if as_json:
        click.echo(_AGENTS.dump_json(agents, indent=2).decode())
        return
    table = Table(
        Column("agent_id", overflow="fold"),
        "name",
        "acts as",
        Column("tool classes", overflow="fold"),
        box=None,
    )
    for agent in agents:
        table.add_row(
            agent.agent_id,
            agent.name + (" (you)" if agent.is_self_agent else ""),
            agent.acts_as or "",
            _tool_classes(agent.tool_classes),
        )
    Console().print(table)
