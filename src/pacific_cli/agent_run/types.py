"""What an agent's run sends and reads: the identity token route, and the agent egress."""

from __future__ import annotations

import base64
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue


class PacificCliAgentRunPublicJwk(BaseModel):
    """The public half of a run's key pair, as the JWK the server binds its identity token to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kty: Literal["OKP"] = Field(..., description="The key type of an Ed25519 key")
    crv: Literal["Ed25519"] = Field(..., description="The curve")
    x: str = Field(..., description="The 32-byte public key, base64url, unpadded")
    alg: Literal["EdDSA"] = Field(
        ..., description="What every proof made with this key is signed with"
    )


class PacificCliAgentRunIdentityTokenRequest(BaseModel):
    """What a run sends to be identified. The private half of the key never leaves the run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_key: PacificCliAgentRunPublicJwk = Field(
        ..., description="The run's public key"
    )


class PacificCliAgentRunIssuedIdentity(BaseModel):
    """An identity token as the server hands it over."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    identity_token: str = Field(
        ...,
        description="The signed token. Not a secret: nothing takes it without "
        "a proof signed by the run's private key",
    )
    workload: str = Field(..., description="The name the run is recorded under")
    expires_at: AwareDatetime = Field(..., description="When it lapses")


class PacificCliAgentRunIdentity(BaseModel):
    """Who the agent egress found a request to come from."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    workload: str = Field(..., description="The run's workload identifier")
    organization_id: UUID = Field(..., description="The agent identity's organization")
    agent_identity_id: UUID = Field(..., description="The agent identity")
    run_key: str = Field(..., description="The thumbprint of the run's public key")
    accountable_user_id: UUID = Field(
        ..., description="The person who answers for what the run does"
    )
    acting_user_id: UUID = Field(..., description="The user the agent identity acts as")
    expires_at: AwareDatetime = Field(
        ..., description="When the run's identity token lapses"
    )


class PacificCliAgentRunSecretRequest(BaseModel):
    """One request a run asks the egress to make with a stored secret it names and never holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    secret: str = Field(
        ..., description="The secret's name, as prn:secret:NAME spells it"
    )
    method: str = Field(..., description="The request's method")
    url: str = Field(..., description="Where to send it: an https address")
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Headers to send with it; the credential is the egress's to add",
    )
    json_body: dict[str, JsonValue] | None = Field(
        None, description="A JSON object to send as the request's body"
    )

    def body(self) -> bytes:
        """The bytes sent, which the request's proof is made for: no header and no body is neither."""
        return self.model_dump_json(exclude_defaults=True).encode()


class PacificCliAgentRunReply(BaseModel):
    """What the outside system answered. The secret is in none of it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    status: int = Field(..., description="The outside system's HTTP status")
    headers: dict[str, str] = Field(
        default_factory=dict, description="The reply headers a run is shown"
    )
    body_base64: str = Field(..., description="The reply's body, base64-encoded")

    def text(self) -> str:
        """The reply's body as text; bytes that are not UTF-8 show as replacement characters."""
        return base64.b64decode(self.body_base64).decode("utf-8", errors="replace")


class PacificCliAgentRunApproval(BaseModel):
    """The approval a held use waits on: where its person decides, and where anyone reads the answer."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    approval_url: str = Field(
        ..., description="The page the accountable person opens to decide it"
    )
    status_url: str = Field(..., description="Where its state is read")
    step: str = Field(..., description="What the page asks of the person")


class PacificCliAgentRunApprovalState(BaseModel):
    """One read of where an approval stands."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    state: str = Field(..., description="pending, approved, denied, expired, ...")


class PacificCliAgentRunRefusal(BaseModel):
    """Why the server or the egress did not do what a run asked."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    error_code: str = Field(..., description="Which check refused it")
    message: str = Field("", description="A sentence safe to show")
    hint: str = Field("", description="The server's next step, when it names one")
    approval: PacificCliAgentRunApproval | None = Field(
        None, description="With needs_approval: the request its person decides"
    )


class PacificCliAgentRunRefusalResponse(BaseModel):
    """A refusal as it is served: under ``detail``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliAgentRunRefusal = Field(..., description="The refusal")


class PacificCliAgentRunOutcome(BaseModel):
    """One request made with a stored secret: the run that made it, and the outside system's reply."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workload: str = Field(..., description="The run that asked")
    reply: PacificCliAgentRunReply = Field(..., description="What came back")
