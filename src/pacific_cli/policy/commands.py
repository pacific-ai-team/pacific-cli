"""``pacific policy``, ``access``, ``activity`` and ``principals``: write permissions, attach them, and see what they decide."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.policy.config import (
    PACIFIC_CLI_POLICY_CHANGES_PAGE_SIZE,
    PACIFIC_CLI_POLICY_ORGANIZATION,
    PACIFIC_CLI_POLICY_PAGE_SIZE,
)
from pacific_cli.policy.service import PacificCliPolicyService, issue_lines
from pacific_cli.policy.types import (
    PACIFIC_CLI_POLICY_ATTACH_KINDS,
    PacificCliAccessKind,
    PacificCliApiCallRecord,
    PacificCliAttachmentList,
    PacificCliCallInternalTools,
    PacificCliCallOutcome,
    PacificCliCallPage,
    PacificCliCallQuery,
    PacificCliCallRecord,
    PacificCliDocumentAction,
    PacificCliEffectiveAccess,
    PacificCliEnforcement,
    PacificCliEnforcementScope,
    PacificCliPolicyKind,
    PacificCliPolicyName,
    PacificCliPrincipalKind,
    PacificCliPrincipalKindPlural,
    PacificCliPrincipalRef,
    PacificCliSimulatedVerdict,
    PacificCliSimulation,
    PacificCliToolAccess,
    PacificCliToolCallRecord,
)

_KIND = click.option(
    "--kind",
    "segment",
    type=click.Choice([segment.value for segment in PacificCliPolicyKind]),
    default=PacificCliPolicyKind.PERMISSION_POLICIES.value,
    show_default=True,
    help="The kind of object",
)
_PRINCIPAL_KIND = click.argument(
    "principal_kind",
    type=click.Choice([kind.value for kind in PacificCliPrincipalKind]),
)
_PRINCIPAL = click.argument("principal", metavar="ID_OR_EMAIL_OR_NAME")
_ATTACH_KIND = click.option(
    "--kind",
    "segment",
    type=click.Choice([kind.value for kind in PACIFIC_CLI_POLICY_ATTACH_KINDS]),
    default=PacificCliPolicyKind.PERMISSION_POLICIES.value,
    show_default=True,
    help="The policy's kind",
)
_TARGET_KIND = click.argument(
    "target_kind",
    type=click.Choice(
        [
            PACIFIC_CLI_POLICY_ORGANIZATION,
            *(kind.value for kind in PacificCliPrincipalKind),
        ]
    ),
)
_TARGET = click.argument("principal", metavar="[ID_OR_EMAIL_OR_NAME]", required=False)
#: The active column: a kind without a kill switch shows "-".
_ACTIVE: dict[bool | None, str] = {True: "yes", False: "no"}


def _print_request_id(request_id: str | None) -> None:
    """The server's id for a write, on stderr so stdout stays the answer.

    ``pacific policy changes`` and ``pacific activity`` show the same id.
    """
    if request_id is not None:
        click.echo(f"request id: {request_id}", err=True)


def _print_coverage(scope: PacificCliEnforcementScope | None) -> None:
    """What the organization applies now: the server's coverage, not the policy's text."""
    if scope is None:
        return
    surfaces = ", ".join(scope.surfaces) or "none"
    click.echo(f"Applied now to: {surfaces}")
    if not scope.document_statements_enforced:
        click.echo(
            "Document statements are not applied to reads until the organization's "
            "documents mode is enforce."
        )


def _print_attachments(attachments: PacificCliAttachmentList) -> None:
    if attachments.items:
        table = Table("policy", "via", box=None)
        for item in attachments.items:
            table.add_row(item.policy, item.target)
        Console().print(table)
    else:
        click.echo("policies: none attached")


def _why(tool: PacificCliToolAccess) -> str:
    """The steps a held call needs, then each identity that did not allow it and by what."""
    parts = [f"needs {', '.join(tool.steps)}"] if tool.steps else []
    for refusal in tool.refused_by:
        by = f" by {', '.join(refusal.statements)}" if refusal.statements else ""
        parts.append(f"{refusal.identity}: {refusal.outcome}{by}")
    return "; ".join(parts)


def _print_access(access: PacificCliEffectiveAccess) -> None:
    if access.kind is PacificCliAccessKind.AGENT:
        click.echo(f"agent {access.id}, acting as user {access.acting_user_id}")
        if access.initiator_user_id is not None:
            click.echo(f"started by user {access.initiator_user_id}")
    else:
        click.echo(f"user {access.id}")
    revision = "-" if access.policy_revision is None else access.policy_revision
    click.echo(f"policy revision: {revision}")
    if not access.enforced:
        click.echo("Not enforced now: each decision is what the policies would answer.")
    if not access.connectors:
        click.echo("connectors: none")
    console = Console(markup=False, highlight=False)
    for connector in access.connectors:
        not_connected = "" if connector.connected else ", not connected"
        click.echo(f"\n{connector.name} ({connector.connector_id}{not_connected})")
        table = Table(box=None)
        for header in ("tool", "declares", "decision", "why"):
            table.add_column(header, overflow="fold")
        for declares, tool in connector.tools():
            table.add_row(
                tool.name, declares, tool.decision.replace("_", " "), _why(tool)
            )
        console.print(table)


@click.group("policy")
def policy_group() -> None:
    """Write, list and attach access policies.

    Permission policies (a grant, or a backstop on the whole organization),
    and the agents, services and principal sets they attach to. Attach grants
    to people, groups, agents, services and principal sets.
    """


def _verdict(verdict: PacificCliSimulatedVerdict) -> str:
    return "allowed" if verdict.allowed else "denied"


def _print_simulation(simulation: PacificCliSimulation) -> None:
    """Each judged document, what decided it, and the count."""
    with_candidates = any(
        document.with_candidates is not None for document in simulation.documents
    )
    click.echo(
        f"as {simulation.as_user_id}  {simulation.action.value}  "
        f"policy revision {simulation.policy_revision}"
    )
    # A PRN is what a policy names a document by: wrapped, never cut short.
    columns: list[Column | str] = [Column("document", overflow="fold"), "active"]
    if with_candidates:
        columns.append("with candidates")
    columns.append(Column("decided by", overflow="fold"))
    table = Table(*columns, box=None)
    for document in simulation.documents:
        deciding = document.with_candidates or document.active
        row = [document.prn, _verdict(document.active)]
        if with_candidates:
            row.append(
                "-"
                if document.with_candidates is None
                else _verdict(document.with_candidates)
            )
        row.append(", ".join(deciding.statements) or "-")
        table.add_row(*row)
    Console().print(table)
    if with_candidates:
        click.echo(
            f"{simulation.allowed} of {simulation.evaluated} allowed with the "
            f"candidate policies ({simulation.allowed_under_active} under the "
            "active policies alone)"
        )
    else:
        click.echo(f"{simulation.allowed} of {simulation.evaluated} allowed")
    if simulation.skipped_prns:
        click.echo(
            "Not judged (not stored, not readable by you, or not yet named): "
            + ", ".join(simulation.skipped_prns)
        )


@policy_group.command("me")
@click.pass_obj
def policy_me(runtime: PacificCliRuntime) -> None:
    """Who you are to the policy engine.

    Your groups, admin standing and what applies to you.
    """
    me = PacificCliPolicyService(runtime.client()).me()
    click.echo(
        f"{me.principal.name} <{me.principal.email or me.principal.id}>  {me.principal.prn}"
    )
    click.echo(f"admin: {'yes' if me.is_admin else 'no'}")
    click.echo(f"groups: {', '.join(group.name for group in me.groups) or '-'}")
    _print_attachments(me.policies)
    _print_coverage(me.enforcement_scope)


def _print_enforcement(enforcement: PacificCliEnforcement) -> None:
    if enforcement.tool_calls:
        click.echo("tool calls: enforced")
    else:
        click.echo(
            "tool calls: not enforced (each decision is what the policies would answer)"
        )
    match enforcement.documents:
        case True:
            click.echo("documents: enforced")
        case False:
            click.echo(
                "documents: not enforced (document statements are not applied to reads)"
            )
        case None:
            click.echo("documents: the server did not say")


@policy_group.command("enforcement")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def policy_enforcement(runtime: PacificCliRuntime, as_json: bool) -> None:
    """Whether your organization enforces policies now.

    One answer for tool calls and one for documents, for the organization you
    are signed in to.
    """
    enforcement = PacificCliPolicyService(runtime.client()).enforcement()
    if as_json:
        click.echo(enforcement.model_dump_json(indent=2))
        return
    _print_enforcement(enforcement)


@policy_group.command("ls")
@_KIND
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def policy_ls(runtime: PacificCliRuntime, segment: str, as_json: bool) -> None:
    """List policies, agents, services or sets.

    The organization's permission policies, or with --kind its principal
    sets, agents, services, resource sets or other objects.
    """
    objects = list(
        PacificCliPolicyService(runtime.client()).objects(PacificCliPolicyKind(segment))
    )
    if as_json:
        click.echo(
            json.dumps(
                [item.model_dump(mode="json", exclude_none=True) for item in objects],
                indent=2,
            )
        )
        return
    # The name is what `get`, `rm` and `attach` take: wrapped, never cut short.
    table = Table(
        Column("name", overflow="fold"), "version", "active", "description", box=None
    )
    for item in objects:
        table.add_row(
            item.metadata.name,
            str(item.metadata.version),
            _ACTIVE.get(None if item.status is None else item.status.active, "-"),
            item.metadata.description or "",
        )
    Console().print(table)


@policy_group.command("get")
@click.argument("name")
@_KIND
@click.pass_obj
def policy_get(runtime: PacificCliRuntime, name: str, segment: str) -> None:
    """Print one object as JSON.

    Edit it and `pacific policy apply` it back.
    """
    item = PacificCliPolicyService(runtime.client()).object(
        PacificCliPolicyKind(segment), name=PacificCliPolicyName(name)
    )
    click.echo(item.model_dump_json(indent=2, exclude_none=True))


@policy_group.command("apply")
@click.option(
    "--file",
    "-f",
    "path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The object, as JSON or YAML (by suffix)",
)
@click.option(
    "--dry-run", is_flag=True, help="Validate and show the change without writing"
)
@click.option(
    "--draft", is_flag=True, help="Save a version that is not active until activated"
)
@click.option(
    "--overwrite",
    is_flag=True,
    help="Write over the latest version instead of refusing when the file's metadata.version is stale",
)
@click.option(
    "--accept-mcp-terms",
    "accepts_mcp_tos",
    is_flag=True,
    help="Accept the Pacific MCP terms of service, for you and on the agent's "
    "behalf; required when an Agent file creates a new agent",
)
@click.pass_obj
def policy_apply(
    runtime: PacificCliRuntime,
    path: Path,
    dry_run: bool,
    draft: bool,
    overwrite: bool,
    accepts_mcp_tos: bool,
) -> None:
    """Create or update a policy from a file.

    Creates it, or writes its next version (as an administrator). The file's
    kind picks where it goes: PermissionPolicy, PrincipalSet, Agent, Service,
    ResourceSet and the server's other kinds. A kind the server API this CLI
    is built for does not have is refused before anything is sent.

    \b
    pacific policy apply -f sales-crm.yaml --dry-run
    pacific policy apply -f salesforce-guardrails.yaml
    """
    service = PacificCliPolicyService(runtime.client())
    result = service.apply(
        service.read_document(path),
        activate=not draft,
        dry_run=dry_run,
        overwrite=overwrite,
        accepts_mcp_tos=accepts_mcp_tos,
    )
    click.echo(json.dumps(result.body, indent=2))
    _print_request_id(result.request_id)


@policy_group.command("simulate")
@click.option(
    "--as",
    "as_user",
    metavar="ID_OR_EMAIL_OR_NAME",
    help="The person to judge as (default: yourself)",
)
@click.option(
    "--action",
    type=click.Choice([action.value for action in PacificCliDocumentAction]),
    default=PacificCliDocumentAction.SEARCH.value,
    show_default=True,
    help="The document action to judge",
)
@click.option(
    "--candidate",
    "candidates",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="An unsaved PermissionPolicy file (JSON, or YAML by suffix) "
    "judged with the active policies (repeatable)",
)
@click.option(
    "--document",
    "documents",
    multiple=True,
    metavar="PRN",
    help="A document to judge, as prn:document:<store>/<id> (repeatable; "
    "default: a sample of what you can read)",
)
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    help="How many documents to sample when none is named (default: the server's cap)",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def policy_simulate(
    runtime: PacificCliRuntime,
    as_user: str | None,
    action: str,
    candidates: tuple[Path, ...],
    documents: tuple[str, ...],
    limit: int | None,
    as_json: bool,
) -> None:
    """Which documents a person could reach.

    Writes nothing (as an administrator). Each document is judged under the active policies and, with --candidate,
    under those plus policies you have not saved yet: a dry run of a change.

    \b
    pacific policy simulate --as alice@acme.com
    pacific policy simulate --as alice@acme.com --candidate restrict.yaml
    """
    service = PacificCliPolicyService(runtime.client())
    simulation = service.simulate(
        as_user=as_user,
        action=PacificCliDocumentAction(action),
        candidates=[service.read_document(path) for path in candidates],
        document_prns=documents,
        limit=limit,
    )
    if as_json:
        click.echo(simulation.model_dump_json(indent=2))
        return
    _print_simulation(simulation)


@policy_group.command("versions")
@click.argument("name")
@_KIND
@click.option("--json", "as_json", is_flag=True, help="Print the server's answer")
@click.pass_obj
def policy_versions(
    runtime: PacificCliRuntime, name: str, segment: str, as_json: bool
) -> None:
    """List an object's saved versions, newest first.

    Which one is in force, whether each write widened access, and who wrote it.
    """
    reply = PacificCliPolicyService(runtime.client()).versions(
        PacificCliPolicyKind(segment), name=PacificCliPolicyName(name)
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    table = Table("version", "active", "widening", "by", "via", "at", "note", box=None)
    for version in reply.parsed.items:
        table.add_row(
            str(version.version),
            "yes" if version.active else "",
            version.widening,
            version.by,
            version.via,
            f"{version.at:%Y-%m-%d %H:%M:%S}",
            version.change_note or "",
        )
    Console().print(table)


@policy_group.command("changes")
@click.option(
    "--limit",
    type=click.IntRange(min=1, max=PACIFIC_CLI_POLICY_PAGE_SIZE),
    default=PACIFIC_CLI_POLICY_CHANGES_PAGE_SIZE,
    show_default=True,
    help="How many changes",
)
@click.option("--cursor", help="The cursor a previous page printed")
@click.option("--json", "as_json", is_flag=True, help="Print the server's answer")
@click.pass_obj
def policy_changes(
    runtime: PacificCliRuntime, limit: int, cursor: str | None, as_json: bool
) -> None:
    """The organization's policy change history, newest first.

    Each write, activation, attach, detach and delete, with the request id
    that made it (the X-Request-Id a refused or accepted command reports).
    """
    reply = PacificCliPolicyService(runtime.client()).changes(
        limit=limit, cursor=cursor
    )
    if as_json:
        click.echo(json.dumps(reply.raw, indent=2))
        return
    table = Table(
        "at",
        "change",
        "kind",
        Column("name", overflow="fold"),
        "version",
        "by",
        Column("request", overflow="fold"),
        box=None,
    )
    for change in reply.parsed.items:
        table.add_row(
            f"{change.at:%Y-%m-%d %H:%M:%S}",
            change.change,
            change.kind.value,
            change.name
            if change.target is None
            else f"{change.name} -> {change.target}",
            "-" if change.version is None else str(change.version),
            change.by,
            change.request_id or "-",
        )
    Console().print(table)
    if reply.parsed.next_cursor is not None:
        click.echo(f"More: --cursor {reply.parsed.next_cursor}")


@policy_group.command("rm")
@click.argument("name")
@_KIND
@click.confirmation_option(prompt="Delete it? Attachments must be removed first.")
@click.pass_obj
def policy_rm(runtime: PacificCliRuntime, name: str, segment: str) -> None:
    """Delete a policy or other object.

    As an administrator; --kind picks principal sets, agents, services,
    resource sets or another kind.
    """
    reply = PacificCliPolicyService(runtime.client()).delete(
        PacificCliPolicyKind(segment), name=PacificCliPolicyName(name)
    )
    click.echo(f"Deleted {reply.parsed.kind} {reply.parsed.name}")
    _print_request_id(reply.request_id)


@click.command("principals")
@click.argument(
    "principal_kind",
    metavar="KIND",
    type=click.Choice(
        [kind.value for kind in PacificCliPrincipalKind]
        + [kind.value for kind in PacificCliPrincipalKindPlural]
    ),
)
@click.option(
    "--query", "-q", help="Match a name, or (as an administrator) a user's email"
)
@click.pass_obj
def principals_command(
    runtime: PacificCliRuntime, principal_kind: str, query: str | None
) -> None:
    """List users, groups, agents, services or principal sets.

    With the ids policies name them by. KIND is user, group, agent, service or
    principal_set, singular or plural (users, groups, agents, services,
    principal_sets).

    \b
    pacific principals users --query alice
    """
    kind = (
        PacificCliPrincipalKind(principal_kind)
        if principal_kind in PacificCliPrincipalKind
        else PacificCliPrincipalKindPlural(principal_kind).principal
    )
    principals = PacificCliPolicyService(runtime.client()).principals(kind, query=query)
    table = Table(
        Column("id", overflow="fold"),
        "name",
        Column("email", overflow="fold"),
        Column("prn", overflow="fold"),
        box=None,
    )
    for principal in principals:
        table.add_row(
            principal.id, principal.name, principal.email or "", principal.prn
        )
    Console().print(table)


@policy_group.command("attached")
@_PRINCIPAL_KIND
@_PRINCIPAL
@click.pass_obj
def policy_attached(
    runtime: PacificCliRuntime, principal_kind: str, principal: str
) -> None:
    """Policies that apply to a principal.

    And what each comes through.

    \b
    pacific policy attached user alice@acme.com
    """
    service = PacificCliPolicyService(runtime.client())
    kind = PacificCliPrincipalKind(principal_kind)
    attached = service.attached(
        kind, principal_id=service.principal_id(kind, reference=principal)
    )
    _print_attachments(attached)
    _print_coverage(attached.enforcement_scope)


def _call_row(record: PacificCliCallRecord) -> list[str]:
    """One call's line: when, how it ended, who, what was called, and why it ended so."""
    who = (
        f"agent {record.agent_id}"
        if record.agent_id is not None
        else record.user_name or record.user_id or "-"
    )
    allowed = [f"by {record.allowed_by}"] if record.allowed_by is not None else []
    if isinstance(record, PacificCliToolCallRecord):
        what = record.tool
        statements = [f"{s.policy}/{s.statement}" for s in record.deciding_statements]
        why = [record.decision, *allowed, *statements]
    elif isinstance(record, PacificCliApiCallRecord):
        what = f"{record.request.method} {record.request.route}"
        why = [str(record.request.status_code), *allowed]
        why += [
            text
            for text in (record.request.refusal_reason, record.request.refusal_message)
            if text is not None
        ]
    else:
        what = f"({getattr(record, 'kind', 'unknown')})"
        why = allowed
    at = record.at.isoformat(timespec="seconds").replace("+00:00", "Z")
    return [at, record.outcome, who, what, " ".join(why)]


