"""Browser sign-in against a fake broker that enforces what the real one does.

The fake checks the exact redirect, the PKCE verifier against its challenge, the
resource binding and refresh-token rotation, so a CLI that skipped any of them
would be refused here as it would be by ``McpBrokerService``. As the real one
does, it refuses a public API sign-in that names any scope but the sign-in
scopes and ``keys:manage``: a token acts as its member and carries no others.
"""

import base64
import hashlib
import secrets
import threading
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from pacific_cli.auth.config import PacificCliSettings
from pacific_cli.auth.oauth import PacificCliLoopbackListener, PacificCliOAuthService
from pacific_cli.auth.types import (
    PacificCliError,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
)

BASE = "http://pacific.test"
BROKER = f"{BASE}/v1/mcp/oauth"
RESOURCE = f"{BASE}/public/v1"
USER_ID = "0190a1b2-0000-7000-8000-000000000001"
#: The MCP endpoint, on a host of its own as in production; its tokens name it.
MCP = "http://mcp.pacific.test"
#: What the broker lets a public API sign-in name (``MCP_BROKER_SCOPES_SUPPORTED``
#: and ``keys:manage``).
KEY_MANAGEMENT = "keys:manage"
PUBLIC_API_SCOPES = {"openid", "profile", "email", "offline_access", KEY_MANAGEMENT}


class FakeGrant(BaseModel):
    client_id: str
    redirect_uri: str
    code_challenge: str
    resource: str
    scope: str | None


