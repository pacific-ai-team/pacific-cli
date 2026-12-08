"""``pacific agent-run``: one run of an agent identity, and the requests it makes with stored secrets."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import click
from pydantic import JsonValue, TypeAdapter, ValidationError

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_HEADER_SEPARATOR,
    PACIFIC_CLI_AGENT_RUN_METHODS,
    PacificCliAgentRunSettings,
)
from pacific_cli.agent_run.service import PacificCliAgentRunService
from pacific_cli.agent_run.types import (
    PacificCliAgentRunApproval,
    PacificCliAgentRunSecretRequest,
)
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliError

_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])


def _started(
    runtime: PacificCliRuntime, settings: PacificCliAgentRunSettings
) -> PacificCliAgentRunService:
    return PacificCliAgentRunService.started(
        runtime.client(), http=runtime.http, settings=settings
    )


def _headers(given: tuple[str, ...]) -> dict[str, str]:
    """``--header NAME:VALUE``, once per header."""
    headers: dict[str, str] = {}
    for item in given:
        name, separator, value = item.partition(PACIFIC_CLI_AGENT_RUN_HEADER_SEPARATOR)
        if not separator or not name.strip() or not value.strip():
            raise PacificCliError(
                f"{item!r} is not a header: write it NAME:VALUE. Nothing was sent."
            )
        headers[name.strip()] = value.strip()
    return headers


def _json_object(text: str | None) -> dict[str, JsonValue] | None:
    """``--json-body``: one JSON object, the only body the egress sends."""
    if text is None:
        return None
    try:
        return _JSON_OBJECT.validate_json(text)
    except ValidationError:
        raise PacificCliError(
            '--json-body takes one JSON object, such as \'{"name": "acme"}\'. '
            "Nothing was sent."
        ) from None


def _method(_ctx: click.Context, _param: click.Parameter, given: str) -> str:
    """METHOD as it is sent: in upper case, and one the egress sends."""
    method = given.upper()
    if method not in PACIFIC_CLI_AGENT_RUN_METHODS:
        raise click.BadParameter(
            f"write one of {', '.join(PACIFIC_CLI_AGENT_RUN_METHODS)}"
        )
    return method


@click.group("agent-run")
def agent_run_group() -> None:
    """Act as one run of an agent identity.

    A run starts from the agent identity's own key: set PACIFIC_API_KEY to it,
    or keep it on a profile (`pacific -p NAME auth set-key --stdin`). Each
    command here is one run. It makes a key pair that never leaves this
    process, gets the run an identity token for it, and signs every request
    it sends the profile's agent egress.
    """


@agent_run_group.command("identity")
@click.option("--json", "as_json", is_flag=True, help="Print the egress's reply")
@click.pass_obj
def agent_run_identity(runtime: PacificCliRuntime, as_json: bool) -> None:
    """Start a run and show who it is.

    Gets an identity token as the agent identity whose key the profile holds,
    then asks the agent egress who a request signed by this run comes from:
    its agent identity, its organization and the person who answers for it.
    """
    reply = _started(runtime, PacificCliAgentRunSettings()).identity()
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    identity = reply.parsed
    click.echo(f"run:           {identity.workload}")
    click.echo(f"agent:         {identity.agent_identity_id}")
    click.echo(f"organization:  {identity.organization_id}")
    click.echo(f"accountable:   {identity.accountable_user_id}")
    click.echo(f"acts as:       {identity.acting_user_id}")
    click.echo(f"expires:       {identity.expires_at:%Y-%m-%d %H:%M:%S} UTC")


@agent_run_group.command("request")
@click.argument("method", callback=_method)
@click.argument("url")
@click.option(
    "--secret",
    "-s",
    required=True,
    metavar="NAME",
    help="The stored secret to send it with: the name a policy writes after prn:secret:",
)
@click.option(
    "--header",
    "-H",
    "headers",
    multiple=True,
    metavar="NAME:VALUE",
    help="A header to send with it, such as Accept:application/json. The "
    "credential is never one of them: the egress adds it",
)
@click.option(
    "--json-body",
    metavar="JSON",
    help="A JSON object to send as the request's body",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print the egress's reply: the status, headers and body (base64)",
)
@click.pass_obj
def agent_run_request(
    runtime: PacificCliRuntime,
    method: str,
    url: str,
    secret: str,
    headers: tuple[str, ...],
    json_body: str | None,
    as_json: bool,
) -> None:
    """Make one request with a stored secret.

    Asks the agent egress to send METHOD URL with the secret attached. It does
    so only when a policy attached to the agent identity allows `secret:Use`
    on that secret for this host, method and path, and the secret lists the
    address. This run never holds the secret: what prints is the outside
    system's reply, on stdout; everything else is on stderr.

    \b
    pacific agent-run request GET https://api.crm.example/v1/accounts -s crm_key
    pacific agent-run request POST https://api.crm.example/v1/notes -s crm_key \\
        --json-body '{"account": "acme", "note": "renewal call"}'
    """
    settings = PacificCliAgentRunSettings()
    asked = PacificCliAgentRunSecretRequest(
        secret=secret,
        method=method,
        url=url,
        headers=_headers(headers),
        json_body=_json_object(json_body),
    )
    run = _started(runtime, settings)
    click.echo(f"Run {run.issued.workload}", err=True)
    click.echo(f"{method} {url} with prn:secret:{secret}", err=True)

    def held(approval: PacificCliAgentRunApproval) -> None:
        minutes = int(settings.approval_timeout.total_seconds() // 60)
        click.echo(
            f"Held until approved ({approval.step}). The person who answers for "
            f"this agent identity decides at:\n\n  {approval.approval_url}\n\n"
            f"Waiting up to {minutes} minutes for their answer.",
            err=True,
        )

    outcome = run.request(asked, held=held)
    if as_json:
        click.echo(outcome.reply.model_dump_json(indent=2))
        return
    click.echo(f"{outcome.reply.status} from {urlsplit(url).netloc}", err=True)
    click.echo(outcome.reply.text(), nl=False)
