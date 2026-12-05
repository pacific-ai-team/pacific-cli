"""What ``pacific try`` did."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from pacific_cli.documents.types import PacificCliSkippedUpload, PacificCliUploadStarted
from pacific_cli.samples.types import PacificCliSamplesCopied
from pacific_cli.search.types import PacificCliSearchChunk


class PacificCliTryOutcome(BaseModel):
    """The samples copied, which were uploaded or already there, and what the search found in them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    samples: PacificCliSamplesCopied = Field(..., description="Where the samples are")
    uploaded: list[PacificCliUploadStarted] = Field(
        ..., description="The samples uploaded by this run, each now searchable"
    )
    skipped: list[PacificCliSkippedUpload] = Field(
        ..., description="The samples an earlier run already uploaded"
    )
    query: str = Field(..., description="What was searched for")
    hits: list[PacificCliSearchChunk] = Field(
        ...,
        description="The result chunks from the samples, best first; anything "
        "else the search returned is left out",
    )
