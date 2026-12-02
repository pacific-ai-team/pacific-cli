"""Acting as an agent over MCP: list the agents you may act as, and run a tool as one.

A call runs as the agent only when it carries ``pacific__acting_as``; without
it, it runs as you. So the CLI adds the argument itself on every call it makes
as an agent, and nothing it sends as an agent can leave it out.

The first call as an agent (and the first after an approval lapses) is refused
with a link: the agent's trust rule says who approves, usually you. The CLI
shows the link, waits on ``wait_for_agent_approval`` until it is decided, and
sends the call again. Approvals are kept per MCP client, so approving the
agent for the CLI does not approve it for Claude Code, or the other way round.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping

from pydantic import JsonValue, TypeAdapter, ValidationError

from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.types import PacificCliBrowserOpener, PacificCliError
from pacific_cli.mcp.client import PacificCliMcpClient
from pacific_cli.mcp.config import (
    PACIFIC_CLI_MCP_ACTING_AS_ARGUMENT,
    PACIFIC_CLI_MCP_APPROVAL_APPROVED,
    PACIFIC_CLI_MCP_APPROVAL_PENDING,
    PACIFIC_CLI_MCP_LIST_AGENTS_QUERY,
    PACIFIC_CLI_MCP_LIST_AGENTS_TOOL,
    PACIFIC_CLI_MCP_NEEDS_APPROVAL,
    PACIFIC_CLI_MCP_WAIT_FOR_APPROVAL_TOOL,
)
from pacific_cli.mcp.types import (
    PacificCliAgentApprovalWait,
    PacificCliAgentId,
    PacificCliAssumableAgent,
    PacificCliMcpToolFailure,
    PacificCliMcpToolResult,
)

_AGENTS = TypeAdapter(list[PacificCliAssumableAgent])


class PacificCliAgentService:
    """Tools on a Pacific MCP endpoint, called as you or as an agent you may act as."""

    def __init__(
        self,
        client: PacificCliMcpClient,
        *,
        settings: PacificCliSettings,
        open_browser: PacificCliBrowserOpener,
        notify: Callable[[str], None],
    ) -> None:
        self._client = client
        self._settings = settings
        self._open_browser = open_browser
        self._notify = notify

    def agents(self) -> list[PacificCliAssumableAgent]:
        """The agents you may act as, your own self agent among them."""
        result = self._client.call_tool(
            PACIFIC_CLI_MCP_LIST_AGENTS_TOOL,
            arguments={},
            user_query=PACIFIC_CLI_MCP_LIST_AGENTS_QUERY,
        )
        self._raise_if_failed(result)
        body = result.body()
        if isinstance(body, dict) and "result" in body:
            # A list answer arrives wrapped, as FastMCP wraps any non-object output.
            body = body["result"]
        try:
            return _AGENTS.validate_python(body)
        except ValidationError as exc:
            raise PacificCliError(
                f"{PACIFIC_CLI_MCP_LIST_AGENTS_TOOL} answered something unexpected: {exc}"
            ) from exc

    def call(
        self,
        tool: str,
        *,
        arguments: Mapping[str, JsonValue],
        as_agent: PacificCliAgentId | None,
        user_query: str,
    ) -> PacificCliMcpToolResult:
        """Run ``tool`` as ``as_agent`` (or as you), approving the agent first if it asks.

        ``user_query`` is the person's request in their own words, recorded with
        the call (and with the approval it may need). A refusal other than a
        pending approval raises, with the server's words.
        """
        sent = dict(arguments)
        if as_agent is not None:
            sent[PACIFIC_CLI_MCP_ACTING_AS_ARGUMENT] = as_agent
        result = self._client.call_tool(tool, arguments=sent, user_query=user_query)
        failure = PacificCliMcpToolFailure.of(result)
        if (
            failure is not None
            and failure.category == PACIFIC_CLI_MCP_NEEDS_APPROVAL
            and failure.links.approval_id is not None
        ):
            self._approve(
                failure,
                approval_id=failure.links.approval_id,
                as_agent=as_agent,
                user_query=user_query,
            )
            result = self._client.call_tool(tool, arguments=sent, user_query=user_query)
        self._raise_if_failed(result)
        return result

    def _approve(
        self,
        failure: PacificCliMcpToolFailure,
        *,
        approval_id: str,
        as_agent: PacificCliAgentId | None,
        user_query: str,
    ) -> None:
        """Show the approval link, then wait until it is decided or the CLI's patience runs out.

        The server's own message is written for a model driving the call (it
        names the wait tool and what to tell the user), so the CLI says what a
        person at a terminal needs instead.
        """
        subject = f"Acting as {as_agent}" if as_agent is not None else failure.tool
        if failure.links.approval_url is not None:
            self._notify(f"{subject} needs your approval.")
            self._open_browser(url=failure.links.approval_url)
        else:
            # An approval someone else gives (an admin's): nothing for this
            # person to open, only a decision to wait for.
            self._notify(f"{subject} is waiting on an administrator's approval.")
        deadline = (
            time.monotonic() + self._settings.agent_approval_timeout.total_seconds()
        )
        while True:
            result = self._client.call_tool(
                PACIFIC_CLI_MCP_WAIT_FOR_APPROVAL_TOOL,
                arguments={"approval_id": approval_id},
                user_query=user_query,
            )
            self._raise_if_failed(result)
            wait = self._wait_status(result)
            if wait.status == PACIFIC_CLI_MCP_APPROVAL_APPROVED:
                self._notify("Approved.")
                return
            if wait.status != PACIFIC_CLI_MCP_APPROVAL_PENDING:
                raise PacificCliError(f"The approval is {wait.status}: {wait.message}")
            if time.monotonic() >= deadline:
                raise PacificCliError(
                    f"Still waiting for approval after {self._settings.agent_approval_timeout}; "
                    "approve it and run the command again"
                )
            self._notify("Still waiting for approval...")

    @staticmethod
    def _wait_status(result: PacificCliMcpToolResult) -> PacificCliAgentApprovalWait:
        """The wait's status block: the first content block, ahead of any call it re-ran."""
        for text in result.texts():
            try:
                return PacificCliAgentApprovalWait.model_validate_json(text)
            except ValidationError:
                continue
        raise PacificCliError(
            f"{PACIFIC_CLI_MCP_WAIT_FOR_APPROVAL_TOOL} answered without a status"
        )

    @staticmethod
    def _raise_if_failed(result: PacificCliMcpToolResult) -> None:
        if not result.is_error:
            return
        failure = PacificCliMcpToolFailure.of(result)
        if failure is None:
            raise PacificCliError(" ".join(result.texts()) or "The tool call failed")
        raise PacificCliError(
            f"{failure.tool} refused ({failure.category}): "
            f"{failure.message or ' '.join(result.texts())}"
        )
