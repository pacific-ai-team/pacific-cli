"""One run of an agent identity: its identity, and the requests it makes with stored secrets.

A run holds two things. The first is its agent identity's own key, which the
profile supplies (``PACIFIC_API_KEY``, or a key kept on a profile). The second
is an Ed25519 key pair this process makes when the run starts and never writes
anywhere. The run trades the first for an identity token bound to the public
half of the second, then signs a proof for each request it sends the agent
egress: this method, this address, this body, once.

The egress is asked to make a request with a stored secret the run names. The
secret is attached there, after a policy allows it; nothing here ever holds it,
and what comes back is the outside system's reply.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from http import HTTPMethod
from typing import Self

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import ValidationError

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_EGRESS_IDENTITY_PATH,
    PACIFIC_CLI_AGENT_EGRESS_REQUEST_PATH,
    PACIFIC_CLI_AGENT_RUN_APPROVAL_APPROVED,
    PACIFIC_CLI_AGENT_RUN_APPROVAL_PENDING,
    PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT_PARAMETER,
    PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_HEADER,
    PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH,
    PACIFIC_CLI_AGENT_RUN_KEY_CURVE,
    PACIFIC_CLI_AGENT_RUN_KEY_TYPE,
    PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM,
    PACIFIC_CLI_AGENT_RUN_NEXT_STEPS,
    PACIFIC_CLI_AGENT_RUN_NO_EGRESS,
    PACIFIC_CLI_AGENT_RUN_PROOF_ID_BYTES,
    PACIFIC_CLI_AGENT_RUN_PROOF_SCHEME,
    PACIFIC_CLI_AGENT_RUN_PROOF_TOKEN_TYPE,
    PACIFIC_CLI_AGENT_RUN_QUERY_DIGEST_CLAIM,
    PACIFIC_CLI_AGENT_RUN_SIGNATURE_ALGORITHM,
    PacificCliAgentRunSettings,
)
from pacific_cli.agent_run.types import (
    PacificCliAgentRunApproval,
    PacificCliAgentRunApprovalState,
    PacificCliAgentRunIdentity,
    PacificCliAgentRunIdentityTokenRequest,
    PacificCliAgentRunIssuedIdentity,
    PacificCliAgentRunOutcome,
    PacificCliAgentRunPublicJwk,
    PacificCliAgentRunRefusal,
    PacificCliAgentRunRefusalResponse,
    PacificCliAgentRunReply,
    PacificCliAgentRunSecretRequest,
)
from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliError,
    PacificCliReply,
    PacificCliResolvedProfile,
)
from pacific_cli.refusals import PacificCliRefusalService

#: Told of a use a policy holds, before the run waits for its person to decide.
type PacificCliAgentRunHeld = Callable[[PacificCliAgentRunApproval], None]


class PacificCliAgentRunService:
    """One run: a private key only this process holds, and the identity token issued for its public half."""

    def __init__(
        self,
        *,
        key: Ed25519PrivateKey,
        issued: PacificCliAgentRunIssuedIdentity,
        profile: PacificCliResolvedProfile,
        egress_url: str,
        http: httpx.Client,
        settings: PacificCliAgentRunSettings,
    ) -> None:
        self._key = key
        self._issued = issued
        self._profile = profile
        self._egress_url = egress_url
        self._http = http
        self._settings = settings

    @property
    def issued(self) -> PacificCliAgentRunIssuedIdentity:
        """The run's identity token, its workload identifier and when it lapses."""
        return self._issued

    @classmethod
    def started(
        cls,
        client: PacificCliApiClient,
        *,
        http: httpx.Client,
        settings: PacificCliAgentRunSettings,
    ) -> Self:
        """Make a key pair and trade the profile's key for an identity token bound to it.

        The profile's credential has to be an agent identity's own key that a
        person owns: the server issues a token for nothing else.
        """
        profile = client.profile
        if profile.egress_url is None:
            raise PacificCliError(
                PACIFIC_CLI_AGENT_RUN_NO_EGRESS.format(
                    profile=profile.name or "PACIFIC_BASE_URL",
                    name=profile.name or "NAME",
                    base_url=profile.base_url,
                )
            )
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        asked = PacificCliAgentRunIdentityTokenRequest(
            public_key=PacificCliAgentRunPublicJwk(
                kty=PACIFIC_CLI_AGENT_RUN_KEY_TYPE,
                crv=PACIFIC_CLI_AGENT_RUN_KEY_CURVE,
                x=cls._encoded(public),
                alg=PACIFIC_CLI_AGENT_RUN_SIGNATURE_ALGORITHM,
            )
        )
        try:
            issued = client.parsed(
                PacificCliAgentRunIssuedIdentity,
                method=HTTPMethod.POST,
                path=PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH,
                json_body=asked.model_dump(),
            )
        except PacificCliApiError as refused:
            raise cls._shown(refused) from None
        return cls(
            key=key,
            issued=issued,
            profile=profile,
            egress_url=profile.egress_url,
            http=http,
            settings=settings,
        )

    def identity(self) -> PacificCliReply[PacificCliAgentRunIdentity]:
        """Who the egress finds this run to be: its agent identity, organization and accountable person."""
        response = self._sent(
            HTTPMethod.GET, path=PACIFIC_CLI_AGENT_EGRESS_IDENTITY_PATH, body=b""
        )
        if response.is_error:
            raise self._refused(response)
        return PacificCliReply[PacificCliAgentRunIdentity](
            parsed=PacificCliAgentRunIdentity.model_validate_json(response.content),
            raw=response.json(),
        )

    def request(
        self, asked: PacificCliAgentRunSecretRequest, *, held: PacificCliAgentRunHeld
    ) -> PacificCliAgentRunOutcome:
        """Ask the egress to make one request with a stored secret.

        A use a policy holds for an approval is told to ``held``; the run then
        waits for the accountable person to decide and, once they approve,
        sends the same request again. An approval covers this run only.
        """
        body = asked.body()
        response = self._sent(
            HTTPMethod.POST, path=PACIFIC_CLI_AGENT_EGRESS_REQUEST_PATH, body=body
        )
        refusal = self._refusal(response)
        if refusal is not None and refusal.approval is not None:
            held(refusal.approval)
            state = self._decided(refusal.approval)
            if state != PACIFIC_CLI_AGENT_RUN_APPROVAL_APPROVED:
                raise PacificCliError(
                    f"The approval is {state}, so the secret was not used."
                )
            response = self._sent(
                HTTPMethod.POST, path=PACIFIC_CLI_AGENT_EGRESS_REQUEST_PATH, body=body
            )
        if response.is_error:
            raise self._refused(response, secret=asked.secret)
        return PacificCliAgentRunOutcome(
            workload=self._issued.workload,
            reply=PacificCliAgentRunReply.model_validate_json(response.content),
        )

    def _sent(self, method: HTTPMethod, *, path: str, body: bytes) -> httpx.Response:
        """One request to the egress, with the run's identity token and a proof made for exactly it."""
        url = f"{self._egress_url}{path}"
        headers = {
            PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_HEADER: self._issued.identity_token,
            "Authorization": f"{PACIFIC_CLI_AGENT_RUN_PROOF_SCHEME} "
            f"{self._proof(method, audience=url, body=body)}",
        }
        if body:
            headers["Content-Type"] = "application/json"
        return self._http.request(method, url, content=body or None, headers=headers)

    def _proof(self, method: HTTPMethod, *, audience: str, body: bytes) -> str:
        """A signed statement of one request: its method, address and body, good once and briefly."""
        expires = datetime.now(UTC) + self._settings.proof_lifetime
        claims = {
            "aud": audience,
            "exp": int(expires.timestamp()),
            "jti": secrets.token_urlsafe(PACIFIC_CLI_AGENT_RUN_PROOF_ID_BYTES),
            "wth": self._digest(self._issued.identity_token.encode("ascii")),
            PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM: method.value,
            # The egress's routes take no query string.
            PACIFIC_CLI_AGENT_RUN_QUERY_DIGEST_CLAIM: self._digest(b""),
            PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM: self._digest(body),
        }
        header = {
            "alg": PACIFIC_CLI_AGENT_RUN_SIGNATURE_ALGORITHM,
            "typ": PACIFIC_CLI_AGENT_RUN_PROOF_TOKEN_TYPE,
        }
        signed = ".".join(
            self._encoded(json.dumps(part, separators=(",", ":")).encode())
            for part in (header, claims)
        )
        return f"{signed}.{self._encoded(self._key.sign(signed.encode('ascii')))}"

    def _decided(self, approval: PacificCliAgentRunApproval) -> str:
        """Where a held use's approval stands once it is decided, or when the wait runs out.

        The status link needs no credential and says only where the request
        stands. It is read only on the profile's own server: a link that
        points anywhere else is not followed.
        """
        if not approval.status_url.startswith(f"{self._profile.base_url}/"):
            raise PacificCliError(
                "The approval's status link is not on "
                f"{self._profile.base_url}, so this command does not wait on it. "
                "An approval covers one run, and a new command is a new run."
            )
        hold = int(self._settings.approval_poll_hold.total_seconds())
        deadline = time.monotonic() + self._settings.approval_timeout.total_seconds()
        state = PACIFIC_CLI_AGENT_RUN_APPROVAL_PENDING
        while (
            state == PACIFIC_CLI_AGENT_RUN_APPROVAL_PENDING
            and time.monotonic() < deadline
        ):
            answered = self._http.get(
                approval.status_url,
                params={PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT_PARAMETER: hold},
            )
            if answered.is_error:
                raise PacificCliError(
                    f"{answered.status_code} from the approval's status link, so "
                    "this command stopped waiting. The secret was not used."
                )
            state = PacificCliAgentRunApprovalState.model_validate_json(
                answered.content
            ).state
        return state

    @staticmethod
    def _refusal(response: httpx.Response) -> PacificCliAgentRunRefusal | None:
        """The coded refusal an error carries; None for a reply, or an error that is not one of them."""
        if not response.is_error:
            return None
        try:
            return PacificCliAgentRunRefusalResponse.model_validate_json(
                response.content
            ).detail
        except ValidationError:
            return None

    @classmethod
    def _refused(
        cls, response: httpx.Response, *, secret: str | None = None
    ) -> PacificCliApiError:
        """The egress's refusal as one command shows it: its code, its sentence and a next step."""
        refusal = cls._refusal(response)
        if refusal is None:
            text = response.text.strip()[:1000]
            path = response.request.url.path
            head = f"{response.status_code} from {response.request.method} {path}"
            return PacificCliApiError(
                f"{head}: {text}" if text else head,
                status_code=response.status_code,
                body=response.content,
            )
        return PacificCliApiError(
            cls._worded(refusal, status_code=response.status_code, secret=secret),
            status_code=response.status_code,
            body=response.content,
        )

    @classmethod
    def _shown(cls, refused: PacificCliApiError) -> PacificCliApiError:
        """The identity token route's refusal: its own coded one, or the public API's scope refusal."""
        try:
            refusal = PacificCliAgentRunRefusalResponse.model_validate_json(
                refused.body
            ).detail
        except ValidationError:
            return PacificCliRefusalService.rendered(refused)
        return PacificCliApiError(
            cls._worded(refusal, status_code=refused.status_code, secret=None),
            status_code=refused.status_code,
            body=refused.body,
        )

    @staticmethod
    def _worded(
        refusal: PacificCliAgentRunRefusal, *, status_code: int, secret: str | None
    ) -> str:
        """The refusal's code and sentence, the server's next step, then this CLI's own."""
        head = f"{status_code} {refusal.error_code}"
        lines = [f"{head}: {refusal.message}" if refusal.message else head]
        if refusal.hint:
            lines.append(f"  {refusal.hint}")
        step = PACIFIC_CLI_AGENT_RUN_NEXT_STEPS.get(refusal.error_code)
        if step is not None:
            lines.append(f"  {step.format(secret=secret or 'NAME')}")
        return "\n".join(lines)

    @staticmethod
    def _encoded(data: bytes) -> str:
        """Base64url without padding: how a JWT and a JWK write bytes."""
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    @classmethod
    def _digest(cls, data: bytes) -> str:
        """The SHA-256 of ``data``, as a proof names a token, a query string or a body."""
        return cls._encoded(hashlib.sha256(data).digest())
