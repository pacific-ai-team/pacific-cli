"""Stored secrets over ``/public/v1/admin/agent-secrets``: credentials agents use and never hold.

An administrator stores a credential once. A policy names it as
``prn:secret:NAME``, and the server attaches it to the requests of an agent run
that policy allows, to the addresses the secret lists; the agent that asked
never holds it. Storing or removing one needs a person (never an agent key)
who is a current administrator of the organization.

No route reads a value back, so nothing here can show one. A value goes from
this process to the server and nowhere else: it is never printed, and an answer
that could repeat it, in any spelling, is not shown.
"""

from __future__ import annotations

import html
import re
from http import HTTPMethod, HTTPStatus

from pydantic import SecretStr, ValidationError

from pacific_cli.admin.config import (
    PACIFIC_CLI_AGENT_SECRET_ECHO_RUN,
    PACIFIC_CLI_AGENT_SECRET_FIELDS_HINT,
    PACIFIC_CLI_AGENT_SECRET_NAME_PATTERN,
    PACIFIC_CLI_AGENT_SECRET_NAME_RULE,
    PACIFIC_CLI_AGENT_SECRET_NEW_ONLY_HEADER,
    PACIFIC_CLI_AGENT_SECRET_NEW_ONLY_VALUE,
    PACIFIC_CLI_AGENT_SECRET_ROUTES_MISSING_HINT,
    PACIFIC_CLI_AGENT_SECRET_STORE_HINT,
    PACIFIC_CLI_AGENT_SECRETS_PATH,
    PACIFIC_CLI_SECRET_STORE_UNAVAILABLE,
    PACIFIC_CLI_VALIDATION_FAILED,
)
from pacific_cli.admin.routes import PacificCliAdminRoutes
from pacific_cli.admin.types import (
    PacificCliAgentSecretRemoved,
    PacificCliAgentSecretRequest,
    PacificCliAgentSecretStored,
)
from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.types import PacificCliApiError, PacificCliError


class PacificCliAgentSecretService:
    """Store and remove the secrets the organization's agents may use."""

    def __init__(self, client: PacificCliApiClient) -> None:
        self._routes = PacificCliAdminRoutes(
            client,
            missing_hint=PACIFIC_CLI_AGENT_SECRET_ROUTES_MISSING_HINT,
            hints={
                PACIFIC_CLI_VALIDATION_FAILED: PACIFIC_CLI_AGENT_SECRET_FIELDS_HINT,
                PACIFIC_CLI_SECRET_STORE_UNAVAILABLE: PACIFIC_CLI_AGENT_SECRET_STORE_HINT,
            },
        )

    def put(
        self,
        name: str,
        *,
        request: PacificCliAgentSecretRequest,
        replace: bool = False,
    ) -> PacificCliAgentSecretStored:
        """Store the secret under ``name``.

        A name that is taken is refused, unless ``replace`` says to replace
        what is stored there. It is the server that refuses, asked to by a
        header: nothing can look first. A server that predates the rule
        replaces all the same, and the answer's ``written`` says which
        happened.
        """
        path = self._path(name)
        sent = f"{HTTPMethod.PUT} {path}"
        headers = (
            None
            if replace
            else {
                PACIFIC_CLI_AGENT_SECRET_NEW_ONLY_HEADER: PACIFIC_CLI_AGENT_SECRET_NEW_ONLY_VALUE
            }
        )
        try:
            response = self._routes.send(
                HTTPMethod.PUT, path=path, json_body=request.body(), headers=headers
            )
        except PacificCliApiError as refused:
            if not replace and refused.status_code == HTTPStatus.CONFLICT:
                # Not chained, and none of the answer is shown: its status is
                # all that is read.
                raise PacificCliError(
                    f"A secret is already stored as prn:secret:{name}. Nothing "
                    "was changed. To replace it, its value, form and addresses "
                    "together, say so with --replace."
                ) from None
            raise self._shown(request.value, refused=refused, sent=sent) from None
        try:
            return PacificCliAgentSecretStored.model_validate_json(response.content)
        except ValidationError:
            # Not chained: the error quotes the answer, which is not shown.
            raise PacificCliError(
                f"{response.status_code} from {sent}: the server took the request "
                "and its answer is not the one this route gives, so it is not "
                "shown. Store the secret again to be sure of what is stored."
            ) from None

    def remove(self, name: str) -> PacificCliAgentSecretRemoved:
        """Delete the secret stored under ``name``. It cannot be recovered."""
        return PacificCliAgentSecretRemoved.model_validate_json(
            self._routes.send(HTTPMethod.DELETE, path=self._path(name)).content
        )

    @staticmethod
    def _path(name: str) -> str:
        """The secret's address. The name is checked first: it is part of the path."""
        if re.fullmatch(PACIFIC_CLI_AGENT_SECRET_NAME_PATTERN, name) is None:
            raise PacificCliError(
                f"{name!r} is not a secret's name: use "
                f"{PACIFIC_CLI_AGENT_SECRET_NAME_RULE}. Nothing was sent."
            )
        return f"{PACIFIC_CLI_AGENT_SECRETS_PATH}/{name}"

    @classmethod
    def _shown(
        cls, value: SecretStr, *, refused: PacificCliApiError, sent: str
    ) -> PacificCliApiError:
        """The refusal as it may be printed: the server's own words, or its status alone.

        A refusal is printed to the terminal. The server never answers with a
        value, but something between here and it might answer with the request
        it was sent. So a refusal is shown only when it is worded from decoded
        fields and holds no stretch of the value. Any other answer could hold
        the value escaped or cut short, so none of its text is shown.
        """
        if not PacificCliAdminRoutes.worded_from_fields(refused.body):
            why = "is not one of this route's refusals, so its text is not shown"
        elif cls._holds(refused.message, secret=value.get_secret_value()):
            why = "repeated the secret's value, so it is not shown"
        else:
            return refused
        lines = [
            f"{refused.status_code} from {sent}: the answer {why}. Nothing here "
            "says the secret was stored."
        ]
        if refused.status_code == HTTPStatus.NOT_FOUND:
            lines.append(PACIFIC_CLI_AGENT_SECRET_ROUTES_MISSING_HINT)
        return PacificCliApiError(
            "\n".join(lines),
            status_code=refused.status_code,
            body=b"",
            request_id=refused.request_id,
        )

    @staticmethod
    def _holds(text: str, *, secret: str) -> bool:
        """Whether a stretch of the secret is in ``text``, as written or under JSON's or HTML's escapes."""
        if not secret:
            return False
        run = min(len(secret), PACIFIC_CLI_AGENT_SECRET_ECHO_RUN)
        stretches = {secret[at : at + run] for at in range(len(secret) - run + 1)}
        unescaped = html.unescape(text)
        readings = (
            text,
            unescaped,
            re.sub(r"\\(.)", r"\1", text),
            re.sub(r"\\(.)", r"\1", unescaped),
        )
        return any(stretch in reading for reading in readings for stretch in stretches)
