"""``pacific agent-run``: be one run of an agent, prove it to the egress, and have a stored secret used for it."""

from __future__ import annotations

import json
import shlex
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from importlib import resources
from pathlib import Path

import click
from pydantic import JsonValue, TypeAdapter, ValidationError

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_DEFAULT_BODY_METHOD,
    PACIFIC_CLI_AGENT_RUN_DEFAULT_METHOD,
    PACIFIC_CLI_AGENT_RUN_FORWARDED_HEADERS,
    PACIFIC_CLI_AGENT_RUN_JSON_MEDIA_TYPE,
    PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_EXIT_CODE,
    PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_STATUS,
    PACIFIC_CLI_AGENT_RUN_SKILL_DIR,
    PACIFIC_CLI_AGENT_RUN_SKILL_FILE,
    PACIFIC_CLI_AGENT_RUN_SKILL_NAME,
    PacificCliAgentRunEnvironment,
)
from pacific_cli.agent_run.keys import PacificCliAgentRunTokenReader
from pacific_cli.agent_run.probe import PacificCliAgentRunProbeService
from pacific_cli.agent_run.service import PacificCliAgentRunService
from pacific_cli.agent_run.store import PacificCliAgentRunStore
from pacific_cli.agent_run.types import (
    PacificCliAgentRunCatalog,
    PacificCliAgentRunDescription,
    PacificCliAgentRunOutsideFailure,
    PacificCliAgentRunPresentedReply,
    PacificCliAgentRunPresentRequest,
    PacificCliAgentRunProbeCaseName,
    PacificCliAgentRunProbeReport,
    PacificCliAgentRunRefusedError,
    PacificCliAgentRunUseStanding,
)
from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliBaseUrl,
    PacificCliError,
    PacificCliProfileForgetter,
    PacificCliProfileName,
)

_BASE_URL = TypeAdapter(PacificCliBaseUrl)
_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])

_json_option = click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print JSON on stdout, and nothing else there",
)


class PacificCliAgentRunCommands:
    """What ``agent-run``'s own options chose, held until a command asks for the service.

    Nothing is resolved when the group is entered, so ``--help`` needs no
    profile and no egress.
    """

    def __init__(
        self,
        runtime: PacificCliRuntime,
        *,
        egress_url: str | None,
        run_file: Path | None,
    ) -> None:
        self._runtime = runtime
        self._egress_url = egress_url
        self._run_file = run_file

    def store(self) -> PacificCliAgentRunStore:
        """Where this command's run is kept: ``--run-file``, PACIFIC_AGENT_RUN_FILE, then the profile's own file."""
        settings = self._runtime.settings
        moved = self._run_file or PacificCliAgentRunEnvironment().file
        if moved is not None:
            return PacificCliAgentRunStore(
                moved, lock_timeout=settings.credentials_lock_timeout
            )
        return PacificCliAgentRunStore.for_profile(
            self._runtime.resolved().name, settings=settings
        )

    def service(self) -> PacificCliAgentRunService:
        """The run service for the selected profile, saying what it waits on on stderr."""
        return PacificCliAgentRunService(
            self._runtime.client(),
            http=self._runtime.http,
            store=self.store(),
            settings=self._runtime.settings,
            egress_url=self._egress_url,
            notify=lambda message: click.echo(message, err=True),
        )


def pacific_cli_agent_run_forgetter(
    settings: PacificCliSettings,
) -> PacificCliProfileForgetter:
    """What the profile service calls when a profile is removed or pointed at another server.

    The run saved for the profile was for the server it pointed at, and its
    private key goes with it. A run kept somewhere else (``--run-file``) is
    not the profile's to delete.
    """

    def forget(name: PacificCliProfileName) -> None:
        if PacificCliAgentRunStore.for_profile(name, settings=settings).delete():
            click.echo(f"Deleted the agent run saved for {name}.")

    return forget


def _egress_url(
    _ctx: click.Context, _param: click.Parameter, value: str | None
) -> str | None:
    if value is None:
        return None
    try:
        return _BASE_URL.validate_python(value)
    except ValidationError as exc:
        raise click.BadParameter(
            "; ".join(error["msg"] for error in exc.errors())
        ) from exc


