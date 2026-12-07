"""``pacific connectors``: what you can connect, connecting it, and who may."""

from __future__ import annotations

import json
from collections.abc import Callable
from uuid import UUID, uuid4

import click
from click.decorators import FC
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.connectors.config import (
    PACIFIC_CLI_CONNECTION_ALLOWED,
    PACIFIC_CLI_CONNECTION_CALLER_CAN_ALLOW,
    PACIFIC_CLI_CONNECTION_DENIED,
    PACIFIC_CLI_CONNECTION_REASON_MAX_CHARS,
    PACIFIC_CLI_CONNECTION_REASON_MIN_CHARS,
    PACIFIC_CLI_POLICY_REQUEST_REASON_MIN_CHARS,
)
from pacific_cli.connectors.service import PacificCliConnectorService
from pacific_cli.connectors.types import (
    PacificCliConnectionCapability,
    PacificCliConnectionPolicyRequestCreate,
    PacificCliConnectionRequest,
    PacificCliConnectionRequestCreate,
    PacificCliConnector,
    PacificCliConnectorAllowedMode,
    PacificCliConnectorPolicyReplacement,
    PacificCliConnectorPurpose,
)

_JSON_OPTION = click.option(
    "--json", "as_json", is_flag=True, help="Print the server's answer as JSON"
)
_CONNECTOR = click.argument("connector_id", metavar="CONNECTOR")
_PURPOSE_CHOICE = click.Choice(
    [purpose.value for purpose in PacificCliConnectorPurpose], case_sensitive=False
)


def _reason(min_chars: int) -> Callable[[FC], FC]:
    """``--reason``, held at the command line to the lengths the route takes."""

    def checked(_ctx: click.Context, param: click.Parameter, value: str) -> str:
        length = len(value.strip())
        if length < min_chars:
            raise click.BadParameter(
                f"must be at least {min_chars} characters", param=param
            )
        if len(value) > PACIFIC_CLI_CONNECTION_REASON_MAX_CHARS:
            raise click.BadParameter(
                f"must be at most {PACIFIC_CLI_CONNECTION_REASON_MAX_CHARS} characters",
                param=param,
            )
        return value

    return click.option(
        "--reason", required=True, callback=checked, help="The task it is for"
    )


def _status(capability: PacificCliConnectionCapability | None) -> str:
    """One purpose, for the caller, in a word or two."""
    if capability is None:
        return "-"
    if capability.usable:
        return "connected"
    if capability.needs_reconnect:
        return "reconnect"
    reason = capability.permission_reason
    if reason == PACIFIC_CLI_CONNECTION_ALLOWED:
        return "can connect"
    if reason == PACIFIC_CLI_CONNECTION_CALLER_CAN_ALLOW:
        return "you can allow"
    if reason == PACIFIC_CLI_CONNECTION_DENIED:
        return "not allowed"
    return reason


def _print_connector(connector: PacificCliConnector) -> None:
    click.echo(f"{connector.display_name}  {connector.connector_id}")
    for capability in connector.capabilities:
        click.echo(f"  {capability.purpose}: {_status(capability)}")
        explanation = capability.explanation
        if explanation is None:
            continue
        if explanation.message:
            click.echo(f"    {explanation.message}")
        click.echo(f"    next: {explanation.next_action}")


def _print_request(request: PacificCliConnectionRequest) -> None:
    click.echo(f"request {request.id}  {request.connector_id or '-'}")
    click.echo(
        f"state: {request.state or '-'}  expires: {request.expires_at.isoformat()}"
    )
    if request.usable_purposes:
        click.echo(f"ready: {', '.join(request.usable_purposes)}")
    if request.missing_purposes:
        click.echo(f"to connect: {', '.join(request.missing_purposes)}")


@click.group(
    "connectors",
    short_help="List and connect connectors, and ask for or set who may.",
)
def connectors_group() -> None:
    """List the connectors you can use, connect one, and ask for or set who may.

    \b
    An admin's list is every connector they can add for the organization; a
    member's is the ones whose tools they can get. --connected narrows either
    to the ones you have connected.
    """


@connectors_group.command("list")
@click.option(
    "--connected", is_flag=True, help="Only the connectors you have connected"
)
@_JSON_OPTION
@click.pass_obj
def connectors_list(runtime: PacificCliRuntime, connected: bool, as_json: bool) -> None:
    """List connectors, with where each stands for you: tools (MCP) and indexing."""
    connectors = list(
        PacificCliConnectorService(runtime.client()).connectors(
            connected_only=connected
        )
    )
    if as_json:
        click.echo(json.dumps([connector.raw for connector in connectors], indent=2))
        return
    if not connectors:
        click.echo("No connectors." if not connected else "No connected connectors.")
        return
    table = Table(
        Column("connector", overflow="fold"), "name", "tools", "indexing", box=None
    )
    for reply in connectors:
        connector = reply.parsed
        by_purpose = {c.purpose: c for c in connector.capabilities}
        table.add_row(
            connector.connector_id,
            connector.display_name,
            _status(by_purpose.get(PacificCliConnectorPurpose.MCP.value)),
            _status(by_purpose.get(PacificCliConnectorPurpose.INDEX.value)),
        )
    Console().print(table)


