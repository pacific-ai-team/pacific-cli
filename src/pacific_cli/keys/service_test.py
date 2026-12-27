"""Key commands: the profile's own session first, then a one-off keys:manage sign-in that is revoked after.

The fake server refuses the way the real ``/public/v1/keys`` routes do:
an API key is never a key manager, a session that did not ask for keys:manage
cannot list, one approved too long ago cannot create, and a mint that names
scopes is a 422 (a key carries none: it acts as its owner).
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from click.testing import CliRunner
from pydantic import JsonValue, SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliBrowserOpener,
    PacificCliError,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
    PacificCliProbe,
    PacificCliSignedIn,
)
from pacific_cli.keys.commands import keys_group
from pacific_cli.keys.service import PacificCliKeyService
from pacific_cli.keys.types import (
    PacificCliKeyId,
    PacificCliKeyLifetime,
    PacificCliKeyRefusal,
)

BASE = "http://pacific.test"
ME = UUID("0190a1b2-0000-7000-8000-000000000001")
#: ``MINT_PAT_SCOPES_REFUSED``, as the mint route's validator says it.
SCOPES_REFUSED = (
    "A key carries no scopes: it acts as you. To give a key less than you can "
    "do, create an agent identity, allow it what the key needs, and mint the "
    "key for it."
)


def _session(
    access: str, *, expires_in: timedelta = timedelta(hours=1)
) -> PacificCliOAuthCredential:
    return PacificCliOAuthCredential(
        access_token=SecretStr(access),
        refresh_token=SecretStr(f"refresh-{access}"),
        expires_at=datetime.now(UTC) + expires_in,
        client_id=PacificCliOAuthClientId("client"),
        issuer=BASE,
        token_endpoint=f"{BASE}/v1/mcp/oauth/token",
        revocation_endpoint=f"{BASE}/v1/mcp/oauth/revoke",
        resource=f"{BASE}/public/v1",
    )


def _refusal(reason: str, status: int = 403) -> httpx.Response:
    return httpx.Response(
        status, json={"detail": {"reason": reason, "message": f"refused: {reason}"}}
    )


class FakeKeysApi:
    """The key routes. Each bearer is one kind of caller."""

    #: Sessions the server treats as fresh keys:manage sign-ins.
    managers: frozenset[str] = frozenset(
        {"pacific_oat_one_off", "pacific_oat_stored_manager"}
    )
    #: A keys:manage sign-in from hours ago: may list, may not create.
    stale: frozenset[str] = frozenset({"pacific_oat_stored_stale"})

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        #: Each body a mint was sent with.
        self.minted: list[JsonValue] = []
        self.key_limit_reached = False
        #: What the broker's token endpoint answers a refresh with.
        self.refresh_answer = httpx.Response(400, json={"error": "invalid_grant"})
        #: Bearers the server takes for something other than a browser session.
        self.non_sessions: frozenset[str] = frozenset()
        #: Sessions the server no longer finds live.
        self.inactive: frozenset[str] = frozenset()

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/mcp/oauth/token":
            return self.refresh_answer
        bearer = request.headers["Authorization"].removeprefix("Bearer ")
        # The raw path, as sent: url.path is already percent-decoded.
        self.calls.append((request.method, request.url.raw_path.decode(), bearer))
        if request.url.path == "/public/v1/test-read":
            return httpx.Response(
                200,
                json={
                    "id": "r",
                    "data": {
                        "ok": True,
                        "auth_type": "oauth",
                        "user_id": str(ME),
                        "agent_identity_id": None,
                    },
                },
            )
        if not bearer.startswith("pacific_oat_") or bearer in self.non_sessions:
            return _refusal("browser_session_required")
        if bearer in self.inactive:
            return _refusal("session_inactive", status=401)
        if bearer not in self.managers | self.stale:
            return _refusal("key_management_not_granted")
        creating = request.method == "POST"
        if creating and bearer in self.stale:
            return _refusal("sign_in_again")
        if request.url.path == "/public/v1/keys" and creating:
            body = json.loads(request.content)
            self.minted.append(body)
            if "scopes" in body:
                return httpx.Response(
                    422,
                    json={
                        "detail": [
                            {
                                "type": "value_error",
                                "loc": ["body"],
                                "msg": f"Value error, {SCOPES_REFUSED}",
                            }
                        ]
                    },
                )
            if self.key_limit_reached:
                return httpx.Response(
                    409, json={"detail": {"reason": "key_limit_reached"}}
                )
            return httpx.Response(201, json=self._key(token="pacific_sk_live_new"))
        if request.url.path == "/public/v1/keys":
            return httpx.Response(200, json={"data": [self._key()]})
        return httpx.Response(404, json={"detail": "Not Found"})

    @staticmethod
    def _key(**extra: JsonValue) -> dict[str, JsonValue]:
        return {
            "key_id": "api_key_1",
            "token_prefix": "pacific_sk_live_n",
            "name": "CI",
            "created_at": "2026-11-26T10:00:00Z",
            "expires_at": None,
            **extra,
        }


class FakeSignIn(PacificCliOAuthService):
    """The browser sign-in, without the browser: records what it was asked for."""

    def __init__(self, http: httpx.Client, *, settings: PacificCliSettings) -> None:
        super().__init__(http, settings=settings)
        #: Whether each sign-in asked for keys:manage.
        self.asked_for: list[bool] = []
        self.revoked: list[str] = []
        self.revocation_fails = False

    def login(
        self,
        base_url: str,
        *,
        manage_keys: bool,
        open_browser: PacificCliBrowserOpener,
    ) -> PacificCliSignedIn:
        del base_url, open_browser
        self.asked_for.append(manage_keys)
        return PacificCliSignedIn(
            credential=_session("pacific_oat_one_off"),
            probe=PacificCliProbe(auth_type="oauth", user_id=ME),
        )

    def revoke(self, credential: PacificCliOAuthCredential) -> bool:
        if self.revocation_fails:
            raise PacificCliError("revocation endpoint unavailable")
        self.revoked.append(credential.access_token.get_secret_value())
        return True


@pytest.fixture
def api() -> FakeKeysApi:
    return FakeKeysApi()


def _runtime(
    tmp_path: Path,
    api: FakeKeysApi,
    *,
    credential: PacificCliApiKeyCredential | PacificCliOAuthCredential,
) -> tuple[PacificCliRuntime, FakeSignIn]:
    settings = PacificCliSettings(config_dir=tmp_path)
    http = httpx.Client(transport=httpx.MockTransport(api.handle))
    runtime = PacificCliRuntime(
        settings,
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=http,
        requested_profile=None,
    )
    runtime.profiles.add("work", base_url=BASE, make_current=True)
    runtime.profiles.save_credential("work", credential=credential)
    sign_in = FakeSignIn(http, settings=settings)
    runtime.oauth = sign_in
    return runtime, sign_in


def _keys(
    tmp_path: Path,
    api: FakeKeysApi,
    *,
    credential: PacificCliApiKeyCredential | PacificCliOAuthCredential,
) -> tuple[PacificCliKeyService, FakeSignIn, list[str]]:
    runtime, sign_in = _runtime(tmp_path, api, credential=credential)
    notices: list[str] = []

    def never_opened(*, url: str) -> None:
        raise AssertionError(f"FakeSignIn opens no browser: {url}")

    service = PacificCliKeyService(
        runtime, open_browser=never_opened, notify=notices.append
    )
    return service, sign_in, notices


def test_a_session_that_may_manage_keys_is_used_as_it_is(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    service, sign_in, _ = _keys(
        tmp_path, api, credential=_session("pacific_oat_stored_manager")
    )

    created = service.create_key(
        name="CI",
        lifetime=PacificCliKeyLifetime.NINETY_DAYS,
    )

    assert created.token == "pacific_sk_live_new"
    assert api.minted == [{"name": "CI", "expires_in": "90d"}], "no scopes"
    assert sign_in.asked_for == []
    assert [bearer for _, _, bearer in api.calls] == ["pacific_oat_stored_manager"]


def test_an_api_key_profile_signs_in_once_and_revokes_it_after(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    service, sign_in, notices = _keys(
        tmp_path,
        api,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_ci")),
    )

    listed = service.list_keys()

    assert [key.key_id for key in listed.data] == ["api_key_1"]
    assert sign_in.asked_for == [True], "a one-off sign-in asks for keys:manage"
    assert sign_in.revoked == ["pacific_oat_one_off"]
    assert [bearer for _, _, bearer in api.calls] == ["pacific_oat_one_off"], (
        "the API key is never sent to a key route"
    )
    assert "never with a key" in notices[0]


def test_a_stale_session_is_retried_with_a_fresh_sign_in(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    service, sign_in, notices = _keys(
        tmp_path, api, credential=_session("pacific_oat_stored_stale")
    )

    created = service.create_key(
        name=None,
        lifetime=PacificCliKeyLifetime.THIRTY_DAYS,
    )

    assert created.key_id == "api_key_1"
    assert [bearer for _, _, bearer in api.calls] == [
        "pacific_oat_stored_stale",
        "pacific_oat_one_off",
    ]
    assert "refused: sign_in_again" in notices[0]
    assert sign_in.revoked == ["pacific_oat_one_off"]


def test_an_ended_session_falls_back_to_the_one_off_sign_in(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    """Expired, and the broker refuses to renew it: the same as being signed out."""
    service, sign_in, notices = _keys(
        tmp_path,
        api,
        credential=_session("pacific_oat_ended", expires_in=-timedelta(minutes=5)),
    )

    listed = service.list_keys()

    assert [key.key_id for key in listed.data] == ["api_key_1"]
    assert sign_in.asked_for == [True]
    assert sign_in.revoked == ["pacific_oat_one_off"]
    assert "session has ended" in notices[0]
    assert [bearer for _, _, bearer in api.calls] == ["pacific_oat_one_off"], (
        "the ended session's token is never sent"
    )


def test_a_broker_outage_during_renewal_is_not_taken_for_an_ended_session(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    api.refresh_answer = httpx.Response(503, text="unavailable")
    service, sign_in, _ = _keys(
        tmp_path,
        api,
        credential=_session("pacific_oat_ended", expires_in=-timedelta(minutes=5)),
    )

    with pytest.raises(PacificCliError, match="503"):
        service.list_keys()
    assert sign_in.asked_for == []


def test_a_refusal_that_is_not_about_signing_in_is_not_retried(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    api.key_limit_reached = True
    service, sign_in, _ = _keys(
        tmp_path, api, credential=_session("pacific_oat_stored_manager")
    )

    with pytest.raises(PacificCliApiError) as refused:
        service.create_key(
            name=None,
            lifetime=PacificCliKeyLifetime.SEVEN_DAYS,
        )

    assert refused.value.status_code == 409
    assert sign_in.asked_for == []


def test_a_failed_revocation_does_not_hide_the_new_key(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    service, sign_in, notices = _keys(
        tmp_path,
        api,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_ci")),
    )
    sign_in.revocation_fails = True

    created = service.create_key(
        name="CI",
        lifetime=PacificCliKeyLifetime.THIRTY_DAYS,
    )

    assert created.token == "pacific_sk_live_new"
    assert "could not be revoked" in notices[-1]


def test_the_key_id_is_sent_in_the_path(tmp_path: Path, api: FakeKeysApi) -> None:
    service, _, _ = _keys(
        tmp_path, api, credential=_session("pacific_oat_stored_manager")
    )

    with pytest.raises(PacificCliApiError):
        service.revoke_key(PacificCliKeyId("api key/1"))

    assert api.calls[-1][:2] == ("DELETE", "/public/v1/keys/api%20key%2F1")


def test_create_refuses_a_scope_before_sending_anything(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    runtime, sign_in = _runtime(
        tmp_path, api, credential=_session("pacific_oat_stored_manager")
    )

    result = CliRunner().invoke(
        keys_group, ["create", "-s", "documents:write", "--name", "CI"], obj=runtime
    )

    assert result.exit_code == 2
    assert "A key carries no scopes: it acts as you" in result.output
    assert "agent identity's key" in result.output
    assert api.calls == [] and sign_in.asked_for == []


def test_create_prints_the_key_once_with_no_scopes(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    runtime, _ = _runtime(
        tmp_path, api, credential=_session("pacific_oat_stored_manager")
    )

    result = CliRunner().invoke(
        keys_group, ["create", "--name", "CI", "--expires", "7d"], obj=runtime
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "pacific_sk_live_new"
    assert "Key api_key_1, expires never." in result.stderr
    assert api.minted == [{"name": "CI", "expires_in": "7d"}]


def test_an_agent_key_in_the_environment_never_stands_in_for_a_browser_sign_in(
    tmp_path: Path, api: FakeKeysApi
) -> None:
    """``PACIFIC_API_KEY`` holding an agent identity's key: never sent to a key route."""
    settings = PacificCliSettings(config_dir=tmp_path)
    http = httpx.Client(transport=httpx.MockTransport(api.handle))
    runtime = PacificCliRuntime(
        settings,
        environment=PacificCliEnvironment(
            profile=None, api_key=SecretStr("pacific_sk_agent_key"), base_url=BASE
        ),
        http=http,
        requested_profile=None,
    )
    sign_in = FakeSignIn(http, settings=settings)
    runtime.oauth = sign_in
    notices: list[str] = []
    service = PacificCliKeyService(
        runtime, open_browser=lambda *, url: None, notify=notices.append
    )

    service.list_keys()

    assert sign_in.asked_for == [True]
    assert [bearer for _, _, bearer in api.calls] == ["pacific_oat_one_off"]
    assert "never with a key" in notices[0]


@pytest.mark.parametrize(
    "reason",
    ["browser_session_required", "key_management_not_granted", "session_inactive"],
)
def test_a_key_route_refusal_is_reported_with_the_servers_reason(
    tmp_path: Path, api: FakeKeysApi, reason: str
) -> None:
    """A one-off sign-in the server refuses as a key manager: its reason, not a retry."""
    service, sign_in, _ = _keys(
        tmp_path,
        api,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("pacific_sk_mine")),
    )
    api.managers = frozenset()
    api.stale = frozenset()
    sign_in_session = "pacific_oat_one_off"
    if reason == "browser_session_required":
        api.non_sessions = frozenset({sign_in_session})
    elif reason == "session_inactive":
        api.inactive = frozenset({sign_in_session})

    with pytest.raises(PacificCliApiError) as refused:
        service.list_keys()

    assert f"{reason}: refused: {reason}" in refused.value.message
    assert sign_in.asked_for == [True], "signed in once, not again"
    assert "pacific_sk_mine" not in refused.value.format_message()