class FakeBroker:
    def __init__(self) -> None:
        self.redirects: dict[str, str] = {}
        self.codes: dict[str, FakeGrant] = {}
        self.live_refresh: dict[str, str] = {}
        self.revoked: list[str] = []
        self.discovery_status = 200
        #: Each live access token, with the scope its grant asked for.
        self.live_access: dict[str, str | None] = {}
        #: The scope each client's grant asked for; a refresh keeps it.
        self.scopes: dict[str, str | None] = {}
        #: The resource each live access token is bound to.
        self.resources: dict[str, str] = {}
        #: The resource each client's grant named; a refresh keeps it.
        self.grant_resources: dict[str, str] = {}
        #: A server whose public API takes only API keys and its own OAuth
        #: apps' tokens refuses a broker session.
        self.public_api_takes_sessions = True
        #: What the MCP endpoint's RFC 9728 document answers; None is a 404.
        self.mcp_document: dict[str, object] | None = {
            "resource": f"{MCP}/",
            "authorization_servers": [BASE],
            "scopes_supported": ["openid", "profile", "email"],
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == urlsplit(MCP).hostname:
            if path != "/.well-known/oauth-protected-resource":
                return httpx.Response(404)
            if self.mcp_document is None:
                return httpx.Response(404)
            return httpx.Response(200, json=self.mcp_document)
        if path == "/public/v1/keys":
            return self._keys(request)
        if path == "/public/v1/test-read":
            bearer = request.headers["Authorization"].removeprefix("Bearer ")
            if not self._public_api_takes(bearer):
                return httpx.Response(401, json={"detail": "Invalid token"})
            # A credential carries no scopes, so the probe answers any accepted one.
            return httpx.Response(
                200,
                json={
                    "id": "req-1",
                    "data": {
                        "ok": True,
                        "auth_type": "oauth",
                        "user_id": USER_ID,
                        "agent_identity_id": None,
                    },
                },
            )
        if path == "/.well-known/oauth-authorization-server":
            if self.discovery_status != 200:
                return httpx.Response(self.discovery_status)
            return httpx.Response(
                200,
                json={
                    # No trailing slash, as the broker spells it.
                    "issuer": BASE,
                    "authorization_endpoint": f"{BROKER}/authorize",
                    "token_endpoint": f"{BROKER}/token",
                    "registration_endpoint": f"{BROKER}/register",
                    "revocation_endpoint": f"{BROKER}/revoke",
                    "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"],
                    "authorization_response_iss_parameter_supported": True,
                },
            )
        if path == f"{urlsplit(BROKER).path}/register":
            body = httpx.Response(200, content=request.content).json()
            (redirect,) = body["redirect_uris"]
            assert urlsplit(redirect).hostname == "127.0.0.1"
            assert body["token_endpoint_auth_method"] == "none"
            client_id = secrets.token_hex(8)
            self.redirects[client_id] = redirect
            return httpx.Response(201, json={"client_id": client_id, **body})
        form = {
            key: values[0] for key, values in parse_qs(request.content.decode()).items()
        }
        if path == f"{urlsplit(BROKER).path}/token":
            return self._token(form)
        if path == f"{urlsplit(BROKER).path}/revoke":
            self.revoked.append(form["token"])
            return httpx.Response(200, json={})
        return httpx.Response(404)

    def legacy_session(self, *, scope: str) -> PacificCliOAuthCredential:
        """A session approved before tokens stopped carrying data scopes.

        The broker no longer grants one, but a session approved then still
        refreshes, and the public API refuses every token it issues.
        """
        client_id = secrets.token_hex(8)
        self.scopes[client_id] = scope
        self.grant_resources[client_id] = RESOURCE
        issued = self._issue(client_id).json()
        return PacificCliOAuthCredential(
            access_token=SecretStr(issued["access_token"]),
            refresh_token=SecretStr(issued["refresh_token"]),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            client_id=PacificCliOAuthClientId(client_id),
            issuer=BASE,
            token_endpoint=f"{BROKER}/token",
            revocation_endpoint=f"{BROKER}/revoke",
            resource=RESOURCE,
        )

    def _public_api_takes(self, bearer: str) -> bool:
        """As ``public_api_principal``: a live session bound to the public API, approved for no data scope."""
        if not self.public_api_takes_sessions or bearer not in self.live_access:
            return False
        if self.resources[bearer] != RESOURCE:
            return False
        scope = set((self.live_access[bearer] or "").split())
        return scope <= PUBLIC_API_SCOPES

    def _keys(self, request: httpx.Request) -> httpx.Response:
        """The key routes' gate (``key_manager``): only a session that asked for keys:manage."""
        bearer = request.headers["Authorization"].removeprefix("Bearer ")
        if not bearer.startswith("pacific_oat_"):
            reason = "browser_session_required"
        elif bearer not in self.live_access or self.resources[bearer] != RESOURCE:
            reason = "session_inactive"
        elif KEY_MANAGEMENT not in (self.live_access[bearer] or "").split():
            reason = "key_management_not_granted"
        else:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(
            403 if reason != "session_inactive" else 401,
            json={"detail": {"reason": reason, "message": f"refused: {reason}"}},
        )

    def approve(
        self, authorize_url: str, *, tamper: dict[str, str] | None = None
    ) -> str:
        """What the consent screen does once the member approves: the redirect with a code."""
        query = {
            key: values[0]
            for key, values in parse_qs(urlsplit(authorize_url).query).items()
        }
        assert query["code_challenge_method"] == "S256"
        assert self.redirects[query["client_id"]] == query["redirect_uri"], (
            "exact redirect"
        )
        unknown = set(query.get("scope", "").split()) - PUBLIC_API_SCOPES
        if query["resource"] == RESOURCE and unknown:
            # Refused before sign-in, rather than granted the member's full access.
            params = {"error": "invalid_scope", "state": query["state"], "iss": BASE}
            return f"{query['redirect_uri']}?{urlencode(params)}"
        code = secrets.token_urlsafe(16)
        self.codes[code] = FakeGrant(
            client_id=query["client_id"],
            redirect_uri=query["redirect_uri"],
            code_challenge=query["code_challenge"],
            resource=query["resource"],
            scope=query.get("scope"),
        )
        params = {"code": code, "state": query["state"], "iss": BASE, **(tamper or {})}
        return f"{query['redirect_uri']}?{urlencode(params)}"

    def _token(self, form: dict[str, str]) -> httpx.Response:
        if form["grant_type"] == "authorization_code":
            grant = self.codes.pop(form["code"], None)
            verifier_hash = (
                base64.urlsafe_b64encode(
                    hashlib.sha256(form["code_verifier"].encode()).digest()
                )
                .decode()
                .rstrip("=")
            )
            if (
                grant is None
                or grant.client_id != form["client_id"]
                or grant.redirect_uri != form["redirect_uri"]
                or grant.code_challenge != verifier_hash
                or grant.resource != form["resource"]
            ):
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.scopes[form["client_id"]] = grant.scope
            self.grant_resources[form["client_id"]] = grant.resource
            return self._issue(form["client_id"])
        if form["grant_type"] == "refresh_token":
            if self.live_refresh.get(form["client_id"]) != form["refresh_token"]:
                return httpx.Response(
                    400,
                    json={
                        "error": "invalid_grant",
                        "error_description": "refresh token is dead",
                    },
                )
            return self._issue(form["client_id"])
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def _issue(self, client_id: str) -> httpx.Response:
        refresh = secrets.token_urlsafe(16)
        access = f"pacific_oat_{secrets.token_urlsafe(8)}"
        self.live_access[access] = self.scopes[client_id]
        self.resources[access] = self.grant_resources[client_id]
        self.live_refresh[client_id] = refresh
        return httpx.Response(
            200,
            json={
                "access_token": access,
                "token_type": "bearer",
                "expires_in": 3600,
                "refresh_token": refresh,
                "scope": "openid profile email offline_access",
            },
        )


