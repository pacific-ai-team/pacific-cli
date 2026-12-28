"""``pacific profile``, ``pacific auth`` and the sign-in verbs: which server, as whom, and signing in."""

from __future__ import annotations

import sys
import webbrowser
from datetime import UTC, datetime
from http import HTTPMethod

import click
from pydantic import SecretStr
from rich.console import Console
from rich.table import Table

from pacific_cli.auth.config import (
    PACIFIC_CLI_KEY_MANAGEMENT_SCOPE,
    PACIFIC_CLI_NO_SCOPES,
)
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliCredential,
    PacificCliError,
    PacificCliOAuthCredential,
    PacificCliProbeEnvelope,
    PacificCliSessionSlot,
)
from pacific_cli.config import PACIFIC_CLI_PROBE_PATH
from pacific_cli.policy.service import PacificCliPolicyService
from pacific_cli.policy.types import PacificCliPolicyMe


def _describe(
    credential: PacificCliCredential | None, *, from_environment: bool
) -> str:
    """One line on how a profile authenticates; never the secret."""
    match credential:
        case None:
            return "signed out"
        case PacificCliApiKeyCredential():
            return "API key (PACIFIC_API_KEY)" if from_environment else "API key"
        case PacificCliOAuthCredential(expires_at=expires_at):
            state = "expired" if expires_at <= datetime.now(UTC) else "valid"
            return f"browser session (access token {state} until {expires_at:%Y-%m-%d %H:%M} UTC; refreshes itself)"


@click.group("profile")
def profile_group() -> None:
    """Choose which server and identity to use.

    One profile per server and person.
    """


@profile_group.command("add")
@click.argument("name")
@click.option(
    "--base-url",
    required=True,
    help="The server's origin, such as https://api.pacific.app or http://localhost:5001",
)
@click.option(
    "--mcp-url",
    help="The server's MCP endpoint, for acting as an agent, such as "
    "https://mcp.pacific.app. Kept when left out",
)
@click.option(
    "--egress-url",
    help="The server's agent egress, for `pacific agent-run`, such as "
    "https://agent-egress.pacific.app. Kept when left out, while the server "
    "stays the same",
)
@click.option("--use", "make_current", is_flag=True, help="Make it the current profile")
@click.pass_obj
def profile_add(
    runtime: PacificCliRuntime,
    name: str,
    base_url: str,
    mcp_url: str | None,
    egress_url: str | None,
    make_current: bool,
) -> None:
    """Add a profile, or repoint one.

    Pointing an existing profile at another server signs it out, deletes an
    agent run saved for it, and drops its agent egress unless one is named.
    Running it again with the same --base-url keeps the sign-in, so it is also
    how to add an MCP endpoint or an agent egress to a profile you already use.
    """
    profile = runtime.profiles.add(
        name,
        base_url=base_url,
        mcp_url=mcp_url,
        egress_url=egress_url,
        make_current=make_current,
    )
    click.echo(f"Profile {name} -> {profile.base_url}")
    current = runtime.profiles.current()
    if current != name:
        click.echo(
            f"Current profile is still {current}; pass --use or run "
            f"`pacific profile use {name}` to switch."
        )
    if profile.mcp_url is not None:
        click.echo(f"MCP endpoint:  {profile.mcp_url}")
    if profile.egress_url is not None:
        click.echo(f"Agent egress:  {profile.egress_url}")
    click.echo(f"Sign in: pacific -p {name} login   (or: auth set-key)")
    if profile.mcp_url is not None:
        click.echo(f"         pacific -p {name} login --mcp   (to act as an agent)")


@profile_group.command("ls")
@click.pass_obj
def profile_ls(runtime: PacificCliRuntime) -> None:
    """List profiles; the current one is marked.

    ``prod`` (Pacific's cloud, the default) and ``local`` are built in.
    """
    stored = runtime.profiles.config().profiles
    current = runtime.profiles.current()
    credentials = runtime.profiles.credentials().profiles
    table = Table("", "profile", "server", "credential", box=None)
    for name, profile in sorted(runtime.profiles.profiles().items()):
        table.add_row(
            "*" if name == current else "",
            name if name in stored else f"{name} (built-in)",
            profile.base_url,
            _describe(credentials.get(name), from_environment=False),
        )
    Console().print(table)
    click.echo(f"\nStored in {runtime.profiles.directory}")


