"""Constants for the Pacific CLI's monitor commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_MONITORS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/monitors"
PACIFIC_CLI_MONITOR_PREVIEW_PATH = f"{PACIFIC_CLI_MONITORS_PATH}/preview"
PACIFIC_CLI_MONITOR_EVENTS_SEGMENT = "events"
PACIFIC_CLI_MONITOR_SUBSCRIBERS_SEGMENT = "subscribers"

#: The longest name the server takes (``CreateMonitorRequest.name``). A preview
#: stores nothing, so it is sent the condition itself, cut to fit.
PACIFIC_CLI_MONITOR_NAME_MAX_CHARS = 64
