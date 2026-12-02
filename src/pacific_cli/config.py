"""Constants every part of the CLI shares."""

from __future__ import annotations

from importlib.metadata import version

#: This installation's version, as MCP's ``clientInfo`` reports it.
PACIFIC_CLI_VERSION = version("pacific-cli")

#: Where the customer public API is mounted on a Pacific server.
PACIFIC_CLI_PUBLIC_API_PREFIX = "/public/v1"

#: A read the public API answers for any credential that may read documents, with
#: who the caller is: what ``auth status`` asks and ``auth login`` checks with.
PACIFIC_CLI_PROBE_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/test-read"
