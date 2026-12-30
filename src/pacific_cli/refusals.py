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

#: How a person gets a scope their credential lacks. ``{required}`` is the scope.
PACIFIC_CLI_SCOPE_HINT = (
    "This credential does not hold {required}. A full-access browser sign-in "
    "does (`pacific login`), as do `pacific login --scope {required}` and a "
    "key made with `pacific keys create`, which acts with all of your access."
)


class PacificCliRefusalService:
    """Renders a ``detail``-shaped refusal; anything else is left as the client wrote it."""

    @staticmethod
    def rendered(
        exc: PacificCliApiError, *, scope_hint: str = PACIFIC_CLI_SCOPE_HINT
    ) -> PacificCliApiError:
        """``exc`` as one line naming the reason, and a second on a missing scope.

        ``scope_hint`` is that second line, for a route whose callers get the
        scope some other way than a person does; ``{required}`` in it is the
        scope the route named.
        """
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
            lines.append(f"  {scope_hint.format(required=refusal.required)}")
        return PacificCliApiError(
            "\n".join(lines), status_code=exc.status_code, body=exc.body
        )
