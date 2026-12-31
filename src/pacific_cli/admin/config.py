"""Constants for the Pacific CLI's admin commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_ADMIN_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/admin"
PACIFIC_CLI_DUMMY_USERS_PATH = f"{PACIFIC_CLI_ADMIN_PATH}/dummy-users"
PACIFIC_CLI_AGENT_SECRETS_PATH = f"{PACIFIC_CLI_ADMIN_PATH}/agent-secrets"

#: What the admin routes ask of a credential. A full-access browser sign-in and
#: your own API key hold both; a scoped sign-in holds them only if it named them.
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

#: A stored secret's name, as the server takes one (``SECRET_NAME_PATTERN``):
#: what a policy spells after ``prn:secret:``. Checked here too because the
#: name is part of the address the request goes to.
PACIFIC_CLI_AGENT_SECRET_NAME_PATTERN = r"[a-z0-9][a-z0-9_.-]*"
PACIFIC_CLI_AGENT_SECRET_NAME_RULE = (
    "lower-case letters, digits, '.', '_' and '-', starting with a letter or digit"
)
#: ``PolicyErrorCode`` when what was sent is not a secret the server can store.
PACIFIC_CLI_VALIDATION_FAILED = "validation_failed"
#: ``PolicyErrorCode`` when the deployment cannot store a secret, or did not.
PACIFIC_CLI_SECRET_STORE_UNAVAILABLE = "secret_store_unavailable"
PACIFIC_CLI_AGENT_SECRET_FIELDS_HINT = (
    "Those are fields of the request: form.FORM.FIELD is that form's --FIELD "
    "option (prefix is --credential-prefix), destinations is --destination, "
    "scopes is --scope, repositories is --repository, permissions is "
    "--permission, and value is the secret itself."
)
PACIFIC_CLI_AGENT_SECRET_STORE_HINT = (
    "Nothing was stored or removed. If it keeps happening, whoever runs this "
    "Pacific deployment has to set it up to store secrets."
)
#: A refusal holding this many characters of a secret in a row is one that
#: repeats it: long enough that a sentence of the server's own never does, and
#: short enough to catch a value that was cut off part way.
PACIFIC_CLI_AGENT_SECRET_ECHO_RUN = 12
PACIFIC_CLI_AGENT_SECRET_ROUTES_MISSING_HINT = (
    "This server has no agent-secret routes; it predates them."
)
#: Sent with a write that is to make a secret and not replace one: the server
#: carries it out only if nothing is stored under the name (RFC 9110,
#: If-None-Match), and answers 409 ``already_exists`` otherwise. A server that
#: predates the rule replaces all the same, and its answer says that it did.
PACIFIC_CLI_AGENT_SECRET_NEW_ONLY_HEADER = "If-None-Match"
PACIFIC_CLI_AGENT_SECRET_NEW_ONLY_VALUE = "*"
#: Shown when a secret was replaced and nobody asked for that: the server is
#: one that cannot yet refuse a name that is taken.
PACIFIC_CLI_AGENT_SECRET_REPLACED_UNASKED = (
    "WARNING: prn:secret:{name} was already stored, and it has been replaced.\n"
    "This server does not yet refuse a name that is taken, so the secret that "
    "was there is gone: its value, form and addresses.\n"
    "If replacing it was not meant, store the old one again. When it is meant, "
    "say so with --replace."
)
