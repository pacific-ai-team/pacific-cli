"""``pacific monitors``: watch extracted values for a condition and alert subscribers."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.monitors.config import PACIFIC_CLI_MONITOR_NAME_MAX_CHARS
from pacific_cli.monitors.service import PacificCliMonitorService
from pacific_cli.monitors.types import (
    PacificCliCreateMonitorRequest,
    PacificCliMonitor,
    PacificCliMonitorPreview,
    PacificCliMonitorSeverity,
    PacificCliMonitorSubscriber,
)


def _nonblank(
    _ctx: click.Context, param: click.Parameter, value: str | tuple[str, ...] | None
) -> str | tuple[str, ...] | None:
    """Refuse an empty value at the command line, where it is a usage error, not a traceback."""
    values = value if isinstance(value, tuple) else (value,)
    if any(item is not None and not item.strip() for item in values):
        raise click.BadParameter("must not be empty", param=param)
    return value


def _utc(
    _ctx: click.Context, _param: click.Parameter, value: datetime | None
) -> datetime | None:
    """A ``--since`` typed with no offset is UTC, as the help says, and is sent with one."""
    return None if value is None else value.replace(tzinfo=UTC)


_JSON_OPTION = click.option(
    "--json", "as_json", is_flag=True, help="Print the server's answer as JSON"
)
_MONITOR = click.argument("monitor_id", metavar="ID", type=click.UUID)
_CONDITION = click.argument("condition", callback=_nonblank)
_SUBSCRIBERS_HELP = "Email its alerts here (repeatable)"
_ENTITY_SCHEMA = click.option(
    "--entity-schema-id",
    type=click.UUID,
    help="Watch this entity type (default: the one the condition names)",
)
_FINDALL = click.option(
    "--findall-id", type=click.UUID, help="Watch this FindAll's entities"
)
_ENTITY = click.option(
    "--entity-id",
    type=click.UUID,
    help="Watch this one entity (a preview's entity_id) rather than the whole type",
)


def _print_conditions(monitor: PacificCliMonitor | PacificCliMonitorPreview) -> None:
    table = Table(
        "attribute", "type", Column("condition", overflow="fold"), "", box=None
    )
    for condition in monitor.trigger_conditions:
        added = "new attribute" if condition.attribute_created_by_monitor else ""
        table.add_row(
            condition.attribute, condition.type, condition.condition or "-", added
        )
    click.echo(f"conditions ({monitor.match}):")
    Console().print(table)


def _print_monitor(monitor: PacificCliMonitor) -> None:
    switched = "" if monitor.enabled else ", switched off"
    click.echo(f"{monitor.name}  {monitor.monitor_id}")
    click.echo(
        f"status: {monitor.status}{switched}  severity: {monitor.severity.value}"
    )
    watching = monitor.entity_type
    if monitor.entity is not None:
        watching = f"{monitor.entity.name} ({monitor.entity_type})"
    click.echo(f"watching: {watching}")
    if monitor.query:
        click.echo(f"query: {monitor.query}")
    _print_conditions(monitor)
    emails = ", ".join(subscriber.email for subscriber in monitor.subscribers)
    click.echo(f"subscribers: {emails or 'none'}")
    if monitor.last_error:
        click.echo(f"last error: {monitor.last_error}")


def _request(
    condition: str,
    *,
    name: str,
    entity_schema_id: UUID | None,
    findall_id: UUID | None,
    entity_id: UUID | None,
    subscribers: tuple[str, ...] = (),
    severity: str | None = None,
    description: str | None = None,
    enabled: bool | None = None,
) -> PacificCliCreateMonitorRequest:
    return PacificCliCreateMonitorRequest(
        name=name,
        query=condition,
        description=description,
        entity_schema_id=entity_schema_id,
        findall_id=findall_id,
        entity_id=entity_id,
        severity=None if severity is None else PacificCliMonitorSeverity(severity),
        subscribers=[PacificCliMonitorSubscriber(email=email) for email in subscribers],
        enabled=enabled,
    )


@click.group("monitors", short_help="Watch extracted values for a condition.")
def monitors_group() -> None:
    """Monitors: watch extracted values for a condition and email subscribers.

    Write the condition in plain language; the server compiles it into typed
    conditions on an entity type, adding an attribute when the condition names
    one the type lacks. Reading needs monitors:read and preview entities:read as
    well; create and delete need monitors:write and entities:write; subscribe
    needs monitors:write. A full-access browser sign-in (`pacific login`)
    holds them all.
    """


@monitors_group.command("preview")
@_CONDITION
@click.option(
    "--name",
    callback=_nonblank,
    help="The name a create would use (default: the condition itself)",
)
@_ENTITY_SCHEMA
@_FINDALL
@_ENTITY
@_JSON_OPTION
@click.pass_obj
def monitors_preview(
    runtime: PacificCliRuntime,
    condition: str,
    name: str | None,
    entity_schema_id: UUID | None,
    findall_id: UUID | None,
    entity_id: UUID | None,
    as_json: bool,
) -> None:
    """Show the monitor a condition would make, without making it.

    \b
    pacific monitors preview "Alert when a company's net leverage exceeds 6x"
    """
    service = PacificCliMonitorService(runtime.client())
    reply = service.preview(
        _request(
            condition,
            # The route requires a name and a preview stores nothing, so it is
            # sent the condition itself, cut to fit.
            name=name or condition[:PACIFIC_CLI_MONITOR_NAME_MAX_CHARS],
            entity_schema_id=entity_schema_id,
            findall_id=findall_id,
            entity_id=entity_id,
        )
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    preview = reply.parsed
    kind = preview.entity_type
    exists = (
        f"existing type {kind.entity_schema_id}"
        if kind.entity_schema_id is not None
        else "a new type the create would make"
    )
    click.echo(f"entity type: {kind.name} ({exists})")
    if preview.entity is not None:
        entity_id_text = (
            str(preview.entity.entity_id)
            if preview.entity.entity_id
            else "not found yet"
        )
        click.echo(f"entity: {preview.entity.name} ({entity_id_text})")
    _print_conditions(preview)
    if preview.attributes_to_add:
        click.echo(
            "attributes it would add: "
            + ", ".join(
                attribute.display_name for attribute in preview.attributes_to_add
            )
        )


@monitors_group.command("create")
@_CONDITION
@click.option(
    "--name",
    required=True,
    callback=_nonblank,
    help="The monitor's name (64 characters at most)",
)
@click.option(
    "--subscriber",
    "subscribers",
    multiple=True,
    metavar="EMAIL",
    callback=_nonblank,
    help=_SUBSCRIBERS_HELP,
)
@click.option(
    "--severity",
    type=click.Choice([severity.value for severity in PacificCliMonitorSeverity]),
    help="How loud its alerts are (the server's default: MEDIUM)",
)
@click.option("--description", help="What the monitor is for")
@click.option("--disabled", is_flag=True, help="Create it switched off")
@_ENTITY_SCHEMA
@_FINDALL
@_ENTITY
@_JSON_OPTION
@click.pass_obj
def monitors_create(
    runtime: PacificCliRuntime,
    condition: str,
    name: str,
    subscribers: tuple[str, ...],
    severity: str | None,
    description: str | None,
    disabled: bool,
    entity_schema_id: UUID | None,
    findall_id: UUID | None,
    entity_id: UUID | None,
    as_json: bool,
) -> None:
    """Create a monitor from a plain-language condition.

    \b
    pacific monitors create "Alert when a company's net leverage exceeds 6x" \\
      --name "Leverage over 6x" --subscriber analyst@example.com
    """
    reply = PacificCliMonitorService(runtime.client()).create(
        _request(
            condition,
            name=name,
            entity_schema_id=entity_schema_id,
            findall_id=findall_id,
            entity_id=entity_id,
            subscribers=subscribers,
            severity=severity,
            description=description,
            enabled=False if disabled else None,
        )
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    click.echo("Created monitor")
    _print_monitor(reply.parsed)


@monitors_group.command("list")
@_JSON_OPTION
@click.pass_obj
def monitors_list(runtime: PacificCliRuntime, as_json: bool) -> None:
    """List the organization's monitors."""
    monitors = list(PacificCliMonitorService(runtime.client()).monitors())
    if as_json:
        click.echo(json.dumps([monitor.raw for monitor in monitors], indent=2))
        return
    if not monitors:
        click.echo("No monitors.")
        return
    table = Table(
        Column("id", overflow="fold"),
        "name",
        "entity type",
        "status",
        "severity",
        "conditions",
        box=None,
    )
    for reply in monitors:
        monitor = reply.parsed
        status = monitor.status if monitor.enabled else f"{monitor.status} (off)"
        table.add_row(
            str(monitor.monitor_id),
            monitor.name,
            monitor.entity_type,
            status,
            monitor.severity.value,
            str(len(monitor.trigger_conditions)),
        )
    Console().print(table)