@profile_group.command("use")
@click.argument("name")
@click.pass_obj
def profile_use(runtime: PacificCliRuntime, name: str) -> None:
    """Make a profile the current one.

    NAME is then the profile commands use when none is named.
    """
    runtime.profiles.use(name)
    click.echo(f"Now using {name}")


@profile_group.command("rm")
@click.argument("name")
@click.pass_obj
def profile_rm(runtime: PacificCliRuntime, name: str) -> None:
    """Sign out of a profile and forget it.

    Revokes NAME's browser sessions first, and deletes an agent run saved
    for it, private key included.
    """
    runtime.profiles.require_stored(name)
    click.echo(runtime.sign_out(name))
    mcp = runtime.sign_out_mcp(name)
    if mcp is not None:
        click.echo(mcp)
    runtime.profiles.remove(name)
    click.echo(f"Removed {name}")


@profile_group.command("show")
@click.pass_obj
def profile_show(runtime: PacificCliRuntime) -> None:
    """Show which profile commands use, and why."""
    profile = runtime.resolved()
    click.echo(
        f"profile:    {profile.name or '(none)'}  [chosen by {profile.source.value}]"
    )
    click.echo(f"server:     {profile.base_url}")
    click.echo(
        "credential: "
        + _describe(
            profile.credential, from_environment=profile.credential_from_environment
        )
    )
    if profile.mcp_url is not None:
        click.echo(f"mcp:        {profile.mcp_url}")
        click.echo(
            "mcp login:  " + _describe(profile.mcp_session, from_environment=False)
        )
    if profile.egress_url is not None:
        click.echo(f"egress:     {profile.egress_url}")


@click.group("auth")
def auth_group() -> None:
    """API keys and bearer tokens for scripts.

    Sign in with `pacific login`; see who you are with `pacific whoami`.
    """


def _asks_to_manage_keys(
    _context: click.Context, _parameter: click.Parameter, scopes: tuple[str, ...]
) -> bool:
    """``--scope`` as whether the sign-in asks for keys:manage; any other scope is refused."""
    refused = sorted(set(scopes) - {PACIFIC_CLI_KEY_MANAGEMENT_SCOPE})
    if refused:
        raise click.BadParameter(
            f"{', '.join(refused)} cannot be asked for. {PACIFIC_CLI_NO_SCOPES}"
        )
    return bool(scopes)


@click.command("login")
@click.option(
    "--scope",
    "-s",
    "manage_keys",
    multiple=True,
    metavar="keys:manage",
    callback=_asks_to_manage_keys,
    help="keys:manage, to let the session manage API keys. A sign-in carries "
    "no other scope: it acts as you",
)
@click.option(
    "--no-browser",
    is_flag=True,
    help="Print the sign-in link instead of opening a browser (for a remote shell, forward the port it names)",
)
@click.option(
    "--mcp",
    "to_mcp",
    is_flag=True,
    help="Sign in to the profile's MCP endpoint instead, to act as an agent",
)
@click.pass_obj
def login_command(
    runtime: PacificCliRuntime, manage_keys: bool, no_browser: bool, to_mcp: bool
) -> None:
    """Sign in in the browser.

    As you do in the Pacific app. The session is bound to the public API and
    acts as you, with whatever access you have: a sign-in carries no
    scopes. `--scope keys:manage` also lets it create, list and revoke your API
    keys. It refreshes itself, and lasts until you sign out or stop using it
    for the server's refresh lifetime.

    With --mcp it signs in to the profile's MCP endpoint instead, a separate
    session that `search --as` and `agents list` use. Approving it accepts
    the server's MCP terms, as connecting any MCP client does.
    """
    profile = runtime.stored_profile()

    def show(*, url: str) -> None:
        click.echo(f"Sign in at:\n\n  {url}\n", err=True)
        if not no_browser and not webbrowser.open(url):
            click.echo("Could not open a browser; open the link above.", err=True)

    if to_mcp:
        if manage_keys:
            raise click.UsageError(
                f"--scope {PACIFIC_CLI_KEY_MANAGEMENT_SCOPE} is for an API sign-in; "
                "an MCP sign-in takes no scope"
            )
        mcp_url = runtime.resolved().mcp_url
        if mcp_url is None:
            raise PacificCliError(
                f"{profile.name} names no MCP endpoint; add one with `pacific profile "
                f"add {profile.name} --base-url {profile.base_url} --mcp-url URL`"
            )
        session = runtime.oauth.login_mcp(mcp_url, open_browser=show)
        runtime.profiles.save_session(
            profile.name, slot=PacificCliSessionSlot.MCP, session=session
        )
        click.echo(f"Signed in to {mcp_url} (profile {profile.name}).")
        return

    if profile.credential_from_environment:
        click.echo(
            "Note: PACIFIC_API_KEY is set and is used instead of this session.",
            err=True,
        )
    signed_in = runtime.oauth.login(
        profile.base_url, manage_keys=manage_keys, open_browser=show
    )
    runtime.profiles.save_credential(profile.name, credential=signed_in.credential)
    keys = ", able to manage API keys" if manage_keys else ""
    click.echo(
        f"Signed in to {profile.base_url} as user {signed_in.probe.user_id} "
        f"(profile {profile.name}){keys}."
    )


