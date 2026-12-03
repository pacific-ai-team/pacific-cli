"""What search takes and answers; each wire model is held to the server's schema of the same name by ``contract_test.py``.

The public API's ``/search/content`` and the MCP tool ``search_content`` are one
route, so both answer ``PublicSearchResponse`` and are read with these models.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from pacific_cli.mcp.types import PacificCliAgentId


class PacificCliSearchRequest(BaseModel):
    """``PublicSearchRequest``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str = Field(..., min_length=1, description="What to search for")
    top_n_results: int | None = Field(None, ge=1, description="How many chunks")


class PacificCliSearchChunkMetadata(BaseModel):
    """``PublicChunkMetadata``: the members the CLI shows."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    file_name: str = Field(..., description="The document's file name")
    section_header: str | None = Field(None, description="The heading it sits under")


class PacificCliSearchCitation(BaseModel):
    """``PublicCitation``: the members the CLI shows."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    citation_id: str = Field(..., description="Its id")
    content: str = Field(..., description="The chunk's text")
    url: str = Field(..., description="Where it opens")
    metadata: PacificCliSearchChunkMetadata = Field(..., description="Its document")


class PacificCliSearchChunk(BaseModel):
    """``PublicSearchChunk``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    source_name: str = Field(..., description="The source it came from")
    citation: PacificCliSearchCitation = Field(..., description="The chunk")
    final_rank: int | None = Field(None, description="Its place in the results")


class PacificCliSearchResponse(BaseModel):
    """``PublicSearchResponse``: the members the CLI reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    chunks: list[PacificCliSearchChunk] = Field(
        default_factory=list, description="The best-matching chunks, best first"
    )


class PacificCliSearchOutcome(BaseModel):
    """One search as the CLI reports it: who searched, which files answered, and the chunks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str = Field(..., description="What was searched for")
    as_agent: PacificCliAgentId | None = Field(
        ..., description="The agent it ran as; None when it ran as you"
    )
    files: list[str] = Field(
        ..., description="Each file a chunk came from, once, best match first"
    )
    chunks: list[PacificCliSearchChunk] = Field(
        ..., description="The chunks, best first"
    )