class FakeBrowser:
    """Approves at the broker, then follows the redirect to the CLI's loopback port, as a browser would."""

    def __init__(
        self, broker: FakeBroker, *, tamper: dict[str, str] | None = None
    ) -> None:
        self._broker = broker
        self._tamper = tamper
        self.opened: list[str] = []

    def __call__(self, *, url: str) -> None:
        self.opened.append(url)
        redirect = self._broker.approve(url, tamper=self._tamper)
        # The CLI serves the loopback port only once this returns, so the
        # browser's request runs beside it, not before it.
        threading.Thread(
            target=lambda: httpx.Client(trust_env=False).get(redirect), daemon=True
        ).start()


@pytest.fixture
def broker() -> FakeBroker:
    return FakeBroker()


@pytest.fixture
def oauth(broker: FakeBroker) -> PacificCliOAuthService:
    return PacificCliOAuthService(
        httpx.Client(transport=httpx.MockTransport(broker.handle)),
        settings=PacificCliSettings(login_timeout=timedelta(seconds=10)),
    )


def test_login_returns_a_session_bound_to_the_public_api(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    browser = FakeBrowser(broker)

    signed_in = oauth.login(BASE, manage_keys=False, open_browser=browser)
    credential = signed_in.credential

    assert str(signed_in.probe.user_id) == USER_ID, "the API accepted the session"
    assert credential.resource == RESOURCE
    assert credential.issuer == BASE
    assert credential.access_token.get_secret_value().startswith("pacific_oat_")
    assert (
        credential.refresh_token.get_secret_value()
        == broker.live_refresh[credential.client_id]
    )
    assert credential.revocation_endpoint == f"{BROKER}/revoke"
    assert (
        timedelta(minutes=59)
        < credential.expires_at - datetime.now(UTC)
        <= timedelta(hours=1)
    )
    (opened,) = browser.opened
    assert opened.startswith(f"{BROKER}/authorize?")


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ({"state": "someone-elses"}, "different sign-in"),
        ({"iss": "https://evil.test"}, "came back from https://evil.test"),
        (
            {"error": "access_denied", "error_description": "member declined"},
            "member declined",
        ),
    ],
)
def test_login_refuses_a_callback_that_does_not_answer_this_request(
    oauth: PacificCliOAuthService,
    broker: FakeBroker,
    tamper: dict[str, str],
    message: str,
) -> None:
    with pytest.raises(PacificCliError, match=message):
        oauth.login(
            BASE, manage_keys=False, open_browser=FakeBrowser(broker, tamper=tamper)
        )


