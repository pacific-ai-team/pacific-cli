"""Connectors: list them as an admin and a member, narrow to connected, connect one, ask an admin, and allow it.

The fake server answers the way ``/public/v1/connections`` does: an admin lists
every connector, a member only the ones whose MCP purpose is allowed,
``connected_only`` keeps the ones with a usable or expiring grant, a named
connector is served whoever asks, and refusals carry either the scope gate's
``{"detail": {"reason": ...}}`` or the connection routes' ``{"detail": {"code": ...}}``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import JsonValue

from pacific_cli.auth.types import PacificCliApiError
from pacific_cli.connectors.service import PacificCliConnectorService
from pacific_cli.connectors.types import (
    PacificCliConnectionCapability,
    PacificCliConnectionPolicyRequestCreate,
    PacificCliConnectionRequestCreate,
    PacificCliConnector,
    PacificCliConnectorAllowedMode,
    PacificCliConnectorPolicyReplacement,
    PacificCliConnectorPurpose,
)
from pacific_cli.schemas.service_test import _client

PATH = "/public/v1/connections"


class FakeConnection:
    """One catalog connector: what each purpose allows, and whether the caller connected it."""

    def __init__(
        self, connector_id: str, *, mcp: str | None, index: str | None, connected: bool
    ) -> None:
        self.connector_id = connector_id
        self.mcp = mcp
        self.index = index
        self.connected = connected

    def body(self, *, admin: bool) -> dict[str, JsonValue]:
        def capability(purpose: str, reason: str) -> dict[str, JsonValue]:
            if reason == "denied" and admin:
                reason = "caller_can_allow"
            usable = self.connected and purpose == "MCP" and reason == "allowed"
            return {
                "purpose": purpose,
                "permitted": reason == "allowed",
                "usable": usable,
                "method": "oauth",
                "needs_reconnect": False,
                "authorization_qualified": True,
                "permission_reason": reason,
                "explanation": None
                if reason == "allowed"
                else {
                    "message": "An admin has not allowed this.",
                    "next_action": "ask_an_admin",
                    "caller_can_change": admin,
                    "why": "org_policy",
                },
            }

        capabilities = [
            capability(purpose, reason)
            for purpose, reason in (("MCP", self.mcp), ("INDEX", self.index))
            if reason is not None
        ]
        return {
            "connector_id": self.connector_id,
            "display_name": self.connector_id.title(),
            "tools_use_indexing_grant": False,
            "capabilities": capabilities,
        }


class FakeConnectorsApi:
    """The connection routes. Each bearer is one caller: an admin or a member, and its scopes."""

    callers: dict[str, tuple[bool, frozenset[str]]] = {
        "sk_admin": (True, frozenset({"tools:write"})),
        "sk_member": (False, frozenset({"tools:write"})),
        "sk_reader": (False, frozenset({"tools:read"})),
    }

    def __init__(self, *, page_size: int = 100) -> None:
        self.page_size = page_size
        self.catalog = [
            FakeConnection("gmail", mcp="allowed", index="denied", connected=True),
            FakeConnection(
                "google-drive", mcp="allowed", index="allowed", connected=False
            ),
            FakeConnection("linear", mcp="denied", index=None, connected=False),
            FakeConnection("sharepoint", mcp=None, index="denied", connected=False),
        ]
        self.requests: dict[UUID, dict[str, JsonValue]] = {}
        #: False answers a request with no consent links, as when one client covers it.
        self.consent_links = True
        #: False is a server from before connected_only, which ignores the parameter.
        self.knows_connected_only = True
        self.asked: set[tuple[str, str]] = set()
        self.params: list[dict[str, str]] = []
        self.bodies: list[JsonValue] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        admin, scopes = self.callers[
            request.headers["Authorization"].removeprefix("Bearer ")
        ]
        self.params.append(dict(request.url.params))
        if request.method != "GET" and "tools:write" not in scopes:
            return httpx.Response(
                403,
                json={
                    "detail": {
                        "reason": "insufficient_scope",
                        "message": "This credential lacks the tools:write scope.",
                        "required": "tools:write",
                    }
                },
            )
        body = json.loads(request.content) if request.content else None
        self.bodies.append(body)
        rest = request.url.path.removeprefix(PATH).strip("/").split("/")
        match request.method, rest:
            case "GET", ["capabilities"]:
                return self._capabilities(request, admin=admin)
            case "POST", ["requests"]:
                return self._connect(body)
            case "GET", ["requests"]:
                return httpx.Response(
                    200,
                    json={
                        "requests": list(self.requests.values()),
                        "next_cursor": None,
                    },
                )
            case "POST", ["requests", request_id, "cancel"]:
                row = self.requests[UUID(request_id)]
                row["state"] = "cancelled"
                return httpx.Response(200, json=row)
            case "POST", ["policy", "requests"]:
                return self._ask(body, admin=admin)
            case "PUT", ["policy"]:
                return self._allow(body, admin=admin)
        return httpx.Response(404, json={"detail": "Not Found"})

    def _capabilities(self, request: httpx.Request, *, admin: bool) -> httpx.Response:
        params = request.url.params
        if "connector_id" in params:
            rows = [c for c in self.catalog if c.connector_id == params["connector_id"]]
        else:
            rows = [c for c in self.catalog if admin or c.mcp == "allowed"]
            if self.knows_connected_only and params.get("connected_only") == "true":
                rows = [c for c in rows if c.connected]
            after = params.get("cursor")
            if after is not None:
                rows = [c for c in rows if c.connector_id > after]
        page = rows[: self.page_size]
        more = len(rows) > self.page_size
        return httpx.Response(
            200,
            json={
                "connectors": [c.body(admin=admin) for c in page],
                "next_cursor": page[-1].connector_id if more else None,
            },
        )

    def _connect(self, body: JsonValue) -> httpx.Response:
        assert isinstance(body, dict)
        request_id = uuid4()
        ready = any(
            c.connected and c.connector_id == body["connector_id"] for c in self.catalog
        )
        row: dict[str, JsonValue] = {
            "id": str(request_id),
            "requested_work_id": body["requested_work_id"],
            "task_reference": "t",
            "connector_id": body["connector_id"],
            "state": "pending",
            "reason": body["reason"],
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "connect_url": f"https://pacific.test/connect/{request_id}",
            "authorization_ready": False,
            "usable_purposes": [],
            "missing_purposes": [] if ready else body.get("purposes") or ["MCP"],
            "grants": [],
            "indexing": {"state": "not_requested"},
        }
        self.requests[request_id] = row
        link = {
            "connect_url": f"https://pacific.test/consent/{request_id}",
            "request_id": str(request_id),
            "connector_ids": [body["connector_id"]],
            "grouping": "single",
        }
        links = [link] if self.consent_links and not ready else []
        return httpx.Response(200, json={**row, "consent_links": links})

    def _ask(self, body: JsonValue, *, admin: bool) -> httpx.Response:
        assert isinstance(body, dict)
        if admin:
            return httpx.Response(
                409,
                json={
                    "detail": {
                        "code": "caller_can_allow",
                        "message": "You can allow this yourself.",
                        "next_step_url": "https://pacific.test/access",
                    }
                },
            )
        key = (str(body["connector_id"]), str(body["purpose"]))
        already = key in self.asked
        self.asked.add(key)
        return httpx.Response(
            200,
            json={
                "notified_admins": 0 if already else 2,
                "already_requested": already,
                "message": "Already asked." if already else "Asked 2 admins.",
            },
        )

    def _allow(self, body: JsonValue, *, admin: bool) -> httpx.Response:
        assert isinstance(body, dict)
        if not admin:
            return httpx.Response(
                403,
                json={"detail": {"reason": "not_admin", "message": "Admins only."}},
            )
        row = next(c for c in self.catalog if c.connector_id == body["connector_id"])
        mode = body["allowed_mode"]
        row.mcp = "allowed" if mode in ("MCP", "BOTH") else "denied"
        return httpx.Response(200, json=row.body(admin=True))


def _service(
    api: FakeConnectorsApi, tmp_path: Path, *, bearer: str
) -> PacificCliConnectorService:
    return PacificCliConnectorService(_client(api.handle, tmp_path, bearer=bearer))


def _ids(
    service: PacificCliConnectorService, *, connected_only: bool = False
) -> list[str]:
    return [
        reply.parsed.connector_id
        for reply in service.connectors(connected_only=connected_only)
    ]


def test_an_admin_lists_every_connector_and_a_member_only_the_ones_allowed(
    tmp_path: Path,
) -> None:
    api = FakeConnectorsApi()

    admin = _ids(_service(api, tmp_path, bearer="sk_admin"))
    member = _ids(_service(api, tmp_path, bearer="sk_member"))

    assert admin == ["gmail", "google-drive", "linear", "sharepoint"]
    assert member == ["gmail", "google-drive"]
    assert api.params[0] == {"limit": "100"}


def test_connected_only_is_sent_and_narrows_the_list(tmp_path: Path) -> None:
    api = FakeConnectorsApi()

    connected = _ids(_service(api, tmp_path, bearer="sk_admin"), connected_only=True)

    assert connected == ["gmail"]
    assert api.params[0]["connected_only"] == "true"


def test_connected_only_holds_against_a_server_that_ignores_it(
    tmp_path: Path,
) -> None:
    """A server without ``connected_only`` answers the whole listing; the CLI still narrows it."""
    api = FakeConnectorsApi()
    api.knows_connected_only = False

    connected = _ids(_service(api, tmp_path, bearer="sk_admin"), connected_only=True)

    assert connected == ["gmail"]


def test_connected_only_pages_past_unconnected_rows_on_a_server_that_ignores_it(
    tmp_path: Path,
) -> None:
    api = FakeConnectorsApi(page_size=1)
    api.knows_connected_only = False
    api.catalog[0].connected = False
    api.catalog[1].connected = True

    connected = _ids(_service(api, tmp_path, bearer="sk_admin"), connected_only=True)

    assert connected == ["google-drive"]
    assert [p.get("cursor") for p in api.params] == [
        None,
        "gmail",
        "google-drive",
        "linear",
    ]


def _capability(
    purpose: str, *, usable: bool = False, needs_reconnect: bool = False
) -> PacificCliConnectionCapability:
    return PacificCliConnectionCapability(
        purpose=purpose,
        permitted=True,
        usable=usable,
        needs_reconnect=needs_reconnect,
        permission_reason="allowed",
    )


@pytest.mark.parametrize(
    ("capabilities", "connected"),
    [
        ([_capability("MCP", usable=True)], True),
        ([_capability("MCP", needs_reconnect=True)], True),
        ([_capability("MCP"), _capability("INDEX", usable=True)], True),
        ([_capability("INDEX", needs_reconnect=True)], True),
        ([_capability("MCP"), _capability("INDEX")], False),
        ([], False),
    ],
    ids=[
        "mcp-usable",
        "mcp-reconnect",
        "index-only",
        "index-reconnect",
        "none",
        "empty",
    ],
)
def test_connected_is_a_usable_or_reconnect_grant_on_any_purpose(
    capabilities: list[PacificCliConnectionCapability], connected: bool
) -> None:
    connector = PacificCliConnector(
        connector_id="c", display_name="C", capabilities=capabilities
    )

    assert connector.connected is connected


def test_the_listing_follows_next_cursor_to_the_last_page(tmp_path: Path) -> None:
    api = FakeConnectorsApi(page_size=1)

    listed = _ids(_service(api, tmp_path, bearer="sk_admin"))

    assert listed == ["gmail", "google-drive", "linear", "sharepoint"]
    assert [p.get("cursor") for p in api.params] == [
        None,
        "gmail",
        "google-drive",
        "linear",
    ]


def test_a_named_connector_is_served_though_the_member_list_leaves_it_out(
    tmp_path: Path,
) -> None:
    api = FakeConnectorsApi()

    reply = _service(api, tmp_path, bearer="sk_member").connector("linear")

    assert reply.parsed.connector_id == "linear"
    assert reply.parsed.capabilities[0].permission_reason == "denied"
    explanation = reply.parsed.capabilities[0].explanation
    assert explanation is not None and explanation.next_action == "ask_an_admin"
    assert (
        isinstance(reply.raw, dict) and reply.raw["tools_use_indexing_grant"] is False
    )


def test_connect_opens_a_request_with_consent_links_and_cancel_ends_it(
    tmp_path: Path,
) -> None:
    api = FakeConnectorsApi()
    service = _service(api, tmp_path, bearer="sk_member")
    work_id = uuid4()

    opened = service.connect(
        PacificCliConnectionRequestCreate(
            requested_work_id=work_id,
            reason="Summarize my inbox",
            connector_id="google-drive",
            purposes=[PacificCliConnectorPurpose.MCP],
        )
    ).parsed
    listed = [reply.parsed.id for reply in service.requests()]
    cancelled = service.cancel(opened.id).parsed

    assert api.bodies[0] == {
        "requested_work_id": str(work_id),
        "reason": "Summarize my inbox",
        "connector_id": "google-drive",
        "purposes": ["MCP"],
    }
    assert [link.connector_ids for link in opened.consent_links] == [["google-drive"]]
    assert listed == [opened.id]
    assert cancelled.state == "cancelled"


def test_asking_an_admin_twice_says_it_was_already_asked(tmp_path: Path) -> None:
    service = _service(FakeConnectorsApi(), tmp_path, bearer="sk_member")
    ask = PacificCliConnectionPolicyRequestCreate(
        connector_id="linear", purpose=PacificCliConnectorPurpose.MCP, reason="Triage"
    )

    first = service.ask_admin(ask).parsed
    second = service.ask_admin(ask).parsed

    assert (first.already_requested, first.notified_admins) == (False, 2)
    assert (second.already_requested, second.notified_admins) == (True, 0)


def test_a_connection_refusal_shows_its_code_message_and_next_step(
    tmp_path: Path,
) -> None:
    service = _service(FakeConnectorsApi(), tmp_path, bearer="sk_admin")

    with pytest.raises(PacificCliApiError) as raised:
        service.ask_admin(
            PacificCliConnectionPolicyRequestCreate(
                connector_id="linear",
                purpose=PacificCliConnectorPurpose.MCP,
                reason="Triage",
            )
        )

    assert raised.value.status_code == 409
    assert str(raised.value.message) == (
        "409 caller_can_allow: You can allow this yourself.\n"
        "  Next: https://pacific.test/access"
    )


def test_an_admin_allows_a_connector_and_a_member_cannot(tmp_path: Path) -> None:
    api = FakeConnectorsApi()
    allow = PacificCliConnectorPolicyReplacement(
        connector_id="linear", allowed_mode=PacificCliConnectorAllowedMode.MCP
    )

    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path, bearer="sk_member").allow(allow)
    allowed = _service(api, tmp_path, bearer="sk_admin").allow(allow).parsed

    assert refused.value.status_code == 403
    assert "not_admin" in refused.value.message
    assert allowed.capabilities[0].permission_reason == "allowed"
    assert api.bodies[-1] == {"connector_id": "linear", "allowed_mode": "MCP"}


def test_a_read_only_credential_is_told_which_scope_it_lacks(tmp_path: Path) -> None:
    service = _service(FakeConnectorsApi(), tmp_path, bearer="sk_reader")

    with pytest.raises(PacificCliApiError) as raised:
        service.cancel(uuid4())

    assert "pacific login --scope tools:write" in raised.value.message
