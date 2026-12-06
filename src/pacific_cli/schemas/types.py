"""What the entity-schema routes take and answer; each wire model is held to the server's schema of the same name by ``contract_test.py``.

``value_type`` and ``cardinality`` stay strings: the server is the validator,
and a type it adds is still one a file may name and a read may show.
"""

from __future__ import annotations

from datetime import datetime
from typing import NewType
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

#: An entity type's name, such as ``Company``; fixed when the schema is created.
PacificCliEntityType = NewType("PacificCliEntityType", str)


class PacificCliAttributeWrite(BaseModel):
    """``AttributeSchema``: one attribute as a schema file or an edit sends it.

    Unknown keys are refused here, before the server sees them, so a typo in a
    file names itself.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    display_name: str = Field(..., description="Its label, such as Net Leverage")
    description: str = Field(..., description="What to extract for it")
    id: UUID | None = Field(
        None, description="An existing attribute's id; omitted for a new one"
    )
    value_type: str | None = Field(None, description="Such as number or currency")
    cardinality: str | None = Field(None, description="one or many")
    section: str | None = Field(None, description="The heading it is shown under")
    source: str | None = Field(None, description="Where its values come from")
    enum_values: list[str] | None = Field(
        None, description="The values it may take, when it is a closed list"
    )
    reference_target_schema_id: UUID | None = Field(
        None, description="entity_reference: the schema it points at"
    )
    inverse_name: str | None = Field(
        None, description="entity_reference: its name seen from the target"
    )


class PacificCliEntitySchemaWrite(BaseModel):
    """``PublicEntitySchemaWrite``: a schema file, and the body that creates one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_type: PacificCliEntityType = Field(..., description="The type's name")
    description: str = Field(..., description="What the type is")
    attributes: list[PacificCliAttributeWrite] = Field(
        default_factory=list, description="What to extract for it"
    )


class PacificCliEntitySchemaEdit(BaseModel):
    """``PublicUpdateEntitySchemaRequest``: ``attributes`` replaces the whole set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    description: str | None = Field(None, description="The new description")
    attributes: list[PacificCliAttributeWrite] | None = Field(
        None, description="Every attribute to keep, each existing one with its id"
    )


class PacificCliEntitySchemaReceipt(BaseModel):
    """``EntitySchemaReceipt``: what a create answers."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: UUID = Field(..., description="The new schema's id")
    created_at: datetime = Field(..., description="When it was created")


class PacificCliAttribute(BaseModel):
    """``AttributeSchemaRead``: an attribute as a read shows it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: UUID = Field(..., description="Its id, which an edit keeps it by")
    display_name: str = Field(..., description="Its label")
    description: str = Field(..., description="What to extract for it")
    value_type: str = Field(..., description="Such as number or currency")
    cardinality: str | None = Field(None, description="one or many")


class PacificCliEntitySchema(BaseModel):
    """``PublicEntitySchema``: the definition in use, or its unrun draft."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: UUID = Field(..., description="Its id")
    entity_type: PacificCliEntityType = Field(..., description="The type's name")
    description: str = Field(..., description="What the type is")
    attributes: list[PacificCliAttribute] = Field(
        default_factory=list, description="What is extracted for it"
    )
    created_at: datetime = Field(..., description="When it was created")
    draft: bool = Field(
        ..., description="True when this is an edit waiting for a FindAll run"
    )
    revision: str = Field(..., description="Changes whenever the definition does")


class PacificCliEntitySchemasPage(BaseModel):
    """``PublicEntitySchemasPage``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliEntitySchema] = Field(
        default_factory=list, description="The schemas on this page"
    )
    has_more: bool = Field(..., description="Whether another page follows")
    next_cursor: str = Field(..., description="Where the next page starts")


class PacificCliSchemaEditChange(BaseModel):
    """``SchemaEditChange``: the attributes one edit touched, by label."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    attributes_added: list[str] = Field(default_factory=list, description="Added")
    attributes_removed: list[str] = Field(default_factory=list, description="Removed")
    attributes_changed: list[str] = Field(default_factory=list, description="Changed")


class PacificCliSchemaEdit(BaseModel):
    """``SchemaEditHistoryEntry``: one saved edit, newest first."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    edited_at: datetime = Field(..., description="When it was saved")
    edited_by_name: str | None = Field(None, description="Who saved it")
    is_create: bool = Field(..., description="True for the create itself")
    change: PacificCliSchemaEditChange | None = Field(
        None, description="What it changed"
    )


class PacificCliSchemaEditsPage(BaseModel):
    """``SchemaEditHistoryPage``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliSchemaEdit] = Field(
        default_factory=list, description="The edits on this page"
    )
    has_more: bool = Field(..., description="Whether another page follows")
    next_cursor: str = Field(..., description="Where the next page starts")


class PacificCliSchemaRefusal(BaseModel):
    """``AttributeInUseDetail`` / ``AttributeIdentityDetail``: why an edit was refused."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    reason: str = Field(..., description="The refusal's code")
    message: str | None = Field(None, description="A sentence safe to show")
    attribute_id: UUID | None = Field(None, description="The attribute it is over")
    monitor_ids: list[UUID] = Field(
        default_factory=list,
        description="attribute_in_use: the monitors watching the attribute",
    )


class PacificCliSchemaRefusalResponse(BaseModel):
    """``AttributeInUseResponse``: FastAPI's ``detail`` envelope."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliSchemaRefusal = Field(..., description="The refusal")


class PacificCliSchemaApplied(BaseModel):
    """What ``apply`` did: created the type, or saved an edit to it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_id: UUID = Field(..., description="The schema written")
    entity_type: PacificCliEntityType = Field(..., description="Its name")
    created: bool = Field(..., description="False when an existing type was edited")
    added: list[str] = Field(default_factory=list, description="Attributes added")
    removed: list[str] = Field(default_factory=list, description="Attributes removed")
    draft: bool = Field(
        ..., description="True when the edit waits for a FindAll run to apply"
    )
    raw: JsonValue = Field(..., description="The write's answer, as the server sent it")
