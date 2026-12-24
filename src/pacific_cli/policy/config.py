"""Constants for the Pacific CLI's policy commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_POLICY_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/policy"
PACIFIC_CLI_POLICY_PRINCIPALS_PATH = f"{PACIFIC_CLI_POLICY_PATH}/principals"
PACIFIC_CLI_POLICY_ME_PATH = f"{PACIFIC_CLI_POLICY_PRINCIPALS_PATH}/me"
PACIFIC_CLI_POLICY_SIMULATE_PATH = f"{PACIFIC_CLI_POLICY_PATH}/simulate"
#: Where a deny policy, or any policy on the whole organization, attaches.
PACIFIC_CLI_POLICY_BACKSTOPS_PATH = f"{PACIFIC_CLI_POLICY_PATH}/backstops"
#: The backstop route's target for the whole organization.
PACIFIC_CLI_POLICY_ORGANIZATION = "organization"
PACIFIC_CLI_POLICY_ATTACHMENTS_SEGMENT = "policies"
PACIFIC_CLI_POLICY_EFFECTIVE_ACCESS_SEGMENT = "effective-access"
PACIFIC_CLI_POLICY_CALLS_PATH = f"{PACIFIC_CLI_POLICY_PATH}/calls"

#: The largest page the policy list routes serve (``POLICY_PAGE_ITEMS_CEILING``).
PACIFIC_CLI_POLICY_PAGE_SIZE = 200

#: The ``error`` of a write sent with a stale ``metadata.version``.
PACIFIC_CLI_POLICY_VERSION_CONFLICT = "version_conflict"
#: The error code of a name no object of the asked kind has.
PACIFIC_CLI_POLICY_NOT_FOUND = "not_found"
#: The error code of a policy sent to a route its kind does not attach through.
PACIFIC_CLI_POLICY_WRONG_TARGET_KIND = "wrong_target_kind"
#: Added to a principal-route refusal of a deny policy.
PACIFIC_CLI_POLICY_DENY_ATTACH_HINT = (
    "a deny policy attaches with --kind deny-policies."
)
#: Added to a not_found from attaching on the backstop route, which looks the policy up by kind.
PACIFIC_CLI_POLICY_ATTACH_KIND_HINT = (
    "if the policy is saved as another kind, pass --kind (grant-policies, "
    "deny-policies or permission-policies)."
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
    "pass --kind to look under another kind (a policy saved before grant and "
    "deny policies is --kind permission-policies)."
)
PACIFIC_CLI_POLICY_API_OFF_HINT = (
    "If every policy command answers 404, the Policy API is off for your "
    "organization: an administrator turns on access_policy_api_enabled."
)
