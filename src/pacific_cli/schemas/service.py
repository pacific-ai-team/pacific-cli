"""Entity schemas over ``/public/v1/entity-schemas``: list, read, create, edit and their history.

Reads need ``entities:read`` and writes ``entities:write``. A write starts no
extraction: a create leaves the type inert, and an attribute edit is saved as a
draft until a FindAll runs it (a description edit applies at once). There is
no delete; removing a type belongs to the schema editor.
"""

from __future__ import annotations

from collections.abc import Iterator
from http import HTTPMethod
from pathlib import Path
from uuid import UUID

import yaml
from pydantic import BaseModel, JsonValue, ValidationError

from pacific_cli.auth.client import PacificCliApiClient, PacificCliQueryParams
from pacific_cli.auth.types import PacificCliApiError, PacificCliError, PacificCliReply
from pacific_cli.refusals import PacificCliRefusalService
from pacific_cli.schemas.config import (
    PACIFIC_CLI_SCHEMA_HISTORY_SEGMENT,
    PACIFIC_CLI_SCHEMA_YAML_SUFFIXES,
    PACIFIC_CLI_SCHEMAS_PATH,
)
from pacific_cli.schemas.types import (
    PacificCliAttributeWrite,
    PacificCliEntitySchema,
    PacificCliEntitySchemaEdit,
    PacificCliEntitySchemaReceipt,
    PacificCliEntitySchemasPage,
    PacificCliEntitySchemaWrite,
    PacificCliSchemaApplied,
    PacificCliSchemaEdit,
    PacificCliSchemaEditsPage,
    PacificCliSchemaRefusalResponse,
)