@monitors_group.command("get")
@_MONITOR
@_JSON_OPTION
@click.pass_obj
def monitors_get(runtime: PacificCliRuntime, monitor_id: UUID, as_json: bool) -> None:
    """Show one monitor: what it watches, its conditions and subscribers."""
    reply = PacificCliMonitorService(runtime.client()).monitor(monitor_id)
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    _print_monitor(reply.parsed)


@monitors_group.command("events")
@_MONITOR
@click.option(
    "--since",
    type=click.DateTime(formats=["%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"]),
    callback=_utc,
    help="Only events from then on (UTC)",
)
@_JSON_OPTION
@click.pass_obj
def monitors_events(
    runtime: PacificCliRuntime, monitor_id: UUID, since: datetime | None, as_json: bool
) -> None:
    """List the times one monitor fired, newest first."""
    events = list(
        PacificCliMonitorService(runtime.client()).events(monitor_id, since=since)
    )
    if as_json:
        click.echo(json.dumps([event.raw for event in events], indent=2))
        return
    if not events:
        click.echo("No events yet.")
        return
    table = Table(
        "when",
        "entity",
        "severity",
        "document",
        Column("matched", overflow="fold"),
        box=None,
    )
    for reply in events:
        event = reply.parsed
        matched = "; ".join(
            f"{match.attribute} = {match.observed.display_value}"
            for match in event.matches
        )
        table.add_row(
            event.occurred_at.strftime("%Y-%m-%d %H:%M"),
            event.entity.name,
            event.severity.value,
            str(event.document.id),
            matched or "-",
        )
    Console().print(table)


