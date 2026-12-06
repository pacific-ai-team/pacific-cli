"""Constants for the Pacific CLI's entity-schema commands."""

from __future__ import annotations

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

PACIFIC_CLI_SCHEMAS_PATH = f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/entity-schemas"
PACIFIC_CLI_SCHEMA_HISTORY_SEGMENT = "history"

#: What the schema routes ask of a credential. ``entities:write`` includes
#: ``entities:read``; a full-access browser sign-in holds both.
PACIFIC_CLI_ENTITIES_READ_SCOPE = "entities:read"
PACIFIC_CLI_ENTITIES_WRITE_SCOPE = "entities:write"

#: A schema file read as YAML; any other suffix is read as JSON.
PACIFIC_CLI_SCHEMA_YAML_SUFFIXES = frozenset({".yaml", ".yml"})