@contextmanager
def _refusal_shown(*, as_json: bool) -> Generator[None]:
    """With ``--json``, an egress refusal is printed as JSON on stdout before it ends the command.

    Its one line still goes to stderr, and the command still exits 1.
    """
    try:
        yield
    except PacificCliAgentRunRefusedError as refused:
        if as_json:
            click.echo(refused.output().model_dump_json(indent=2))
        raise


@click.group("agent-run")
@click.option(
    "--egress-url",
    callback=_egress_url,
    help="The agent egress, such as https://agent-egress.pacific.app (default: "
    "$PACIFIC_EGRESS_URL, then the saved run's, then the profile's)",
)
@click.option(
    "--run-file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Where the run is kept (default: $PACIFIC_AGENT_RUN_FILE, then "
    "agent-runs/PROFILE.json under the configuration directory)",
)
@click.pass_context
def agent_run_group(
    ctx: click.Context, egress_url: str | None, run_file: Path | None
) -> None:
    """Act as one run of an agent, using secrets it never holds.

    A run is a key pair made on this machine. `start` trades the agent's API
    key for an identity token that names the public half; after that every
    request to the egress carries the token and a proof signed with the
    private half, and the egress attaches the secret itself.

    The profile's credential must be the agent's own API key (PACIFIC_API_KEY,
    or `pacific auth set-key`); a browser sign-in is a person, not an agent.
    """
    ctx.obj = PacificCliAgentRunCommands(
        ctx.obj, egress_url=egress_url, run_file=run_file
    )


@agent_run_group.command("start")
@click.option(
    "--ephemeral",
    is_flag=True,
    help="Keep nothing: the key pair is dropped and no run file is written, so "
    "this only checks that the agent's key can begin a run",
)
@click.option(
    "--new",
    is_flag=True,
    help="Begin a new run, with a new key and run id, in place of the saved one",
)
@_json_option
@click.pass_obj
def agent_run_start(
    commands: PacificCliAgentRunCommands, ephemeral: bool, new: bool, as_json: bool
) -> None:
    """Begin a run, or carry on the saved one: get an identity token for it.

    The private key stays in the run file, which only you can read. A run
    already saved for this profile is carried on: it keeps its key, so its
    run id stays the same, and its identity token is renewed now. --new
    begins a new run in its place.
    """
    started = commands.service().start(ephemeral=ephemeral, new=new)
    if as_json:
        click.echo(started.description.printed())
        return
    if ephemeral:
        click.echo(
            "The agent's key can begin a run. Nothing was kept, so this one cannot be used."
        )
    elif started.resumed:
        click.echo("Carried on the saved agent run; its run id is unchanged.")
    else:
        click.echo("Started an agent run.")
    _echo_description(started.description)


@agent_run_group.command("renew")
@click.option(
    "--if-due",
    "only_if_due",
    is_flag=True,
    help="Renew only when the token lapses within the refresh window, as every "
    "other command does before it sends anything",
)
@_json_option
@click.pass_obj
def agent_run_renew(
    commands: PacificCliAgentRunCommands, only_if_due: bool, as_json: bool
) -> None:
    """Get a new identity token for the saved run now.

    The run keeps its key, so its run id and workload stay the same, and an
    approval given to the run still applies. It needs the agent's API key,
    as start does. Every command renews a token about to lapse on its own;
    this is for a harness that holds the token itself, or a long step that
    should start with a full lifetime.
    """
    renewal = commands.service().renew(only_if_due=only_if_due)
    if as_json:
        click.echo(renewal.description.printed())
        return
    click.echo(
        "Renewed the run's identity token; its run id is unchanged."
        if renewal.renewed
        else "The run's identity token is not due for renewal, so nothing was asked."
    )
    _echo_description(renewal.description)


