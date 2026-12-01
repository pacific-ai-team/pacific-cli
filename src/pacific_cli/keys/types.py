"""What the key routes take and answer; each model is held to the server's schema of the same name by ``contract_test.py``."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import NewType

from pydantic import BaseModel, ConfigDict, Field

#: A key's id at its issuer, as the key routes name it.
PacificCliKeyId = NewType("PacificCliKeyId", str)


class PacificCliKeyLifetime(StrEnum):
    """``ApiKeyLifetime``: how long a key lasts."""

    THIRTY_MINUTES = "30m"
    SEVEN_DAYS = "7d"
    THIRTY_DAYS = "30d"
    NINETY_DAYS = "90d"
    ONE_YEAR = "1y"
    NEVER = "never"


class PacificCliKeyRefusal(StrEnum):
    """``ApiKeyManagementRefusal``: why the key routes refused the caller."""

    BROWSER_SESSION_REQUIRED = "browser_session_required"
    KEY_MANAGEMENT_NOT_GRANTED = "key_management_not_granted"
    SIGN_IN_AGAIN = "sign_in_again"
    SESSION_INACTIVE = "session_inactive"
    SCOPES_EXCEED_SESSION = "scopes_exceed_session"


class PacificCliKeyRefusalBody(BaseModel):
    """``ApiKeyManagementRefusalBody``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    reason: PacificCliKeyRefusal = Field(..., description="Why, as a code")
    message: str = Field(..., description="What to do about it")


class PacificCliKeyRefusalResponse(BaseModel):
    """``ApiKeyManagementRefusalResponse``: FastAPI's ``detail`` envelope."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliKeyRefusalBody = Field(..., description="The refusal")


class PacificCliApiKeyRequest(BaseModel):
    """``PublicMintApiKeyRequest``: a key for yourself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scopes: list[str] = Field(..., min_length=1, description="What it may do")
    name: str | None = Field(None, description="A label, shown in the list")
    expires_in: PacificCliKeyLifetime = Field(..., description="How long it lasts")


class PacificCliApiKey(BaseModel):
    """``PatSummary``: one of your keys, without its value."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    key_id: PacificCliKeyId = Field(..., description="Its id, for revoking it")
    token_prefix: str = Field(
        ..., description="The start of its value, to recognize it"
    )
    name: str | None = Field(None, description="Its label")
    scopes: list[str] = Field(..., description="What it may do")
    created_at: datetime = Field(..., description="When it was created")
    expires_at: datetime | None = Field(
        ..., description="When it stops working; null never"
    )


class PacificCliApiKeyList(BaseModel):
    """``ListPatsResponse``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliApiKey] = Field(..., description="Your keys")


class PacificCliCreatedApiKey(PacificCliApiKey):
    """``MintPatResponse``: the new key, its value shown once."""

    token: str = Field(..., description="The key's value; never shown again")


class PacificCliRevoked(BaseModel):
    """``RevokePatResponse``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    revoked: bool = Field(..., description="Always true")
