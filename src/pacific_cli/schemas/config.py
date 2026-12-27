"""Constants for the Pacific CLI's entity-schema commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_SCHEMAS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/entity-schemas"
PACIFIC_CLI_SCHEMA_HISTORY_SEGMENT = "history"

#: A schema file read as YAML; any other suffix is read as JSON.
PACIFIC_CLI_SCHEMA_YAML_SUFFIXES = frozenset({".yaml", ".yml"})
