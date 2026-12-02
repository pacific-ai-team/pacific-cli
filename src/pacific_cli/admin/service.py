"""Dummy users over ``/public/v1/admin/dummy-users``: an administrator's test members.

A dummy user is a real member with no access of its own and no way to sign in,
made to try access policies on and removed after. Every route needs a person
(never an agent key) who is a current administrator of the organization, which
the server checks on each call, and a credential holding ``admin:read`` to list
or ``admin:write`` to create and remove. A full-access browser sign-in holds
both; a key or a scoped sign-in only if it named them.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from http import HTTPMethod
from uuid import UUID

import httpx
from pydantic import JsonValue, ValidationError

from pacific_cli.admin.config import (
    PACIFIC_CLI_ADMIN_ROUTES_MISSING_HINT,
    PACIFIC_CLI_DUMMY_LOCAL_PART_DISALLOWED,
    PACIFIC_CLI_DUMMY_LOCAL_PART_MAX_CHARS,
    PACIFIC_CLI_DUMMY_LOCAL_PART_SEPARATOR,
    PACIFIC_CLI_DUMMY_USER_LIMIT,
    PACIFIC_CLI_DUMMY_USER_LIMIT_HINT,
    PACIFIC_CLI_DUMMY_USERS_PATH,
    PACIFIC_CLI_INSUFFICIENT_SCOPE,
)
from pacific_cli.admin.types import (
    PacificCliDummyUser,
    PacificCliDummyUserCreated,
    PacificCliDummyUserList,
    PacificCliDummyUserRequest,
    PacificCliDummyUsersRemoved,
    PacificCliToolRefusalResponse,
)
from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.types import PacificCliApiError, PacificCliError
from pacific_cli.policy.types import PacificCliPolicyErrorBody

#: Trimmed from both ends of a derived local part; the server wants it to start
#: with a letter or digit.
_LOCAL_PART_EDGES = "._+-"


class PacificCliDummyUserService:
    """Create, list and remove the organization's dummy users."""

    def __init__(self, client: PacificCliApiClient) -> None:
        self._client = client

    def create(
        self, *, name: str, email_local_part: str | None
    ) -> PacificCliDummyUserCreated:
        """Create a dummy user, or get back the live one with this name and local part.

        The server answers 200 rather than 201 when that dummy already exists, so
        a setup script can run again; the same name at another local part is a
        409. Without ``email_local_part`` the address starts with the name, so a
        rerun derives the same one.
        """
        request = PacificCliDummyUserRequest(
            name=name, email_local_part=email_local_part or self.local_part_for(name)
        )
        response = self._send(
            HTTPMethod.POST,
            path=PACIFIC_CLI_DUMMY_USERS_PATH,
            json_body=request.model_dump(mode="json"),
        )
        return PacificCliDummyUserCreated(
            dummy=PacificCliDummyUser.model_validate_json(response.content),
            created=response.status_code == httpx.codes.CREATED,
        )

    def list_dummies(self) -> PacificCliDummyUserList:
        return PacificCliDummyUserList.model_validate_json(
            self._send(HTTPMethod.GET, path=PACIFIC_CLI_DUMMY_USERS_PATH).content
        )

    def remove(self, user_id: UUID) -> PacificCliDummyUsersRemoved:
        return PacificCliDummyUsersRemoved.model_validate_json(
            self._send(
                HTTPMethod.DELETE, path=f"{PACIFIC_CLI_DUMMY_USERS_PATH}/{user_id}"
            ).content
        )

    def remove_all(self) -> PacificCliDummyUsersRemoved:
        return PacificCliDummyUsersRemoved.model_validate_json(
            self._send(HTTPMethod.DELETE, path=PACIFIC_CLI_DUMMY_USERS_PATH).content
        )

    def dummy_ids(self, references: Sequence[str]) -> list[UUID]:
        """The ids the remove route takes, from ids, or live dummies' exact emails or names.

        Every reference is resolved before anything is removed, and only an
        exact, unique match is taken: removing the wrong test member is not
        something to guess at. An id is passed through, and the server refuses
        one that is not a live dummy user here. The list is read at most once.
        """
        listed: list[PacificCliDummyUser] | None = None
        ids: list[UUID] = []
        for reference in references:
            try:
                ids.append(UUID(reference))
                continue
            except ValueError:
                pass
            if listed is None:
                listed = self.list_dummies().data
            wanted = reference.casefold()
            matches = [
                dummy
                for dummy in listed
                if wanted in (dummy.name.casefold(), dummy.email.casefold())
            ]
            if len(matches) != 1:
                found = "no" if not matches else f"{len(matches)}"
                raise PacificCliError(
                    f"{found} dummy users match {reference!r} exactly; pass its id "
                    "(`pacific admin dummy-users list` shows them)"
                )
            ids.append(matches[0].user_id)
        return ids

    @staticmethod
    def local_part_for(name: str) -> str:
        """The start of a dummy's address when none is given: ``Test Analyst`` is ``test-analyst``."""
        derived = re.sub(
            PACIFIC_CLI_DUMMY_LOCAL_PART_DISALLOWED,
            PACIFIC_CLI_DUMMY_LOCAL_PART_SEPARATOR,
            name.lower(),
        ).strip(_LOCAL_PART_EDGES)
        derived = derived[:PACIFIC_CLI_DUMMY_LOCAL_PART_MAX_CHARS].rstrip(
            _LOCAL_PART_EDGES
        )
        if not derived:
            raise PacificCliError(
                f"Could not make an address from {name!r}; pass --email, such as "
                "--email test-analyst"
            )
        return derived

    def _send(
        self, method: HTTPMethod, *, path: str, json_body: JsonValue | None = None
    ) -> httpx.Response:
        try:
            return self._client.request(method, path=path, json_body=json_body)
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc

    @staticmethod
    def _refusal(exc: PacificCliApiError) -> PacificCliApiError:
        """The refusal in the admin routes' terms: their error code, or the scope the credential lacks."""
        try:
            body = PacificCliPolicyErrorBody.model_validate_json(exc.body)
        except ValidationError:
            pass
        else:
            lines = [f"{exc.status_code} {body.error}: {body.message}"]
            if body.error == PACIFIC_CLI_DUMMY_USER_LIMIT:
                lines.append(f"  {PACIFIC_CLI_DUMMY_USER_LIMIT_HINT}")
            return PacificCliApiError(
                "\n".join(lines), status_code=exc.status_code, body=exc.body
            )
        try:
            refusal = PacificCliToolRefusalResponse.model_validate_json(exc.body).detail
        except ValidationError:
            if exc.status_code != httpx.codes.NOT_FOUND:
                return exc
            return PacificCliApiError(
                f"{exc.message}\n{PACIFIC_CLI_ADMIN_ROUTES_MISSING_HINT}",
                status_code=exc.status_code,
                body=exc.body,
            )
        head = f"{exc.status_code} {refusal.reason}"
        lines = [f"{head}: {refusal.message}" if refusal.message else head]
        if (
            refusal.reason == PACIFIC_CLI_INSUFFICIENT_SCOPE
            and refusal.required is not None
        ):
            lines.append(
                f"  This credential does not hold {refusal.required}. A full-access "
                "browser sign-in does (`pacific auth login`), as does "
                f"`pacific auth login --scope {refusal.required}` or a key made with "
                f"`pacific keys create -s {refusal.required}`."
            )
        return PacificCliApiError(
            "\n".join(lines), status_code=exc.status_code, body=exc.body
        )
