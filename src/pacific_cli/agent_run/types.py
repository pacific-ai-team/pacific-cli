"""What an agent run holds, sends and reads: its key's public half, the two tokens' claims,
the egress's answers, and the run as it is kept on disk and shown.

The wire models follow pacific-server's (``pacific/auth/agent_run_identity/types.py``,
``pacific/agent_egress/types.py``). They read leniently, so a member the server
adds is not an error here, and write exactly what the server's models take.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal, NewType, Self, override
from uuid import UUID

import click
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    field_serializer,
)

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_ACCOUNTABLE_USER_CLAIM,
    PACIFIC_CLI_AGENT_RUN_ACTING_USER_CLAIM,
    PACIFIC_CLI_AGENT_RUN_ALGORITHM,
    PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM,
    PACIFIC_CLI_AGENT_RUN_DIGEST_PATTERN,
    PACIFIC_CLI_AGENT_RUN_KEY_CURVE,
    PACIFIC_CLI_AGENT_RUN_KEY_PATTERN,
    PACIFIC_CLI_AGENT_RUN_KEY_TYPE,
    PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM,
    PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_EXIT_CODE,
    PACIFIC_CLI_AGENT_RUN_PROOF_ID_BYTES,
    PACIFIC_CLI_AGENT_RUN_QUERY_DIGEST_CLAIM,
    PACIFIC_CLI_AGENT_RUN_WORKLOAD_PATTERN,
)
from pacific_cli.auth.types import (
    PacificCliBaseUrl,
    PacificCliError,
    PacificCliProfileName,
)

#: A run's id: the RFC 7638 thumbprint of its public key. A run is whoever
#: holds the private half.
PacificCliAgentRunId = NewType("PacificCliAgentRunId", str)
#: A SHA-256 digest, base64url without padding.
PacificCliAgentRunDigest = NewType("PacificCliAgentRunDigest", str)
#: A signed identity token, as it travels in ``Workload-Identity-Token``. Not a
#: secret: without the run's private key it opens nothing.
PacificCliAgentRunIdentityToken = NewType("PacificCliAgentRunIdentityToken", str)
#: A signed proof, as it travels after ``Authorization: WPT``.
PacificCliAgentRunProofToken = NewType("PacificCliAgentRunProofToken", str)


def pacific_cli_agent_run_base64url(data: bytes) -> str:
    """``data`` in base64url without padding: the one spelling a key, a digest and a token part have."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def pacific_cli_agent_run_digest(data: bytes) -> PacificCliAgentRunDigest:
    """The SHA-256 of ``data``: how a proof names a token, a query or a body."""
    return PacificCliAgentRunDigest(
        pacific_cli_agent_run_base64url(hashlib.sha256(data).digest())
    )


class PacificCliAgentRunRefusalCode(StrEnum):
    """Every ``error_code`` the egress refuses a request with.

    The server's ``AgentRunRefusal`` (the door), ``AgentEgressFault`` and
    ``SecretUseResult`` (a use of a secret), member for member. A code the
    server adds later is still shown, as it was received.
    """

    IDENTITY_TOKEN_MISSING = "identity_token_missing"
    IDENTITY_TOKEN_INVALID = "identity_token_invalid"
    IDENTITY_TOKEN_EXPIRED = "identity_token_expired"
    PROOF_MISSING = "proof_missing"
    PROOF_INVALID = "proof_invalid"
    PROOF_EXPIRED = "proof_expired"
    PROOF_LIFETIME = "proof_lifetime"
    PROOF_TOKEN_MISMATCH = "proof_token_mismatch"
    PROOF_AUDIENCE = "proof_audience"
    PROOF_METHOD = "proof_method"
    PROOF_QUERY = "proof_query"
    PROOF_BODY = "proof_body"
    PROOF_REPLAYED = "proof_replayed"
    REPLAY_GUARD_UNAVAILABLE = "replay_guard_unavailable"
    BODY_TOO_LARGE = "body_too_large"
    REQUEST_INVALID = "request_invalid"
    TOO_MANY_IN_FLIGHT = "too_many_in_flight"
    NOT_ENFORCING = "not_enforcing"
    NOT_PERMITTED = "not_permitted"
    NEEDS_APPROVAL = "needs_approval"
    POLICY_UNAVAILABLE = "policy_unavailable"
    SECRET_UNKNOWN = "secret_unknown"
    SECRET_EXPIRED = "secret_expired"
    SECRET_STORE_UNAVAILABLE = "secret_store_unavailable"
    DESTINATION_NOT_LISTED = "destination_not_listed"
    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    DESTINATION_BLOCKED = "destination_blocked"
    DESTINATION_UNREACHABLE = "destination_unreachable"
    DESTINATION_FAILED = "destination_failed"
    REPLY_WITHHELD = "reply_withheld"


