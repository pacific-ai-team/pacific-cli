"""Constants for the Pacific CLI's key commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_KEYS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/keys"

#: Why ``keys create --scope`` is refused before anything is sent, as the
#: server refuses a mint that names scopes.
PACIFIC_CLI_KEY_HAS_NO_SCOPES = (
    "A key carries no scopes: it acts as you, with whatever access your role "
    "gives you. For a key that may do less than you, use an agent identity's key."
)
