"""OAuth consent is not data access: each sign-in, through the CLI's own client, against the fake broker.

A sign-in acts as the member who approved it; what it may read is the
member's access, decided per call by the server. The one scope it may carry
is ``keys:manage``, which is about managing keys, never about data. The fake
broker refuses as ``McpBrokerService`` does: a token bound to the MCP endpoint
is not a public API token, a session approved for a data scope a token once
held is refused by the public API (it still refreshes), and only a session
that asked for ``keys:manage`` passes the key routes' gate.
"""

from datetime import timedelta
from http import HTTPMethod
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from click.testing import CliRunner

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.commands import login_command
from pacific_cli.auth.config import (
    PACIFIC_CLI_NO_SCOPES,
    PacificCliEnvironment,
    PacificCliSettings,
)
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.oauth_test import (
    BASE,
    MCP,
    RESOURCE,
    FakeBroker,
    FakeBrowser,
)
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliError,
    PacificCliOAuthCredential,
)

#: The legacy data scope a session might have been approved for. The CLI
#: never names it: it is here only so a test can show it is not repeated.
LEGACY_SCOPE = "tools:read"
#: What the broker answers a public API authorize that names a data scope.
INVALID_SCOPE_DESCRIPTION = (
    "the public API takes no scope tools:read: a token acts as the member who "
    "approved it"
)


@pytest.fixture
def broker() -> FakeBroker:
    return FakeBroker()


@pytest.fixture
def oauth(broker: FakeBroker, tmp_path: Path) -> PacificCliOAuthService:
    return PacificCliOAuthService(
        httpx.Client(transport=httpx.MockTransport(broker.handle)),
        settings=PacificCliSettings(
            config_dir=tmp_path, login_timeout=timedelta(seconds=10)
        ),
    )


def _client(
    tmp_path: Path, broker: FakeBroker, *, session: PacificCliOAuthCredential
) -> PacificCliApiClient:
    """The client a command builds for a profile holding ``session``."""
    settings = PacificCliSettings(config_dir=tmp_path)
    profiles = PacificCliProfileService(
        settings,
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
    )
    profiles.add("work", base_url=BASE, make_current=True)
    profiles.save_credential("work", credential=session)
    http = httpx.Client(transport=httpx.MockTransport(broker.handle))
    return PacificCliApiClient(
        profiles.resolve(None),
        http=http,
        profiles=profiles,
        oauth=PacificCliOAuthService(http, settings=settings),
        settings=settings,
    )


def test_a_plain_api_login_reads_as_the_member_but_may_not_manage_keys(
    tmp_path: Path, oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    browser = FakeBrowser(broker)
    signed_in = oauth.login(BASE, manage_keys=False, open_browser=browser)
    client = _client(tmp_path, broker, session=signed_in.credential)

    probe = client.request(HTTPMethod.GET, path="/public/v1/test-read")
    with pytest.raises(PacificCliApiError) as refused:
        client.request(HTTPMethod.GET, path="/public/v1/keys")

    assert "scope" not in parse_qs(urlsplit(browser.opened[0]).query), "asks for none"
    assert probe.json()["data"]["auth_type"] == "oauth"
    assert refused.value.status_code == 403
    assert "key_management_not_granted" in refused.value.message


def test_a_keys_manage_login_may_manage_keys(
    tmp_path: Path, oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    signed_in = oauth.login(BASE, manage_keys=True, open_browser=FakeBrowser(broker))
    client = _client(tmp_path, broker, session=signed_in.credential)

    listed = client.request(HTTPMethod.GET, path="/public/v1/keys")

    assert listed.json() == {"data": []}
    assert signed_in.probe.agent_identity_id is None, "the session is the person"


def test_an_mcp_login_is_bound_to_the_mcp_endpoint_and_is_no_api_session(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    session = oauth.login_mcp(f"{MCP}/", open_browser=FakeBrowser(broker))
    bearer = {"Authorization": f"Bearer {session.access_token.get_secret_value()}"}
    http = httpx.Client(transport=httpx.MockTransport(broker.handle))

    probe = http.get(f"{BASE}/public/v1/test-read", headers=bearer)
    keys = http.get(f"{BASE}/public/v1/keys", headers=bearer)

    assert session.resource == f"{MCP}/"
    assert session.resource != RESOURCE
    assert probe.status_code == 401
    assert keys.json()["detail"]["reason"] == "session_inactive"


def test_a_legacy_data_scoped_session_is_renewed_once_then_told_to_sign_in_again(
    tmp_path: Path, broker: FakeBroker
) -> None:
    legacy = broker.legacy_session(
        scope=f"openid profile email offline_access {LEGACY_SCOPE}"
    )
    client = _client(tmp_path, broker, session=legacy)
    before = broker.live_refresh[legacy.client_id]

    with pytest.raises(PacificCliApiError) as refused:
        client.request(HTTPMethod.GET, path="/public/v1/test-read")

    message = refused.value.format_message()
    assert broker.live_refresh[legacy.client_id] != before, "renewed once first"
    assert refused.value.status_code == 401
    assert "401 Unauthorized from GET /public/v1/test-read: Invalid token" in message
    assert "sign in again with `pacific login`" in message
    assert LEGACY_SCOPE not in message, "the CLI reads no meaning into scopes"
    assert legacy.access_token.get_secret_value() not in message


def test_a_data_scope_is_refused_before_sign_in_without_naming_a_tool_or_action(
    tmp_path: Path, broker: FakeBroker
) -> None:
    settings = PacificCliSettings(config_dir=tmp_path)
    runtime = PacificCliRuntime(
        settings,
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(broker.handle)),
        requested_profile=None,
    )

    result = CliRunner().invoke(login_command, ["--scope", LEGACY_SCOPE], obj=runtime)

    assert result.exit_code == 2
    assert f"{LEGACY_SCOPE} cannot be asked for." in result.output
    for name in ("tool:Read", "search_content"):
        assert name not in PACIFIC_CLI_NO_SCOPES
        assert name not in result.output
    assert broker.codes == {} and broker.redirects == {}, "nothing was sent"


def test_the_brokers_invalid_scope_refusal_is_shown_as_it_said_it(
    oauth: PacificCliOAuthService, broker: FakeBroker
) -> None:
    refusing = FakeBrowser(
        broker,
        tamper={
            "error": "invalid_scope",
            "error_description": INVALID_SCOPE_DESCRIPTION,
        },
    )

    with pytest.raises(PacificCliError) as refused:
        oauth.login(BASE, manage_keys=False, open_browser=refusing)

    assert refused.value.message == (
        f"Sign-in was refused: invalid_scope ({INVALID_SCOPE_DESCRIPTION})"
    )
