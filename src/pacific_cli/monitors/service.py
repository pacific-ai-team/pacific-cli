"""Monitors over ``/public/v1/monitors``: preview, create, list, read, delete, events and subscribers.

A monitor watches an entity type's extracted values for a condition written in
plain language, which the server compiles into typed conditions (adding an
attribute to the type when the condition names one it lacks), and emails its
subscribers when a document makes the condition true. Reads and preview need
``monitors:read``; create and delete need ``monitors:write`` and
``entities:write``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import datetime
from http import HTTPMethod
from uuid import UUID

from pydantic import BaseModel, JsonValue, ValidationError

from pacific_cli.auth.client import PacificCliApiClient, PacificCliQueryParams
from pacific_cli.auth.types import PacificCliApiError, PacificCliReply
from pacific_cli.monitors.config import (
    PACIFIC_CLI_MONITOR_EVENTS_SEGMENT,
    PACIFIC_CLI_MONITOR_NAME_MAX_CHARS,
    PACIFIC_CLI_MONITOR_PREVIEW_PATH,
    PACIFIC_CLI_MONITOR_SUBSCRIBERS_SEGMENT,
    PACIFIC_CLI_MONITORS_PATH,
)
from pacific_cli.monitors.types import (
    PacificCliAddSubscribersRequest,
    PacificCliCreateMonitorRequest,
    PacificCliMonitor,
    PacificCliMonitorEvent,
    PacificCliMonitorEventsPage,
    PacificCliMonitorPreview,
    PacificCliMonitorRefusalResponse,
    PacificCliMonitorsPage,
    PacificCliMonitorSubscriber,
    PacificCliMonitorSubscribers,
)
from pacific_cli.refusals import PacificCliRefusalService


class PacificCliMonitorService:
    """The monitor routes."""

    def __init__(self, client: PacificCliApiClient) -> None:
        self._client = client

    def preview(
        self, request: PacificCliCreateMonitorRequest
    ) -> PacificCliReply[PacificCliMonitorPreview]:
        """The monitor a create with ``request`` would make; nothing is stored."""
        return self._call(
            PacificCliMonitorPreview,
            method=HTTPMethod.POST,
            path=PACIFIC_CLI_MONITOR_PREVIEW_PATH,
            json_body=request.model_dump(mode="json", exclude_none=True),
        )

    @staticmethod
    def preview_name(query: str) -> str:
        """The name a preview is sent: the route requires one and stores nothing, so the condition, cut to fit."""
        return query[:PACIFIC_CLI_MONITOR_NAME_MAX_CHARS]

    def create(
        self, request: PacificCliCreateMonitorRequest
    ) -> PacificCliReply[PacificCliMonitor]:
        return self._call(
            PacificCliMonitor,
            method=HTTPMethod.POST,
            path=PACIFIC_CLI_MONITORS_PATH,
            json_body=request.model_dump(mode="json", exclude_none=True),
        )

    def monitors(self) -> Iterator[PacificCliReply[PacificCliMonitor]]:
        """Every monitor in the organization, each with its body as served."""
        for page in self._pages(PacificCliMonitorsPage, path=PACIFIC_CLI_MONITORS_PATH):
            yield from PacificCliReply.page_items(page.raw, page.parsed.data)

    def monitor(self, monitor_id: UUID) -> PacificCliReply[PacificCliMonitor]:
        return self._call(
            PacificCliMonitor,
            method=HTTPMethod.GET,
            path=f"{PACIFIC_CLI_MONITORS_PATH}/{monitor_id}",
        )

    def events(
        self, monitor_id: UUID, *, since: datetime | None
    ) -> Iterator[PacificCliReply[PacificCliMonitorEvent]]:
        """Every time one monitor fired, newest first; with ``since``, only from then on."""
        filters: dict[str, str | int | bool] = {}
        if since is not None:
            filters["since"] = since.isoformat()
        for page in self._pages(
            PacificCliMonitorEventsPage,
            path=f"{PACIFIC_CLI_MONITORS_PATH}/{monitor_id}/{PACIFIC_CLI_MONITOR_EVENTS_SEGMENT}",
            filters=filters,
        ):
            yield from PacificCliReply.page_items(page.raw, page.parsed.data)

    def delete(self, monitor_id: UUID) -> None:
        """Delete a monitor; the server answers 204 with no body."""
        try:
            self._client.request(
                HTTPMethod.DELETE, path=f"{PACIFIC_CLI_MONITORS_PATH}/{monitor_id}"
            )
        except PacificCliApiError as exc:
            raise self._refusal(exc) from exc

    def subscribe(
        self, monitor_id: UUID, *, emails: Sequence[str]
    ) -> PacificCliReply[PacificCliMonitorSubscribers]:
        """Add subscribers; the answer lists everyone the monitor now alerts."""
        request = PacificCliAddSubscribersRequest(
            subscribers=[PacificCliMonitorSubscriber(email=email) for email in emails]
        )
        return self._call(
            PacificCliMonitorSubscribers,
            method=HTTPMethod.POST,
            path=f"{PACIFIC_CLI_MONITORS_PATH}/{monitor_id}/{PACIFIC_CLI_MONITOR_SUBSCRIBERS_SEGMENT}",
            json_body=request.model_dump(mode="json"),
        )

    def _pages[PageT: BaseModel](
        self,
        model: type[PageT],
        *,
        path: str,
        filters: PacificCliQueryParams | None = None,
    ) -> Iterator[PacificCliReply[PageT]]:
        """Each page of a cursor-paged read, until ``has_more`` is false (never on an empty ``data``)."""
        cursor: str | None = None
        while True:
            params = dict(filters or {})
            if cursor is not None:
                params["cursor"] = cursor
            page = self._call(model, method=HTTPMethod.GET, path=path, params=params)
            yield page
            raw = page.raw
            if not isinstance(raw, dict) or raw.get("has_more") is not True:
                return
            next_cursor = raw.get("next_cursor")
            if not isinstance(next_cursor, str):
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
        """The refusal in the monitor routes' terms: its reason, rule and message."""
        try:
            refusal = PacificCliMonitorRefusalResponse.model_validate_json(
                exc.body
            ).detail
        except ValidationError:
            return PacificCliRefusalService.rendered(exc)
        if exc.status_code == 403:
            return PacificCliRefusalService.rendered(exc)
        reason = (
            refusal.reason
            if refusal.code is None
            else f"{refusal.reason} ({refusal.code})"
        )
        head = f"{exc.status_code} {reason}"
        return PacificCliApiError(
            f"{head}: {refusal.message}" if refusal.message else head,
            status_code=exc.status_code,
            body=exc.body,
        )
