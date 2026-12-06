"""A gated route's refusal, in the terms every area of the CLI shows it.

Each public route is gated on a scope, and its 403 says which one the
credential lacks. The routes then answer their own refusals as
``{"detail": {"reason": ..., "message": ...}}``; this reads both shapes so a
command shows one line naming the reason, and how to get the missing scope.
"""

from __future__ import annotations

from pydantic import ValidationError

from pacific_cli.admin.config import PACIFIC_CLI_INSUFFICIENT_SCOPE
from pacific_cli.admin.types import PacificCliToolRefusalResponse
from pacific_cli.auth.types import PacificCliApiError


class PacificCliRefusalService:
    """Renders a ``detail``-shaped refusal; anything else is left as the client wrote it."""

    @staticmethod
    def rendered(exc: PacificCliApiError) -> PacificCliApiError:
        try:
            refusal = PacificCliToolRefusalResponse.model_validate_json(exc.body).detail
        except ValidationError:
            return exc
        head = f"{exc.status_code} {refusal.reason}"
        lines = [f"{head}: {refusal.message}" if refusal.message else head]
        if (
            refusal.reason == PACIFIC_CLI_INSUFFICIENT_SCOPE
            and refusal.required is not None
        ):
            lines.append(
                f"  This credential does not hold {refusal.required}. A full-access "
                "browser sign-in does (`pacific login`), as does "
                f"`pacific login --scope {refusal.required}` or a key made with "
                f"`pacific keys create -s {refusal.required}`."
            )
        return PacificCliApiError(
            "\n".join(lines), status_code=exc.status_code, body=exc.body
        )
