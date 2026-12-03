"""Constants for the Pacific CLI's MCP client.

The tool names, argument name, failure category and approval states are the
server's wire values (``mcp_server/tools/enums.py``, ``pacific/schema/v1/config.py``,
``pacific/schema/v1/access_explanation.py``, ``pacific/schema/v1/approvals.py`` in
pacific-server). They are not in the public API's OpenAPI document, so the
contract tests cannot hold them; ``client_test.py``'s fake server speaks them.
"""

from __future__ import annotations

#: The MCP revision the client asks for; the server answers with the one it speaks.
PACIFIC_CLI_MCP_PROTOCOL_VERSION = "2025-11-25"
#: Revisions whose streamable HTTP transport this client speaks.
PACIFIC_CLI_MCP_PROTOCOL_VERSIONS = frozenset({"2025-06-18", "2025-11-25"})
PACIFIC_CLI_MCP_CLIENT_NAME = "pacific-cli"
PACIFIC_CLI_MCP_JSONRPC_VERSION = "2.0"
PACIFIC_CLI_MCP_ACCEPT = "application/json, text/event-stream"
PACIFIC_CLI_MCP_EVENT_STREAM = "text/event-stream"
PACIFIC_CLI_MCP_SESSION_HEADER = "Mcp-Session-Id"
PACIFIC_CLI_MCP_PROTOCOL_HEADER = "MCP-Protocol-Version"

#: The argument that runs one call as an agent instead of as the signed-in person.
PACIFIC_CLI_MCP_ACTING_AS_ARGUMENT = "pacific__acting_as"
#: The person's request, in their own words, for the workspace's audit log.
#: Every tool advertises it as required; Pacific's API tools (search_content
#: among them) refuse a call without it.
PACIFIC_CLI_MCP_USER_QUERY_ARGUMENT = "pacific__original_user_query"
#: Searches the organization's documents: the public API's /search/content as a tool.
PACIFIC_CLI_MCP_SEARCH_TOOL = "search_content"
#: The agents the signed-in person may act as.
PACIFIC_CLI_MCP_LIST_AGENTS_TOOL = "list_agent_identities"
#: The request ``pacific agents list`` stands for, in the audit log.
PACIFIC_CLI_MCP_LIST_AGENTS_QUERY = "List the agents I can act as"
#: Waits (about 45 seconds a call) for an approval a refused call asked for.
PACIFIC_CLI_MCP_WAIT_FOR_APPROVAL_TOOL = "wait_for_agent_approval"

#: ``ToolFailureCategory`` of a call that waits on someone's approval.
PACIFIC_CLI_MCP_NEEDS_APPROVAL = "needs_approval"
#: ``ApprovalRequestState`` values the wait answers with.
PACIFIC_CLI_MCP_APPROVAL_PENDING = "pending"
PACIFIC_CLI_MCP_APPROVAL_APPROVED = "approved"
