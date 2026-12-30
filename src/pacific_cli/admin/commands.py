"""``pacific admin``: organization administration, as a current administrator."""

from __future__ import annotations

import json
from uuid import UUID

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.admin.agent_secret_commands import agent_secrets_group
from pacific_cli.admin.service import PacificCliDummyUserService
from pacific_cli.auth.runtime import PacificCliRuntime


@click.group("admin")
def admin_group() -> None:
    """Organization administration, for administrators.

    For a current administrator of the organization. The server checks that
    you administer the organization on every call, and refuses agent keys. It
    also needs a credential holding admin:read to read or admin:write to
    change: a full-access browser sign-in (`pacific login`) and your own key
    hold both, and a scoped sign-in holds them only if it named them.
    """


@admin_group.group("dummy-users")
def dummy_users_group() -> None:
    """Test members to try policies on.

    Create, list and remove them. A dummy user is a member at
    LOCAL_PART-SUFFIX@your-domain with no access of its own and no way to sign
    in. Grant it what a real member would get, test through an agent that acts
    as it, then remove it.
    """


@dummy_users_group.command("create")
@click.argument("name")
@click.option(
    "--email",
    "email_local_part",
    metavar="LOCAL_PART",
    help="The start of its address, such as test-analyst; the server adds a "
    "random suffix and your organization's domain. Default: NAME lower-cased, "
    "with dashes",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def dummy_users_create(
    runtime: PacificCliRuntime,
    name: str,
    email_local_part: str | None,
    as_json: bool,
) -> None:
    """Create a dummy user (needs admin:write).

    Named NAME. Running it again with the same name and address gives back the
    same dummy user, so a setup script can rerun it.

    \b
    pacific admin dummy-users create "Test Analyst"
    pacific admin dummy-users create "Test Analyst" --email analyst --json
    """
    result = PacificCliDummyUserService(runtime.client()).create(
        name=name, email_local_part=email_local_part
    )
    dummy = result.dummy
    if as_json:
        click.echo(dummy.model_dump_json(indent=2))
        return
    verb = "Created" if result.created else "Already had"
    click.echo(f"{verb} dummy user {dummy.name} <{dummy.email}>  {dummy.user_id}")


@dummy_users_group.command("list")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def dummy_users_list(runtime: PacificCliRuntime, as_json: bool) -> None:
    """List dummy users (needs admin:read).

    The organization's dummy users, oldest first.
    """
    dummies = PacificCliDummyUserService(runtime.client()).list_dummies()
    if as_json:
        click.echo(dummies.model_dump_json(indent=2))
        return
    if not dummies.data:
        click.echo("No dummy users.")
        return
    # The id and email are what `remove` takes: wrapped in a narrow terminal,
    # never cut short.
    table = Table(
        Column("id", overflow="fold"),
        "name",
        Column("email", overflow="fold"),
        "created",
        box=None,
    )
    for dummy in dummies.data:
        table.add_row(
            str(dummy.user_id),
            dummy.name,
            dummy.email,
            dummy.created_at.strftime("%Y-%m-%d %H:%M"),
        )
    Console().print(table)


@dummy_users_group.command("remove")
@click.argument("dummies", nargs=-1, metavar="[ID_OR_EMAIL_OR_NAME]...")
@click.option(
    "--all", "remove_all", is_flag=True, help="Remove every dummy user instead"
)
@click.option("--yes", is_flag=True, help="Do not ask before removing every one")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def dummy_users_remove(
    runtime: PacificCliRuntime,
    dummies: tuple[str, ...],
    remove_all: bool,
    yes: bool,
    as_json: bool,
) -> None:
    """Remove dummy users (needs admin:write).

    Agents acting as them are switched off.

    \b
    pacific admin dummy-users remove "Test Analyst"
    pacific admin dummy-users remove --all
    """
    if remove_all == bool(dummies):
        raise click.UsageError("Name the dummy users to remove, or pass --all")
    service = PacificCliDummyUserService(runtime.client())
    removed: list[UUID] = []
    if remove_all:
        if not yes:
            click.confirm(
                "Remove every dummy user in the organization?", abort=True, err=True
            )
        removed = service.remove_all().removed
    else:
        # Resolved together, so a name that matches nothing removes nothing.
        for user_id in service.dummy_ids(dummies):
            removed.extend(service.remove(user_id).removed)
    if as_json:
        click.echo(json.dumps({"removed": [str(user_id) for user_id in removed]}))
        return
    if not removed:
        click.echo("No dummy users to remove.")
    for user_id in removed:
        click.echo(f"Removed {user_id}")


admin_group.add_command(agent_secrets_group)