class PacificCliAgentRunProbeCaseName(StrEnum):
    """Each bad request the probe sends, and the good one it measures them against.

    Names only: what each must be answered with, and how it is made, is the
    probe's one table (``PACIFIC_CLI_AGENT_RUN_PROBE_CASES``).
    ``identity_token_expired`` is not among them: an identity token cannot be
    made to lapse early, so showing that refusal takes its whole lifetime.
    """

    NO_IDENTITY_TOKEN = "no_identity_token"
    TAMPERED_IDENTITY_TOKEN = "tampered_identity_token"
    NO_PROOF = "no_proof"
    VALID = "valid"
    REPLAYED_PROOF = "replayed_proof"
    PROOF_FROM_ANOTHER_KEY = "proof_from_another_key"
    PROOF_FOR_ANOTHER_TOKEN = "proof_for_another_token"
    PROOF_FOR_ANOTHER_ADDRESS = "proof_for_another_address"
    PROOF_FOR_ANOTHER_METHOD = "proof_for_another_method"
    PROOF_FOR_ANOTHER_QUERY = "proof_for_another_query"
    PROOF_FOR_ANOTHER_BODY = "proof_for_another_body"
    PROOF_TOO_LONG_LIVED = "proof_too_long_lived"
    EXPIRED_PROOF = "expired_proof"


class PacificCliAgentRunTokenRefusalCode(StrEnum):
    """The token route's own refusals (the server's ``PublicToolRefusalCode``)."""

    NEEDS_AGENT_KEY = "agent_run_needs_agent_key"
    NEEDS_ACCOUNTABLE_PERSON = "agent_run_needs_accountable_person"
    IDENTITY_UNAVAILABLE = "agent_run_identity_unavailable"

    @property
    def sentence(self) -> str:
        """What the person running the command can do about it."""
        match self:
            case PacificCliAgentRunTokenRefusalCode.NEEDS_AGENT_KEY:
                return (
                    "This API key is a person's, not an agent's own, so it names "
                    "no agent for the run to be; use a key minted for the agent "
                    "(PACIFIC_API_KEY, or `pacific auth set-key`)."
                )
            case PacificCliAgentRunTokenRefusalCode.NEEDS_ACCOUNTABLE_PERSON:
                return (
                    "This agent key has no owner, so nobody answers for what its "
                    "runs do; ask an administrator to mint the agent a key that a "
                    "person owns."
                )
            case PacificCliAgentRunTokenRefusalCode.IDENTITY_UNAVAILABLE:
                return (
                    "This server issues no run identity tokens (it has no signing "
                    "key set up for them), so no agent run can start against it."
                )


class PacificCliAgentRunApprovalState(StrEnum):
    """Where an approval request stands (the server's ``ApprovalRequestState``)."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    REVOKED = "revoked"
    NOT_FOUND = "not_found"


class PacificCliAgentRunPublicJwk(BaseModel):
    """The public half of a run's key pair, as the JWK an identity token confirms (RFC 7800).

    Only these four members are ever written, so a private member (``d``)
    cannot leave through this model.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    kty: Literal["OKP"] = Field(
        PACIFIC_CLI_AGENT_RUN_KEY_TYPE, description="The key type of an Ed25519 key"
    )
    crv: Literal["Ed25519"] = Field(
        PACIFIC_CLI_AGENT_RUN_KEY_CURVE, description="The curve"
    )
    x: str = Field(
        ...,
        pattern=PACIFIC_CLI_AGENT_RUN_KEY_PATTERN,
        description="The 32-byte public key, base64url without padding",
    )
    alg: Literal["EdDSA"] = Field(
        PACIFIC_CLI_AGENT_RUN_ALGORITHM,
        description="The algorithm every proof made with this key is signed with",
    )

    def thumbprint(self) -> PacificCliAgentRunId:
        """Its RFC 7638 thumbprint: the required members, in order, with no spaces, hashed."""
        canonical = json.dumps(
            {"crv": self.crv, "kty": self.kty, "x": self.x},
            separators=(",", ":"),
            sort_keys=True,
        )
        return PacificCliAgentRunId(
            pacific_cli_agent_run_digest(canonical.encode("ascii"))
        )