def _print_calls(page: PacificCliCallPage) -> None:
    if not page.items:
        click.echo("No calls.")
    for record in page.items:
        click.echo("  ".join(_call_row(record)))
    if page.next_cursor is not None:
        click.echo(f"More: pass --cursor {page.next_cursor}")


@click.command("activity")
@click.option("--agent-id", help="Only calls this agent made (its agent_id)")
@click.option("--user-id", help="Only calls run as this person (their id or email)")
@click.option("--tool", help="Only calls of this tool, e.g. <connector>__<tool>")
@click.option(
    "--outcome",
    type=click.Choice([outcome.value for outcome in PacificCliCallOutcome]),
    help="Only calls that ended so",
)
@click.option("--since", help="Only calls at or after this time (ISO 8601)")
@click.option(
    "--internal-tools",
    type=click.Choice([choice.value for choice in PacificCliCallInternalTools]),
    help="hidden leaves out the tools Pacific's own AI uses to run itself; "
    "the server shows them unless asked",
)
@click.option(
    "--limit",
    type=click.IntRange(1, PACIFIC_CLI_POLICY_PAGE_SIZE),
    help="Calls per page (the server's default when omitted)",
)
@click.option("--cursor", help="Continue from the cursor a previous page printed")
@click.option("--json", "as_json", is_flag=True, help="Print the server's reply")
@click.pass_obj
def activity_command(
    runtime: PacificCliRuntime,
    agent_id: str | None,
    user_id: str | None,
    tool: str | None,
    outcome: str | None,
    since: str | None,
    internal_tools: str | None,
    limit: int | None,
    cursor: str | None,
    as_json: bool,
) -> None:
    """Recent tool and API calls, newest first.

    The organization's tool calls and API calls, and what decided each.

    \b
    pacific activity --agent-id research_bot --outcome blocked
    pacific activity --user-id alice@acme.com --since 2026-11-25T10:00:00Z
    """
    query = PacificCliCallQuery.model_validate(
        {
            "user_id": user_id,
            "agent_id": agent_id,
            "tool": tool,
            "outcome": outcome,
            "since": since,
            "internal_tools": internal_tools,
            "limit": limit,
            "cursor": cursor,
        }
    )
    reply = PacificCliPolicyService(runtime.client()).calls(query)
    if as_json:
        click.echo(json.dumps(reply, indent=2))
        return
    _print_calls(PacificCliCallPage.model_validate(reply))


