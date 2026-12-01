"""``pacific policy``: write permissions, list them, and attach them to principals."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.policy.service import PacificCliPolicyService
from pacific_cli.policy.types import (
    PacificCliAttachmentList,
    PacificCliEnforcementScope,
    PacificCliPolicyKind,
    PacificCliPolicyName,
    PacificCliPrincipalKind,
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
