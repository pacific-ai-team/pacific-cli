"""Constants for the Pacific CLI's key commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_KEYS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/keys"

#: The scope a sign-in names to manage keys. Full access does not imply it, so
#: a one-off sign-in asks for it and nothing else (the member's full access).
PACIFIC_CLI_KEY_MANAGEMENT_SCOPE = "keys:manage"