@click.command("access")
@click.argument(
    "access_kind", type=click.Choice([kind.value for kind in PacificCliAccessKind])
)
@_PRINCIPAL
@click.option("--json", "as_json", is_flag=True, help="Print the server's reply")
@click.pass_obj
def access_command(
    runtime: PacificCliRuntime, access_kind: str, principal: str, as_json: bool
) -> None:
    """What someone can do with each tool.

    What a person, or an agent you may act as, can do with each connector's
    tools.

    \b
    pacific access agent research_bot
    pacific access user alice@acme.com
    """
    service = PacificCliPolicyService(runtime.client())
    kind = PacificCliAccessKind(access_kind)
    reply = service.effective_access(
        kind, principal_id=service.principal_id(kind.principal, reference=principal)
    )
    if as_json:
        click.echo(json.dumps(reply, indent=2))
        return
    _print_access(PacificCliEffectiveAccess.model_validate(reply))


def _target(
    service: PacificCliPolicyService, target_kind: str, principal: str | None
) -> PacificCliPrincipalRef | None:
    """The principal ``attach`` and ``detach`` name, or None for the whole organization."""
    if target_kind == PACIFIC_CLI_POLICY_ORGANIZATION:
        if principal is not None:
            raise click.UsageError("organization takes no ID_OR_EMAIL_OR_NAME")
        return None
    if principal is None:
        raise click.UsageError(f"{target_kind} needs an ID_OR_EMAIL_OR_NAME")
    kind = PacificCliPrincipalKind(target_kind)
    return PacificCliPrincipalRef(
        kind=kind, id=service.principal_id(kind, reference=principal)
    )


