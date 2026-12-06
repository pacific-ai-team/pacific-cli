"""Monitors: preview a condition, create it, list it, read its events, subscribe someone and delete it.

The fake server answers the way ``/public/v1/monitors`` does: a preview stores
nothing, a create compiles the query into a condition on an entity type, a
deleted monitor is a ``monitor_not_found``, and refusals carry
``{"detail": {"reason": ...}}``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import JsonValue

from pacific_cli.auth.types import PacificCliApiError
from pacific_cli.monitors.service import PacificCliMonitorService
from pacific_cli.monitors.types import (
    PacificCliCreateMonitorRequest,
    PacificCliMonitorSeverity,
    PacificCliMonitorSubscriber,
)
from pacific_cli.schemas.service_test import _client

PATH = "/public/v1/monitors"
SCHEMA_ID = UUID("0193f6a2-0000-7000-8000-000000000001")
CONDITION = "Alert when a company's leverage exceeds 6x"


class FakeMonitorsApi:
    """The monitor routes. Each bearer is one caller's scopes."""

    callers: dict[str, frozenset[str]] = {
        "sk_writer": frozenset({"monitors:write", "entities:write"}),
        "sk_monitors_only": frozenset({"monitors:write"}),
        "sk_monitors_read": frozenset({"monitors:read"}),
    }

    def __init__(self, *, page_size: int = 50) -> None:
        self.page_size = page_size
        self.monitors: dict[UUID, dict[str, JsonValue]] = {}
        self.events: dict[UUID, list[dict[str, JsonValue]]] = {}
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[JsonValue] = []
        self.params: list[dict[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        self.params.append(dict(request.url.params))
        scopes = self.callers[request.headers["Authorization"].removeprefix("Bearer ")]
        writes = request.method == "DELETE" or (
            request.method == "POST"
            and not request.url.path.endswith(("/preview", "/subscribers"))
        )
        if (
            request.method == "POST"
            and request.url.path.endswith("/preview")
            and not scopes & {"entities:read", "entities:write"}
        ):
            return httpx.Response(
                403,
                json={
                    "detail": {
                        "reason": "insufficient_scope",
                        "message": "This credential lacks the entities:read scope.",
                        "required": "entities:read",
                    }
                },
            )
        if writes and "entities:write" not in scopes:
            return httpx.Response(
                403,
                json={
                    "detail": {
                        "reason": "insufficient_scope",
                        "message": "This credential lacks the entities:write scope.",
                        "required": "entities:write",
                    }
                },
            )
        body = json.loads(request.content) if request.content else None
        self.bodies.append(body)
        rest = request.url.path.removeprefix(PATH).strip("/")
        parts = rest.split("/") if rest else []
        match request.method, parts:
            case "POST", ["preview"]:
                return httpx.Response(200, json=self._preview(body))
            case "POST", []:
                return self._create(body)
            case "GET", []:
                return self._page(request)
            case _, [monitor_id, *_] if UUID(monitor_id) not in self.monitors:
                return httpx.Response(
                    404, json={"detail": {"reason": "monitor_not_found"}}
                )
            case "GET", [monitor_id]:
                return httpx.Response(200, json=self.monitors[UUID(monitor_id)])
            case "DELETE", [monitor_id]:
                del self.monitors[UUID(monitor_id)]
                return httpx.Response(204)
            case "GET", [monitor_id, "events"]:
                events = self.events.get(UUID(monitor_id), [])
                return httpx.Response(
                    200, json={"data": events, "has_more": False, "next_cursor": "end"}
                )
            case "POST", [monitor_id, "subscribers"]:
                assert isinstance(body, dict) and isinstance(body["subscribers"], list)
                monitor = self.monitors[UUID(monitor_id)]
                subscribers = monitor["subscribers"]
                assert isinstance(subscribers, list)
                subscribers.extend(body["subscribers"])
                return httpx.Response(
                    200,
                    json={
                        "monitor_id": monitor_id,
                        "subscribers": [
                            {**s, "user_id": None}
                            for s in subscribers
                            if isinstance(s, dict)
                        ],
                    },
                )
        return httpx.Response(404, json={"detail": "Not Found"})

    @staticmethod
    def _condition() -> dict[str, JsonValue]:
        return {
            "attribute": "Net Leverage",
            "type": "METRIC",
            "condition": "> 6",
            "attribute_created_by_monitor": False,
            "attribute_id": str(uuid4()),
        }

    def _preview(self, body: JsonValue) -> dict[str, JsonValue]:
        assert isinstance(body, dict) and body["name"]
        return {
            "entity_type": {
                "entity_schema_id": str(SCHEMA_ID),
                "name": "Company",
                "description": "A company",
                "enabled": True,
                "attributes": [],
            },
            "entity": None,
            "trigger_conditions": [self._condition()],
            "attributes_to_add": [],
            "match": "ALL",
            "conditions_source": "compiled",
        }

    def _create(self, body: JsonValue) -> httpx.Response:
        assert isinstance(body, dict)
        if not body.get("query"):
            return httpx.Response(
                422,
                json={
                    "detail": {
                        "reason": "target_required",
                        "message": "Send a query, a findall_id or an entity_schema_id.",
                    }
                },
            )
        monitor_id = uuid4()
        condition = {
            **self._condition(),
            "trigger_condition_id": str(uuid4()),
            "unavailable_reason": None,
        }
        self.monitors[monitor_id] = {
            "monitor_id": str(monitor_id),
            "name": body["name"],
            "description": body.get("description"),
            "findall_id": str(uuid4()),
            "entity_type": "Company",
            "entity_schema_id": str(SCHEMA_ID),
            "entity": None,
            "trigger_conditions": [condition],
            "match": "ALL",
            "severity": body.get("severity", "MEDIUM"),
            "status": "active",
            "paused_reason": None,
            "enabled": body.get("enabled", True),
            "conditions_source": "compiled",
            "findall_created": True,
            "entity_type_created": False,
            "query": body["query"],
            "last_evaluated_at": None,
            "last_error": None,
            "webhook": None,
            "subscribers": [
                {"email": s["email"], "delivery_method": "email"}
                for s in body.get("subscribers", [])  # type: ignore[union-attr]
            ],
            "signing_secret": None,
            "created_at": "2026-12-05T00:00:00Z",
        }
        return httpx.Response(201, json=self.monitors[monitor_id])

    def _page(self, request: httpx.Request) -> httpx.Response:
        rows = list(self.monitors.values())
        start = int(request.url.params.get("cursor", "0"))
        more = start + self.page_size < len(rows)
        return httpx.Response(
            200,
            json={
                "data": rows[start : start + self.page_size],
                "has_more": more,
                "next_cursor": str(start + self.page_size),
            },
        )

    def fire(self, monitor_id: UUID) -> None:
        """Record one event, as the evaluator would on a matching document."""
        self.events.setdefault(monitor_id, []).append(
            {
                "event_id": str(uuid4()),
                "monitor_id": str(monitor_id),
                "occurred_at": "2026-12-05T02:00:00Z",
                "type": "monitor.triggered",
                "findall_id": str(uuid4()),
                "entity": {"id": str(uuid4()), "name": "Acme Corp", "type": "Company"},
                "document": {"id": 42, "version": 1},
                "severity": "HIGH",
                "match": "ALL",
                "fired_without_conditions": False,
                "is_backfill": False,
                "matches": [
                    {
                        "attribute": "Net Leverage",
                        "observed": {"display_value": "6.4x"},
                        "rationale": None,
                    }
                ],
                "citations": {},
            }
        )


@pytest.fixture
def api() -> FakeMonitorsApi:
    return FakeMonitorsApi()


def _service(
    api: FakeMonitorsApi, tmp_path: Path, *, bearer: str = "sk_writer"
) -> PacificCliMonitorService:
    return PacificCliMonitorService(_client(api.handle, tmp_path, bearer=bearer))


def _request(**overrides: object) -> PacificCliCreateMonitorRequest:
    return PacificCliCreateMonitorRequest.model_validate(
        {"name": "Leverage over 6x", "query": CONDITION, **overrides}
    )


def test_preview_create_list_events_and_delete(
    api: FakeMonitorsApi, tmp_path: Path
) -> None:
    monitors = _service(api, tmp_path)

    preview = monitors.preview(_request(name="preview")).parsed
    assert api.monitors == {}, "a preview stores nothing"
    created = monitors.create(
        _request(
            severity=PacificCliMonitorSeverity.HIGH,
            subscribers=[PacificCliMonitorSubscriber(email="analyst@example.com")],
        )
    ).parsed
    api.fire(created.monitor_id)
    listed = [reply.parsed for reply in monitors.monitors()]
    events = [
        reply.parsed
        for reply in monitors.events(
            created.monitor_id, since=datetime(2026, 12, 1, tzinfo=UTC)
        )
    ]
    monitors.delete(created.monitor_id)

    assert preview.entity_type.entity_schema_id == SCHEMA_ID
    assert [c.attribute for c in preview.trigger_conditions] == ["Net Leverage"]
    assert created.severity is PacificCliMonitorSeverity.HIGH
    assert [s.email for s in created.subscribers] == ["analyst@example.com"]
    assert [m.monitor_id for m in listed] == [created.monitor_id]
    assert events[0].matches[0].observed.display_value == "6.4x"
    assert api.params[-2] == {"since": "2026-12-01T00:00:00+00:00"}
    assert api.monitors == {}
    # Fields left unset are not sent, so the server's own defaults apply.
    create_body = api.bodies[1]
    assert isinstance(create_body, dict)
    assert "enabled" not in create_body and "findall_id" not in create_body


def test_a_deleted_monitor_is_not_found(api: FakeMonitorsApi, tmp_path: Path) -> None:
    monitors = _service(api, tmp_path)
    created = monitors.create(_request()).parsed
    monitors.delete(created.monitor_id)

    with pytest.raises(PacificCliApiError) as refused:
        monitors.monitor(created.monitor_id)

    assert refused.value.message == "404 monitor_not_found"


def test_subscribe_answers_everyone_the_monitor_alerts(
    api: FakeMonitorsApi, tmp_path: Path
) -> None:
    monitors = _service(api, tmp_path)
    created = monitors.create(
        _request(subscribers=[PacificCliMonitorSubscriber(email="a@example.com")])
    ).parsed

    subscribed = monitors.subscribe(
        created.monitor_id, emails=["b@example.com", "c@example.com"]
    ).parsed

    assert [s.email for s in subscribed.subscribers] == [
        "a@example.com",
        "b@example.com",
        "c@example.com",
    ]


def test_a_create_without_entities_write_names_the_scope(
    api: FakeMonitorsApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path, bearer="sk_monitors_only").create(_request())

    assert refused.value.message.splitlines()[0] == (
        "403 insufficient_scope: This credential lacks the entities:write scope."
    )
    assert "pacific keys create -s entities:write" in refused.value.message


def test_a_refused_create_shows_the_reason_and_message(
    api: FakeMonitorsApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path).create(_request(query=None))

    assert refused.value.message == (
        "422 target_required: Send a query, a findall_id or an entity_schema_id."
    )


def test_list_walks_every_page(tmp_path: Path) -> None:
    api = FakeMonitorsApi(page_size=1)
    monitors = _service(api, tmp_path)
    for index in range(3):
        monitors.create(_request(name=f"m{index}"))

    assert [reply.parsed.name for reply in monitors.monitors()] == ["m0", "m1", "m2"]


def test_a_preview_without_entities_read_names_that_scope(
    api: FakeMonitorsApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path, bearer="sk_monitors_read").preview(_request())

    assert "pacific keys create -s entities:read" in refused.value.message