class PacificCliEntitySchemaService:
    """The entity-schema routes, and ``apply``: create a type from a file, or edit the one it names."""

    def __init__(self, client: PacificCliApiClient) -> None:
        self._client = client

    def schemas(self) -> Iterator[PacificCliReply[PacificCliEntitySchema]]:
        """Every schema the organization has, oldest first, each with its body as served."""
        cursor: str | None = None
        while True:
            page = self._call(
                PacificCliEntitySchemasPage,
                method=HTTPMethod.GET,
                path=PACIFIC_CLI_SCHEMAS_PATH,
                params=None if cursor is None else {"cursor": cursor},
            )
            yield from PacificCliReply.page_items(page.raw, page.parsed.data)
            if not page.parsed.has_more:
                return
            cursor = page.parsed.next_cursor

    def schema(
        self, schema_id: UUID, *, draft: bool
    ) -> PacificCliReply[PacificCliEntitySchema]:
        """One schema: the definition in use, or with ``draft`` its unrun edit when one waits."""
        return self._call(
            PacificCliEntitySchema,
            method=HTTPMethod.GET,
            path=f"{PACIFIC_CLI_SCHEMAS_PATH}/{schema_id}",
            params={"draft": draft},
        )

    def history(
        self, schema_id: UUID
    ) -> Iterator[PacificCliReply[PacificCliSchemaEdit]]:
        """Every saved edit to one schema, newest first."""
        path = f"{PACIFIC_CLI_SCHEMAS_PATH}/{schema_id}/{PACIFIC_CLI_SCHEMA_HISTORY_SEGMENT}"
        cursor: str | None = None
        while True:
            page = self._call(
                PacificCliSchemaEditsPage,
                method=HTTPMethod.GET,
                path=path,
                params=None if cursor is None else {"cursor": cursor},
            )
            yield from PacificCliReply.page_items(page.raw, page.parsed.data)
            if not page.parsed.has_more:
                return
            cursor = page.parsed.next_cursor

    def schema_id(self, reference: str) -> UUID:
        """A schema's id, from its id or its entity type's exact name (any case)."""
        try:
            return UUID(reference)
        except ValueError:
            pass
        found = self._by_entity_type(reference)
        if found is None:
            raise PacificCliError(
                f"No entity schema is named {reference!r}; `pacific schemas list` "
                "shows them"
            )
        return found.id

    @staticmethod
    def read_document(path: Path) -> PacificCliEntitySchemaWrite:
        """A schema file (JSON, or YAML by its suffix): an entity type, its description and attributes."""
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise PacificCliError(f"Could not read {path}: {exc}") from exc
        try:
            if path.suffix.lower() in PACIFIC_CLI_SCHEMA_YAML_SUFFIXES:
                return PacificCliEntitySchemaWrite.model_validate(yaml.safe_load(text))
            return PacificCliEntitySchemaWrite.model_validate_json(text)
        except (ValidationError, yaml.YAMLError) as exc:
            raise PacificCliError(f"{path} is not an entity schema: {exc}") from exc

    def apply(self, document: PacificCliEntitySchemaWrite) -> PacificCliSchemaApplied:
        """Create the type, or save the file as an edit to the type of that name.

        The edit replaces the whole attribute set, and the server keeps an
        existing attribute only when it is sent with its id. A file names
        attributes by label, so each attribute without an id takes the id of
        the current one with the same label (any case); one with no match is
        added, and a current attribute the file leaves out is removed.
        """
        existing = self._by_entity_type(document.entity_type)
        if existing is None:
            receipt = self._call(
                PacificCliEntitySchemaReceipt,
                method=HTTPMethod.POST,
                path=PACIFIC_CLI_SCHEMAS_PATH,
                json_body=document.model_dump(mode="json", exclude_none=True),
            )
            return PacificCliSchemaApplied(
                schema_id=receipt.parsed.id,
                entity_type=document.entity_type,
                created=True,
                added=[attribute.display_name for attribute in document.attributes],
                draft=False,
                raw=receipt.raw,
            )
        # An edit lands on top of the newest one, which may be a draft.
        current = self.schema(existing.id, draft=True).parsed
        ids = {
            attribute.display_name.casefold(): attribute.id
            for attribute in current.attributes
        }
        attributes = [
            attribute
            if attribute.id is not None or attribute.display_name.casefold() not in ids
            else attribute.model_copy(
                update={"id": ids[attribute.display_name.casefold()]}
            )
            for attribute in document.attributes
        ]
        kept = {attribute.id for attribute in attributes if attribute.id is not None}
        saved = self._call(
            PacificCliEntitySchema,
            method=HTTPMethod.PATCH,
            path=f"{PACIFIC_CLI_SCHEMAS_PATH}/{existing.id}",
            json_body=PacificCliEntitySchemaEdit(
                description=document.description, attributes=attributes
            ).model_dump(mode="json", exclude_none=True),
        )
        return PacificCliSchemaApplied(
            schema_id=existing.id,
            entity_type=current.entity_type,
            created=False,
            added=self._new_labels(attributes),
            removed=[
                attribute.display_name
                for attribute in current.attributes
                if attribute.id not in kept
            ],
            draft=saved.parsed.draft,
            raw=saved.raw,
        )

    @staticmethod
    def _new_labels(attributes: list[PacificCliAttributeWrite]) -> list[str]:
        return [
            attribute.display_name for attribute in attributes if attribute.id is None
        ]

    def _by_entity_type(self, entity_type: str) -> PacificCliEntitySchema | None:
        wanted = entity_type.casefold()
        return next(
            (
                reply.parsed
                for reply in self.schemas()
                if reply.parsed.entity_type.casefold() == wanted
            ),
            None,
        )

    def _call[ModelT: BaseModel](
        self,
        model: type[ModelT],
        *,
        method: HTTPMethod,
        path: str,
        params: PacificCliQueryParams | None = None,
        json_body: JsonValue | None = None,
    ) -> PacificCliReply[ModelT]:
        try:
            return self._client.replied(
                model, method=method, path=path, params=params, json_body=json_body
            )
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc

    @staticmethod
    def _refusal(exc: PacificCliApiError) -> PacificCliApiError:
        """An edit's refusal in the schema routes' terms: the reason, and the monitors in the way."""
        try:
            refusal = PacificCliSchemaRefusalResponse.model_validate_json(
                exc.body
            ).detail
        except ValidationError:
            return PacificCliRefusalService.rendered(exc)
        if refusal.attribute_id is None:
            return PacificCliRefusalService.rendered(exc)
        head = f"{exc.status_code} {refusal.reason}"
        lines = [f"{head}: {refusal.message}" if refusal.message else head]
        if refusal.monitor_ids:
            watching = ", ".join(str(monitor_id) for monitor_id in refusal.monitor_ids)
            lines.append(
                f"  Watched by monitor {watching}. Delete it first "
                "(`pacific monitors delete ID`), or keep the attribute in the file."
            )
        return PacificCliApiError(
            "\n".join(lines), status_code=exc.status_code, body=exc.body
        )
