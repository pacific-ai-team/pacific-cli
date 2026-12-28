"""The key requests this CLI sends, against the fixtures the paired server replays.

pacific-server keeps, for each client release, the exact request it sends
(``pacific/testing/client_contract/requests/cli/<release>/<operation>.json``)
and replays every one over HTTP against a real server. Here the CLI's own
``PacificCliKeyService`` builds each request from the fixture's example values
and must send exactly the fixture's method, path and body, so a change to
either side fails one of the two. Fixtures are read from the paired server ref
(``paired_test.py``).

Release 1's list and revoke are built by code this release still has; its
mint named scopes, which this release refuses before sending anything.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr

from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliOAuthClientId, PacificCliOAuthCredential
from pacific_cli.keys.commands import keys_group
from pacific_cli.keys.service import PacificCliKeyService
from pacific_cli.keys.types import PacificCliKeyId, PacificCliKeyLifetime
from pacific_cli.paired_test import paired_server_path

BASE = "http://pacific.test"
FIXTURES = "pacific/testing/client_contract/requests/cli"
#: The id the CLI is handed for a ``{key_id}`` path template.
EXAMPLE_KEY_ID = "api_key_example"


class SentRequest(BaseModel):
    """What went on the wire, in the fixture's terms."""

    model_config = ConfigDict(frozen=True)

    method: str = Field(..., description="The HTTP method")
    path: str = Field(..., description="The raw path, templates filled in")
    body: JsonValue = Field(..., description="The JSON body; None when there is none")


class RecordingKeysApi:
    """Answers every key route as a success and records what it was sent."""

    def __init__(self) -> None:
        self.sent: list[SentRequest] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(
            SentRequest(
                method=request.method,
                path=request.url.raw_path.decode(),
                body=json.loads(request.content) if request.content else None,
            )
        )
        key: dict[str, JsonValue] = {
            "key_id": EXAMPLE_KEY_ID,
            "token_prefix": "pacific_sk_live_e",
            "name": "CI deploy",
            "created_at": "2026-12-01T10:00:00Z",
            "expires_at": None,
        }
        match request.method:
            case "POST":
                return httpx.Response(201, json={**key, "token": "pacific_sk_live_x"})
            case "DELETE":
                return httpx.Response(200, json={"revoked": True})
            case _:
                return httpx.Response(200, json={"data": [key]})


def _runtime(tmp_path: Path, api: RecordingKeysApi) -> PacificCliRuntime:
    """A profile whose own browser session manages keys, so no one-off sign-in runs."""
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(api.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("work", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "work",
        credential=PacificCliOAuthCredential(
            access_token=SecretStr("pacific_oat_manager"),
            refresh_token=SecretStr("refresh-manager"),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            client_id=PacificCliOAuthClientId("client"),
            issuer=BASE,
            token_endpoint=f"{BASE}/v1/mcp/oauth/token",
            revocation_endpoint=f"{BASE}/v1/mcp/oauth/revoke",
            resource=f"{BASE}/public/v1",
        ),
    )
    return runtime


def _service(runtime: PacificCliRuntime) -> PacificCliKeyService:
    def never_opened(*, url: str) -> None:
        raise AssertionError(f"no sign-in is needed: {url}")

    return PacificCliKeyService(
        runtime, open_browser=never_opened, notify=lambda _message: None
    )


def _example(body: JsonValue, field: str) -> str | None:
    assert isinstance(body, dict), body
    value = body.get(field)
    assert value is None or isinstance(value, str), value
    return value


def _mint(service: PacificCliKeyService, body: JsonValue) -> None:
    lifetime = _example(body, "expires_in")
    assert lifetime is not None
    service.create_key(
        name=_example(body, "name"), lifetime=PacificCliKeyLifetime(lifetime)
    )


#: Each operation a release sends -> how the CLI makes it from the fixture's body.
BUILDERS: dict[str, Callable[[PacificCliKeyService, JsonValue], None]] = {
    "mint_api_key": _mint,
    "list_api_keys": lambda service, _body: service.list_keys(),
    "revoke_api_key": lambda service, _body: service.revoke_key(
        PacificCliKeyId(EXAMPLE_KEY_ID)
    ),
}
#: Release 1's mint named scopes; this release has no code that sends one.
R1_GONE = frozenset({"mint_api_key"})
CASES = [("r2", operation) for operation in BUILDERS] + [
    ("r1", operation) for operation in BUILDERS if operation not in R1_GONE
]


def _fixture(release: str, operation: str) -> dict[str, JsonValue]:
    path = paired_server_path(f"{FIXTURES}/{release}/{operation}.json")
    fixture = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(fixture, dict)
    assert (fixture["client"], fixture["release"], fixture["operation"]) == (
        "cli",
        release,
        operation,
    )
    return fixture


@pytest.mark.parametrize("release", ["r1", "r2"])
def test_the_server_holds_a_fixture_for_each_request_and_no_other(
    release: str,
) -> None:
    folder = paired_server_path(f"{FIXTURES}/{release}")
    assert {path.stem for path in folder.glob("*.json")} == set(BUILDERS)


@pytest.mark.parametrize(
    ("release", "operation"), CASES, ids=[f"{r}-{o}" for r, o in CASES]
)
def test_the_cli_sends_exactly_the_fixture(
    tmp_path: Path, release: str, operation: str
) -> None:
    fixture = _fixture(release, operation)
    request = fixture["request"]
    assert isinstance(request, dict)
    api = RecordingKeysApi()

    BUILDERS[operation](_service(_runtime(tmp_path, api)), request["body"])

    path = str(request["path"]).replace("{key_id}", EXAMPLE_KEY_ID)
    assert api.sent == [
        SentRequest(method=str(request["method"]), path=path, body=request["body"])
    ]


def test_release_ones_mint_with_scopes_is_refused_before_anything_is_sent(
    tmp_path: Path,
) -> None:
    fixture = _fixture("r1", "mint_api_key")
    request = fixture["request"]
    assert isinstance(request, dict) and isinstance(request["body"], dict)
    scopes = request["body"]["scopes"]
    assert isinstance(scopes, list) and scopes
    api = RecordingKeysApi()

    result = CliRunner().invoke(
        keys_group,
        ["create", *(f"--scope={scope}" for scope in scopes)],
        obj=_runtime(tmp_path, api),
    )

    assert result.exit_code != 0
    assert api.sent == []
