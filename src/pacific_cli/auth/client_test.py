import threading
import time
from datetime import UTC, datetime, timedelta
from http import HTTPMethod
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
    PacificCliSessionEndedError,
    PacificCliUploadPart,
)

BASE = "http://pacific.test"
TOKEN_ENDPOINT = f"{BASE}/v1/mcp/oauth/token"


class FakeServer:
    """The public API plus the broker's refresh grant, which rotates."""

    def __init__(self) -> None:
        self.live_access = "pacific_oat_live"
        self.live_refresh = "refresh-1"
        self.bearers: list[str] = []
        self.bodies: list[bytes] = []
        self.refreshes = 0
        self.next_status: int | None = None
        #: Answered once, in place of whatever the route would say.
        self.next_response: httpx.Response | None = None
        #: How long a refresh takes, to hold two commands inside it at once.
        self.refresh_delay = timedelta()

    def handle(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_ENDPOINT:
            form = dict(httpx.QueryParams(request.content.decode()))
            time.sleep(self.refresh_delay.total_seconds())
            if form["refresh_token"] != self.live_refresh:
                # As the broker does: a spent refresh token is reuse, and the
                # whole session dies with it.
                self.live_refresh = "revoked"
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.refreshes += 1
            self.live_access = f"pacific_oat_{self.refreshes}"
            self.live_refresh = f"refresh-{self.refreshes + 1}"
            return httpx.Response(
                200,
                json={
                    "access_token": self.live_access,
                    "token_type": "bearer",
                    "expires_in": 3600,
                    "refresh_token": self.live_refresh,
                },
            )
        bearer = request.headers["Authorization"].removeprefix("Bearer ")
        self.bearers.append(bearer)
        if request.url.path == "/public/v1/ingest":
            self.bodies.append(request.read())
        if self.next_response is not None:
            response, self.next_response = self.next_response, None
            return response
        if self.next_status is not None:
            status, self.next_status = self.next_status, None
            return httpx.Response(
                status, json={"error": "forbidden", "message": "Needs an administrator"}
            )
        if bearer not in (self.live_access, "sk_live_key"):
            return httpx.Response(401, json={"detail": "Invalid token"})
        return httpx.Response(200, json={"ok": True})


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


def _client(
    tmp_path: Path,
    server: FakeServer,
    *,
    credential: PacificCliApiKeyCredential | PacificCliOAuthCredential | None,
) -> tuple[PacificCliApiClient, PacificCliProfileService]:
    settings = PacificCliSettings(config_dir=tmp_path)
    profiles = PacificCliProfileService(
        settings,
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
    )
    profiles.add("local", base_url=BASE, make_current=True)
    if credential is not None:
        profiles.save_credential("local", credential=credential)
    http = httpx.Client(transport=httpx.MockTransport(server.handle))
    client = PacificCliApiClient(
        profiles.resolve(None),
        http=http,
        profiles=profiles,
        oauth=PacificCliOAuthService(http, settings=settings),
        settings=settings,
    )
    return client, profiles


def _another_command(tmp_path: Path, server: FakeServer) -> PacificCliApiClient:
    """A second command on the same profile: its own process-like handles, the same files."""
    settings = PacificCliSettings(config_dir=tmp_path)
    profiles = PacificCliProfileService(
        settings,
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
    )
    http = httpx.Client(transport=httpx.MockTransport(server.handle))
    return PacificCliApiClient(
        profiles.resolve(None),
        http=http,
        profiles=profiles,
        oauth=PacificCliOAuthService(http, settings=settings),
        settings=settings,
    )


def _session(
    *, access: str, refresh: str, expires_in: timedelta
) -> PacificCliOAuthCredential:
    return PacificCliOAuthCredential(
        access_token=SecretStr(access),
        refresh_token=SecretStr(refresh),
        expires_at=datetime.now(UTC) + expires_in,
        client_id=PacificCliOAuthClientId("client"),
        issuer=BASE,
        token_endpoint=TOKEN_ENDPOINT,
        revocation_endpoint=None,
        resource=f"{BASE}/public/v1",
    )


def test_an_api_key_is_sent_as_the_bearer(tmp_path: Path, server: FakeServer) -> None:
    client, _ = _client(
        tmp_path,
        server,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_key")),
    )

    client.request(HTTPMethod.GET, path="/public/v1/test-read")

    assert server.bearers == ["sk_live_key"]


def test_a_session_about_to_expire_is_refreshed_first_and_saved(
    tmp_path: Path, server: FakeServer
) -> None:
    stale = _session(
        access="pacific_oat_old", refresh="refresh-1", expires_in=timedelta(seconds=10)
    )
    client, profiles = _client(tmp_path, server, credential=stale)

    client.request(HTTPMethod.GET, path="/public/v1/test-read")

    assert server.bearers == ["pacific_oat_1"], "the stale token is never sent"
    saved = profiles.credentials().profiles["local"]
    assert isinstance(saved, PacificCliOAuthCredential)
    assert saved.refresh_token.get_secret_value() == "refresh-2", (
        "the rotated token is kept"
    )


def test_a_session_another_command_renewed_is_used_not_renewed_again(
    tmp_path: Path, server: FakeServer
) -> None:
    """Both commands loaded the same expiring session; only one may spend its refresh token."""
    stale = _session(
        access="pacific_oat_old", refresh="refresh-1", expires_in=timedelta(seconds=10)
    )
    first, profiles = _client(tmp_path, server, credential=stale)
    second = _another_command(tmp_path, server)

    first.request(HTTPMethod.GET, path="/public/v1/test-read")
    second.request(HTTPMethod.GET, path="/public/v1/test-read")

    assert server.refreshes == 1
    assert server.bearers == ["pacific_oat_1", "pacific_oat_1"]
    saved = profiles.credentials().profiles["local"]
    assert isinstance(saved, PacificCliOAuthCredential)
    assert saved.refresh_token.get_secret_value() == "refresh-2"


def test_two_commands_renewing_at_once_spend_the_refresh_token_once(
    tmp_path: Path, server: FakeServer
) -> None:
    server.refresh_delay = timedelta(milliseconds=200)
    stale = _session(
        access="pacific_oat_old", refresh="refresh-1", expires_in=timedelta(seconds=10)
    )
    first, _ = _client(tmp_path, server, credential=stale)
    second = _another_command(tmp_path, server)
    together = threading.Barrier(2)
    failures: list[Exception] = []

    def run(client: PacificCliApiClient) -> None:
        together.wait()
        try:
            client.request(HTTPMethod.GET, path="/public/v1/test-read")
        except Exception as exc:  # noqa: BLE001 -- collected and asserted below
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(c,)) for c in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert server.refreshes == 1
    assert server.live_refresh == "refresh-2", "the session was never revoked"


