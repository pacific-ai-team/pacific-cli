"""``pacific admin agent-secrets``: credentials agents use and never hold."""

from __future__ import annotations

import sys
from datetime import UTC, datetime

import click
from pydantic import SecretStr

from pacific_cli.admin.agent_secrets import PacificCliAgentSecretService
from pacific_cli.admin.config import PACIFIC_CLI_AGENT_SECRET_REPLACED_UNASKED
from pacific_cli.admin.types import (
    PacificCliAgentSecretRequest,
    PacificCliAgentSecretWrite,
    PacificCliSecretForm,
)
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliError


@click.group("agent-secrets")
def agent_secrets_group() -> None:
    """Credentials your agents use without holding them.

    Store a credential once. A policy names it as prn:secret:NAME, and Pacific
    attaches it to the requests of an agent run that policy allows, to the
    addresses you listed and no others. The agent never holds it. Nothing
    reads a stored value back: not these commands, and not the API.
    """


def _expiry(
    _ctx: click.Context, _param: click.Parameter, given: str | None
) -> datetime | None:
    """WHEN with its offset: the one written, or UTC when none is."""
    if given is None:
        return None
    try:
        when = datetime.fromisoformat(given)
    except ValueError:
        raise click.BadParameter(
            "write a date or a time, such as 2027-03-01 or 2027-03-01T09:00:00+00:00"
        ) from None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _permissions(
    _ctx: click.Context, _param: click.Parameter, given: tuple[str, ...]
) -> dict[str, str]:
    """Each NAME=ACCESS. What either may be is the server's to say."""
    permissions: dict[str, str] = {}
    for one in given:
        name, _, access = one.partition("=")
        if not name or not access:
            raise click.BadParameter(
                "write a permission and how much of it, such as contents=read"
            )
        if name in permissions:
            raise click.BadParameter(f"{name} is given more than once")
        permissions[name] = access
    return permissions


def _value(kind: PacificCliSecretForm, *, from_stdin: bool) -> SecretStr:
    """The secret, from a hidden prompt typed twice or from standard input.

    Never an argument or an option: a command line is kept in shell history
    and shown to every process that lists processes.
    """
    many_lines = kind is PacificCliSecretForm.GITHUB_APP
    if many_lines and not from_stdin:
        raise click.UsageError(
            "A GitHub App's private key is many lines, and a prompt reads one: "
            "pipe the file in with --value-stdin. Nothing was sent."
        )
    if from_stdin:
        # One trailing newline is the pipe's, not the secret's.
        given = sys.stdin.read().removesuffix("\n").removesuffix("\r")
        if not many_lines and ("\n" in given or "\r" in given):
            raise PacificCliError(
                "Standard input held more than one line, and a secret is one "
                "line. Nothing was sent."
            )
    else:
        given = click.prompt(
            "Secret value",
            hide_input=True,
            confirmation_prompt="Again, to confirm",
            err=True,
        )
    if not given:
        raise PacificCliError("No value given. Nothing was sent.")
    return SecretStr(given)


