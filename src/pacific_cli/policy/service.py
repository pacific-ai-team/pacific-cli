"""Access policies over ``/public/v1/policy``: write, read, list, and attach to principals or the organization.

A write needs a person (not an agent key) who is a current administrator of the
organization, and the organization's Policy API switched on. The server is the
validator: ``apply --dry-run`` shows its verdict without writing.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from http import HTTPMethod
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

import yaml
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from pacific_cli.auth.client import PacificCliApiClient, PacificCliQueryParams
from pacific_cli.auth.config import PACIFIC_CLI_REQUEST_ID_HEADER
from pacific_cli.auth.types import PacificCliApiError, PacificCliError, PacificCliReply
from pacific_cli.policy.config import (
    PACIFIC_CLI_POLICY_API_OFF_HINT,
    PACIFIC_CLI_POLICY_API_VERSION,
    PACIFIC_CLI_POLICY_ATTACHMENTS_SEGMENT,
    PACIFIC_CLI_POLICY_BACKSTOP_ATTACH_HINT,
    PACIFIC_CLI_POLICY_BACKSTOPS_PATH,
    PACIFIC_CLI_POLICY_CALLS_PATH,
    PACIFIC_CLI_POLICY_CHANGES_PATH,
    PACIFIC_CLI_POLICY_EFFECTIVE_ACCESS_SEGMENT,
    PACIFIC_CLI_POLICY_GRANT_ATTACH_HINT,
    PACIFIC_CLI_POLICY_MCP_TOS_HINT,
    PACIFIC_CLI_POLICY_MCP_TOS_NOT_ACCEPTED,
    PACIFIC_CLI_POLICY_ME_PATH,
    PACIFIC_CLI_POLICY_NOT_FOUND,
    PACIFIC_CLI_POLICY_ORGANIZATION,
    PACIFIC_CLI_POLICY_OTHER_KIND_HINT,
    PACIFIC_CLI_POLICY_PAGE_SIZE,
    PACIFIC_CLI_POLICY_PATH,
    PACIFIC_CLI_POLICY_PRINCIPALS_PATH,
    PACIFIC_CLI_POLICY_SERVER_API,
    PACIFIC_CLI_POLICY_SIMULATE_PATH,
    PACIFIC_CLI_POLICY_UNKNOWN_API_VERSION,
    PACIFIC_CLI_POLICY_UNSUPPORTED_KIND,
    PACIFIC_CLI_POLICY_VERSION_CONFLICT,
    PACIFIC_CLI_POLICY_VERSIONS_SEGMENT,
    PACIFIC_CLI_POLICY_WRONG_TARGET_KIND,
    PACIFIC_CLI_POLICY_YAML_SUFFIXES,
)
from pacific_cli.policy.types import (
    PacificCliAccessKind,
    PacificCliAttached,
    PacificCliAttachmentList,
    PacificCliCallQuery,
    PacificCliDeleted,
    PacificCliDetached,
    PacificCliDocumentAction,
    PacificCliEffectiveAccess,
    PacificCliEnforcement,
    PacificCliPolicyChangePage,
    PacificCliPolicyErrorBody,
    PacificCliPolicyIssue,
    PacificCliPolicyKind,
    PacificCliPolicyMe,
    PacificCliPolicyName,
    PacificCliPolicyObject,
    PacificCliPolicyObjectKind,
    PacificCliPolicyPage,
    PacificCliPolicyVersionList,
    PacificCliPolicyWriteReply,
    PacificCliPrincipal,
    PacificCliPrincipalId,
    PacificCliPrincipalKind,
    PacificCliPrincipalPage,
    PacificCliPrincipalRef,
    PacificCliSimulateMode,
    PacificCliSimulateRequest,
    PacificCliSimulation,
    PacificCliValidationErrorBody,
)

_JSON = TypeAdapter(JsonValue)


def issue_lines(label: str, issues: Sequence[PacificCliPolicyIssue]) -> list[str]:
    """Each issue on its own line, with the server's suggestions under it."""
    lines = []
    for issue in issues:
        lines.append(
            f"  {label} at {issue.path or '/'}: {issue.message} [{issue.code}]"
        )
        lines.extend(f"    try: {suggestion}" for suggestion in issue.suggestions)
    return lines