def test_a_profile_signed_out_mid_command_is_a_session_that_ended(
    tmp_path: Path, server: FakeServer
) -> None:
    stale = _session(
        access="pacific_oat_old", refresh="refresh-1", expires_in=timedelta(seconds=10)
    )
    client, profiles = _client(tmp_path, server, credential=stale)
    profiles.clear_credential("local")

    with pytest.raises(PacificCliSessionEndedError, match="signed out"):
        client.request(HTTPMethod.GET, path="/public/v1/test-read")
    assert server.refreshes == 0


def test_a_401_refreshes_and_retries_once(tmp_path: Path, server: FakeServer) -> None:
    revoked_early = _session(
        access="pacific_oat_revoked", refresh="refresh-1", expires_in=timedelta(hours=1)
    )
    client, _ = _client(tmp_path, server, credential=revoked_early)

    client.request(HTTPMethod.GET, path="/public/v1/test-read")

    assert server.bearers == ["pacific_oat_revoked", "pacific_oat_1"]


def test_an_upload_retried_after_a_401_sends_the_whole_file_again(
    tmp_path: Path, server: FakeServer
) -> None:
    revoked_early = _session(
        access="pacific_oat_revoked", refresh="refresh-1", expires_in=timedelta(hours=1)
    )
    client, _ = _client(tmp_path / "config", server, credential=revoked_early)
    deck = tmp_path / "deck.pdf"
    deck.write_bytes(b"%PDF-1.4 every byte of the deck")

    client.request(
        HTTPMethod.POST,
        path="/public/v1/ingest",
        files=[PacificCliUploadPart(field="file", path=deck)],
    )

    assert server.bearers == ["pacific_oat_revoked", "pacific_oat_1"]
    assert len(server.bodies) == 2
    assert all(b"%PDF-1.4 every byte of the deck" in body for body in server.bodies)


def test_a_refusal_carries_the_servers_reason(
    tmp_path: Path, server: FakeServer
) -> None:
    client, _ = _client(
        tmp_path,
        server,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_key")),
    )
    server.next_status = 403

    with pytest.raises(
        PacificCliApiError,
        match="403 Forbidden from PUT /public/v1/policy/permission-policies/x: "
        "forbidden - Needs an administrator",
    ):
        client.request(HTTPMethod.PUT, path="/public/v1/policy/permission-policies/x")


