"""What the sample commands list and copy."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class PacificCliSample(BaseModel):
    """One sample document shipped inside the package."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_name: str = Field(
        ..., description="Its file name, in the package and once copied"
    )
    description: str = Field(..., description="What it is, and which docs page uses it")


class PacificCliSamplesCopied(BaseModel):
    """Where ``copy`` wrote the samples."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    directory: Path = Field(..., description="The directory they were written to")
    files: list[Path] = Field(..., description="Each file written, in catalog order")
