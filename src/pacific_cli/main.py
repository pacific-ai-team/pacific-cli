"""The ``pacific`` root command and its groups."""

from __future__ import annotations

from typing import override

import click
import httpx

from pacific_cli.admin.commands import admin_group
from pacific_cli.agent_run.commands import (
    agent_run_group,
    pacific_cli_agent_run_forgetter,
)
from pacific_cli.agents.commands import agents_group
from pacific_cli.aliases.commands import pacific_cli_add_hidden_aliases
from pacific_cli.aliases.config import PACIFIC_CLI_HIDDEN_ALIASES
from pacific_cli.auth.commands import (
    auth_group,
    login_command,
    logout_command,
    profile_group,
    whoami_command,
)
from pacific_cli.auth.config import (
    PACIFIC_CLI_HELP,
    PacificCliEnvironment,
    PacificCliSettings,
)
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliError
from pacific_cli.connectors.commands import connectors_group
from pacific_cli.documents.commands import (
    documents_group,
    job_command,
    ls_command,
    upload_command,
)
from pacific_cli.keys.commands import keys_group
from pacific_cli.monitors.commands import monitors_group
from pacific_cli.policy.commands import (
    access_command,
    activity_command,
    policy_group,
    principals_command,
)
from pacific_cli.samples.commands import samples_group
from pacific_cli.schemas.commands import schemas_group
from pacific_cli.search.commands import search_command
from pacific_cli.tryout.commands import try_command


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
        profile_forgetters=(pacific_cli_agent_run_forgetter(settings),),
    )


for command in (
    login_command,
    logout_command,
    whoami_command,
    try_command,
    upload_command,
    ls_command,
    job_command,
    search_command,
    access_command,
    activity_command,
    principals_command,
    policy_group,
    schemas_group,
    monitors_group,
    connectors_group,
    keys_group,
    profile_group,
    auth_group,
    admin_group,
    agents_group,
    agent_run_group,
    samples_group,
    documents_group,
):
    pacific_cli.add_command(command)
pacific_cli_add_hidden_aliases(pacific_cli, PACIFIC_CLI_HIDDEN_ALIASES)