@agent_run_group.command("show")
@click.option(
    "--token", "with_token", is_flag=True, help="Also print the raw identity token"
)
@_json_option
@click.pass_obj
def agent_run_show(
    commands: PacificCliAgentRunCommands, with_token: bool, as_json: bool
) -> None:
    """Show the saved run and what its identity token says.

    Reads the run file only: nothing is sent and the token is not renewed.
    The token's signature is the egress's to check, not this command's. The
    private key is never printed.
    """
    service = commands.service()
    run = service.saved()
    description = service.described(run, with_token=with_token)
    if as_json:
        click.echo(description.printed())
        return
    _echo_description(description)
    decoded = PacificCliAgentRunTokenReader.decoded(run.identity_token)
    click.echo("\nidentity token header:")
    click.echo(json.dumps(decoded.header, indent=2))
    click.echo("identity token claims:")
    click.echo(json.dumps(decoded.claims, indent=2))
    if with_token:
        click.echo("\nidentity token:")
        click.echo(run.identity_token)


@agent_run_group.command("whoami")
@_json_option
@click.pass_obj
def agent_run_whoami(commands: PacificCliAgentRunCommands, as_json: bool) -> None:
    """Ask the egress who it takes this run to be.

    Sends the identity token and a fresh proof; the answer is what the egress
    established from them, not what the run claims.
    """
    with _refusal_shown(as_json=as_json):
        reply = commands.service().whoami()
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    identity = reply.parsed
    click.echo(f"workload:        {identity.workload}")
    click.echo(f"run id:          {identity.run_key}")
    click.echo(f"organization:    {identity.organization_id}")
    click.echo(f"agent:           {identity.agent_identity_id}")
    click.echo(f"answers for it:  {identity.accountable_user_id}")
    click.echo(f"acting user:     {identity.acting_user_id}")
    click.echo(f"expires:         {_when(identity.expires_at)}")


@agent_run_group.command("curl")
@click.argument("url")
@click.option(
    "--secret",
    required=True,
    help="The stored secret the egress attaches: the NAME of prn:secret:NAME",
)
@click.option(
    "-X",
    "--request",
    "method",
    help="The outside request's method (default: "
    f"{PACIFIC_CLI_AGENT_RUN_DEFAULT_METHOD}, or "
    f"{PACIFIC_CLI_AGENT_RUN_DEFAULT_BODY_METHOD} with --json-body)",
)
@click.option(
    "-H",
    "--header",
    "headers",
    multiple=True,
    help="A header to send, as 'name: value'. The egress forwards only: "
    f"{', '.join(PACIFIC_CLI_AGENT_RUN_FORWARDED_HEADERS)}",
)
@click.option(
    "--json-body",
    help="A JSON object to send as the body, or @FILE to read one from a file",
)
@click.option(
    "-i",
    "--include",
    is_flag=True,
    help="Print the outside system's status and headers before the body",
)
@click.option(
    "-f",
    "--fail",
    "fail",
    is_flag=True,
    help=f"Exit {PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_EXIT_CODE} and print no "
    f"body when the outside system answers "
    f"{PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_STATUS} or above",
)
@click.option(
    "--wait",
    is_flag=True,
    help="When a policy holds the use for approval: print the link, wait for "
    "the decision, and ask again",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Send nothing: say whether the egress would make this request "
    "(allowed), hold it for approval (needs_approval), or refuse it",
)
@_json_option
@click.pass_obj
def agent_run_curl(
    commands: PacificCliAgentRunCommands,
    url: str,
    secret: str,
    method: str | None,
    headers: tuple[str, ...],
    json_body: str | None,
    include: bool,
    fail: bool,
    wait: bool,
    dry_run: bool,
    as_json: bool,
) -> None:
    """Have the egress send a request to URL with a stored secret, and print the reply.

    The run sends no credential: it names the secret, and the egress attaches
    it if a policy lets this agent use it for this destination. Exits 0
    whenever the egress made the request, whatever the outside system
    answered (see --fail), and 1 when the egress refused.

    With --dry-run the egress makes no request and asks nobody for an
    approval. It answers what this exact request would meet: `allowed`,
    `needs_approval`, or the refusal, with exit 1, that sending it would get.
    """
    if dry_run and (wait or include or fail):
        raise click.UsageError(
            "--dry-run sends nothing, so --wait, -i and --fail have nothing to act on"
        )
    body = _json_body(json_body)
    request = PacificCliAgentRunPresentRequest(
        secret=secret,
        method=(
            method
            or (
                PACIFIC_CLI_AGENT_RUN_DEFAULT_METHOD
                if body is None
                else PACIFIC_CLI_AGENT_RUN_DEFAULT_BODY_METHOD
            )
        ).upper(),
        url=url,
        headers=_headers(headers),
        json_body=body,
    )
    service = commands.service()
    if dry_run:
        with _refusal_shown(as_json=as_json):
            checked = service.check(request)
        if as_json:
            click.echo(json.dumps(checked.raw, indent=2))
            return
        click.echo(_standing(checked.parsed.standing, request=request))
        return
    with _refusal_shown(as_json=as_json):
        reply = (
            service.present_once_approved(request) if wait else service.present(request)
        )
    failed = fail and reply.status >= PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_STATUS
    if as_json:
        click.echo(reply.shown().model_dump_json(indent=2))
    elif not failed:
        _echo_reply(reply, include=include)
    if failed:
        raise PacificCliAgentRunOutsideFailure(
            f"The outside system answered {reply.status}"
        )


