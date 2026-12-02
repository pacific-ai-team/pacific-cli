"""What the admin routes take and answer; each wire model is held to the server's schema of the same name by ``contract_test.py``."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PacificCliDummyUser(BaseModel):
    """``DummyUser``: a member an administrator made to try access policies on."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    user_id: UUID = Field(..., description="Its Pacific user id")
    name: str = Field(..., description="The name it was given")
    email: str = Field(..., description="Its address on the organization's domain")
    created_at: datetime = Field(..., description="When it was created")


class PacificCliDummyUserRequest(BaseModel):
    """``DummyUserCreateRequest``: the server forbids any other field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., description="Unique among the live dummy users")
    email_local_part: str = Field(
        ..., description="The start of its address; the server adds a suffix and domain"
    )


class PacificCliDummyUserCreated(BaseModel):
    """What ``create`` did: the dummy, and whether this call made it (201) or found it (200)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dummy: PacificCliDummyUser = Field(..., description="The live dummy user")
    created: bool = Field(
        ..., description="False when one with that name and local part already existed"
    )


class PacificCliDummyUserList(BaseModel):
    """``DummyUserList``: every live dummy user, oldest first (the server caps how many)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliDummyUser] = Field(..., description="The live dummy users")


class PacificCliDummyUsersRemoved(BaseModel):
    """``DummyUserRemoveResponse``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    removed: list[UUID] = Field(..., description="The ids removed")


class PacificCliToolRefusal(BaseModel):
    """``ToolCallRefusalDetail``: the members the CLI reads from a gated route's 403.

    ``reason`` stays a string: the server adds reasons, and a refusal the CLI
    cannot name is still one to show.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    reason: str = Field(..., description="Why the call was refused")
    message: str | None = Field(None, description="A sentence safe to show")
    required: str | None = Field(
        None, description="insufficient_scope: the scope the credential lacks"
    )


class PacificCliToolRefusalResponse(BaseModel):
    """``ToolCallRefusalResponse``: FastAPI's ``detail`` envelope."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliToolRefusal = Field(..., description="The refusal")
