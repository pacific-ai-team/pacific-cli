"""Write the part of Pacific's public API spec this CLI calls.

The contract tests hold the CLI's models to the server's published OpenAPI
document. This repository keeps only the routes the CLI calls and the schemas
they reach, so refresh it from the server's full document when the API changes:

    python scripts/trim_openapi.py path/to/public_api_openapi.json [more.json ...]

The paired CI job writes the trim of the paired server ref's document with
``--output`` and fails when it differs from the checked-in copy.

Each route comes from the first document that has it, so routes still on
different server branches can be combined; a schema they share must agree.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "openapi" / "public_api_openapi.json"
REF_PREFIX = "#/components/schemas/"
#: Prose the contract tests never read; dropped so only the shapes are kept.
PROSE_KEYS = frozenset({"description", "summary"})
#: Every route the CLI calls.
PATHS = (
    "/public/v1/admin/agent-secrets/{name}",
    "/public/v1/admin/dummy-users",
    "/public/v1/admin/dummy-users/{user_id}",
    "/public/v1/connections/capabilities",
    "/public/v1/connections/policy",
    "/public/v1/connections/policy/requests",
    "/public/v1/connections/requests",
    "/public/v1/connections/requests/{request_id}/cancel",
    "/public/v1/documents",
    "/public/v1/entity-schemas",
    "/public/v1/entity-schemas/{schema_id}",
    "/public/v1/entity-schemas/{schema_id}/history",
    "/public/v1/ingest",
    "/public/v1/ingest/bulk",
    "/public/v1/jobs/{job_id}",
    "/public/v1/keys",
    "/public/v1/keys/{key_id}",
    "/public/v1/monitors",
    "/public/v1/monitors/preview",
    "/public/v1/monitors/{monitor_id}",
    "/public/v1/monitors/{monitor_id}/events",
    "/public/v1/monitors/{monitor_id}/subscribers",
    "/public/v1/policy/backstops/{target}/policies/{policy_name}",
    "/public/v1/policy/calls",
    "/public/v1/policy/changes",
    "/public/v1/policy/principals/me",
    "/public/v1/policy/principals/{principal_kind}",
    "/public/v1/policy/principals/{principal_kind}/{principal_id}/effective-access",
    "/public/v1/policy/principals/{principal_kind}/{principal_id}/policies",
    "/public/v1/policy/principals/{principal_kind}/{principal_id}/policies/{policy_name}",
    "/public/v1/policy/simulate",
    "/public/v1/policy/{kind}",
    "/public/v1/policy/{kind}/{name}",
    "/public/v1/policy/{kind}/{name}/versions",
    "/public/v1/search/content",
    "/public/v1/test-read",
)


def _refs(node: object) -> set[str]:
    """The schema names ``node`` refers to, at any depth."""
    if isinstance(node, dict):
        found = {
            ref.removeprefix(REF_PREFIX)
            for key, ref in node.items()
            if key == "$ref" and isinstance(ref, str) and ref.startswith(REF_PREFIX)
        }
        for value in node.values():
            found |= _refs(value)
        return found
    if isinstance(node, list):
        found: set[str] = set()
        for value in node:
            found |= _refs(value)
        return found
    return set()


def _shape(node: object, *, naming_fields: bool = False) -> object:
    """``node`` without its prose.

    Under ``properties`` the keys are field names, and a field may be called
    ``description``; only prose (a string under a prose key) is dropped.
    """
    if isinstance(node, dict):
        return {
            key: _shape(value, naming_fields=key == "properties")
            for key, value in node.items()
            if naming_fields or key not in PROSE_KEYS or not isinstance(value, str)
        }
    if isinstance(node, list):
        return [_shape(value) for value in node]
    return node


def _reached(spec: dict, paths: dict) -> dict[str, object]:
    """Each schema ``paths`` reaches in ``spec``, by name."""
    schemas = spec.get("components", {}).get("schemas", {})
    wanted: set[str] = set()
    pending = _refs(paths)
    while pending:
        name = pending.pop()
        if name in wanted:
            continue
        wanted.add(name)
        pending |= _refs(schemas[name]) - wanted
    return {name: schemas[name] for name in wanted}


def trim(*specs: dict) -> dict:
    """The CLI's routes, each from the first of ``specs`` that has it."""
    paths: dict = {}
    schemas: dict[str, object] = {}
    for path in PATHS:
        spec = next((spec for spec in specs if path in spec["paths"]), None)
        if spec is None:
            raise SystemExit(f"No server document has {path}")
        paths[path] = spec["paths"][path]
        for name, schema in _reached(spec, {path: paths[path]}).items():
            if _shape(schemas.setdefault(name, schema)) != _shape(schema):
                raise SystemExit(f"The documents disagree on schema {name}")
    spec = specs[0]
    return {
        "openapi": spec["openapi"],
        "info": {"title": spec["info"]["title"], "version": spec["info"]["version"]},
        "paths": _shape(paths),
        "components": {
            "schemas": {name: _shape(schemas[name]) for name in sorted(schemas)}
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("specs", nargs="+", type=Path, help="Server documents")
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT,
        help="Where to write (default: the checked-in copy); CI writes elsewhere and compares",
    )
    args = parser.parse_args()
    output: Path = args.output
    specs = [json.loads(path.read_text(encoding="utf-8")) for path in args.specs]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(trim(*specs), indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {output}")


if __name__ == "__main__":
    main()
