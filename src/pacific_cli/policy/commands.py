"""``pacific policy``: write permissions, list them, and attach them to principals."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.console import Console
from rich.table import Column, Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.policy.service import PacificCliPolicyService
from pacific_cli.policy.types import (
    PacificCliAttachmentList,
    PacificCliDocumentAction,
    PacificCliEnforcementScope,
    PacificCliPolicyKind,
    PacificCliPolicyName,
    PacificCliPrincipalKind,
    PacificCliSimulatedVerdict,
    PacificCliSimulation,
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
    _print_coverage(attachments.enforcement_scope)


@click.group("policy")
def policy_group() -> None:
    """Access policies: write them, list them, attach them to people, groups, agents and services."""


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
    """Who you are to the policy engine: your groups, admin standing and what applies to you."""
    me = PacificCliPolicyService(runtime.client()).me()
    click.echo(
        f"{me.principal.name} <{me.principal.email or me.principal.id}>  {me.principal.prn}"
    )
    click.echo(f"admin: {'yes' if me.is_admin else 'no'}")
    click.echo(f"groups: {', '.join(group.name for group in me.groups) or '-'}")
    _print_attachments(me.policies)


@policy_group.command("list")
@_KIND
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
@click.pass_obj
def policy_list(runtime: PacificCliRuntime, segment: str, as_json: bool) -> None:
    """List the organization's policies (or agents, services, resource sets with --kind)."""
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
    table = Table("name", "version", "active", "description", box=None)
    for item in objects:
        table.add_row(
            item.metadata.name,
            str(item.metadata.version),
            "-" if item.status is None else ("yes" if item.status.active else "no"),
            item.metadata.description or "",
        )
    Console().print(table)


@policy_group.command("get")
@click.argument("name")
@_KIND
@click.pass_obj
def policy_get(runtime: PacificCliRuntime, name: str, segment: str) -> None:
    """Print one object as JSON: edit it and `policy apply` it back."""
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
    """Create a policy from a file, or write its next version (as an administrator)."""
    service = PacificCliPolicyService(runtime.client())
    result = service.apply(
        service.read_document(path),
        activate=not draft,
        dry_run=dry_run,
        overwrite=overwrite,
        accepts_mcp_tos=accepts_mcp_tos,
    )
    click.echo(json.dumps(result, indent=2))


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
    help="An unsaved PermissionPolicy file (JSON, or YAML by suffix) judged with "
    "the active policies (repeatable)",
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
    """Which documents a person could reach, without writing anything (as an administrator).

    Each document is judged under the active policies and, with --candidate,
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


@policy_group.command("delete")
@click.argument("name")
@_KIND
@click.confirmation_option(prompt="Delete it? Attachments must be removed first.")
@click.pass_obj
def policy_delete(runtime: PacificCliRuntime, name: str, segment: str) -> None:
    """Delete an object (as an administrator)."""
    deleted = PacificCliPolicyService(runtime.client()).delete(
        PacificCliPolicyKind(segment), name=PacificCliPolicyName(name)
    )
    click.echo(f"Deleted {deleted.kind} {deleted.name}")


@policy_group.command("principals")
@_PRINCIPAL_KIND
@click.option(
    "--query", "-q", help="Match a name, or (as an administrator) a user's email"
)
@click.pass_obj
def policy_principals(
    runtime: PacificCliRuntime, principal_kind: str, query: str | None
) -> None:
    """List users, groups, agents or services, with the ids policies name them by."""
    principals = PacificCliPolicyService(runtime.client()).principals(
        PacificCliPrincipalKind(principal_kind), query=query
    )
    table = Table("id", "name", "email", "prn", box=None)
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
    """The policies that apply to a principal, and what each comes through.

    \b
    pacific policy attached user alice@acme.com
    """
    service = PacificCliPolicyService(runtime.client())
    kind = PacificCliPrincipalKind(principal_kind)
    _print_attachments(
        service.attached(
            kind, principal_id=service.principal_id(kind, reference=principal)
        )
    )


@policy_group.command("attach")
@click.argument("policy")
@_PRINCIPAL_KIND
@_PRINCIPAL
@click.pass_obj
def policy_attach(
    runtime: PacificCliRuntime, policy: str, principal_kind: str, principal: str
) -> None:
    """Attach POLICY to a user, group, agent or service (as an administrator).

    \b
    pacific policy attach board-readers user alice@acme.com
    pacific policy attach board-readers group "Investment Committee"
    """
    service = PacificCliPolicyService(runtime.client())
    kind = PacificCliPrincipalKind(principal_kind)
    attached = service.attach(
        kind,
        principal_id=service.principal_id(kind, reference=principal),
        policy=PacificCliPolicyName(policy),
    )
    click.echo(f"Attached {attached.policy} to {attached.target}")
    _print_coverage(attached.enforcement_scope)


@policy_group.command("detach")
@click.argument("policy")
@_PRINCIPAL_KIND
@_PRINCIPAL
@click.pass_obj
def policy_detach(
    runtime: PacificCliRuntime, policy: str, principal_kind: str, principal: str
) -> None:
    """Detach POLICY from a user, group, agent or service (as an administrator)."""
    service = PacificCliPolicyService(runtime.client())
    kind = PacificCliPrincipalKind(principal_kind)
    detached = service.detach(
        kind,
        principal_id=service.principal_id(kind, reference=principal),
        policy=PacificCliPolicyName(policy),
    )
    click.echo(f"Detached {detached.policy} from {detached.target}")