class PacificCliAgentRunIdentityTokenRequest(BaseModel):
    """What a run sends to be identified. The server's model forbids any other member."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_key: PacificCliAgentRunPublicJwk = Field(
        ..., description="The run's public key; the private half never leaves the run"
    )


class PacificCliAgentRunIssuedIdentity(BaseModel):
    """``AgentRunIssuedIdentity``: an identity token as the API hands it over."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    identity_token: PacificCliAgentRunIdentityToken = Field(
        ..., description="The signed token"
    )
    workload: str = Field(..., description="The workload identifier it names")
    expires_at: AwareDatetime = Field(..., description="When it lapses")


class PacificCliAgentRunWorkload(BaseModel):
    """What a workload identifier names: one run of one agent in one organization."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trust_domain: str = Field(..., description="The deployment's trust domain")
    organization_id: UUID = Field(..., description="The agent's organization")
    agent_identity_id: UUID = Field(..., description="The agent identity")
    run_key: PacificCliAgentRunId = Field(
        ..., description="The thumbprint of the run's public key"
    )

    @classmethod
    def parse(cls, identifier: str) -> Self:
        """The run ``identifier`` names. Raises ``ValueError`` unless the profile writes it that way."""
        matched = re.fullmatch(PACIFIC_CLI_AGENT_RUN_WORKLOAD_PATTERN, identifier)
        if matched is None:
            raise ValueError("not an agent run's workload identifier")
        return cls(
            trust_domain=matched["trust_domain"],
            organization_id=UUID(matched["organization_id"]),
            agent_identity_id=UUID(matched["agent_identity_id"]),
            run_key=PacificCliAgentRunId(matched["run_key"]),
        )


class PacificCliAgentRunTokenHeader(BaseModel):
    """A token's JOSE header: the members this profile writes."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    alg: str = Field(..., description="The signature algorithm")
    typ: str = Field(..., description="wit+jwt or wpt+jwt")
    kid: str | None = Field(None, description="The issuer's key id; a proof has none")


class PacificCliAgentRunKeyConfirmation(BaseModel):
    """An identity token's ``cnf`` claim: the key its holder must prove it has."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    jwk: PacificCliAgentRunPublicJwk = Field(..., description="The run's public key")


class PacificCliAgentRunIdentityTokenClaims(BaseModel):
    """``AgentRunIdentityTokenClaims``: what an identity token says, read without checking its signature.

    The CLI holds no issuer key, so it cannot check one. The egress does.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    iss: str = Field(..., description="The issuing API")
    sub: str = Field(..., description="The run's workload identifier")
    iat: int = Field(..., description="Issued at, epoch seconds")
    exp: int = Field(..., description="Expires at, epoch seconds")
    jti: str = Field(..., description="The token's id")
    cnf: PacificCliAgentRunKeyConfirmation = Field(
        ..., description="The run's public key"
    )
    accountable_user: UUID = Field(
        ...,
        alias=PACIFIC_CLI_AGENT_RUN_ACCOUNTABLE_USER_CLAIM,
        description="The person who answers for what the run does",
    )
    acting_user: UUID = Field(
        ...,
        alias=PACIFIC_CLI_AGENT_RUN_ACTING_USER_CLAIM,
        description="The user the agent's key is bound to",
    )