def test_refresh_rotates_and_the_old_session_is_then_refused(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    first = oauth.login(
        BASE, manage_keys=False, open_browser=FakeBrowser(broker)
    ).credential

    second = oauth.refresh(first)

    assert second.client_id == first.client_id
    assert second.access_token != first.access_token
    assert second.refresh_token != first.refresh_token
    with pytest.raises(PacificCliError, match="pacific login"):
        oauth.refresh(first)


def test_revoke_revokes_both_tokens(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    credential = oauth.login(
        BASE, manage_keys=False, open_browser=FakeBrowser(broker)
    ).credential

    assert oauth.revoke(credential)

    assert broker.revoked == [
        credential.refresh_token.get_secret_value(),
        credential.access_token.get_secret_value(),
    ]


def test_a_key_management_login_asks_for_keys_manage_beside_the_sign_in_scopes(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    browser = FakeBrowser(broker)

    signed_in = oauth.login(BASE, manage_keys=True, open_browser=browser)

    (opened,) = browser.opened
    asked = parse_qs(urlsplit(opened).query)["scope"]
    assert asked == ["openid profile email offline_access keys:manage"]
    assert str(signed_in.probe.user_id) == USER_ID
    assert signed_in.probe.agent_identity_id is None, "a sign-in is a person"


def test_a_login_with_no_scope_asks_for_none(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    browser = FakeBrowser(broker)

    oauth.login(BASE, manage_keys=False, open_browser=browser)

    assert "scope" not in parse_qs(urlsplit(browser.opened[0]).query)


def test_a_session_the_public_api_refuses_is_revoked_not_kept(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    broker.public_api_takes_sessions = False

    with pytest.raises(
        PacificCliError, match="does not accept browser sessions.*set-key"
    ):
        oauth.login(BASE, manage_keys=False, open_browser=FakeBrowser(broker))

    assert len(broker.revoked) == 2, "both tokens of the refused session are revoked"


def test_a_server_without_a_broker_points_at_api_keys(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    broker.discovery_status = 404

    with pytest.raises(PacificCliError, match="pacific auth set-key"):
        oauth.login(BASE, manage_keys=False, open_browser=FakeBrowser(broker))


def test_a_browser_that_never_returns_times_out(broker: FakeBroker) -> None:
    oauth = PacificCliOAuthService(
        httpx.Client(transport=httpx.MockTransport(broker.handle)),
        settings=PacificCliSettings(login_timeout=timedelta(seconds=1)),
    )

    def ignore(*, url: str) -> None:
        del url

    with pytest.raises(PacificCliError, match="Timed out"):
        oauth.login(BASE, manage_keys=False, open_browser=ignore)


def test_expires_within_counts_the_refresh_window() -> None:
    credential = PacificCliOAuthCredential.model_validate(
        {
            "access_token": "a",
            "refresh_token": "r",
            "expires_at": datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
            "client_id": "c",
            "issuer": BASE,
            "token_endpoint": f"{BROKER}/token",
            "revocation_endpoint": None,
            "resource": RESOURCE,
        }
    )
    window = timedelta(minutes=1)

    assert not credential.expires_within(
        window, now=datetime(2026, 1, 1, 11, 58, tzinfo=UTC)
    )
    assert credential.expires_within(
        window, now=datetime(2026, 1, 1, 11, 59, tzinfo=UTC)
    )


def test_mcp_login_binds_the_session_to_the_endpoint_its_document_names(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    browser = FakeBrowser(broker)

    session = oauth.login_mcp(MCP, open_browser=browser)

    assert session.resource == f"{MCP}/", "the resource as the endpoint spells it"
    assert session.issuer == BASE
    (opened,) = browser.opened
    query = parse_qs(urlsplit(opened).query)
    assert query["resource"] == [f"{MCP}/"]
    assert "scope" not in query, "an MCP sign-in asks for no API scope"
    assert broker.live_access[session.access_token.get_secret_value()] is None


def test_mcp_login_refuses_a_document_that_describes_another_resource(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    broker.mcp_document = {
        "resource": "https://elsewhere.test/",
        "authorization_servers": [BASE],
    }
    browser = FakeBrowser(broker)

    with pytest.raises(PacificCliError, match="describes https://elsewhere.test/"):
        oauth.login_mcp(MCP, open_browser=browser)

    assert browser.opened == [], "nothing was signed in to"


def test_mcp_login_at_a_url_that_is_not_an_mcp_endpoint_names_the_setting(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    broker.mcp_document = None

    with pytest.raises(PacificCliError, match="check the profile's --mcp-url"):
        oauth.login_mcp(MCP, open_browser=FakeBrowser(broker))


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (BASE, f"{BASE}/.well-known/oauth-protected-resource"),
        (f"{MCP}/", f"{MCP}/.well-known/oauth-protected-resource"),
        (f"{MCP}/mcp", f"{MCP}/.well-known/oauth-protected-resource/mcp"),
    ],
)
def test_well_known_documents_sit_after_the_host_before_any_path(
    url: str, expected: str
) -> None:
    assert (
        PacificCliOAuthService._well_known(
            url, path="/.well-known/oauth-protected-resource"
        )
        == expected
    )


@pytest.mark.parametrize(
    ("query", "shown"),
    [
        ({"code": "a-code", "state": "s"}, "pacific try"),
        ({"error": "access_denied", "state": "s"}, "pacific login"),
    ],
)
def test_the_browser_lands_on_a_page_naming_the_next_command(
    query: dict[str, str], shown: str
) -> None:
    pages: list[httpx.Response] = []
    with PacificCliLoopbackListener() as listener:
        url = f"{listener.redirect_uri}?{urlencode(query)}"
        browser = threading.Thread(
            target=lambda: pages.append(httpx.Client(trust_env=False).get(url)),
            daemon=True,
        )
        browser.start()
        listener.wait(timeout=timedelta(seconds=10))
    browser.join(timeout=10)

    (page,) = pages
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    assert f"<code>{shown}</code>" in page.text