@auth_group.command("set-key")
@click.option(
    "--stdin",
    "from_stdin",
    is_flag=True,
    help="Read the key from standard input instead of a prompt",
)
@click.pass_obj
def auth_set_key(runtime: PacificCliRuntime, from_stdin: bool) -> None:
    """Store an API key on the profile.

    Mint one in the Pacific app under API keys, or with `pacific keys create`.
    """
    profile = runtime.stored_profile()
    key = (
        sys.stdin.read().strip()
        if from_stdin
        else click.prompt("API key", hide_input=True).strip()
    )
    if not key:
        raise PacificCliError("No key given")
    if any(character.isspace() for character in key):
        # A key is one token; spaces or lines mean something else was pasted
        # (pbpaste of a copied command), and storing it breaks every command.
        raise PacificCliError(
            "That is not an API key: it has spaces or several lines. Copy the key "
            "itself and try again; nothing was stored."
        )
    runtime.profiles.save_credential(
        profile.name, credential=PacificCliApiKeyCredential(api_key=SecretStr(key))
    )
    click.echo(f"Stored an API key on profile {profile.name}.")


@click.command("whoami")
@click.pass_obj
def whoami_command(runtime: PacificCliRuntime) -> None:
    """Show who you are signed in as.

    Asks the server who this profile acts as: you, or for an agent's key, the
    agent identity (its id and name) beside the person it is bound to. What
    either may do is its policy, which the last line says how to read: a
    credential carries no scopes.
    """
    client = runtime.client()
    profile = client.profile
    click.echo(f"profile: {profile.name or '(PACIFIC_BASE_URL)'} -> {profile.base_url}")
    probe = client.parsed(
        PacificCliProbeEnvelope, method=HTTPMethod.GET, path=PACIFIC_CLI_PROBE_PATH
    ).data
    click.echo(f"user:    {probe.user_id}")
    click.echo(f"auth:    {probe.auth_type}")
    try:
        me: PacificCliPolicyMe | None = PacificCliPolicyService(client).me()
    except PacificCliApiError as exc:
        # Who the credential is still stands on the probe; why the policy
        # engine would not say more is printed, never dropped.
        me = None
        click.echo(f"policy:  the server would not say: {exc.format_message()}")
    agent = None if me is None else me.session_agent
    if agent is not None:
        click.echo(
            f"acting:  agent {agent.id} ({agent.name}), for user {probe.user_id}"
        )
        click.echo(
            f"policy:  `pacific policy get {agent.id} --kind agents`, and what it "
            f"may call now: `pacific access agent {agent.id}`"
        )
    elif probe.agent_identity_id is not None:
        click.echo(f"acting:  agent identity {probe.agent_identity_id}")
    else:
        click.echo("acting:  you")
        if me is not None:
            click.echo(
                "policy:  `pacific policy me`, and what you may call now: "
                f"`pacific access user {me.principal.email or me.principal.id}`"
            )
    if profile.mcp_url is not None:
        click.echo(
            f"mcp:     {profile.mcp_url} -- "
            + _describe(profile.mcp_session, from_environment=False)
        )


@auth_group.command("token")
@click.pass_obj
def auth_token(runtime: PacificCliRuntime) -> None:
    """Print a bearer token for scripts.

    Refreshed first if it was about to expire.

    curl -H "Authorization: Bearer $(pacific auth token)" "$URL/public/v1/documents"
    """
    click.echo(runtime.client().bearer())


@click.command("logout")
@click.pass_obj
def logout_command(runtime: PacificCliRuntime) -> None:
    """Sign out and revoke browser sessions.

    Revokes the profile's browser sessions (API and MCP) and forgets its
    credential.
    """
    profile = runtime.stored_profile()
    click.echo(runtime.sign_out(profile.name))
    mcp = runtime.sign_out_mcp(profile.name)
    if mcp is not None:
        click.echo(mcp)
