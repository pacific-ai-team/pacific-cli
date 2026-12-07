"""Connectors over ``/public/v1/connections``: list them, connect one, and ask for or set who may.

An admin's listing is every connector they can add for the organization; a
member's is the ones whose tools an admin allowed. ``connected_only`` narrows
either to the ones the caller has connected. Listing needs ``tools:read``;
connecting, cancelling, asking an admin and setting a policy need ``tools:write``.
"""

from __future__ import annotations

from collections.abc import Iterator
from http import HTTPMethod
from uuid import UUID

from pydantic import BaseModel, JsonValue, ValidationError

from pacific_cli.auth.client import PacificCliApiClient, PacificCliQueryParams
from pacific_cli.auth.types import PacificCliApiError, PacificCliError, PacificCliReply
from pacific_cli.connectors.config import (
    PACIFIC_CLI_CONNECTION_CANCEL_SEGMENT,
    PACIFIC_CLI_CONNECTION_CAPABILITIES_PATH,
    PACIFIC_CLI_CONNECTION_POLICY_PATH,
    PACIFIC_CLI_CONNECTION_POLICY_REQUESTS_PATH,
    PACIFIC_CLI_CONNECTION_REQUESTS_PAGE_SIZE,
    PACIFIC_CLI_CONNECTION_REQUESTS_PATH,
    PACIFIC_CLI_CONNECTORS_PAGE_SIZE,
)
from pacific_cli.connectors.types import (
    PacificCliConnectionPolicyRequestCreate,
    PacificCliConnectionPolicyRequestReceipt,
    PacificCliConnectionRefusalResponse,
    PacificCliConnectionRequest,
    PacificCliConnectionRequestCreate,
    PacificCliConnectionRequestGroup,
    PacificCliConnectionRequestsPage,
    PacificCliConnector,
    PacificCliConnectorPolicyReplacement,
    PacificCliConnectorsPage,
)
from pacific_cli.refusals import PacificCliRefusalService


