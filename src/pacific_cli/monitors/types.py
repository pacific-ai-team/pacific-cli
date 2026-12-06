"""What the monitor routes take and answer; each wire model is held to the server's schema of the same name by ``contract_test.py``.

Status, match mode and condition type stay strings in what the CLI reads: the
server adds members, and one the CLI cannot name is still one to show.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PacificCliMonitorSeverity(StrEnum):
    """``MonitorSeverity``: how loud a monitor's alerts are."""

    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class PacificCliMonitorSubscriber(BaseModel):
    """``MonitorSubscriber``: who a monitor's alerts are emailed to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    email: str = Field(..., min_length=1, description="Where alerts are sent")


class PacificCliCreateMonitorRequest(BaseModel):
    """``CreateMonitorRequest``: what a create, and a preview, send."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1, description="The monitor's name")
    query: str | None = Field(
        None, description="The condition in plain language, which the server compiles"
    )
    description: str | None = Field(None, description="What it is for")
    findall_id: UUID | None = Field(None, description="The FindAll to watch")
    entity_schema_id: UUID | None = Field(None, description="The entity type to watch")
    entity_id: UUID | None = Field(None, description="The one entity to watch")
    severity: PacificCliMonitorSeverity | None = Field(
        None, description="How loud its alerts are (the server's default: MEDIUM)"
    )
    subscribers: list[PacificCliMonitorSubscriber] = Field(
        default_factory=list, description="Who its alerts are emailed to"
    )
    enabled: bool | None = Field(
        None, description="False creates it switched off (the server's default: on)"
    )


class PacificCliAddSubscribersRequest(BaseModel):
    """``AddMonitorSubscribersRequest``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subscribers: list[PacificCliMonitorSubscriber] = Field(
        ..., min_length=1, description="Who to add"
    )


class PacificCliMonitorEntity(BaseModel):
    """``MonitorEntity``: the one entity a monitor watches, when it watches one."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    entity_id: UUID = Field(..., description="Its id")
    name: str = Field(..., description="Its name")


class PacificCliMonitorCondition(BaseModel):
    """``TriggerCondition``: one condition a monitor tests."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    attribute: str = Field(..., description="The attribute it reads")
    type: str = Field(..., description="METRIC, FACT or PRESENCE")
    condition: str | None = Field(None, description="The test, as written")
    attribute_created_by_monitor: bool = Field(
        ..., description="Whether the monitor added the attribute to its type"
    )


class PacificCliMonitorSubscriberRead(BaseModel):
    """``MonitorSubscriber`` as a monitor read shows it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    email: str = Field(..., description="Where alerts are sent")


class PacificCliMonitor(BaseModel):
    """``Monitor``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    monitor_id: UUID = Field(..., description="Its id")
    name: str = Field(..., description="Its name")
    entity_type: str = Field(..., description="The entity type it watches")
    entity_schema_id: UUID = Field(..., description="That type's schema")
    findall_id: UUID = Field(..., description="The FindAll it watches")
    entity: PacificCliMonitorEntity | None = Field(
        None, description="The one entity it watches, if not the whole type"
    )
    trigger_conditions: list[PacificCliMonitorCondition] = Field(
        default_factory=list, description="What it tests"
    )
    match: str = Field(..., description="ALL or ANY of its conditions")
    severity: PacificCliMonitorSeverity = Field(..., description="How loud it is")
    status: str = Field(..., description="active, paused or errored")
    enabled: bool = Field(..., description="Whether it is switched on")
    query: str | None = Field(None, description="The plain-language condition")
    last_error: str | None = Field(None, description="Why it last failed")
    subscribers: list[PacificCliMonitorSubscriberRead] = Field(
        default_factory=list, description="Who its alerts go to"
    )
    created_at: datetime = Field(..., description="When it was created")


class PacificCliMonitorsPage(BaseModel):
    """``MonitorsPage``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliMonitor] = Field(
        default_factory=list, description="The monitors on this page"
    )
    has_more: bool = Field(..., description="Whether another page follows")
    next_cursor: str = Field(..., description="Where the next page starts")