@policy_group.command("attach")
@click.argument("policy")
@_TARGET_KIND
@_TARGET
@_ATTACH_KIND
@click.pass_obj
def policy_attach(
    runtime: PacificCliRuntime,
    policy: str,
    target_kind: str,
    principal: str | None,
    segment: str,
) -> None:
    """Attach a policy to the organization or a principal.

    Attaches POLICY to a user, group, agent, service or principal set when it
    is a grant (spec.role: grant), or to the whole organization when it is a
    backstop (spec.role: backstop), as an administrator. The server refuses
    the other route with wrong_target_kind.

    \b
    pacific policy attach board-readers user alice@acme.com
    pacific policy attach board-readers group "Investment Committee"
    pacific policy attach sales-crm principal_set sales-team
    pacific policy attach block-exports organization
    """
    service = PacificCliPolicyService(runtime.client())
    reply = service.attach(
        PacificCliPolicyName(policy),
        kind=PacificCliPolicyKind(segment),
        principal=_target(service, target_kind, principal),
    )
    attached = reply.parsed
    click.echo(f"Attached {attached.policy} to {attached.target}")
    for line in issue_lines("warning", attached.warnings):
        click.echo(line)
    _print_coverage(attached.enforcement_scope)
    _print_request_id(reply.request_id)


@policy_group.command("detach")
@click.argument("policy")
@_TARGET_KIND
@_TARGET
@_ATTACH_KIND
@click.pass_obj
def policy_detach(
    runtime: PacificCliRuntime,
    policy: str,
    target_kind: str,
    principal: str | None,
    segment: str,
) -> None:
    """Detach a policy from the organization or a principal.

    Detaches POLICY from the whole organization or from a user, group, agent,
    service or principal set (as an administrator).

    \b
    pacific policy detach board-readers user alice@acme.com
    pacific policy detach block-exports organization
    """
    service = PacificCliPolicyService(runtime.client())
    reply = service.detach(
        PacificCliPolicyName(policy),
        kind=PacificCliPolicyKind(segment),
        principal=_target(service, target_kind, principal),
    )
    click.echo(f"Detached {reply.parsed.policy} from {reply.parsed.target}")
    _print_request_id(reply.request_id)
