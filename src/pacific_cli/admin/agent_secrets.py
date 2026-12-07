"""Stored secrets over ``/public/v1/admin/agent-secrets``: credentials agents use and never hold.

An administrator stores a credential once. A policy names it as
``prn:secret:NAME``, and the server attaches it to the requests of an agent run
that policy allows, to the addresses the secret lists; the agent that asked
never holds it. Storing one needs a person (never an agent key) who is a current
administrator of the organization, with a credential holding ``admin:write``.

No route reads a value back, so nothing here can show one. A value goes from
this process to the server and nowhere else: it is never printed, and a refusal
that repeated it would not be shown.
"""

from __future__ import annotations

import re
from http import HTTPMethod

from pydantic import SecretStr

from pacific_cli.admin.config import (
    PACIFIC_CLI_AGENT_SECRET_FIELDS_HINT,
    PACIFIC_CLI_AGENT_SECRET_NAME_PATTERN,
    PACIFIC_CLI_AGENT_SECRET_NAME_RULE,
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
        self, name: str, *, request: PacificCliAgentSecretRequest
    ) -> PacificCliAgentSecretStored:
        """Store the secret under ``name``, replacing the one stored there if there is one."""
        path = self._path(name)
        try:
            response = self._routes.send(
                HTTPMethod.PUT, path=path, json_body=request.body()
            )
        except PacificCliApiError as refused:
            raise self._without(request.value, refused=refused) from None
        return PacificCliAgentSecretStored.model_validate_json(response.content)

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

    @staticmethod
    def _without(
        value: SecretStr, *, refused: PacificCliApiError
    ) -> PacificCliApiError:
        """The refusal, unless it repeats the value, which is then not shown.

        The server never answers with a value. Something between here and it
        might echo a request, and a refusal is printed to the terminal.
        """
        secret = value.get_secret_value()
        if secret not in refused.message and secret.encode() not in refused.body:
            return refused
        return PacificCliApiError(
            f"{refused.status_code}: the secret was refused, and the answer "
            "repeated its value, so the answer is not shown. Nothing here says "
            "it was stored.",
            status_code=refused.status_code,
            body=b"",
        )