class PacificCliPolicyService:
    """The policy routes, with principals named by email or name as well as id."""

    def __init__(self, client: PacificCliApiClient) -> None:
        self._client = client

    def me(self) -> PacificCliPolicyMe:
        return self._call(
            PacificCliPolicyMe, method=HTTPMethod.GET, path=PACIFIC_CLI_POLICY_ME_PATH
        )

    def objects(self, kind: PacificCliPolicyKind) -> Iterator[PacificCliPolicyObject]:
        """Every object of one kind, by name."""
        cursor: str | None = None
        while True:
            page = self._call(
                PacificCliPolicyPage,
                method=HTTPMethod.GET,
                path=f"{PACIFIC_CLI_POLICY_PATH}/{kind.value}",
                params=self._page(cursor),
            )
            yield from page.items
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    def object(
        self, kind: PacificCliPolicyKind, *, name: PacificCliPolicyName
    ) -> PacificCliPolicyObject:
        return self._call(
            PacificCliPolicyObject,
            method=HTTPMethod.GET,
            path=self._object_path(kind, name=name),
            hints=self._other_kind(kind),
        )

    @staticmethod
    def read_document(path: Path) -> PacificCliPolicyObject:
        """A policy file (JSON, or YAML by its suffix) with a kind and a name.

        A kind the pinned server API does not have is refused here, naming the
        kinds it has, rather than sent to a route that does not exist.
        """
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise PacificCliError(f"Could not read {path}: {exc}") from exc
        try:
            raw: JsonValue = (
                yaml.safe_load(text)
                if path.suffix.lower() in PACIFIC_CLI_POLICY_YAML_SUFFIXES
                else _JSON.validate_json(text)
            )
        except (ValidationError, yaml.YAMLError) as exc:
            raise PacificCliError(f"{path} is not a policy object: {exc}") from exc
        kind = raw.get("kind") if isinstance(raw, dict) else None
        if isinstance(kind, str):
            try:
                PacificCliPolicyObjectKind(kind)
            except ValueError:
                raise PacificCliError(
                    f"{path} is a {kind}, which the server API this CLI calls does "
                    f"not have. {PacificCliPolicyService.unsupported_kind()}"
                ) from None
        try:
            return PacificCliPolicyObject.model_validate(raw)
        except ValidationError as exc:
            raise PacificCliError(f"{path} is not a policy object: {exc}") from exc

    @staticmethod
    def unsupported_kind() -> str:
        """The pinned server API and its kinds, for a kind or route it does not have."""
        return PACIFIC_CLI_POLICY_UNSUPPORTED_KIND.format(
            server_api=PACIFIC_CLI_POLICY_SERVER_API,
            api_version=PACIFIC_CLI_POLICY_API_VERSION,
            kinds=", ".join(kind.value for kind in PacificCliPolicyObjectKind),
        )

    def apply(
        self,
        document: PacificCliPolicyObject,
        *,
        activate: bool,
        dry_run: bool,
        overwrite: bool,
        accepts_mcp_tos: bool,
    ) -> PacificCliPolicyWriteReply:
        """Create the object, or write its next version; returns the server's answer and request id.

        The server refuses a write whose ``metadata.version`` is not the latest,
        so two people cannot silently overwrite each other. ``overwrite`` reads
        the latest version first and writes on top of it, for a file that is the
        source of truth.

        ``accepts_mcp_tos`` is the caller's own acceptance of the MCP terms,
        which creating an agent requires. It is sent only when given, never
        assumed: the server ignores it for anything that is not a new agent.
        """
        kind = document.kind.route
        name = document.metadata.name
        if overwrite:
            current = self._existing(kind, name=name)
            if current is not None:
                document = document.model_copy(
                    update={
                        "metadata": document.metadata.model_copy(
                            update={"version": current.metadata.version}
                        )
                    }
                )
        params: dict[str, str | int | bool] = {"activate": activate, "dry_run": dry_run}
        if accepts_mcp_tos:
            params["accepts_mcp_tos"] = True
        try:
            response = self._client.request(
                HTTPMethod.PUT,
                path=self._object_path(kind, name=name),
                params=params,
                json_body=document.written().model_dump(mode="json", exclude_none=True),
            )
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc
        return PacificCliPolicyWriteReply(
            body=_JSON.validate_json(response.content),
            request_id=response.headers.get(PACIFIC_CLI_REQUEST_ID_HEADER),
        )

    def versions(
        self, kind: PacificCliPolicyKind, *, name: PacificCliPolicyName
    ) -> PacificCliReply[PacificCliPolicyVersionList]:
        """Every saved version of one object, newest first."""
        path = f"{self._object_path(kind, name=name)}/{PACIFIC_CLI_POLICY_VERSIONS_SEGMENT}"
        try:
            return self._client.replied(
                PacificCliPolicyVersionList, method=HTTPMethod.GET, path=path
            )
        except PacificCliApiError as exc:
            raise self._refusal(exc, hints=self._other_kind(kind)) from exc

    def changes(
        self, *, limit: int, cursor: str | None
    ) -> PacificCliReply[PacificCliPolicyChangePage]:
        """One page of the organization's policy change history, newest first."""
        params: dict[str, str | int | bool] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        try:
            return self._client.replied(
                PacificCliPolicyChangePage,
                method=HTTPMethod.GET,
                path=PACIFIC_CLI_POLICY_CHANGES_PATH,
                params=params,
            )
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc

    def delete(
        self, kind: PacificCliPolicyKind, *, name: PacificCliPolicyName
    ) -> PacificCliReply[PacificCliDeleted]:
        return self._replied(
            PacificCliDeleted,
            method=HTTPMethod.DELETE,
            path=self._object_path(kind, name=name),
            hints=self._other_kind(kind),
        )

    def principals(
        self, kind: PacificCliPrincipalKind, *, query: str | None
    ) -> Iterator[PacificCliPrincipal]:
        """The organization's principals of one kind; ``query`` matches a name, and a user's email for an admin."""
        cursor: str | None = None
        while True:
            params = self._page(cursor)
            if query is not None:
                params["q"] = query
            page = self._call(
                PacificCliPrincipalPage,
                method=HTTPMethod.GET,
                path=f"{PACIFIC_CLI_POLICY_PRINCIPALS_PATH}/{kind.value}",
                params=params,
            )
            yield from page.items
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    def principal_id(
        self, kind: PacificCliPrincipalKind, *, reference: str
    ) -> PacificCliPrincipalId:
        """The id the attachment routes take, from an id, a user's email or a group's name.

        Only an exact, unique match is taken: attaching a policy to the wrong
        person is not something to guess at.
        """
        match kind:
            case (
                PacificCliPrincipalKind.AGENT
                | PacificCliPrincipalKind.SERVICE
                | PacificCliPrincipalKind.PRINCIPAL_SET
            ):
                # An agent's id is its agent_id; a service's and a principal set's is its name.
                return PacificCliPrincipalId(reference)
            case PacificCliPrincipalKind.USER | PacificCliPrincipalKind.GROUP:
                pacific_id = self._uuid(reference)
                if pacific_id is not None:
                    return PacificCliPrincipalId(str(pacific_id))
        wanted = reference.casefold()
        matches = [
            principal
            for principal in self.principals(kind, query=reference)
            if principal.name.casefold() == wanted
            or (principal.email is not None and principal.email.casefold() == wanted)
        ]
        if not matches and kind is PacificCliPrincipalKind.USER:
            # The search matches emails for administrators only; a member's own email is in me.
            caller = self.me().principal
            if caller.email is not None and caller.email.casefold() == wanted:
                matches = [caller]
        if len(matches) != 1:
            found = "no" if not matches else f"{len(matches)}"
            raise PacificCliError(
                f"{found} {kind.value} matches {reference!r} exactly; pass its id "
                f"(`pacific principals {kind.value} --query ...` lists them)"
            )
        return matches[0].id

    def attached(
        self, kind: PacificCliPrincipalKind, *, principal_id: PacificCliPrincipalId
    ) -> PacificCliAttachmentList:
        return self._call(
            PacificCliAttachmentList,
            method=HTTPMethod.GET,
            path=self._attachments_path(kind, principal_id=principal_id),
        )

    def attach(
        self,
        policy: PacificCliPolicyName,
        *,
        kind: PacificCliPolicyKind,
        principal: PacificCliPrincipalRef | None,
    ) -> PacificCliReply[PacificCliAttached]:
        """Attach ``policy`` to ``principal``, or to the whole organization when None."""
        path, params, hints = self._attachment_route(
            policy, kind=kind, principal=principal
        )
        return self._replied(
            PacificCliAttached,
            method=HTTPMethod.PUT,
            path=path,
            params=params,
            hints=hints,
        )

    def detach(
        self,
        policy: PacificCliPolicyName,
        *,
        kind: PacificCliPolicyKind,
        principal: PacificCliPrincipalRef | None,
    ) -> PacificCliReply[PacificCliDetached]:
        """Detach ``policy`` from ``principal``, or from the whole organization when None."""
        path, params, hints = self._attachment_route(
            policy, kind=kind, principal=principal
        )
        return self._replied(
            PacificCliDetached,
            method=HTTPMethod.DELETE,
            path=path,
            params=params,
            hints=hints,
        )

    def simulate(
        self,
        *,
        as_user: str | None,
        action: PacificCliDocumentAction,
        candidates: Sequence[PacificCliPolicyObject],
        document_prns: Sequence[str],
        limit: int | None,
    ) -> PacificCliSimulation:
        """Judge documents for a person, under the active policies and any unsaved ``candidates``.

        Writes nothing. ``as_user`` is an id, an email or a name, resolved as
        ``attach`` resolves one; None judges as yourself. With no
        ``document_prns`` the server samples documents you can read.
        """
        as_user_id = (
            None
            if as_user is None
            else UUID(
                self.principal_id(PacificCliPrincipalKind.USER, reference=as_user)
            )
        )
        request = PacificCliSimulateRequest(
            mode=PacificCliSimulateMode.DOCUMENT,
            as_user_id=as_user_id,
            action=action,
            document_prns=list(document_prns) or None,
            limit=limit,
            candidate_policies=[candidate.written() for candidate in candidates]
            or None,
        )
        try:
            response = self._client.request(
                HTTPMethod.POST,
                path=PACIFIC_CLI_POLICY_SIMULATE_PATH,
                json_body=request.model_dump(mode="json", exclude_none=True),
            )
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc
        return PacificCliSimulation.model_validate_json(response.content)

    def effective_access(
        self, kind: PacificCliAccessKind, *, principal_id: PacificCliPrincipalId
    ) -> JsonValue:
        """What a person, or an agent you may act as, can do with each connector's tools, as the server answers it."""
        base = self._principal_path(kind.principal, principal_id=principal_id)
        return self._get_json(f"{base}/{PACIFIC_CLI_POLICY_EFFECTIVE_ACCESS_SEGMENT}")

    def enforcement(self) -> PacificCliEnforcement:
        """What the caller's organization applies now.

        Tool calls come from the caller's own effective access, the answer that
        carries the organization's tool-call mode; documents from the coverage
        the server reports on the caller's own record.
        """
        me = self.me()
        own = self._principal_path(
            PacificCliPrincipalKind.USER, principal_id=me.principal.id
        )
        access = self._call(
            PacificCliEffectiveAccess,
            method=HTTPMethod.GET,
            path=f"{own}/{PACIFIC_CLI_POLICY_EFFECTIVE_ACCESS_SEGMENT}",
        )
        scope = me.enforcement_scope
        return PacificCliEnforcement(
            tool_calls=access.enforced,
            documents=None if scope is None else scope.document_statements_enforced,
        )

    def calls(self, query: PacificCliCallQuery) -> JsonValue:
        """One page of the organization's call history, as the server answers it."""
        params = query.model_dump(mode="json", exclude_none=True)
        if query.user_id is not None:
            params["user_id"] = self.principal_id(
                PacificCliPrincipalKind.USER, reference=query.user_id
            )
        return self._get_json(PACIFIC_CLI_POLICY_CALLS_PATH, params=params)

    def _get_json(
        self, path: str, *, params: PacificCliQueryParams | None = None
    ) -> JsonValue:
        try:
            response = self._client.request(HTTPMethod.GET, path=path, params=params)
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc
        return _JSON.validate_json(response.content)

    def _existing(
        self, kind: PacificCliPolicyKind, *, name: PacificCliPolicyName
    ) -> PacificCliPolicyObject | None:
        try:
            return self.object(kind, name=name)
        except PacificCliApiError as exc:
            if exc.status_code == 404:
                return None
            raise

    def _call[ModelT: BaseModel](
        self,
        model: type[ModelT],
        *,
        method: HTTPMethod,
        path: str,
        params: PacificCliQueryParams | None = None,
        hints: Mapping[str, str] | None = None,
    ) -> ModelT:
        """One parsed answer; ``hints`` adds a line to a refusal with that error code."""
        try:
            return self._client.parsed(model, method=method, path=path, params=params)
        except PacificCliApiError as exc:
            raise self._refusal(exc, hints=hints) from exc

    def _replied[ModelT: BaseModel](
        self,
        model: type[ModelT],
        *,
        method: HTTPMethod,
        path: str,
        params: PacificCliQueryParams | None = None,
        hints: Mapping[str, str] | None = None,
    ) -> PacificCliReply[ModelT]:
        """A write's parsed answer with its request id; ``hints`` as ``_call``'s."""
        try:
            return self._client.replied(model, method=method, path=path, params=params)
        except PacificCliApiError as exc:
            raise self._refusal(exc, hints=hints) from exc

    @staticmethod
    def _refusal(
        exc: PacificCliApiError, *, hints: Mapping[str, str] | None = None
    ) -> PacificCliApiError:
        """The refusal in the policy API's own terms: its code, message and each issue."""
        try:
            body = PacificCliPolicyErrorBody.model_validate_json(exc.body)
        except ValidationError:
            if PacificCliPolicyService._refuses_the_kind(exc):
                return exc.replaced(
                    f"{exc.message}\nThe server does not take this policy kind. "
                    f"{PacificCliPolicyService.unsupported_kind()}"
                )
            if exc.status_code != 404:
                return exc
            return exc.replaced(f"{exc.message}\n{PACIFIC_CLI_POLICY_API_OFF_HINT}")
        lines = [f"{exc.status_code} {body.error}: {body.message}"]
        lines += issue_lines("error", body.errors or [])
        lines += issue_lines("warning", body.warnings or [])
        if body.references:
            lines.append(f"  still used by: {', '.join(body.references)}")
        if any(
            issue.code == PACIFIC_CLI_POLICY_MCP_TOS_NOT_ACCEPTED
            for issue in body.errors or []
        ):
            lines.append(f"  {PACIFIC_CLI_POLICY_MCP_TOS_HINT}")
        hint = (hints or {}).get(body.error)
        if hint is not None:
            lines.append(f"  {hint}")
        if body.error == PACIFIC_CLI_POLICY_VERSION_CONFLICT:
            lines.append(
                f"  The latest version is {body.latest}. Set metadata.version to it, "
                "or pass --overwrite to write over it."
            )
        if body.error == PACIFIC_CLI_POLICY_UNKNOWN_API_VERSION:
            lines.append(f"  {PacificCliPolicyService.unsupported_kind()}")
        return exc.replaced("\n".join(lines))

    @staticmethod
    def _refuses_the_kind(exc: PacificCliApiError) -> bool:
        """Whether a 422 is the server's route refusing the ``{kind}`` path segment.

        A server older or newer than the pinned one answers a kind it does not
        have with FastAPI's validation error on that path parameter.
        """
        if exc.status_code != 422:
            return False
        try:
            body = PacificCliValidationErrorBody.model_validate_json(exc.body)
        except ValidationError:
            return False
        return any(item.loc[:2] == ["path", "kind"] for item in body.detail)

    @staticmethod
    def _uuid(reference: str) -> UUID | None:
        """``reference`` as a Pacific id, or None when it is a name or an email instead."""
        try:
            return UUID(reference)
        except ValueError:
            return None

    @staticmethod
    def _page(cursor: str | None) -> dict[str, str | int | bool]:
        params: dict[str, str | int | bool] = {"limit": PACIFIC_CLI_POLICY_PAGE_SIZE}
        if cursor is not None:
            params["cursor"] = cursor
        return params

    @staticmethod
    def _object_path(kind: PacificCliPolicyKind, *, name: PacificCliPolicyName) -> str:
        return f"{PACIFIC_CLI_POLICY_PATH}/{kind.value}/{quote(name, safe='')}"

    @staticmethod
    def _principal_path(
        kind: PacificCliPrincipalKind, *, principal_id: PacificCliPrincipalId
    ) -> str:
        return (
            f"{PACIFIC_CLI_POLICY_PRINCIPALS_PATH}/{kind.value}/"
            f"{quote(principal_id, safe='')}"
        )

    def _attachments_path(
        self, kind: PacificCliPrincipalKind, *, principal_id: PacificCliPrincipalId
    ) -> str:
        base = self._principal_path(kind, principal_id=principal_id)
        return f"{base}/{PACIFIC_CLI_POLICY_ATTACHMENTS_SEGMENT}"

    @staticmethod
    def _other_kind(kind: PacificCliPolicyKind) -> dict[str, str]:
        """The hint on a name missing under ``kind``: it may be saved under another."""
        return {
            PACIFIC_CLI_POLICY_NOT_FOUND: f"No {kind.value} object has that name; "
            f"{PACIFIC_CLI_POLICY_OTHER_KIND_HINT}"
        }

    def _attachment_route(
        self,
        policy: PacificCliPolicyName,
        *,
        kind: PacificCliPolicyKind,
        principal: PacificCliPrincipalRef | None,
    ) -> tuple[str, PacificCliQueryParams | None, dict[str, str]]:
        """The path, query and refusal hints of an attach or detach.

        A grant on a principal takes the principal's route; a backstop on the
        organization the backstop route, with its kind. The server decides which
        a policy is (its ``spec.role``) and refuses the other route with
        ``wrong_target_kind``; the hint names the route that takes it.
        """
        name = quote(policy, safe="")
        if principal is not None:
            base = self._attachments_path(principal.kind, principal_id=principal.id)
            hints = {
                PACIFIC_CLI_POLICY_WRONG_TARGET_KIND: PACIFIC_CLI_POLICY_BACKSTOP_ATTACH_HINT
            }
            return f"{base}/{name}", None, hints
        path = (
            f"{PACIFIC_CLI_POLICY_BACKSTOPS_PATH}/{PACIFIC_CLI_POLICY_ORGANIZATION}/"
            f"{PACIFIC_CLI_POLICY_ATTACHMENTS_SEGMENT}/{name}"
        )
        hints = {
            PACIFIC_CLI_POLICY_WRONG_TARGET_KIND: PACIFIC_CLI_POLICY_GRANT_ATTACH_HINT
        }
        return path, {"kind": kind.object_kind.value}, hints
