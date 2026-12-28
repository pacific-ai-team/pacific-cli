"""The CLI's policy kinds and demo manifests against the paired server's policy schema.

pacific-server publishes the JSON Schema it validates policy objects with, cut
to the kinds it serves (``docs/api/policy.v1alpha1.schema.json``). Here every
demo manifest must pass it, and the CLI's kinds must be exactly its kinds, so
a demo written in a kind the server does not serve (``Audience``,
``Exemption``) or with a selector it rejects fails CI. The schema is read from
the paired server ref (``paired_test.py``); ``{{ADMIN}}`` in a demo is filled
with a user id, as each demo's ``demo.sh`` does before applying it.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from pydantic import JsonValue

from pacific_cli.paired_test import paired_server_path
from pacific_cli.policy.config import PACIFIC_CLI_POLICY_API_VERSION
from pacific_cli.policy.types import PacificCliPolicyObjectKind

SCHEMA = "docs/api/policy.v1alpha1.schema.json"
DEMOS = Path(__file__).resolve().parents[3] / "demos"
MANIFESTS = sorted(
    path
    for folder in ("policies", "agents")
    for path in DEMOS.glob(f"*/{folder}/*.yaml")
)
#: What a demo's ``demo.sh`` puts in for ``{{ADMIN}}``: the admin's user id.
ADMIN_PLACEHOLDER = "{{ADMIN}}"
EXAMPLE_ADMIN_ID = "0190a1b2-0000-7000-8000-000000000001"


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads(paired_server_path(SCHEMA).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _errors(document: JsonValue) -> list[str]:
    return [
        f"{'/'.join(map(str, error.absolute_path)) or '/'}: {error.message}"
        for error in _validator().iter_errors(document)
    ]


def _manifest(path: Path) -> JsonValue:
    text = path.read_text(encoding="utf-8").replace(ADMIN_PLACEHOLDER, EXAMPLE_ADMIN_ID)
    return yaml.safe_load(text)


def test_the_cli_kinds_are_the_kinds_the_server_serves() -> None:
    schema = _validator().schema
    assert schema["properties"]["api_version"]["const"] == (
        PACIFIC_CLI_POLICY_API_VERSION
    )
    served = schema["properties"]["kind"]["enum"]
    assert sorted(served) == sorted(kind.value for kind in PacificCliPolicyObjectKind)


def test_there_are_demo_manifests_to_check() -> None:
    assert len(MANIFESTS) >= 5


@pytest.mark.parametrize(
    "manifest", MANIFESTS, ids=[str(path.relative_to(DEMOS)) for path in MANIFESTS]
)
def test_each_demo_manifest_passes_the_servers_schema(manifest: Path) -> None:
    assert _errors(_manifest(manifest)) == []


@pytest.mark.parametrize("kind", ["Audience", "Exemption", "GrantPolicy"])
def test_a_kind_the_server_does_not_serve_fails(kind: str) -> None:
    document = _manifest(DEMOS / "agent_access/policies/demo-access.yaml")
    assert isinstance(document, dict)

    assert _errors({**document, "kind": kind}) != []


def test_a_selector_the_server_rejects_fails() -> None:
    document = _manifest(DEMOS / "agent_access/agents/agent.yaml")
    assert isinstance(document, dict) and _errors(document) == []
    spec = document["spec"]
    assert isinstance(spec, dict) and isinstance(spec["trust"], dict)
    statements = spec["trust"]["statements"]
    assert isinstance(statements, list) and isinstance(statements[0], dict)
    # An agent is never trusted to assume another agent.
    statements[0]["principals"] = ["prn:agent:someone_else"]

    assert _errors(document) != []