@agent_run_group.command("secrets")
@_json_option
@click.pass_obj
def agent_run_secrets(commands: PacificCliAgentRunCommands, as_json: bool) -> None:
    """List the stored secrets this run may use, and for what.

    Each with what it is for, where its API's documentation is, the addresses
    it may be sent to, and the requests the organization's policy allowed or
    holds for approval when the egress asked it as this run. A secret this
    agent may not use is not listed, and no value ever is. The policy is
    asked about `/` and the paths it spells: `curl --dry-run` answers for any
    one request.
    """
    with _refusal_shown(as_json=as_json):
        reply = commands.service().secrets()
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    _echo_catalog(reply.parsed)


@agent_run_group.command("skill")
@click.option(
    "--install",
    "install_in",
    is_flag=False,
    flag_value=".",
    type=click.Path(file_okay=False, path_type=Path),
    metavar="[DIR]",
    help=f"Write it to DIR/{PACIFIC_CLI_AGENT_RUN_SKILL_DIR}/"
    f"{PACIFIC_CLI_AGENT_RUN_SKILL_NAME}/{PACIFIC_CLI_AGENT_RUN_SKILL_FILE} "
    "instead of printing it (DIR: this directory when not given)",
)
def agent_run_skill(install_in: Path | None) -> None:
    """Print the instructions an AI agent needs to use these commands.

    A skill: when to reach for a stored secret, how to find out what this
    run may call, how to check and make a request, and what each refusal
    means. Paste it into an agent's instructions, or --install it where
    Claude Code reads a project's skills. Nothing is sent.
    """
    skill = (
        resources.files("pacific_cli.agent_run")
        .joinpath("skill", PACIFIC_CLI_AGENT_RUN_SKILL_FILE)
        .read_text(encoding="utf-8")
    )
    if install_in is None:
        click.echo(skill, nl=False)
        return
    target = (
        install_in
        / PACIFIC_CLI_AGENT_RUN_SKILL_DIR
        / PACIFIC_CLI_AGENT_RUN_SKILL_NAME
        / PACIFIC_CLI_AGENT_RUN_SKILL_FILE
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(skill, encoding="utf-8")
    except OSError as exc:
        raise PacificCliError(
            f"Could not write the skill to {target}: {exc.strerror or exc}"
        ) from exc
    click.echo(f"Wrote the skill to {target}.")


@agent_run_group.command("proof")
@click.argument("method")
@click.argument("path_or_url")
@click.option(
    "--body-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The body the request will send; the proof covers exactly these bytes",
)
@click.option(
    "--curl",
    "as_curl",
    is_flag=True,
    help="Print a complete curl command instead of the two headers",
)
@_json_option
@click.pass_obj
def agent_run_proof(
    commands: PacificCliAgentRunCommands,
    method: str,
    path_or_url: str,
    body_file: Path | None,
    as_curl: bool,
    as_json: bool,
) -> None:
    """Print the two headers that prove one request to the egress.

    PATH_OR_URL is a path on the egress (/v1/identity) or a whole address. The
    proof is good for that method, address, query and body only, for a
    minute, and the egress takes it once.
    """
    if as_curl and as_json:
        raise click.UsageError("--curl and --json are two forms of one answer")
    body = body_file.read_bytes() if body_file is not None else b""
    proof = commands.service().proof(method, target=path_or_url, body=body)
    if as_json:
        click.echo(proof.model_dump_json(indent=2, by_alias=True))
        return
    if as_curl:
        command = ["curl", "-X", proof.method, proof.url]
        for name, value in proof.headers.items():
            command += ["-H", f"{name}: {value}"]
        if body_file is not None:
            command += [
                "-H",
                f"Content-Type: {PACIFIC_CLI_AGENT_RUN_JSON_MEDIA_TYPE}",
                "--data-binary",
                f"@{body_file}",
            ]
        click.echo(shlex.join(command))
    else:
        for name, value in proof.headers.items():
            click.echo(f"{name}: {value}")
    click.echo(
        f"Good for one {proof.method} of {proof.url} until {_when(proof.expires_at)}.",
        err=True,
    )


@agent_run_group.command("probe")
@click.option(
    "--only",
    "only",
    multiple=True,
    type=click.Choice([case.value for case in PacificCliAgentRunProbeCaseName]),
    help="Send only this case; may be given more than once",
)
@_json_option
@click.pass_obj
def agent_run_probe(
    commands: PacificCliAgentRunCommands, only: tuple[str, ...], as_json: bool
) -> None:
    """Send the egress each request it must refuse, and check that it does.

    One request is right and each of the others is wrong in one way: no
    token, a changed token, no proof, a proof used twice, a proof from
    another key or made for another token, address, method, query or body,
    one made to last too long, and one long past its time. Exits 1 when any
    answer differs from the one expected.
    """
    report = PacificCliAgentRunProbeService(commands.service().session()).report(
        [PacificCliAgentRunProbeCaseName(name) for name in only]
    )
    if as_json:
        click.echo(report.model_dump_json(indent=2))
    else:
        _echo_report(report)
    if not report.passed:
        differing = sum(1 for case in report.cases if not case.passed)
        raise PacificCliError(
            f"The egress answered {differing} of {len(report.cases)} probe "
            "requests otherwise than it must"
        )


@agent_run_group.command("end")
@_json_option
@click.pass_obj
def agent_run_end(commands: PacificCliAgentRunCommands, as_json: bool) -> None:
    """Delete the saved run, its private key with it.

    Nothing is sent: the identity token lapses on its own within minutes, and
    without the key nobody can make a proof for it.
    """
    ended = commands.service().end()
    if as_json:
        click.echo(ended.model_dump_json(indent=2))
        return
    click.echo(
        f"Ended the run and deleted {ended.run_file}."
        if ended.ended
        else f"There was no saved run at {ended.run_file}."
    )


def _when(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"


def _echo_description(description: PacificCliAgentRunDescription) -> None:
    """A run in lines. The private key is not in the description, so it cannot be in these."""
    lapsed = description.expires_at <= datetime.now(UTC)
    key = f" (key {description.key_id})" if description.key_id else ""
    click.echo(f"workload:        {description.workload}")
    click.echo(f"run id:          {description.run_id}")
    click.echo(f"organization:    {description.organization_id}")
    click.echo(f"agent:           {description.agent_identity_id}")
    click.echo(f"answers for it:  {description.accountable_user}")
    click.echo(f"acting user:     {description.acting_user}")
    click.echo(f"issued by:       {description.issuer}{key}")
    click.echo(f"issued:          {_when(description.issued_at)}")
    click.echo(
        f"expires:         {_when(description.expires_at)}"
        + (
            " (lapsed; the next request renews it, or `pacific agent-run renew`)"
            if lapsed
            else ""
        )
    )
    click.echo(f"api:             {description.api_url}")
    click.echo(f"egress:          {description.egress_url}")
    if description.run_file is not None:
        click.echo(
            f"run file:        {description.run_file} (owner-only; it holds the "
            "run's private key)"
        )


def _standing(
    standing: PacificCliAgentRunUseStanding | str,
    *,
    request: PacificCliAgentRunPresentRequest,
) -> str:
    """One line on where a checked request stands. Nothing was sent."""
    asked = f"{request.method} {request.url}"
    match standing:
        case PacificCliAgentRunUseStanding.ALLOWED:
            return f"allowed: the egress would send {asked} with {request.secret}."
        case PacificCliAgentRunUseStanding.NEEDS_APPROVAL:
            return (
                f"needs_approval: the egress would hold {asked} until the person "
                "who answers for this run approves it. Sending it is what asks "
                "them; `--wait` then sees it through."
            )
        case _:
            return f"{standing}: the egress answered a standing this CLI does not know."


def _echo_catalog(catalog: PacificCliAgentRunCatalog) -> None:
    """What the run may use, a secret at a time. No value is in a catalog, so none is here."""
    if not catalog.secrets:
        click.echo("No stored secret is this run's to use.")
    for index, secret in enumerate(catalog.secrets):
        if index:
            click.echo()
        click.echo(
            f"{secret.name}: {secret.description}"
            if secret.description
            else secret.name
        )
        if secret.docs_url:
            click.echo(f"  docs      {secret.docs_url}")
        click.echo(f"  sent as   {secret.attached_as}")
        if secret.expires_at is not None:
            click.echo(f"  expires   {_when(secret.expires_at)}")
        for destination in secret.destinations:
            click.echo(f"  {destination.address}")
            for request in destination.requests:
                held = "  (needs approval)" if request.needs_approval else ""
                click.echo(f"    {request.method} {request.path}{held}")
    if not catalog.complete:
        click.echo(
            "The egress stopped at its limit, so this list may be missing some.",
            err=True,
        )


def _echo_reply(reply: PacificCliAgentRunPresentedReply, *, include: bool) -> None:
    """The outside system's reply as curl would show it: the body as it came, to the byte."""
    if include:
        try:
            phrase = f" {HTTPStatus(reply.status).phrase}"
        except ValueError:
            phrase = ""
        click.echo(f"HTTP {reply.status}{phrase}")
        for name, value in reply.headers.items():
            click.echo(f"{name}: {value}")
        click.echo()
    click.echo(reply.content(), nl=False)


def _echo_report(report: PacificCliAgentRunProbeReport) -> None:
    rows = [
        (
            case.case.value,
            case.expected,
            case.got,
            str(case.http_status),
            "ok" if case.passed else "DIFFERS",
        )
        for case in report.cases
    ]
    table = [("case", "expected", "got", "http", ""), *rows]
    widths = [max(len(row[column]) for row in table) for column in range(len(table[0]))]
    for row in table:
        click.echo(
            "  ".join(
                cell.ljust(width) for cell, width in zip(row, widths, strict=True)
            ).rstrip()
        )
    passed = sum(1 for case in report.cases if case.passed)
    click.echo(f"\n{passed} of {len(report.cases)} answered as they must be.")


def _headers(given: tuple[str, ...]) -> dict[str, str]:
    """``name: value`` options as the headers the egress is asked to send."""
    headers: dict[str, str] = {}
    for header in given:
        name, separator, value = header.partition(":")
        if not separator or not name.strip():
            raise click.UsageError(f"-H takes 'name: value', not {header!r}")
        headers[name.strip()] = value.strip()
    return headers


def _json_body(given: str | None) -> dict[str, JsonValue] | None:
    """``--json-body`` as the object to send: written out, or read from ``@FILE``."""
    if given is None:
        return None
    text = given
    if given.startswith("@"):
        try:
            text = Path(given[1:]).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise click.UsageError(
                f"--json-body could not read {given[1:]}: {exc}"
            ) from exc
    try:
        return _JSON_OBJECT.validate_json(text)
    except ValidationError as exc:
        raise click.UsageError(
            '--json-body takes a JSON object, such as \'{"name": "Acme"}\', or '
            "@FILE holding one"
        ) from exc
