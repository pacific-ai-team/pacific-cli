"""The ``pacific`` root command and its groups."""

from __future__ import annotations

from typing import override

import click
import httpx

from pacific_cli.admin.commands import admin_group
from pacific_cli.agents.commands import agents_group
from pacific_cli.auth.commands import auth_group, profile_group
from pacific_cli.auth.config import (
    PACIFIC_CLI_HELP,
    PacificCliEnvironment,
    PacificCliSettings,
)
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliError
from pacific_cli.documents.commands import documents_group
from pacific_cli.keys.commands import keys_group
from pacific_cli.policy.commands import policy_group
from pacific_cli.samples.commands import samples_group
from pacific_cli.search.commands import search_command


class PacificCliGroup(click.Group):
    """The root group: a server that cannot be reached is a one-line error, not a traceback."""

    @override
    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except httpx.TransportError as exc:
            raise PacificCliError(f"Could not reach {exc.request.url}: {exc}") from exc


@click.group(cls=PacificCliGroup, help=PACIFIC_CLI_HELP)
@click.option(
    "--profile",
    "-p",
    "requested_profile",
    help="The profile to run as (default: $PACIFIC_PROFILE, then the current profile)",
)
@click.pass_context
def pacific_cli(ctx: click.Context, requested_profile: str | None) -> None:
    settings = PacificCliSettings()
    http = httpx.Client(timeout=settings.http_timeout.total_seconds())
    ctx.call_on_close(http.close)
    ctx.obj = PacificCliRuntime(
        settings,
        environment=PacificCliEnvironment(),
        http=http,
        requested_profile=requested_profile,
    )


pacific_cli.add_command(profile_group)
pacific_cli.add_command(auth_group)
pacific_cli.add_command(documents_group)
pacific_cli.add_command(policy_group)
pacific_cli.add_command(keys_group)
pacific_cli.add_command(admin_group)
pacific_cli.add_command(search_command)
pacific_cli.add_command(agents_group)
pacific_cli.add_command(samples_group)
