"""``pacific keys``: create, list and revoke your API keys."""

from __future__ import annotations

import webbrowser

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.keys.config import PACIFIC_CLI_KEY_HAS_NO_SCOPES
from pacific_cli.keys.service import PacificCliKeyService
from pacific_cli.keys.types import PacificCliKeyId, PacificCliKeyLifetime

_LIFETIMES = click.Choice([lifetime.value for lifetime in PacificCliKeyLifetime])


def _service(runtime: PacificCliRuntime) -> PacificCliKeyService:
    def show(*, url: str) -> None:
        click.echo(f"Sign in at:\n\n  {url}\n", err=True)
        if not webbrowser.open(url):
            click.echo("Could not open a browser; open the link above.", err=True)

    return PacificCliKeyService(
        runtime, open_browser=show, notify=lambda message: click.echo(message, err=True)
    )


def _expiry(value: object) -> str:
    return "never" if value is None else str(value)


def _refuse_scopes(
    _context: click.Context, _parameter: click.Parameter, scopes: tuple[str, ...]
) -> None:
    """The retired ``--scope``: a key carries none, so any value is refused."""
    if scopes:
        raise click.BadParameter(PACIFIC_CLI_KEY_HAS_NO_SCOPES)


@click.group("keys")
def keys_group() -> None:
    """Create, list and revoke your API keys.

    Your own keys, for scripts and CI. A key acts as you and carries no scopes.
    Keys are managed from a browser sign-in that asked for keys:manage (never
    with a key). If this profile's sign-in did not ask, or is too old to create
    a key, the command signs you in once more and revokes that sign-in after.
    """


@keys_group.command("ls")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def keys_ls(runtime: PacificCliRuntime, as_json: bool) -> None:
    """List your keys, without their values."""
    keys = _service(runtime).list_keys()
    if as_json:
        click.echo(keys.model_dump_json(indent=2))
        return
    table = Table(Column("id", overflow="fold"), "name", "prefix", "expires", box=None)
    for key in keys.data:
        table.add_row(
            key.key_id, key.name or "", key.token_prefix, _expiry(key.expires_at)
        )
    Console().print(table)


@keys_group.command("create")
@click.option(
    "--scope",
    "-s",
    multiple=True,
    hidden=True,
    expose_value=False,
    callback=_refuse_scopes,
    help="Retired: a key carries no scopes",
)
@click.option("--name", help="A label, shown in the list")
@click.option(
    "--expires",
    type=_LIFETIMES,
    default=PacificCliKeyLifetime.THIRTY_DAYS.value,
    show_default=True,
    help="How long the key lasts",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def keys_create(
    runtime: PacificCliRuntime, name: str | None, expires: str, as_json: bool
) -> None:
    """Create a key; its value prints once.

    The key acts as you: whatever your role lets you do, it may do. It carries
    no scopes; a credential that may do less than you is an agent identity's key.

    \b
    pacific keys create --name "CI deploy" --expires 90d
    """
    key = _service(runtime).create_key(
        name=name, lifetime=PacificCliKeyLifetime(expires)
    )
    if as_json:
        click.echo(key.model_dump_json(indent=2))
        return
    click.echo(key.token)
    click.echo(
        f"\nKey {key.key_id}, expires {_expiry(key.expires_at)}. "
        "This is the only time its value is shown. To use it from a profile:\n"
        "  pacific profile add NAME --base-url URL && pacific -p NAME auth set-key --stdin",
        err=True,
    )


@keys_group.command("revoke")
@click.argument("key_id")
@click.pass_obj
def keys_revoke(runtime: PacificCliRuntime, key_id: str) -> None:
    """Revoke one of your keys.

    Calls already using it may succeed for up to a minute.
    """
    _service(runtime).revoke_key(PacificCliKeyId(key_id))
    click.echo(f"Revoked {key_id}")
