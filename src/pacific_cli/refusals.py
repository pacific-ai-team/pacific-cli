"""A gated route's refusal, in the terms every area of the CLI shows it.

A credential carries no scopes: who may call a route is decided by the
person's role (its capabilities) and, for an agent's key, by the agent's own
policy. A route refuses in one of two bodies: a tool call's
``{"detail": {"reason": ..., "message": ...}}`` (``tool_not_permitted``,
``policy_not_permitted``, ``approval_required`` and the rest), or a capability
check's ``{"detail": ..., "error_code": "capability_required", "capability":
...}``. This reads both, so a command shows one line: the reason and the
server's own sentence.
"""

from __future__ import annotations

from pydantic import ValidationError

from pacific_cli.admin.types import (
    PacificCliCapabilityRefusal,
    PacificCliToolRefusalResponse,
)
from pacific_cli.auth.types import PacificCliApiError


class PacificCliRefusalService:
    """Renders a gated route's refusal; anything else is left as the client wrote it."""

    @staticmethod
    def rendered(exc: PacificCliApiError) -> PacificCliApiError:
        """``exc`` as one line naming the reason and saying the server's message."""
        line = PacificCliRefusalService._tool_refusal(
            exc
        ) or PacificCliRefusalService._capability_refusal(exc)
        if line is None:
            return exc
        return PacificCliApiError(line, status_code=exc.status_code, body=exc.body)

    @staticmethod
    def _tool_refusal(exc: PacificCliApiError) -> str | None:
        try:
            refusal = PacificCliToolRefusalResponse.model_validate_json(exc.body).detail
        except ValidationError:
            return None
        head = f"{exc.status_code} {refusal.reason}"
        return f"{head}: {refusal.message}" if refusal.message else head

    @staticmethod
    def _capability_refusal(exc: PacificCliApiError) -> str | None:
        """The capability the caller's role lacks, named as the server names it."""
        try:
            refusal = PacificCliCapabilityRefusal.model_validate_json(exc.body)
        except ValidationError:
            return None
        line = f"{exc.status_code} {refusal.error_code}: {refusal.detail}"
        if refusal.capability not in refusal.detail:
            line += f" ({refusal.capability})"
        return line