@monitors_group.command("delete")
@_MONITOR
@_JSON_OPTION
@click.pass_obj
def monitors_delete(
    runtime: PacificCliRuntime, monitor_id: UUID, as_json: bool
) -> None:
    """Delete a monitor; its alerts stop. Its entity type and values stay."""
    PacificCliMonitorService(runtime.client()).delete(monitor_id)
    if as_json:
        # The route answers 204 with no body, so this is what was deleted.
        click.echo(json.dumps({"deleted": str(monitor_id)}))
        return
    click.echo(f"Deleted monitor {monitor_id}")


@monitors_group.command("subscribe")
@_MONITOR
@click.option(
    "--subscriber",
    "subscribers",
    multiple=True,
    required=True,
    metavar="EMAIL",
    callback=_nonblank,
    help=_SUBSCRIBERS_HELP,
)
@_JSON_OPTION
@click.pass_obj
def monitors_subscribe(
    runtime: PacificCliRuntime,
    monitor_id: UUID,
    subscribers: tuple[str, ...],
    as_json: bool,
) -> None:
    """Add subscribers to a monitor's alerts."""
    reply = PacificCliMonitorService(runtime.client()).subscribe(
        monitor_id, emails=subscribers
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    emails = ", ".join(subscriber.email for subscriber in reply.parsed.subscribers)
    click.echo(f"Monitor {monitor_id} alerts: {emails}")