class PacificCliAgentRunDecodedToken(BaseModel):
    """A token's two JSON parts as they were signed, for showing whole."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    header: dict[str, JsonValue] = Field(..., description="The JOSE header")
    claims: dict[str, JsonValue] = Field(..., description="The claims")


class PacificCliAgentRunProofClaims(BaseModel):
    """``AgentRunProofClaims``: the one request a proof was made for."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    aud: str = Field(
        ..., description="The address the request is sent to: origin and path, no query"
    )
    exp: int = Field(..., description="Expires at, epoch seconds")
    jti: str = Field(..., description="The proof's id, never used twice")
    wth: PacificCliAgentRunDigest = Field(
        ...,
        pattern=PACIFIC_CLI_AGENT_RUN_DIGEST_PATTERN,
        description="The hash of the identity token it accompanies",
    )
    method: str = Field(
        ...,
        alias=PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM,
        description="The request's method, upper case",
    )
    query_sha256: PacificCliAgentRunDigest = Field(
        ...,
        alias=PACIFIC_CLI_AGENT_RUN_QUERY_DIGEST_CLAIM,
        pattern=PACIFIC_CLI_AGENT_RUN_DIGEST_PATTERN,
        description="The hash of the query string as sent; of no bytes when there is none",
    )
    body_sha256: PacificCliAgentRunDigest = Field(
        ...,
        alias=PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM,
        pattern=PACIFIC_CLI_AGENT_RUN_DIGEST_PATTERN,
        description="The hash of the body as sent; of no bytes when there is none",
    )

    @classmethod
    def for_request(
        cls,
        *,
        identity_token: PacificCliAgentRunIdentityToken,
        method: str,
        audience: str,
        query: bytes,
        body: bytes,
        now: datetime,
        lifetime: timedelta,
    ) -> Self:
        """The claims of a fresh proof for exactly this request."""
        return cls.model_validate(
            {
                "aud": audience,
                "exp": int((now + lifetime).timestamp()),
                "jti": secrets.token_urlsafe(PACIFIC_CLI_AGENT_RUN_PROOF_ID_BYTES),
                "wth": pacific_cli_agent_run_digest(identity_token.encode("ascii")),
                PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM: method.upper(),
                PACIFIC_CLI_AGENT_RUN_QUERY_DIGEST_CLAIM: pacific_cli_agent_run_digest(
                    query
                ),
                PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM: pacific_cli_agent_run_digest(
                    body
                ),
            }
        )

    def changed(self, **claims: JsonValue) -> Self:
        """These claims with some replaced, named as they are on the wire: what the probe signs."""
        return type(self).model_validate({**self.wire(), **claims})

    def wire(self) -> dict[str, JsonValue]:
        """The claims under the names they are signed with."""
        return self.model_dump(mode="json", by_alias=True)

    @property
    def expires_at(self) -> datetime:
        return datetime.fromtimestamp(self.exp, tz=UTC)


class PacificCliAgentRunProof(BaseModel):
    """One request to the egress and the two headers that prove it: what ``proof`` prints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    method: str = Field(..., description="The request's method")
    url: str = Field(..., description="Where it is sent, query included")
    headers: dict[str, str] = Field(
        ..., description="The identity token and the proof, by header name"
    )
    claims: PacificCliAgentRunProofClaims = Field(
        ..., description="What the proof says of the request"
    )
    expires_at: AwareDatetime = Field(..., description="When the proof lapses")


class PacificCliAgentRunEgressIdentity(BaseModel):
    """``AgentRunIdentity``: who the egress established the caller to be."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    workload: str = Field(..., description="The run's workload identifier")
    organization_id: UUID = Field(..., description="The agent's organization")
    agent_identity_id: UUID = Field(..., description="The agent identity")
    run_key: PacificCliAgentRunId = Field(..., description="The run's key thumbprint")
    accountable_user_id: UUID = Field(
        ..., description="The person who answers for what the run does"
    )
    acting_user_id: UUID = Field(..., description="The user the agent acts as")
    expires_at: AwareDatetime = Field(
        ..., description="When the run's identity token lapses"
    )


class PacificCliAgentRunPresentRequest(BaseModel):
    """``AgentEgressPresentRequest``: one request the egress makes with a secret the run names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    secret: str = Field(
        ..., description="The secret's name: the NAME of prn:secret:NAME"
    )
    method: str = Field(..., description="The outside request's method")
    url: str = Field(..., description="Where the egress sends it")
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Headers to send with it; the credential is the egress's to add",
    )
    json_body: dict[str, JsonValue] | None = Field(
        None, description="A JSON object to send as its body"
    )

    def body(self) -> bytes:
        """The request as bytes, made once: the bytes a proof hashes are the bytes that are sent."""
        return json.dumps(
            self.model_dump(mode="json", exclude_defaults=True), separators=(",", ":")
        ).encode("utf-8")


class PacificCliAgentRunShownReply(BaseModel):
    """What ``curl --json`` prints: the outside reply, with its body as text when it is text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: int = Field(..., description="The outside system's HTTP status")
    headers: dict[str, str] = Field(..., description="The reply headers a run is shown")
    body: str | None = Field(
        ..., description="The body when it is UTF-8 text; None when it is not"
    )
    body_base64: str = Field(..., description="The body, base64-encoded")


