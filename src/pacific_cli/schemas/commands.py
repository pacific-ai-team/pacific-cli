"""``pacific schemas``: the entity types Pacific extracts, and their attributes."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.schemas.service import PacificCliEntitySchemaService
from pacific_cli.schemas.types import PacificCliEntitySchema, PacificCliSchemaEdit

_JSON_OPTION = click.option(
    "--json", "as_json", is_flag=True, help="Print the server's answer as JSON"
)
_SCHEMA = click.argument("schema", metavar="ID_OR_ENTITY_TYPE")


def _print_schema(schema: PacificCliEntitySchema) -> None:
    state = "draft, waiting for a FindAll run" if schema.draft else "in use"
    click.echo(f"{schema.entity_type}  {schema.id}  ({state})")
    click.echo(schema.description)
    if not schema.attributes:
        click.echo("attributes: none")
        return
    table = Table(
        "attribute",
        "type",
        Column("description", overflow="fold"),
        Column("id", overflow="fold"),
        box=None,
    )
    for attribute in schema.attributes:
        kind = attribute.value_type
        if attribute.cardinality == "many":
            kind = f"{kind} (many)"
        table.add_row(
            attribute.display_name, kind, attribute.description, str(attribute.id)
        )
    Console().print(table)


def _change(edit: PacificCliSchemaEdit) -> str:
    if edit.is_create:
        return "created"
    if edit.change is None:
        return "edited"
    parts = [
        *(f"+{label}" for label in edit.change.attributes_added),
        *(f"-{label}" for label in edit.change.attributes_removed),
        *(f"~{label}" for label in edit.change.attributes_changed),
    ]
    return ", ".join(parts) or "description"


@click.group("schemas", short_help="Define the types Pacific extracts.")
def schemas_group() -> None:
    """Entity schemas: the types Pacific extracts, and their attributes.

    Reading needs entities:read and writing entities:write; a full-access
    browser sign-in (`pacific login`) holds both. A write starts no
    extraction: a FindAll run does.
    """


@schemas_group.command("list")
@_JSON_OPTION
@click.pass_obj
def schemas_list(runtime: PacificCliRuntime, as_json: bool) -> None:
    """List the organization's entity schemas, oldest first."""
    schemas = list(PacificCliEntitySchemaService(runtime.client()).schemas())
    if as_json:
        click.echo(json.dumps([schema.raw for schema in schemas], indent=2))
        return
    if not schemas:
        click.echo("No entity schemas.")
        return
    table = Table(
        Column("id", overflow="fold"),
        "entity type",
        "attributes",
        "created",
        box=None,
    )
    for reply in schemas:
        schema = reply.parsed
        table.add_row(
            str(schema.id),
            schema.entity_type,
            str(len(schema.attributes)),
            schema.created_at.strftime("%Y-%m-%d %H:%M"),
        )
    Console().print(table)


@schemas_group.command("get")
@_SCHEMA
@click.option(
    "--draft",
    is_flag=True,
    help="Show an attribute edit still waiting for a FindAll run",
)
@_JSON_OPTION
@click.pass_obj
def schemas_get(
    runtime: PacificCliRuntime, schema: str, draft: bool, as_json: bool
) -> None:
    """Show one entity schema and its attributes.

    \b
    pacific schemas get Company
    pacific schemas get 0193f6a2-... --draft --json
    """
    service = PacificCliEntitySchemaService(runtime.client())
    reply = service.schema(service.schema_id(schema), draft=draft)
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    _print_schema(reply.parsed)


@schemas_group.command("history")
@_SCHEMA
@_JSON_OPTION
@click.pass_obj
def schemas_history(runtime: PacificCliRuntime, schema: str, as_json: bool) -> None:
    """Show the saved edits to one entity schema, newest first."""
    service = PacificCliEntitySchemaService(runtime.client())
    edits = list(service.history(service.schema_id(schema)))
    if as_json:
        click.echo(json.dumps([edit.raw for edit in edits], indent=2))
        return
    if not edits:
        click.echo("No edits.")
        return
    table = Table("when", "by", Column("change", overflow="fold"), box=None)
    for reply in edits:
        edit = reply.parsed
        table.add_row(
            edit.edited_at.strftime("%Y-%m-%d %H:%M:%S"),
            edit.edited_by_name or "-",
            _change(edit),
        )
    Console().print(table)


@schemas_group.command("apply")
@click.option(
    "--file",
    "-f",
    "path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The schema, as JSON or YAML (by suffix)",
)
@_JSON_OPTION
@click.pass_obj
def schemas_apply(runtime: PacificCliRuntime, path: Path, as_json: bool) -> None:
    """Create an entity schema from a file, or edit the one it names.

    The file names an entity_type, a description and its attributes. When a
    schema of that entity type exists the file replaces its description and
    attributes: an attribute keeps its id (and its extracted values) by
    keeping its display_name, one the file leaves out is removed. An
    attribute edit is a draft until a FindAll runs it.

    \b
    pacific schemas apply -f company.yaml
    """
    service = PacificCliEntitySchemaService(runtime.client())
    applied = service.apply(service.read_document(path))
    if as_json:
        click.echo(json.dumps(applied.raw, indent=2))
        return
    verb = "Created" if applied.created else "Updated"
    click.echo(f"{verb} entity schema {applied.entity_type}  {applied.schema_id}")
    if applied.added:
        click.echo(f"  added: {', '.join(applied.added)}")
    if applied.removed:
        click.echo(f"  removed: {', '.join(applied.removed)}")
    if applied.draft:
        click.echo(
            "  The attribute edit is a draft until a FindAll runs it "
            "(`pacific schemas get ... --draft` shows it)."
        )
