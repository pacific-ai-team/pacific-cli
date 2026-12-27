"""How every ``pacific admin`` command calls its routes and words a refusal.

The admin routes answer a refusal in the policy routes' ``error``/``message``
pair: the administrator check (``forbidden``), an agent's key, and what the
route itself refuses.
The tool gate in front of them answers in the shared refusal shapes
(:mod:`pacific_cli.refusals`). A server that predates a group of routes answers
a bare 404.
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPMethod
from types import MappingProxyType

import httpx
from pydantic import JsonValue, ValidationError

from pacific_cli.admin.types import PacificCliToolRefusalResponse
from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.types import PacificCliApiError, PacificCliErrorBody
from pacific_cli.policy.types import PacificCliPolicyErrorBody
from pacific_cli.refusals import PacificCliRefusalService


class PacificCliAdminRoutes:
    """One group of admin routes: sends a call, and says each refusal in the routes' terms."""

    def __init__(
        self,
        client: PacificCliApiClient,
        *,
        missing_hint: str,
        hints: Mapping[str, str] = MappingProxyType({}),
    ) -> None:
        self._client = client
        #: What to say when the server has no such routes at all.
        self._missing_hint = missing_hint
        #: A line to add under a refusal, by its error code.
        self._hints = hints

    def send(
        self,
        method: HTTPMethod,
        *,
        path: str,
        json_body: JsonValue | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        try:
            return self._client.request(
                method, path=path, json_body=json_body, headers=headers
            )
        except PacificCliApiError as exc:
            raise self.refusal(exc) from exc

    @staticmethod
    def worded_from_fields(body: bytes) -> bool:
        """Whether a refusal with this body is worded from its decoded strings alone.

        True for the two bodies :meth:`refusal` reads, and for a body whose
        ``detail``, if it has one, is a sentence. Any other body reaches the
        message as text: a page, or a ``detail`` object spelled out as JSON,
        where something the request sent could sit escaped.
        """
        try:
            read = PacificCliErrorBody.model_validate_json(body)
        except ValidationError:
            return False
        if read.detail is None or isinstance(read.detail, str):
            return True
        try:
            PacificCliToolRefusalResponse.model_validate_json(body)
        except ValidationError:
            return False
        return True

    def refusal(self, exc: PacificCliApiError) -> PacificCliApiError:
        """The refusal in the admin routes' terms: their error code and the server's sentence."""
        try:
            body = PacificCliPolicyErrorBody.model_validate_json(exc.body)
        except ValidationError:
            pass
        else:
            lines = [f"{exc.status_code} {body.error}: {body.message}"]
            if (hint := self._hints.get(body.error)) is not None:
                lines.append(f"  {hint}")
            return PacificCliApiError(
                "\n".join(lines), status_code=exc.status_code, body=exc.body
            )
        rendered = PacificCliRefusalService.rendered(exc)
        if rendered is exc and exc.status_code == httpx.codes.NOT_FOUND:
            return PacificCliApiError(
                f"{exc.message}\n{self._missing_hint}",
                status_code=exc.status_code,
                body=exc.body,
            )
        return rendered