@connectors_group.command("show")
@_CONNECTOR
@_JSON_OPTION
@click.pass_obj
def connectors_show(
    runtime: PacificCliRuntime, connector_id: str, as_json: bool
) -> None:
    """Show one connector, listed for you or not, and what to do to use it.

    \b
    pacific connectors show google-drive
    """
    reply = PacificCliConnectorService(runtime.client()).connector(connector_id)
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    _print_connector(reply.parsed)


@connectors_group.command("connect")
@_CONNECTOR
@click.option(
    "--purpose",
    "purposes",
    multiple=True,
    type=_PURPOSE_CHOICE,
    help="Connect it for this (repeatable; default: every purpose open to you)",
)
@_reason(PACIFIC_CLI_CONNECTION_REASON_MIN_CHARS)
@click.option(
    "--work-id",
    type=click.UUID,
    help="The work waiting on access; pass the same id to retry it (default: new work)",
)
@_JSON_OPTION
@click.pass_obj
def connectors_connect(
    runtime: PacificCliRuntime,
    connector_id: str,
    purposes: tuple[str, ...],
    reason: str,
    work_id: UUID | None,
    as_json: bool,
) -> None:
    """Start connecting a connector, and print the links to consent at.

    \b
    pacific connectors connect gmail --purpose MCP --reason "Summarize my inbox"
    """
    reply = PacificCliConnectorService(runtime.client()).connect(
        PacificCliConnectionRequestCreate(
            requested_work_id=work_id or uuid4(),
            reason=reason,
            connector_id=connector_id,
            purposes=[PacificCliConnectorPurpose(p.upper()) for p in purposes] or None,
        )
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    request = reply.parsed
    _print_request(request)
    links = request.consent_links
    if not links and not request.missing_purposes:
        click.echo("Nothing to connect: it is ready.")
        return
    for link in links:
        click.echo(f"open: {link.connect_url}  ({', '.join(link.connector_ids)})")
    if not links:
        click.echo(f"open: {request.connect_url}")


@connectors_group.command("requests")
@_JSON_OPTION
@click.pass_obj
def connectors_requests(runtime: PacificCliRuntime, as_json: bool) -> None:
    """List the requests to connect you have opened."""
    requests = list(PacificCliConnectorService(runtime.client()).requests())
    if as_json:
        click.echo(json.dumps([request.raw for request in requests], indent=2))
        return
    if not requests:
        click.echo("No connection requests.")
        return
    table = Table(
        Column("id", overflow="fold"),
        "connector",
        "state",
        "expires",
        "to connect",
        box=None,
    )
    for reply in requests:
        request = reply.parsed
        table.add_row(
            str(request.id),
            request.connector_id or "-",
            request.state or "-",
            request.expires_at.isoformat(),
            ", ".join(request.missing_purposes) or "-",
        )
    Console().print(table)


@connectors_group.command("cancel")
@click.argument("request_id", metavar="REQUEST_ID", type=click.UUID)
@_JSON_OPTION
@click.pass_obj
def connectors_cancel(
    runtime: PacificCliRuntime, request_id: UUID, as_json: bool
) -> None:
    """Cancel a request to connect."""
    reply = PacificCliConnectorService(runtime.client()).cancel(request_id)
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    _print_request(reply.parsed)


@connectors_group.command("ask-admin")
@_CONNECTOR
@click.option(
    "--purpose", required=True, type=_PURPOSE_CHOICE, help="What to allow it for"
)
@_reason(PACIFIC_CLI_POLICY_REQUEST_REASON_MIN_CHARS)
@_JSON_OPTION
@click.pass_obj
def connectors_ask_admin(
    runtime: PacificCliRuntime,
    connector_id: str,
    purpose: str,
    reason: str,
    as_json: bool,
) -> None:
    """Ask your organization's admins to allow a connector.

    \b
    pacific connectors ask-admin linear --purpose MCP --reason "Triage my issues"
    """
    reply = PacificCliConnectorService(runtime.client()).ask_admin(
        PacificCliConnectionPolicyRequestCreate(
            connector_id=connector_id,
            purpose=PacificCliConnectorPurpose(purpose.upper()),
            reason=reason,
        )
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    click.echo(reply.parsed.message)


@connectors_group.command("allow")
@_CONNECTOR
@click.option(
    "--for",
    "mode",
    required=True,
    type=click.Choice(
        [mode.value for mode in PacificCliConnectorAllowedMode], case_sensitive=False
    ),
    help="MCP (tools), INDEXED (search), BOTH, or OFF",
)
@_JSON_OPTION
@click.pass_obj
def connectors_allow(
    runtime: PacificCliRuntime, connector_id: str, mode: str, as_json: bool
) -> None:
    """Set what your organization may use a connector for (admins only).

    \b
    Who it is open to stays as it is.
    pacific connectors allow linear --for MCP
    """
    reply = PacificCliConnectorService(runtime.client()).allow(
        PacificCliConnectorPolicyReplacement(
            connector_id=connector_id,
            allowed_mode=PacificCliConnectorAllowedMode(mode.upper()),
        )
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    _print_connector(reply.parsed)