class PacificCliAgentRunPresentedReply(BaseModel):
    """``AgentEgressPresentedReply``: what the outside system answered. The secret is in none of it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    status: int = Field(..., description="The outside system's HTTP status")
    headers: dict[str, str] = Field(
        default_factory=dict, description="The reply headers a run is shown"
    )
    body_base64: str = Field(..., description="The reply's body, base64-encoded")

    def content(self) -> bytes:
        """The body's bytes. Raises ``PacificCliError`` when the egress sent something else."""
        try:
            return base64.b64decode(self.body_base64, validate=True)
        except binascii.Error as exc:
            raise PacificCliError(
                "The egress answered a reply whose body is not base64"
            ) from exc

    def text(self) -> str | None:
        """The body as text, or None when it is not UTF-8."""
        try:
            return self.content().decode("utf-8")
        except UnicodeDecodeError:
            return None

    def shown(self) -> PacificCliAgentRunShownReply:
        return PacificCliAgentRunShownReply(
            status=self.status,
            headers=self.headers,
            body=self.text(),
            body_base64=self.body_base64,
        )


class PacificCliAgentRunUseStanding(StrEnum):
    """``AgentEgressUseStanding``: where a request stands when it is checked and not sent."""

    ALLOWED = "allowed"
    NEEDS_APPROVAL = "needs_approval"


class PacificCliAgentRunCheckedUse(BaseModel):
    """``AgentEgressCheckedUse``: what the egress would do with one request, having made none."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    standing: PacificCliAgentRunUseStanding | str = Field(
        ..., description="allowed, needs_approval, or a standing added later"
    )


class PacificCliAgentRunCatalogRequest(BaseModel):
    """``AgentEgressCatalogRequest``: one kind of request the policy answered for."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    method: str = Field(..., description="The request's method")
    path: str = Field(
        ...,
        description="The path the policy was asked about: `/`, or one a "
        "statement on the secret names",
    )
    needs_approval: bool = Field(
        ..., description="Whether it waits for the person who answers for the run"
    )


class PacificCliAgentRunCatalogDestination(BaseModel):
    """``AgentEgressCatalogDestination``: one address a secret may be sent to."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    address: str = Field(..., description="The address: host, or host:port")
    requests: list[PacificCliAgentRunCatalogRequest] = Field(
        ..., description="The requests the policy allowed or holds"
    )


class PacificCliAgentRunCatalogSecret(BaseModel):
    """``AgentEgressCatalogSecret``: one stored secret the run may use. Never its value."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str = Field(..., description="The name `--secret` takes")
    description: str | None = Field(
        None, description="What it is for, as whoever stored it said"
    )
    docs_url: str | None = Field(
        None, description="Where the outside system's documentation is"
    )
    attached_as: str = Field(..., description="How the egress attaches it")
    expires_at: AwareDatetime | None = Field(
        None, description="When it lapses; None when it does not"
    )
    destinations: list[PacificCliAgentRunCatalogDestination] = Field(
        ..., description="The addresses the policy lets this run reach with it"
    )


class PacificCliAgentRunCatalog(BaseModel):
    """``AgentEgressCatalog``: the stored secrets one run may use, and for what."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    secrets: list[PacificCliAgentRunCatalogSecret] = Field(
        ..., description="Each secret a policy lets this run use somewhere"
    )
    complete: bool = Field(
        True, description="False when the egress stopped at its limit"
    )


class PacificCliAgentRunApproval(BaseModel):
    """``SecretUseApprovalAsked``: where a held use is decided, and where its answer is read."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    approval_id: str = Field(..., description="The approval request")
    approval_url: str = Field(
        ..., description="The page only the accountable person can open to decide it"
    )
    status_url: str = Field(
        ..., description="Where anyone holding it reads whether it was decided"
    )
    expires_at: AwareDatetime = Field(
        ..., description="When the request can no longer be decided"
    )
    step: str = Field(..., description="What the page asks of the person")


