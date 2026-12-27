"""Constants for the Pacific CLI's policy commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_POLICY_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/policy"
PACIFIC_CLI_POLICY_PRINCIPALS_PATH = f"{PACIFIC_CLI_POLICY_PATH}/principals"
PACIFIC_CLI_POLICY_ME_PATH = f"{PACIFIC_CLI_POLICY_PRINCIPALS_PATH}/me"
PACIFIC_CLI_POLICY_SIMULATE_PATH = f"{PACIFIC_CLI_POLICY_PATH}/simulate"
#: Where a backstop policy attaches: the whole organization (or one connector).
PACIFIC_CLI_POLICY_BACKSTOPS_PATH = f"{PACIFIC_CLI_POLICY_PATH}/backstops"
#: The backstop route's target for the whole organization.
PACIFIC_CLI_POLICY_ORGANIZATION = "organization"
PACIFIC_CLI_POLICY_ATTACHMENTS_SEGMENT = "policies"
PACIFIC_CLI_POLICY_EFFECTIVE_ACCESS_SEGMENT = "effective-access"
PACIFIC_CLI_POLICY_CALLS_PATH = f"{PACIFIC_CLI_POLICY_PATH}/calls"
PACIFIC_CLI_POLICY_CHANGES_PATH = f"{PACIFIC_CLI_POLICY_PATH}/changes"
PACIFIC_CLI_POLICY_VERSIONS_SEGMENT = "versions"

#: The largest page the policy list routes serve (``POLICY_PAGE_ITEMS_CEILING``).
PACIFIC_CLI_POLICY_PAGE_SIZE = 200
#: The page ``policy changes`` asks for, as the server's own default.
PACIFIC_CLI_POLICY_CHANGES_PAGE_SIZE = 50

#: The ``error`` of a write sent with a stale ``metadata.version``.
PACIFIC_CLI_POLICY_VERSION_CONFLICT = "version_conflict"
#: The error code of a name no object of the asked kind has.
PACIFIC_CLI_POLICY_NOT_FOUND = "not_found"
#: The error code of a policy sent to a route its kind does not attach through.
PACIFIC_CLI_POLICY_WRONG_TARGET_KIND = "wrong_target_kind"
#: Added to a principal-route refusal of a backstop (``spec.role: backstop``).
PACIFIC_CLI_POLICY_BACKSTOP_ATTACH_HINT = (
    "a backstop policy (spec.role: backstop) attaches to the whole "
    "organization: `pacific policy attach NAME organization`."
)
#: Added to a backstop-route refusal of a grant (``spec.role: grant``).
PACIFIC_CLI_POLICY_GRANT_ATTACH_HINT = (
    "a grant policy (spec.role: grant) attaches to a principal: "
    "`pacific policy attach NAME user|group|agent|service|principal_set ID`."
)

#: The server policy API this CLI is built and tested against. The routes,
#: kinds and shapes it calls are ``openapi/public_api_openapi.json``, trimmed
#: from that server's published document by ``scripts/trim_openapi.py``;
#: ``contract_test.py`` holds the CLI's kinds to it member for member. Refresh
#: both together when the server's policy kinds change.
PACIFIC_CLI_POLICY_SERVER_API = "permissions-as-policy release 2"
#: The ``api_version`` every policy document of that server is written in.
PACIFIC_CLI_POLICY_API_VERSION = "policy.pacific.app/v1alpha1"
#: The policy API's error code for a document in another ``api_version``.
PACIFIC_CLI_POLICY_UNKNOWN_API_VERSION = "unknown_api_version"
#: Why a kind or a route the pinned server API lacks is refused.
PACIFIC_CLI_POLICY_UNSUPPORTED_KIND = (
    "This CLI is built for the server policy API {server_api} "
    "({api_version}), whose kinds are {kinds}. Write the document as one of "
    "those, or use a CLI built for the server you are calling."
)

#: A policy file read as YAML; any other suffix is read as JSON.
PACIFIC_CLI_POLICY_YAML_SUFFIXES = frozenset({".yaml", ".yml"})

#: What the server answers when an organization has not opted into the Policy
#: API: the router answers a plain 404 rather than say the feature exists.
#: The issue code the server answers when an Agent document would create an
#: agent without the MCP terms being accepted.
PACIFIC_CLI_POLICY_MCP_TOS_NOT_ACCEPTED = "mcp_tos_not_accepted"
PACIFIC_CLI_POLICY_MCP_TOS_HINT = (
    "Creating an agent accepts the Pacific MCP terms of service for you and on "
    "the agent's behalf. Read them, then pass --accept-mcp-terms."
)
PACIFIC_CLI_POLICY_OTHER_KIND_HINT = (
    "pass --kind to look under another kind (agents, principal-sets, ...)."
)
PACIFIC_CLI_POLICY_API_OFF_HINT = (
    "If every policy command answers 404, the Policy API is off for your "
    "organization: an administrator turns on access_policy_api_enabled."
)
