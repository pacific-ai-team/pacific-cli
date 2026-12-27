"""A gated route's refusal, in the terms every area of the CLI shows it.

A credential carries no scopes: who may call a route is decided by the
organization's rules and, for an agent's key, by the agent's own policy, and an
administration call also needs an organization admin. A route refuses as
``{"detail": {"reason": ..., "message": ...}}`` (``tool_not_permitted``,
``policy_not_permitted``, ``approval_required``, ``capability_required`` and the
rest). This reads it, so a command shows one line: the reason and the server's
own sentence.
"""

from __future__ import annotations

from pydantic import ValidationError

from pacific_cli.admin.types import PacificCliToolRefusalResponse
from pacific_cli.auth.types import PacificCliApiError


class PacificCliRefusalService:
    """Renders a ``detail``-shaped refusal; anything else is left as the client wrote it."""

    @staticmethod
    def rendered(exc: PacificCliApiError) -> PacificCliApiError:
        """``exc`` as one line naming the reason and saying the server's message."""
        try:
            refusal = PacificCliToolRefusalResponse.model_validate_json(exc.body).detail
        except ValidationError:
            return exc
        head = f"{exc.status_code} {refusal.reason}"
        line = f"{head}: {refusal.message}" if refusal.message else head
        return PacificCliApiError(line, status_code=exc.status_code, body=exc.body)