@agent_secrets_group.command("put")
@click.argument("name")
@click.option(
    "--destination",
    "destinations",
    multiple=True,
    required=True,
    metavar="HOST[:PORT]",
    help="An address it may be sent to, over https. Repeat for more. It is "
    "sent nowhere else, whatever a policy allows",
)
@click.option(
    "--form",
    "kind",
    type=click.Choice([form.value for form in PacificCliSecretForm]),
    default=PacificCliSecretForm.BEARER.value,
    show_default=True,
    help="How it is attached. bearer: Authorization: Bearer VALUE. header: in "
    "a header you name. basic: a user name, with VALUE as its password. "
    "client_credentials: VALUE is an OAuth client secret, exchanged at the "
    "token endpoint for the access token that is sent. github_app: VALUE is a "
    "GitHub App's private key, used to get the installation token that is sent",
)
@click.option("--header", help="header: the header it is sent in, such as X-Api-Key")
@click.option(
    "--credential-prefix",
    help="header: what goes ahead of the value, such as 'Token '",
)
@click.option("--username", help="basic: the user name")
@click.option("--client-id", help="client_credentials: the client id")
@click.option("--token-url", help="client_credentials: the token endpoint")
@click.option(
    "--scope",
    "scopes",
    multiple=True,
    help="client_credentials: a scope to ask for. Repeat for more",
)
@click.option("--app-id", help="github_app: the App's id, or its client id")
@click.option(
    "--installation-id",
    type=int,
    help="github_app: the installation of the App a token is for",
)
@click.option(
    "--repository",
    "repositories",
    multiple=True,
    metavar="NAME",
    help="github_app: a repository a token reaches, by name with no owner. At "
    "least one; repeat for more",
)
@click.option(
    "--permission",
    "permissions",
    multiple=True,
    metavar="NAME=ACCESS",
    callback=_permissions,
    help="github_app: a permission a token has, such as contents=read or "
    "pull_requests=write. At least one; repeat for more",
)
@click.option(
    "--expires-at",
    metavar="WHEN",
    callback=_expiry,
    help="When it stops being usable, such as 2027-03-01 or "
    "2027-03-01T09:00:00+00:00. With no offset it is read as UTC",
)
@click.option(
    "--description",
    help="What it is for, in one line, such as \"Acme's CRM: accounts and "
    'contacts". An agent run that may use the secret is shown it '
    "(`pacific agent-run secrets`), so say what an agent needs to know",
)
@click.option(
    "--docs-url",
    metavar="URL",
    help="An https link to the outside system's API documentation, shown to "
    "the run the same way",
)
@click.option(
    "--value-stdin",
    is_flag=True,
    help="Read the value from standard input instead of a prompt. A GitHub "
    "App's key is read no other way",
)
@click.option(
    "--replace",
    is_flag=True,
    help="Replace the secret already stored under NAME: its value, form and "
    "addresses together. Without it, a name that is taken is refused",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def agent_secrets_put(
    runtime: PacificCliRuntime,
    name: str,
    *,
    destinations: tuple[str, ...],
    kind: str,
    header: str | None,
    credential_prefix: str | None,
    username: str | None,
    client_id: str | None,
    token_url: str | None,
    scopes: tuple[str, ...],
    app_id: str | None,
    installation_id: int | None,
    repositories: tuple[str, ...],
    permissions: dict[str, str],
    expires_at: datetime | None,
    description: str | None,
    docs_url: str | None,
    value_stdin: bool,
    replace: bool,
    as_json: bool,
) -> None:
    """Store a secret (needs admin:write).

    Named NAME: prn:secret:NAME in a policy. You are asked for the value at a
    hidden prompt, or pass --value-stdin to pipe it in; it is never an
    argument. Agent runs use a new or replaced secret within about a minute.

    A secret's name is the whole organization's, and nothing can look to see
    whether one is taken. So a name that is taken is refused, and nothing is
    changed. To replace the secret stored under NAME, pass --replace: its
    value, form and addresses are replaced together, and every agent that
    uses it gets the new one. A server that cannot yet refuse replaces it all
    the same, and you are warned that it did.

    --description and --docs-url are for the agent: a run that may use the
    secret is told what it is for and where the API's documentation is, and
    never the value.

    \b
    pacific admin agent-secrets put crm_key --destination api.crm.example \\
        --description "Acme's CRM: accounts and contacts" \\
        --docs-url https://docs.crm.example/api
    pacific admin agent-secrets put billing --form header --header X-Api-Key \\
        --destination billing.example:8443
    pass show crm/client-secret | pacific admin agent-secrets put crm_oauth \\
        --form client_credentials --client-id pacific-agents \\
        --token-url https://login.crm.example/oauth/token \\
        --destination api.crm.example --value-stdin
    pacific admin agent-secrets put github --form github_app \\
        --app-id 123456 --installation-id 7890123 \\
        --repository billing-service --permission contents=read \\
        --destination api.github.com --value-stdin < app.pem
    """
    service = PacificCliAgentSecretService(runtime.client())
    if replace:
        # Before the value is asked for, while there is still time to stop.
        click.echo(
            f"Replacing whatever is stored as prn:secret:{name}: its value, "
            "form and addresses together, for every agent that uses it.",
            err=True,
        )
    stored = service.put(
        name,
        replace=replace,
        request=PacificCliAgentSecretRequest(
            value=_value(PacificCliSecretForm(kind), from_stdin=value_stdin),
            kind=PacificCliSecretForm(kind),
            destinations=list(destinations),
            header=header,
            credential_prefix=credential_prefix,
            username=username,
            client_id=client_id,
            token_url=token_url,
            scopes=list(scopes),
            app_id=app_id,
            installation_id=installation_id,
            repositories=list(repositories),
            permissions=permissions,
            expires_at=expires_at,
            description=description,
            docs_url=docs_url,
        ),
    )
    created = stored.written is PacificCliAgentSecretWrite.CREATED
    if not created and not replace:
        click.echo(
            PACIFIC_CLI_AGENT_SECRET_REPLACED_UNASKED.format(name=stored.name),
            err=True,
        )
    if as_json:
        click.echo(stored.model_dump_json(indent=2))
        return
    verb = "Stored" if created else "Replaced"
    click.echo(
        f"{verb} prn:secret:{stored.name}, to be sent only to "
        f"{', '.join(destinations)}."
    )


@agent_secrets_group.command("remove")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Do not ask before removing it")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def agent_secrets_remove(
    runtime: PacificCliRuntime, name: str, *, yes: bool, as_json: bool
) -> None:
    """Remove a stored secret (needs admin:write).

    It is deleted at once and cannot be recovered. Agent runs stop being able
    to use it within about a minute.

    \b
    pacific admin agent-secrets remove crm_key
    """
    if not yes:
        click.confirm(
            f"Remove prn:secret:{name}? It cannot be recovered.", abort=True, err=True
        )
    removed = PacificCliAgentSecretService(runtime.client()).remove(name)
    if as_json:
        click.echo(removed.model_dump_json(indent=2))
        return
    click.echo(f"Removed prn:secret:{removed.name}")