class PacificCliAgentRunApprovalStatus(BaseModel):
    """``ApprovalRequestStateView``: one read of an approval's status link."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    state: PacificCliAgentRunApprovalState | str = Field(
        ..., union_mode="left_to_right", description="Where the request stands"
    )


class PacificCliAgentRunRefusal(BaseModel):
    """``AgentEgressRefusalBody``: why the egress did not accept a request."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    error_code: PacificCliAgentRunRefusalCode | str = Field(
        ...,
        union_mode="left_to_right",
        description="Which check refused it; a code this CLI does not know is kept as sent",
    )
    message: str = Field("", description="A sentence safe to show")
    approval: PacificCliAgentRunApproval | None = Field(
        None, description="With needs_approval: where the accountable person decides"
    )


class PacificCliAgentRunRefusalResponse(BaseModel):
    """FastAPI's ``detail`` envelope around a refusal, from the egress or the token route."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliAgentRunRefusal = Field(..., description="The refusal")


class PacificCliAgentRunRefused(BaseModel):
    """A refusal with the status it came under: what ``--json`` prints under ``refused``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    http_status: int = Field(..., description="The egress's HTTP status")
    error_code: PacificCliAgentRunRefusalCode | str = Field(
        ..., union_mode="left_to_right", description="Which check refused it"
    )
    message: str = Field(..., description="The egress's sentence")
    approval: PacificCliAgentRunApproval | None = Field(
        ..., description="Where a held use is decided; None for any other refusal"
    )


class PacificCliAgentRunRefusedOutput(BaseModel):
    """The whole of ``--json``'s output when the egress refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refused: PacificCliAgentRunRefused = Field(..., description="The refusal")


class PacificCliAgentRunAgentChangedError(PacificCliError):
    """The agent's API key now names another agent than the one a saved run began as."""


class PacificCliAgentRunRefusedError(PacificCliError):
    """The egress refused a request. Shown as ``<error_code>: <message>``, as the egress worded it."""

    def __init__(self, refused: PacificCliAgentRunRefused, *, note: str = "") -> None:
        lines = [f"{refused.error_code}: {refused.message}".rstrip(": ")]
        if refused.approval is not None:
            lines.append(
                f"  The person who answers for this run decides at: "
                f"{refused.approval.approval_url}"
            )
        if note:
            lines.append(f"  {note}")
        super().__init__("\n".join(lines))
        self.refused = refused

    @override
    def show(self, file: object = None) -> None:
        # The egress's own code leads the line, so a script can match it; no
        # "Error:" ahead of it.
        click.echo(self.format_message(), err=True)

    def output(self) -> PacificCliAgentRunRefusedOutput:
        return PacificCliAgentRunRefusedOutput(refused=self.refused)


class PacificCliAgentRunUnexpectedAnswerError(PacificCliError):
    """An error status that is not the egress's own answer: a proxy's page, or another server's."""

    def __init__(self, message: str, *, http_status: int) -> None:
        super().__init__(message)
        self.http_status = http_status


class PacificCliAgentRunOutsideFailure(PacificCliError):
    """``curl --fail``: the egress did its part and the outside system answered an error.

    Exits as curl does for the same thing, so a script can tell it from a
    refusal by the egress.
    """

    exit_code = PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_EXIT_CODE


