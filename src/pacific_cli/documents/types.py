"""What the CLI sends to and reads from the ingest, jobs and documents routes.

Each model names only the members the CLI uses and ignores the rest, so the
server can add fields freely; ``contract_test.py`` holds each one to the schema
of the same name in ``openapi/public_api_openapi.json``.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, NewType

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    field_validator,
)

#: An ingest job's opaque handle: a string the server says not to parse.
PacificCliJobId = NewType("PacificCliJobId", str)

#: A label as policies match it: trimmed and lower-cased, as the server stores it.
PacificCliLabel = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1)
]
PacificCliAttributeValue = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1)
]


class PacificCliJobStatus(StrEnum):
    """``PublicJobStatus``: where a job is."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NOT_STARTED = "not_started"

    @property
    def stopped_short(self) -> bool:
        """The job ended without its document becoming searchable."""
        match self:
            case PacificCliJobStatus.FAILED | PacificCliJobStatus.CANCELLED:
                return True
            case (
                PacificCliJobStatus.RUNNING
                | PacificCliJobStatus.COMPLETED
                | PacificCliJobStatus.NOT_STARTED
            ):
                return False


class PacificCliIngestStage(StrEnum):
    """``DocumentIngestStage``: how far an ingest has carried its document."""

    RECEIVED = "received"
    SEARCHABLE = "searchable"
    COMPLETED = "completed"


class PacificCliUploadAttributes(RootModel[dict[str, list[PacificCliAttributeValue]]]):
    """Custom keys on an upload, each with one or more values (``resource.metadata.<key>``)."""

    root: dict[str, list[PacificCliAttributeValue]] = Field(
        default_factory=dict, description="Each key with its values"
    )


class PacificCliUploadMetadata(BaseModel):
    """The ``metadata`` form field of an ingest: what access policies match on the document.

    The server owns the limits (how many keys, values and labels) and refuses a
    call past one with a 422 the CLI prints; this checks only the shape.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    labels: list[PacificCliLabel] = Field(
        default_factory=list, description="Matched as resource.metadata.labels"
    )
    attributes: PacificCliUploadAttributes = Field(
        default_factory=PacificCliUploadAttributes,
        description="Matched as resource.metadata.<key>",
    )

    @field_validator("labels")
    @classmethod
    def _dedupe_labels(cls, labels: list[str]) -> list[str]:
        return list(dict.fromkeys(labels))


class PacificCliIngestReceipt(BaseModel):
    """``PublicIngestResponse``: the job that processes the file."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    job_id: PacificCliJobId = Field(
        ..., description="Poll it at /public/v1/jobs/{job_id}"
    )


class PacificCliBulkIngestFile(BaseModel):
    """``PublicBulkIngestFile``: one accepted file of a bulk ingest."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    file_name: str = Field(..., description="The file name as sent")
    job_id: PacificCliJobId = Field(..., description="This file's ingestion job")


class PacificCliBulkIngestReceipt(BaseModel):
    """``PublicBulkIngestResponse``: one job per file, in the order sent."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliBulkIngestFile] = Field(..., description="One per file")


class PacificCliJob(BaseModel):
    """``PublicJob``: where an ingest job is."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    job_id: PacificCliJobId = Field(..., description="The job's handle")
    status: PacificCliJobStatus = Field(..., description="Where the job is")
    stage: PacificCliIngestStage | None = Field(
        None, description="received, searchable, completed"
    )
    resource_id: int | None = Field(
        None, description="The document id, once there is one"
    )
    error: str | None = Field(None, description="Why it failed")


class PacificCliDocumentMetadata(BaseModel):
    """``PublicDocumentMetadata``: what a policy matches on a listed document."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    labels: list[str] = Field(
        default_factory=list, description="resource.metadata.labels"
    )


class PacificCliDocument(BaseModel):
    """``PublicDocument``: one document the caller can read."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    document_id: int = Field(..., description="The document id")
    file_name: str | None = Field(None, description="Its file name")
    source: str = Field(..., description="Where it came from, such as Upload")
    metadata: PacificCliDocumentMetadata = Field(..., description="What policies match")


class PacificCliDocumentsPage(BaseModel):
    """``PublicDocumentsPage``: one page of the documents list."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    data: list[PacificCliDocument] = Field(..., description="The documents")
    has_more: bool = Field(..., description="Whether to ask for another page")
    next_cursor: str = Field(..., description="Pass back as `cursor`")


class PacificCliUploadStarted(BaseModel):
    """One file the server accepted, and the job processing it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_name: str = Field(..., description="The file as sent")
    job_id: PacificCliJobId = Field(..., description="Its ingestion job")


class PacificCliSkippedUpload(BaseModel):
    """A file ``--skip-existing`` did not send: a document with its name and labels exists."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_name: str = Field(..., description="The file as named")
    document_id: int = Field(..., description="The document already uploaded")


class PacificCliUploadPlan(BaseModel):
    """What ``--skip-existing`` decided: the files to send, and the ones already there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    to_upload: list[Path] = Field(..., description="Files with no such document yet")
    skipped: list[PacificCliSkippedUpload] = Field(
        ..., description="Files already uploaded with the same labels"
    )