class PacificCliMonitorPreviewEntityType(BaseModel):
    """``MonitorPreviewEntityType``: the type a create would watch, existing or new."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    entity_schema_id: UUID | None = Field(
        None, description="Its schema, or None when the create would make the type"
    )
    name: str = Field(..., description="Its name")


class PacificCliMonitorPreviewEntity(BaseModel):
    """``MonitorPreviewEntity``: the one entity a create would watch."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    entity_id: UUID | None = Field(
        None, description="Its id, or None when no such entity exists yet"
    )
    name: str = Field(..., description="Its name")


class PacificCliMonitorPreviewCondition(BaseModel):
    """``MonitorPreviewCondition``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    attribute: str = Field(..., description="The attribute it would read")
    type: str = Field(..., description="METRIC, FACT or PRESENCE")
    condition: str | None = Field(None, description="The test, as compiled")
    attribute_created_by_monitor: bool = Field(
        ..., description="Whether the create would add the attribute"
    )


class PacificCliMonitorPreviewAttribute(BaseModel):
    """``AttributeSchema``: an attribute the create would add to the type."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    display_name: str = Field(..., description="Its label")
    description: str = Field(..., description="What would be extracted for it")


class PacificCliMonitorPreview(BaseModel):
    """``MonitorPreview``: the monitor a create with this body would make."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    entity_type: PacificCliMonitorPreviewEntityType = Field(
        ..., description="The type it would watch"
    )
    entity: PacificCliMonitorPreviewEntity | None = Field(
        None, description="The one entity it would watch"
    )
    trigger_conditions: list[PacificCliMonitorPreviewCondition] = Field(
        ..., description="What it would test"
    )
    attributes_to_add: list[PacificCliMonitorPreviewAttribute] = Field(
        ..., description="The attributes it would add to the type"
    )
    match: str = Field(..., description="ALL or ANY of its conditions")


class PacificCliMonitorEventEntity(BaseModel):
    """``MonitorEventEntity``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: UUID = Field(..., description="Its id")
    name: str = Field(..., description="Its name")


class PacificCliMonitorEventDocument(BaseModel):
    """``MonitorEventDocument``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: int = Field(..., description="The document that triggered it")


class PacificCliObservedValue(BaseModel):
    """``ObservedValue``: the value a condition matched."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    display_value: str = Field(..., description="The value as shown")


class PacificCliConditionMatch(BaseModel):
    """``TriggerConditionMatch``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    attribute: str = Field(..., description="The attribute matched")
    observed: PacificCliObservedValue = Field(..., description="What it read")


class PacificCliMonitorEvent(BaseModel):
    """``MonitorEvent``: one time a monitor fired."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_id: UUID = Field(..., description="Its id")
    occurred_at: datetime = Field(..., description="When it fired")
    entity: PacificCliMonitorEventEntity = Field(..., description="What it fired on")
    document: PacificCliMonitorEventDocument = Field(..., description="Why")
    severity: PacificCliMonitorSeverity = Field(..., description="How loud it was")
    matches: list[PacificCliConditionMatch] = Field(
        ..., description="The conditions it matched"
    )


class PacificCliMonitorEventsPage(BaseModel):
    """``MonitorEventsPage``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliMonitorEvent] = Field(
        default_factory=list, description="The events on this page"
    )
    has_more: bool = Field(..., description="Whether another page follows")
    next_cursor: str = Field(..., description="Where the next page starts")


class PacificCliMonitorSubscriberAccount(BaseModel):
    """``MonitorSubscriberAccount``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    email: str = Field(..., description="Where alerts are sent")
    user_id: UUID | None = Field(None, description="The member, when one has it")


class PacificCliMonitorSubscribers(BaseModel):
    """``MonitorSubscribersResponse``: everyone a monitor alerts, after the add."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    monitor_id: UUID = Field(..., description="The monitor")
    subscribers: list[PacificCliMonitorSubscriberAccount] = Field(
        ..., description="Who its alerts go to"
    )


class PacificCliMonitorRefusal(BaseModel):
    """``MonitorErrorDetail``: the members the CLI shows."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    reason: str = Field(..., description="The refusal's code")
    message: str | None = Field(None, description="A sentence safe to show")
    code: str | None = Field(None, description="The specific rule, when there is one")


class PacificCliMonitorRefusalResponse(BaseModel):
    """``MonitorErrorResponse``: FastAPI's ``detail`` envelope."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    detail: PacificCliMonitorRefusal = Field(..., description="The refusal")
