"""One agent run talking to one egress: every request carries the run's identity token and a proof made for it alone."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime

import httpx
from pydantic import ValidationError

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_ERROR_TEXT_LIMIT,
    PACIFIC_CLI_AGENT_RUN_ERROR_TITLE_LIMIT,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_HEADER,
    PACIFIC_CLI_AGENT_RUN_JSON_MEDIA_TYPE,
    PACIFIC_CLI_AGENT_RUN_PAGE_MEDIA_TYPES,
    PACIFIC_CLI_AGENT_RUN_PAGE_OPENINGS,
    PACIFIC_CLI_AGENT_RUN_PAGE_TITLE_PATTERN,
    PACIFIC_CLI_AGENT_RUN_PROOF_HEADER,
    PACIFIC_CLI_AGENT_RUN_PROOF_LIFETIME,
    PACIFIC_CLI_AGENT_RUN_PROOF_SCHEME,
)
from pacific_cli.agent_run.keys import PacificCliAgentRunKeyPair
from pacific_cli.agent_run.types import (
    PacificCliAgentRunIdentityToken,
    PacificCliAgentRunProof,
    PacificCliAgentRunProofClaims,
    PacificCliAgentRunProofToken,
    PacificCliAgentRunRefusalResponse,
    PacificCliAgentRunRefused,
    PacificCliAgentRunRefusedError,
    PacificCliAgentRunSavedRun,
    PacificCliAgentRunUnexpectedAnswerError,
)
from pacific_cli.auth.types import PacificCliError


class PacificCliAgentRunSession:
    """Makes and sends a run's requests to its egress.

    It holds the run's key and identity token and nothing else: no API key and
    no secret. A proof covers one method, address, query and body, and the
    egress takes it once, so each request gets a new one.
    """

    def __init__(
        self,
        run: PacificCliAgentRunSavedRun,
        *,
        key: PacificCliAgentRunKeyPair,
        egress_url: str,
        http: httpx.Client,
    ) -> None:
        self._run = run
        self._key = key
        self._egress_url = egress_url
        self._http = http

    @property
    def run(self) -> PacificCliAgentRunSavedRun:
        return self._run

    @property
    def key(self) -> PacificCliAgentRunKeyPair:
        return self._key

    def url(self, target: str) -> httpx.URL:
        """Where a request goes: ``target`` as a path on the egress, or as a whole address.

        Raises ``PacificCliError`` for anything else.
        """
        if target.startswith("/"):
            return httpx.URL(f"{self._egress_url}{target}")
        try:
            url = httpx.URL(target)
        except httpx.InvalidURL as exc:
            raise PacificCliError(f"{target!r} is not a URL: {exc}") from exc
        if url.scheme not in ("http", "https") or not url.host:
            raise PacificCliError(
                f"{target!r} is neither a path on the egress (/v1/identity) nor an "
                "http(s) address"
            )
        return url

    @staticmethod
    def audience(url: httpx.URL) -> str:
        """The address a proof for ``url`` names: its origin and path, without the query.

        The egress compares this with its own configured origin and the path it
        was asked for, never with the ``Host`` header.
        """
        return f"{url.scheme}://{url.netloc.decode('ascii')}{url.path}"

    def claims(
        self,
        method: str,
        *,
        url: httpx.URL,
        body: bytes = b"",
        identity_token: PacificCliAgentRunIdentityToken | None = None,
    ) -> PacificCliAgentRunProofClaims:
        """What a fresh proof says of one request to ``url``.

        It is bound to the run's identity token unless another is named, which
        only the probe does.
        """
        return PacificCliAgentRunProofClaims.for_request(
            identity_token=identity_token or self._run.identity_token,
            method=method,
            audience=self.audience(url),
            query=url.query,
            body=body,
            now=datetime.now(UTC),
            lifetime=PACIFIC_CLI_AGENT_RUN_PROOF_LIFETIME,
        )

    @staticmethod
    def headers(
        *,
        identity_token: PacificCliAgentRunIdentityToken | None,
        proof: PacificCliAgentRunProofToken | None,
    ) -> dict[str, str]:
        """The headers that carry a run's two tokens; one that is None is left out."""
        headers: dict[str, str] = {}
        if identity_token is not None:
            headers[PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_HEADER] = identity_token
        if proof is not None:
            headers[PACIFIC_CLI_AGENT_RUN_PROOF_HEADER] = (
                f"{PACIFIC_CLI_AGENT_RUN_PROOF_SCHEME} {proof}"
            )
        return headers

    def proved(
        self, method: str, *, url: httpx.URL, body: bytes = b""
    ) -> PacificCliAgentRunProof:
        """One request to ``url`` with a fresh proof for exactly it."""
        claims = self.claims(method, url=url, body=body)
        return PacificCliAgentRunProof(
            method=method.upper(),
            url=str(url),
            headers=self.headers(
                identity_token=self._run.identity_token, proof=self._key.proof(claims)
            ),
            claims=claims,
            expires_at=claims.expires_at,
        )

    def send(
        self,
        method: str,
        *,
        url: httpx.URL,
        headers: dict[str, str],
        body: bytes = b"",
    ) -> httpx.Response:
        """Send one request as it stands and hand back whatever the egress answered.

        ``body`` goes out as these exact bytes, the ones its proof hashed.
        """
        sent = dict(headers)
        if body:
            sent["Content-Type"] = PACIFIC_CLI_AGENT_RUN_JSON_MEDIA_TYPE
        return self._http.request(method, url, headers=sent, content=body or None)

    def request(self, method: str, *, path: str, body: bytes = b"") -> httpx.Response:
        """Send one proved request to a path on the egress.

        Raises :class:`PacificCliAgentRunRefusedError` when the egress refuses
        it, and :class:`PacificCliAgentRunUnexpectedAnswerError` for an error
        that is not the egress's own.
        """
        url = self.url(path)
        proof = self.proved(method, url=url, body=body)
        response = self.send(method, url=url, headers=proof.headers, body=body)
        if not response.is_error:
            return response
        refused = self.refusal(response)
        if refused is not None:
            raise PacificCliAgentRunRefusedError(refused)
        raise PacificCliAgentRunUnexpectedAnswerError(
            self.unexpected(response), http_status=response.status_code
        )

    @staticmethod
    def refusal(response: httpx.Response) -> PacificCliAgentRunRefused | None:
        """The egress's refusal in ``response``, or None when the body is not one."""
        try:
            detail = PacificCliAgentRunRefusalResponse.model_validate_json(
                response.content
            ).detail
        except ValidationError:
            return None
        return PacificCliAgentRunRefused(
            http_status=response.status_code,
            error_code=detail.error_code,
            message=detail.message,
            approval=detail.approval,
        )

    @staticmethod
    def unexpected(response: httpx.Response) -> str:
        """One line for an answer that is not the egress's: a proxy's page, or another server's."""
        request = response.request
        said = PacificCliAgentRunSession._said(response)
        head = (
            f"{response.status_code} from {request.method} {request.url.copy_with(query=None)}, "
            "which did not answer as the agent egress does"
        )
        return f"{head}: {said}" if said else head

    @staticmethod
    def _said(response: httpx.Response) -> str:
        """What an answer that is not the egress's said: a page by its title, anything else by its opening words."""
        text = response.text
        media_type = response.headers.get("content-type", "").partition(";")[0]
        is_page = (
            media_type.strip().lower() in PACIFIC_CLI_AGENT_RUN_PAGE_MEDIA_TYPES
            or text.lstrip().lower().startswith(PACIFIC_CLI_AGENT_RUN_PAGE_OPENINGS)
        )
        if not is_page:
            return " ".join(text.split())[:PACIFIC_CLI_AGENT_RUN_ERROR_TEXT_LIMIT]
        found = re.search(
            PACIFIC_CLI_AGENT_RUN_PAGE_TITLE_PATTERN, text, re.IGNORECASE | re.DOTALL
        )
        title = " ".join(html.unescape(found.group(1)).split()) if found else ""
        if not title:
            return "an HTML page"
        return (
            f'an HTML page titled "{title[:PACIFIC_CLI_AGENT_RUN_ERROR_TITLE_LIMIT]}"'
        )