class PacificCliConnectorService:
    """The connection routes."""

    def __init__(self, client: PacificCliApiClient) -> None:
        self._client = client

    def connectors(
        self, *, connected_only: bool
    ) -> Iterator[PacificCliReply[PacificCliConnector]]:
        """Every connector the caller's listing holds, each with its body as served.

        ``connected_only`` is also applied here: a server older than the
        parameter ignores it and serves the whole listing, and ``--connected``
        must not then show connectors the caller never connected.
        """
        filters: dict[str, str | int | bool] = {
            "limit": PACIFIC_CLI_CONNECTORS_PAGE_SIZE
        }
        if connected_only:
            filters["connected_only"] = True
        for page in self._pages(
            PacificCliConnectorsPage,
            path=PACIFIC_CLI_CONNECTION_CAPABILITIES_PATH,
            filters=filters,
        ):
            for item in self._items(
                page, key="connectors", parsed=page.parsed.connectors
            ):
                if not connected_only or item.parsed.connected:
                    yield item

    def connector(self, connector_id: str) -> PacificCliReply[PacificCliConnector]:
        """One connector, by slug, whether or not the caller's listing holds it."""
        page = self._call(
            PacificCliConnectorsPage,
            method=HTTPMethod.GET,
            path=PACIFIC_CLI_CONNECTION_CAPABILITIES_PATH,
            params={"connector_id": connector_id},
        )
        items = self._items(page, key="connectors", parsed=page.parsed.connectors)
        if len(items) != 1:
            raise PacificCliError(
                f"The server answered {len(items)} rows for {connector_id}"
            )
        return items[0]

    def connect(
        self, request: PacificCliConnectionRequestCreate
    ) -> PacificCliReply[PacificCliConnectionRequestGroup]:
        """Open a request to connect; its answer carries the links to consent at."""
        return self._call(
            PacificCliConnectionRequestGroup,
            method=HTTPMethod.POST,
            path=PACIFIC_CLI_CONNECTION_REQUESTS_PATH,
            json_body=request.model_dump(mode="json", exclude_none=True),
        )

    def requests(self) -> Iterator[PacificCliReply[PacificCliConnectionRequest]]:
        """Every request the caller has opened, newest first."""
        for page in self._pages(
            PacificCliConnectionRequestsPage,
            path=PACIFIC_CLI_CONNECTION_REQUESTS_PATH,
            filters={"limit": PACIFIC_CLI_CONNECTION_REQUESTS_PAGE_SIZE},
        ):
            yield from self._items(page, key="requests", parsed=page.parsed.requests)

    def cancel(self, request_id: UUID) -> PacificCliReply[PacificCliConnectionRequest]:
        return self._call(
            PacificCliConnectionRequest,
            method=HTTPMethod.POST,
            path=f"{PACIFIC_CLI_CONNECTION_REQUESTS_PATH}/{request_id}/{PACIFIC_CLI_CONNECTION_CANCEL_SEGMENT}",
        )

    def ask_admin(
        self, request: PacificCliConnectionPolicyRequestCreate
    ) -> PacificCliReply[PacificCliConnectionPolicyRequestReceipt]:
        """Ask the organization's admins to allow a connector for a purpose."""
        return self._call(
            PacificCliConnectionPolicyRequestReceipt,
            method=HTTPMethod.POST,
            path=PACIFIC_CLI_CONNECTION_POLICY_REQUESTS_PATH,
            json_body=request.model_dump(mode="json"),
        )

    def allow(
        self, request: PacificCliConnectorPolicyReplacement
    ) -> PacificCliReply[PacificCliConnector]:
        """Set what the organization may use a connector for (admins only)."""
        return self._call(
            PacificCliConnector,
            method=HTTPMethod.PUT,
            path=PACIFIC_CLI_CONNECTION_POLICY_PATH,
            json_body=request.model_dump(mode="json"),
        )

    @staticmethod
    def _items[ItemT: BaseModel](
        page: PacificCliReply[BaseModel], *, key: str, parsed: list[ItemT]
    ) -> list[PacificCliReply[ItemT]]:
        """A page's list under ``key``, each item beside its own body as served."""
        raw = page.raw
        bodies = raw.get(key) if isinstance(raw, dict) else None
        if not isinstance(bodies, list) or len(bodies) != len(parsed):
            raise PacificCliError(
                f"The server answered a page whose {key} is not a list"
            )
        return [
            PacificCliReply[ItemT](parsed=item, raw=body)
            for item, body in zip(parsed, bodies, strict=True)
        ]

    def _pages[PageT: BaseModel](
        self,
        model: type[PageT],
        *,
        path: str,
        filters: PacificCliQueryParams,
    ) -> Iterator[PacificCliReply[PageT]]:
        """Each page of a cursor-paged read, until the server answers no ``next_cursor``."""
        cursor: str | None = None
        while True:
            params = dict(filters)
            if cursor is not None:
                params["cursor"] = cursor
            page = self._call(model, method=HTTPMethod.GET, path=path, params=params)
            yield page
            raw = page.raw
            next_cursor = raw.get("next_cursor") if isinstance(raw, dict) else None
            if not isinstance(next_cursor, str) or next_cursor == cursor:
                return
            cursor = next_cursor

    def _call[ModelT: BaseModel](
        self,
        model: type[ModelT],
        *,
        method: HTTPMethod,
        path: str,
        params: PacificCliQueryParams | None = None,
        json_body: JsonValue | None = None,
    ) -> PacificCliReply[ModelT]:
        try:
            return self._client.replied(
                model, method=method, path=path, params=params, json_body=json_body
            )
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc

    @staticmethod
    def _refusal(exc: PacificCliApiError) -> PacificCliApiError:
        """The refusal in the connection routes' terms: its code, message and next step."""
        try:
            refusal = PacificCliConnectionRefusalResponse.model_validate_json(
                exc.body
            ).detail
        except ValidationError:
            return PacificCliRefusalService.rendered(exc)
        lines = [f"{exc.status_code} {refusal.code}: {refusal.message}"]
        if refusal.next_step_url is not None:
            lines.append(f"  Next: {refusal.next_step_url}")
        return PacificCliApiError(
            "\n".join(lines), status_code=exc.status_code, body=exc.body
        )
