"""Constants for the Pacific CLI's search command."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_SEARCH_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/search/content"
#: Result chunks asked for when --top is not given.
PACIFIC_CLI_SEARCH_DEFAULT_TOP = 10
#: Characters of each chunk shown in the table; --json carries all of it.
PACIFIC_CLI_SEARCH_SNIPPET_CHARS = 120
