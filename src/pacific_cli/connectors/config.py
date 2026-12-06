"""Constants for the Pacific CLI's connector commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_CONNECTIONS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/connections"
PACIFIC_CLI_CONNECTION_CAPABILITIES_PATH = (
    f"{PACIFIC_CLI_CONNECTIONS_PATH}/capabilities"
)
PACIFIC_CLI_CONNECTION_REQUESTS_PATH = f"{PACIFIC_CLI_CONNECTIONS_PATH}/requests"
PACIFIC_CLI_CONNECTION_CANCEL_SEGMENT = "cancel"
PACIFIC_CLI_CONNECTION_POLICY_PATH = f"{PACIFIC_CLI_CONNECTIONS_PATH}/policy"
PACIFIC_CLI_CONNECTION_POLICY_REQUESTS_PATH = (
    f"{PACIFIC_CLI_CONNECTION_POLICY_PATH}/requests"
)

#: The most each listing route serves in one page; the CLI asks for that much.
PACIFIC_CLI_CONNECTORS_PAGE_SIZE = 100
PACIFIC_CLI_CONNECTION_REQUESTS_PAGE_SIZE = 100

#: What the connection routes ask of a credential: listing connectors and
#: requests needs ``tools:read``; connecting, cancelling, asking an admin and
#: changing a connector's policy need ``tools:write``, which includes the read.
PACIFIC_CLI_TOOLS_READ_SCOPE = "tools:read"
PACIFIC_CLI_TOOLS_WRITE_SCOPE = "tools:write"

#: ``ConnectionPermission`` values the CLI names when it shows a connector.
PACIFIC_CLI_CONNECTION_ALLOWED = "allowed"
PACIFIC_CLI_CONNECTION_CALLER_CAN_ALLOW = "caller_can_allow"
PACIFIC_CLI_CONNECTION_DENIED = "denied"

#: The reason lengths the server takes: ``ConnectorConnectionRequestCreate.reason``
#: and ``ConnectionPolicyRequestCreate.reason`` both stop at 500; asking an admin
#: needs at least three characters, connecting at least one.
PACIFIC_CLI_CONNECTION_REASON_MAX_CHARS = 500
PACIFIC_CLI_CONNECTION_REASON_MIN_CHARS = 1
PACIFIC_CLI_POLICY_REQUEST_REASON_MIN_CHARS = 3
