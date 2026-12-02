"""Constants for the Pacific CLI's admin commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_ADMIN_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/admin"
PACIFIC_CLI_DUMMY_USERS_PATH = f"{PACIFIC_CLI_ADMIN_PATH}/dummy-users"

#: What the admin routes ask of a credential. A full-access browser sign-in
#: holds both; an API key or a scoped sign-in holds them only if it named them.
#: ``admin:write`` includes ``admin:read``. The person behind the credential
#: must also be a current administrator, which the server checks every time.
PACIFIC_CLI_ADMIN_READ_SCOPE = "admin:read"
PACIFIC_CLI_ADMIN_WRITE_SCOPE = "admin:write"

#: ``ToolCallRefusalReason`` when the credential lacks the route's scope.
PACIFIC_CLI_INSUFFICIENT_SCOPE = "insufficient_scope"
#: ``PolicyErrorCode`` when the organization holds as many dummy users as it may.
PACIFIC_CLI_DUMMY_USER_LIMIT = "dummy_user_limit"

#: What a dummy's address starts with when ``--email`` is not given: its name,
#: lower-cased, with each run of other characters made one ``-``.
PACIFIC_CLI_DUMMY_LOCAL_PART_SEPARATOR = "-"
PACIFIC_CLI_DUMMY_LOCAL_PART_DISALLOWED = r"[^a-z0-9._+]+"
#: The longest local part the server takes (``DUMMY_USER_EMAIL_LOCAL_PART_PATTERN``:
#: one leading character and up to 56 more), so a suffix still fits in 64.
PACIFIC_CLI_DUMMY_LOCAL_PART_MAX_CHARS = 57

PACIFIC_CLI_DUMMY_USER_LIMIT_HINT = (
    "Remove one first: `pacific admin dummy-users list`, then "
    "`pacific admin dummy-users remove ID_OR_EMAIL_OR_NAME` (or `--all`)."
)
PACIFIC_CLI_ADMIN_ROUTES_MISSING_HINT = (
    "This server has no dummy-user routes; it predates them."
)
