"""Dummy users: what an administrator, a member, an agent and an under-scoped key each get back.

The fake server checks in the order the real ``/public/v1/admin/dummy-users``
routes do: an agent credential is refused first, then a credential without the
route's ``admin:*`` scope, then a person who is not a current administrator.
"""

import json
import re
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import JsonValue, SecretStr

from pacific_cli.admin.service import PacificCliDummyUserService
from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
)

BASE = "http://pacific.test"
PATH = "/public/v1/admin/dummy-users"
#: ``DUMMY_USER_EMAIL_LOCAL_PART_PATTERN``, as the server validates it.
LOCAL_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,56}$")


class FakeDummyUsersApi:
    """The dummy-user routes. Each bearer is one caller: (scopes, administrator, agent)."""

    callers: dict[str, tuple[frozenset[str], bool, bool]] = {
        "sk_admin": (frozenset({"admin:write"}), True, False),
        "sk_admin_reader": (frozenset({"admin:read"}), True, False),
        "sk_admin_docs": (frozenset({"documents:write"}), True, False),
        "pacific_oat_full": (frozenset({"*"}), True, False),
        "sk_member": (frozenset({"admin:write"}), False, False),
        "sk_agent": (frozenset({"*"}), True, True),
    }

    def __init__(self, *, cap: int = 50) -> None:
        self.cap = cap
        self.routes_exist = True
        self.dummies: dict[UUID, dict[str, JsonValue]] = {}
        self.local_parts: dict[UUID, str] = {}
        self.calls: list[tuple[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if not self.routes_exist or not request.url.path.startswith(PATH):
            return httpx.Response(404, json={"detail": "Not Found"})
        scopes, admin, agent = self.callers[
            request.headers["Authorization"].removeprefix("Bearer ")
        ]
        if agent:
            return self._error(
                403,
                "forbidden",
                "Agent credentials cannot change policy; switch to yourself and try again",
            )
        needed = "admin:read" if request.method == "GET" else "admin:write"
        held = scopes | ({"admin:read"} if "admin:write" in scopes else set())
        if "*" not in held and needed not in held:
            return httpx.Response(
                403,
                json={
                    "detail": {
                        "reason": "insufficient_scope",
                        "message": f"This credential lacks the {needed} scope.",
                        "required": needed,
                        "tool": "createDummyUser",
                    }
                },
            )
        if not admin:
            return self._error(
                403, "forbidden", "This needs a current organization administrator"
            )
        rest = request.url.path.removeprefix(PATH)
        match request.method, rest:
            case "GET", "":
                return httpx.Response(200, json={"data": list(self.dummies.values())})
            case "POST", "":
                return self._create(json.loads(request.content))
            case "DELETE", "":
                removed = [str(user_id) for user_id in self.dummies]
                self.dummies.clear()
                return httpx.Response(200, json={"removed": removed})
            case "DELETE", _:
                user_id = UUID(rest.removeprefix("/"))
                if self.dummies.pop(user_id, None) is None:
                    return self._error(
                        404,
                        "not_found",
                        "No live dummy user with this id in your organization",
                    )
                return httpx.Response(200, json={"removed": [str(user_id)]})
        return httpx.Response(405)

    def _create(self, body: dict[str, str]) -> httpx.Response:
        assert set(body) == {"name", "email_local_part"}, body
        assert LOCAL_PART.match(body["email_local_part"]), body
        for user_id, dummy in self.dummies.items():
            if dummy["name"] == body["name"]:
                if self.local_parts[user_id] == body["email_local_part"]:
                    return httpx.Response(200, json=dummy)
                return self._error(
                    409,
                    "already_exists",
                    "A dummy user with this name has another address",
                )
        if len(self.dummies) >= self.cap:
            return self._error(
                409,
                "dummy_user_limit",
                "Your organization has as many dummy users as it may hold; remove one first",
            )
        user_id = uuid4()
        self.local_parts[user_id] = body["email_local_part"]
        self.dummies[user_id] = {
            "user_id": str(user_id),
            "name": body["name"],
            "email": f"{body['email_local_part']}-3f9a1c@acme.com",
            "created_at": "2026-12-02T00:00:00Z",
        }
        return httpx.Response(201, json=self.dummies[user_id])

    @staticmethod
    def _error(status: int, error: str, message: str) -> httpx.Response:
        return httpx.Response(status, json={"error": error, "message": message})


@pytest.fixture
def api() -> FakeDummyUsersApi:
    return FakeDummyUsersApi()


def _service(
    api: FakeDummyUsersApi, tmp_path: Path, *, bearer: str = "sk_admin"
) -> PacificCliDummyUserService:
    settings = PacificCliSettings(config_dir=tmp_path)
    http = httpx.Client(transport=httpx.MockTransport(api.handle))
    return PacificCliDummyUserService(
        PacificCliApiClient(
            PacificCliResolvedProfile(
                name=None,
                source=PacificCliProfileSource.ENVIRONMENT_ONLY,
                base_url=BASE,
                credential=PacificCliApiKeyCredential(api_key=SecretStr(bearer)),
                credential_from_environment=True,
            ),
            http=http,
            profiles=PacificCliProfileService(
                settings,
                environment=PacificCliEnvironment(
                    profile=None, api_key=None, base_url=None
                ),
            ),
            oauth=PacificCliOAuthService(http, settings=settings),
            settings=settings,
        )
    )


def test_create_derives_the_address_and_a_rerun_gets_the_same_dummy(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    dummies = _service(api, tmp_path)

    first = dummies.create(name="Test Analyst", email_local_part=None)
    again = dummies.create(name="Test Analyst", email_local_part=None)

    assert first.created and not again.created
    assert first.dummy == again.dummy
    assert first.dummy.email == "test-analyst-3f9a1c@acme.com"
    assert len(api.dummies) == 1


def test_the_same_name_at_another_address_is_refused(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    dummies = _service(api, tmp_path)
    dummies.create(name="Test Analyst", email_local_part=None)

    with pytest.raises(PacificCliApiError) as refused:
        dummies.create(name="Test Analyst", email_local_part="analyst")

    assert refused.value.message == (
        "409 already_exists: A dummy user with this name has another address"
    )


@pytest.mark.parametrize(
    ("name", "local_part"),
    [
        ("Test Analyst", "test-analyst"),
        ("  J.R. Smith (Legal)!! ", "j.r.-smith-legal"),
        ("-- dummy+1 --", "dummy+1"),
        ("x" * 56 + " y", "x" * 56),
    ],
)
def test_a_derived_address_is_one_the_server_takes(name: str, local_part: str) -> None:
    derived = PacificCliDummyUserService.local_part_for(name)

    assert derived == local_part
    assert LOCAL_PART.match(derived)


def test_a_name_with_nothing_to_make_an_address_from_asks_for_one(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliError, match="pass --email"):
        _service(api, tmp_path).create(name="!!!", email_local_part=None)

    assert api.calls == []


def test_a_full_access_sign_in_holds_the_admin_scopes(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    dummies = _service(api, tmp_path, bearer="pacific_oat_full")

    created = dummies.create(name="Test Analyst", email_local_part=None)

    assert [dummy.user_id for dummy in dummies.list_dummies().data] == [
        created.dummy.user_id
    ]


def test_admin_read_lists_but_cannot_create(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    reader = _service(api, tmp_path, bearer="sk_admin_reader")

    assert reader.list_dummies().data == []
    with pytest.raises(PacificCliApiError) as refused:
        reader.create(name="Test Analyst", email_local_part=None)

    assert refused.value.status_code == 403
    assert "403 insufficient_scope: This credential lacks the admin:write scope." in (
        refused.value.message
    )
    assert "pacific auth login --scope admin:write" in refused.value.message
    assert "pacific keys create -s admin:write" in refused.value.message
    assert api.dummies == {}


def test_a_key_without_admin_scopes_is_told_which_one_it_lacks(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path, bearer="sk_admin_docs").list_dummies()

    assert "does not hold admin:read" in refused.value.message


@pytest.mark.parametrize(
    ("bearer", "message"),
    [
        ("sk_member", "403 forbidden: This needs a current organization administrator"),
        ("sk_agent", "403 forbidden: Agent credentials cannot change policy"),
    ],
)
def test_only_an_administrator_in_person_creates_one(
    api: FakeDummyUsersApi, tmp_path: Path, bearer: str, message: str
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path, bearer=bearer).create(
            name="Test Analyst", email_local_part=None
        )

    assert refused.value.message.startswith(message)
    assert api.dummies == {}


def test_a_full_organization_says_how_to_make_room(tmp_path: Path) -> None:
    api = FakeDummyUsersApi(cap=1)
    dummies = _service(api, tmp_path)
    dummies.create(name="One", email_local_part=None)

    with pytest.raises(PacificCliApiError) as refused:
        dummies.create(name="Two", email_local_part=None)

    assert refused.value.message.startswith("409 dummy_user_limit:")
    assert "pacific admin dummy-users remove" in refused.value.message


def test_a_server_without_the_routes_says_so(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    api.routes_exist = False

    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path).list_dummies()

    assert "predates them" in refused.value.message


def test_dummies_are_named_by_id_email_or_name_and_listed_once(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    dummies = _service(api, tmp_path)
    analyst = dummies.create(name="Test Analyst", email_local_part=None).dummy
    banker = dummies.create(name="Test Banker", email_local_part=None).dummy
    partner = dummies.create(name="Test Partner", email_local_part=None).dummy
    api.calls.clear()

    ids = dummies.dummy_ids(
        [str(analyst.user_id), "TEST-BANKER-3f9a1c@acme.com", "test partner"]
    )

    assert ids == [analyst.user_id, banker.user_id, partner.user_id]
    assert api.calls == [("GET", PATH)]


def test_a_reference_that_matches_no_dummy_removes_nothing(
    api: FakeDummyUsersApi, tmp_path: Path
) -> None:
    dummies = _service(api, tmp_path)
    dummies.create(name="Test Analyst", email_local_part=None)

    with pytest.raises(PacificCliError, match="no dummy users match 'Alice'"):
        dummies.dummy_ids(["Test Analyst", "Alice"])

    assert len(api.dummies) == 1


def test_remove_one_then_all(api: FakeDummyUsersApi, tmp_path: Path) -> None:
    dummies = _service(api, tmp_path)
    analyst = dummies.create(name="Test Analyst", email_local_part=None).dummy
    banker = dummies.create(name="Test Banker", email_local_part=None).dummy

    assert dummies.remove(analyst.user_id).removed == [analyst.user_id]
    with pytest.raises(PacificCliApiError) as missing:
        dummies.remove(analyst.user_id)
    assert dummies.remove_all().removed == [banker.user_id]

    assert missing.value.message.startswith("404 not_found:")
    assert api.dummies == {}