def test_a_signed_out_profile_says_how_to_sign_in(
    tmp_path: Path, server: FakeServer
) -> None:
    client, _ = _client(tmp_path, server, credential=None)

    with pytest.raises(PacificCliError, match="pacific login"):
        client.request(HTTPMethod.GET, path="/public/v1/test-read")


@pytest.mark.parametrize(
    "stored",
    [
        "pbpaste | pacific -p prod auth set-key --stdin\npacific auth status",
        "sk_live_key\n",
        "",
    ],
)
def test_a_stored_key_that_is_not_one_key_is_refused_without_being_printed(
    tmp_path: Path, server: FakeServer, stored: str
) -> None:
    """A key saved by an older CLI from a pasted block: never sent, never echoed."""
    client, _ = _client(
        tmp_path,
        server,
        credential=PacificCliApiKeyCredential(api_key=SecretStr(stored)),
    )

    with pytest.raises(PacificCliError) as refused:
        client.request(HTTPMethod.GET, path="/public/v1/test-read")

    assert "is not one API key" in refused.value.message
    assert "auth set-key" in refused.value.message
    assert not stored or stored.strip() not in refused.value.message
    assert server.bearers == []


def test_a_proxy_timeout_page_is_its_title_and_names_the_request(
    tmp_path: Path, server: FakeServer
) -> None:
    client, _ = _client(
        tmp_path,
        server,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_key")),
    )
    server.next_response = httpx.Response(
        524,
        text="<!DOCTYPE html><html><head>\n<title>pacific.app | 524: A timeout "
        "occurred</title></head><body><div>much more</div></body></html>",
        headers={"content-type": "text/html; charset=UTF-8"},
    )

    with pytest.raises(PacificCliApiError) as refused:
        client.request(HTTPMethod.GET, path="/public/v1/documents")

    assert refused.value.message == (
        "524 from GET /public/v1/documents: pacific.app | 524: A timeout occurred"
    )


def test_a_structured_refusal_is_its_reason_message_and_request_id(
    tmp_path: Path, server: FakeServer
) -> None:
    client, _ = _client(
        tmp_path,
        server,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_key")),
    )
    server.next_response = httpx.Response(
        403,
        json={
            "detail": {
                "reason": "agent_credential_refused",
                "message": "An agent identity's credential cannot administer the organization.",
            }
        },
        headers={"X-Request-Id": "req-7f3a"},
    )

    with pytest.raises(PacificCliApiError) as refused:
        client.request(HTTPMethod.GET, path="/public/v1/policy/principals/me")

    assert refused.value.request_id == "req-7f3a"
    assert refused.value.format_message() == (
        "403 Forbidden from GET /public/v1/policy/principals/me: "
        "agent_credential_refused: An agent identity's credential cannot "
        "administer the organization.\nrequest id: req-7f3a"
    )
    assert refused.value.replaced("said again").format_message() == (
        "said again\nrequest id: req-7f3a"
    )


def test_a_scope_named_in_a_refusal_is_printed_as_the_server_said_it(
    tmp_path: Path, server: FakeServer
) -> None:
    """A key minted with scopes and not yet settled: the server's words, no scope advice added."""
    client, _ = _client(
        tmp_path,
        server,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_key")),
    )
    detail = (
        "API key was minted with scopes and is not yet settled into an agent identity"
    )
    server.next_response = httpx.Response(401, json={"detail": detail})

    with pytest.raises(PacificCliApiError) as refused:
        client.request(HTTPMethod.GET, path="/public/v1/test-read")

    assert refused.value.format_message() == (
        f"401 Unauthorized from GET /public/v1/test-read: {detail}"
    )


def test_a_refusal_that_repeats_the_bearer_never_prints_it(
    tmp_path: Path, server: FakeServer
) -> None:
    client, _ = _client(
        tmp_path,
        server,
        credential=PacificCliApiKeyCredential(api_key=SecretStr("sk_live_key")),
    )
    server.next_response = httpx.Response(
        401, json={"detail": "Unknown API key sk_live_key for this organization"}
    )

    with pytest.raises(PacificCliApiError) as refused:
        client.request(HTTPMethod.GET, path="/public/v1/test-read")

    assert "sk_live_key" not in refused.value.format_message()
    assert "Unknown API key [credential] for this organization" in refused.value.message
