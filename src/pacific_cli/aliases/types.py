"""What an old command name stands for."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class PacificCliCommandAlias(BaseModel):
    """An old command path that still runs the command now at ``new``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    old: tuple[str, ...] = Field(
        ..., min_length=1, description="The old path after `pacific`"
    )
    new: tuple[str, ...] = Field(
        ..., min_length=1, description="The command it runs, by its path now"
    )
