"""What the CLI sends to and reads from an MCP endpoint: JSON-RPC envelopes and Pacific's tool answers."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Literal, NewType

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from pacific_cli.mcp.config import PACIFIC_CLI_MCP_JSONRPC_VERSION

#: An agent's handle: what ``pacific__acting_as`` takes, such as ``demo_reader``.
PacificCliAgentId = NewType("PacificCliAgentId", str)


class PacificCliMcpRequest(BaseModel):
    """A JSON-RPC request, or a notification when ``id`` is None."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    jsonrpc: Literal["2.0"] = Field(
        PACIFIC_CLI_MCP_JSONRPC_VERSION, description="Always 2.0"
    )
    id: int | None = Field(
        None, description="Matches the answer; None for a notification"
    )
    method: str = Field(..., description="The MCP method")
    params: dict[str, JsonValue] = Field(default_factory=dict, description="Its params")


class PacificCliMcpRpcError(BaseModel):
    """A JSON-RPC error object."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    code: int = Field(..., description="The JSON-RPC error code")
    message: str = Field(..., description="What happened")
    data: JsonValue = Field(None, description="Anything the server added")


class PacificCliMcpResponse(BaseModel):
    """A JSON-RPC response: a result or an error."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: int | str | None = Field(None, description="The request it answers")
    result: JsonValue = Field(None, description="The answer, on success")
    error: PacificCliMcpRpcError | None = Field(
        None, description="The error, on failure"
    )


class PacificCliMcpInitializeResult(BaseModel):
    """The members of ``initialize``'s answer the client uses."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    protocol_version: str = Field(
        ..., alias="protocolVersion", description="The revision the server speaks"
    )


class PacificCliMcpToolResult(BaseModel):
    """``tools/call``'s answer: content blocks, an optional structured body, and whether it failed."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    content: list[dict[str, JsonValue]] = Field(
        default_factory=list, description="The content blocks"
    )
    structured_content: JsonValue = Field(
        None, alias="structuredContent", description="The structured body, if any"
    )
    is_error: bool = Field(
        False, alias="isError", description="Whether the call failed"
    )

    def texts(self) -> list[str]:
        """Every text block, in order."""
        return [
            block["text"]
            for block in self.content
            if block.get("type") == "text" and isinstance(block.get("text"), str)
        ]

    def body(self) -> JsonValue:
        """The structured body, or else the first text block that is JSON; None when neither."""
        if self.structured_content is not None:
            return self.structured_content
        for text in self.texts():
            try:
                return json.loads(text)
            except ValueError:
                continue
        return None


class PacificCliMcpFailureLinks(BaseModel):
    """``ToolResultLinks``: where a refused call's next step happens."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    approval_id: str | None = Field(None, description="The approval to wait on")
    approval_url: str | None = Field(None, description="Where the person approves")
    status_url: str | None = Field(None, description="Where the decision can be polled")


class PacificCliMcpToolFailure(BaseModel):
    """``ToolCallFailure``: the structured body of every failed Pacific MCP tool call."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    tool: str = Field(..., description="The tool that failed")
    category: str = Field(
        ..., description="What kind of failure, such as needs_approval"
    )
    message: str | None = Field(None, description="A sentence safe to show")
    links: PacificCliMcpFailureLinks = Field(
        default_factory=PacificCliMcpFailureLinks, description="Links for the next step"
    )

    @classmethod
    def of(cls, result: PacificCliMcpToolResult) -> PacificCliMcpToolFailure | None:
        """The failure an ``isError`` result carries; None for a success or an unshaped error."""
        if not result.is_error:
            return None
        try:
            return cls.model_validate(result.body())
        except ValidationError:
            return None


class PacificCliAgentApprovalWait(BaseModel):
    """``AgentApprovalWaitResult``: where an approval stands after one wait."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    status: str = Field(..., description="pending, approved, denied, expired, ...")
    message: str = Field(..., description="What to tell the person")
    grant_expires_at: datetime | None = Field(
        None, description="When acting as the agent needs approving again"
    )


class PacificCliAssumableAgent(BaseModel):
    """``AssumableAgentListing``: an agent the signed-in person may act as."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    agent_id: PacificCliAgentId = Field(..., description="What search --as takes")
    name: str = Field(..., description="Its display name")
    description: str | None = Field(None, description="What it is for")
    acts_as: str | None = Field(None, description="Whose access it runs under")
    is_self_agent: bool = Field(False, description="Whether it is your own self agent")
    tool_classes: list[str] | None = Field(
        None,
        description="The classes of other sources' tools its default allowlist "
        "allows (READ, WRITE, DESTRUCTIVE); null once an admin removed that "
        "allowlist from its policy",
    )