class PacificCliAgentRunSavedRun(BaseModel):
    """One run as the CLI keeps it between commands, in an owner-only file.

    The private key is the run: whoever holds it and the identity token can
    act as the run until the token lapses.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    private_key: SecretStr = Field(
        ...,
        description="The Ed25519 private key's 32-byte seed, base64url without "
        "padding. Never printed",
    )
    public_key: PacificCliAgentRunPublicJwk = Field(
        ..., description="Its public half; its thumbprint is the run's id"
    )
    identity_token: PacificCliAgentRunIdentityToken = Field(
        ..., description="The identity token issued for that key"
    )
    workload: str = Field(..., description="The run's workload identifier")
    expires_at: AwareDatetime = Field(..., description="When the identity token lapses")
    api_url: PacificCliBaseUrl = Field(..., description="The API that issued the token")
    egress_url: PacificCliBaseUrl = Field(
        ..., description="The egress the run was started for"
    )
    profile: PacificCliProfileName | None = Field(
        None,
        description="The profile the run was started under; None when "
        "PACIFIC_BASE_URL stood in for one. Two profiles whose names differ "
        "only in case share one file on a volume that ignores case, and this "
        "is what tells their runs apart",
    )

    @field_serializer("private_key", when_used="json")
    def _stored_secret(self, value: SecretStr) -> str:
        # Written to the owner-only run file, the one place this model is
        # serialized; SecretStr would otherwise store its mask.
        return value.get_secret_value()

    def expires_within(self, window: timedelta, *, now: datetime) -> bool:
        """Whether the identity token is gone, or will be within ``window``."""
        return self.expires_at - window <= now

    def renewed(self, issued: PacificCliAgentRunIssuedIdentity) -> Self:
        """This run with a later identity token for the same key."""
        return self.model_copy(
            update={
                "identity_token": issued.identity_token,
                "expires_at": issued.expires_at,
            }
        )


class PacificCliAgentRunDescription(BaseModel):
    """A run as ``start`` and ``show`` print it. The private key is no part of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workload: str = Field(..., description="The run's workload identifier")
    run_id: PacificCliAgentRunId = Field(
        ..., description="The run's id: its public key's thumbprint"
    )
    organization_id: UUID = Field(..., description="The agent's organization")
    agent_identity_id: UUID = Field(..., description="The agent identity")
    accountable_user: UUID = Field(
        ..., description="The person who answers for what the run does"
    )
    acting_user: UUID = Field(..., description="The user the agent acts as")
    issuer: str = Field(..., description="The API that signed the identity token")
    key_id: str | None = Field(..., description="The issuer's key id")
    issued_at: AwareDatetime = Field(..., description="When the token was issued")
    expires_at: AwareDatetime = Field(..., description="When it lapses")
    api_url: str = Field(..., description="The API the run renews its token at")
    egress_url: str = Field(..., description="The egress the run talks to")
    run_file: Path | None = Field(
        ..., description="Where the run is kept; None for one that was not saved"
    )
    identity_token: PacificCliAgentRunIdentityToken | None = Field(
        None, description="The raw token; only when asked for"
    )

    def printed(self) -> str:
        """The JSON ``--json`` prints: the token is a member only when it was asked for."""
        return self.model_dump_json(
            indent=2, exclude=None if self.identity_token else {"identity_token"}
        )


class PacificCliAgentRunStart(BaseModel):
    """What ``start`` came to: a run begun, or the saved one carried on."""

    description: PacificCliAgentRunDescription = Field(
        ..., description="The run, as its identity token names it"
    )
    resumed: bool = Field(
        ...,
        description="True when the saved run was carried on, with its key and run id",
    )


class PacificCliAgentRunRenewal(BaseModel):
    """What ``renew`` came to."""

    description: PacificCliAgentRunDescription = Field(
        ..., description="The run, as its identity token now names it"
    )
    renewed: bool = Field(
        ..., description="False when the token was not due and nothing was asked"
    )


class PacificCliAgentRunEnded(BaseModel):
    """What ``end`` did."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ended: bool = Field(..., description="Whether there was a saved run to delete")
    run_file: Path = Field(..., description="Where the run was kept")


class PacificCliAgentRunProbeCase(BaseModel):
    """One request the probe sent, what the egress should have said and what it did say."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case: PacificCliAgentRunProbeCaseName = Field(..., description="Which request")
    expected: str = Field(
        ..., description="The refusal's code, or accepted for the valid request"
    )
    got: str = Field(..., description="What the egress answered, in the same terms")
    http_status: int = Field(..., description="The egress's HTTP status")
    passed: bool = Field(..., description="Whether it answered as expected")


class PacificCliAgentRunProbeReport(BaseModel):
    """Every probe request and whether the egress answered each as it must."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cases: list[PacificCliAgentRunProbeCase] = Field(..., description="Each request")
    passed: bool = Field(..., description="Whether every one was answered as expected")
