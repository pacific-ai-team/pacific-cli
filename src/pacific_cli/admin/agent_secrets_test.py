"""Stored secrets: what an administrator, a member, an agent and an under-scoped key each get back,
and that a value goes to the server and nowhere else.

The fake server checks in the order the real ``/public/v1/admin/agent-secrets``
routes do: an agent credential is refused first, then a credential without
``admin:write``, then a person who is not a current administrator.
"""

import html
import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue, SecretStr

from pacific_cli.admin.agent_secrets import PacificCliAgentSecretService
from pacific_cli.admin.types import (
    PacificCliAgentSecretRequest,
    PacificCliAgentSecretWrite,
    PacificCliSecretForm,
)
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
PATH = "/public/v1/admin/agent-secrets"
# Made at run time: no credential, real or not, is committed.
VALUE = f"crm-{secrets.token_urlsafe(18)}"
#: Every field ``AgentSecretPutRequest`` takes; the server forbids any other.
TAKEN = {
    "value",
    "kind",
    "destinations",
    "header",
    "credential_prefix",
    "username",
    "client_id",
    "token_url",
    "scopes",
    "app_id",
    "installation_id",
    "repositories",
    "permissions",
    "expires_at",
}
#: What each form needs said of it beyond the value, and what it may also be told.
NEEDED: dict[str, set[str]] = {
    "bearer": set(),
    "header": {"header"},
    "basic": {"username"},
    "client_credentials": {"client_id", "token_url"},
    "github_app": {"app_id", "installation_id", "repositories", "permissions"},
}
ALSO_TAKEN: dict[str, set[str]] = {"header": {"credential_prefix"}}


class FakeAgentSecretsApi:
    """The agent-secret routes. Each bearer is one caller: (scopes, administrator, agent)."""

    callers: dict[str, tuple[frozenset[str], bool, bool]] = {
        "sk_admin": (frozenset({"admin:write"}), True, False),
        "sk_admin_reader": (frozenset({"admin:read"}), True, False),
        "pacific_oat_full": (frozenset({"*"}), True, False),
        "sk_member": (frozenset({"admin:write"}), False, False),
        "sk_agent": (frozenset({"*"}), True, True),
    }

    def __init__(self) -> None:
        self.routes_exist = True
        #: False: the deployment names no store to write to.
        self.set_up = True
        #: False: a server from before it could refuse a name that is taken.
        self.refuses_a_taken_name = True
        #: Set: something on the way answers with this, made from the request it was sent.
        self.echo: Callable[[bytes], httpx.Response] | None = None
        self.stored: dict[str, dict[str, JsonValue]] = {}
        self.calls: list[tuple[str, str]] = []
        #: For each PUT: whether it asked to be refused if the name is taken.
        self.asked_for_new_only: list[bool] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if not self.routes_exist or not request.url.path.startswith(f"{PATH}/"):
            return httpx.Response(404, json={"detail": "Not Found"})
        if self.echo is not None:
            return self.echo(request.content)
        scopes, admin, agent = self.callers[
            request.headers["Authorization"].removeprefix("Bearer ")
        ]
        if agent:
            return self._error(
                403,
                "forbidden",
                "Agent credentials cannot change policy; switch to yourself and try again",
            )
        if not scopes & {"*", "admin:write"}:
            return httpx.Response(
                403,
                json={
                    "detail": {
                        "reason": "insufficient_scope",
                        "message": "This credential lacks the admin:write scope.",
                        "required": "admin:write",
                        "tool": "putAgentSecret",
                    }
                },
            )
        if not admin:
            return self._error(
                403, "forbidden", "This needs a current organization administrator"
            )
        if not self.set_up:
            return self._error(
                503,
                "secret_store_unavailable",
                "This deployment is not set up to store secrets for agent identities",
            )
        name = request.url.path.removeprefix(f"{PATH}/")
        match request.method:
            case "PUT":
                new_only = request.headers.get("If-None-Match") == "*"
                self.asked_for_new_only.append(new_only)
                if new_only and name in self.stored and self.refuses_a_taken_name:
                    return self._error(
                        409,
                        "already_exists",
                        f"A secret is already stored as {name}, and this was to "
                        "store a new one, not replace one. Nothing was changed",
                    )
                return self._put(name, json.loads(request.content))
            case "DELETE":
                if self.stored.pop(name, None) is None:
                    return self._error(
                        404,
                        "not_found",
                        "Your organization has no secret stored under that name",
                    )
                return httpx.Response(200, json={"name": name})
        return httpx.Response(405)

    def _put(self, name: str, body: dict[str, JsonValue]) -> httpx.Response:
        assert set(body) <= TAKEN, body
        assert {"value", "kind", "destinations"} <= set(body), body
        kind = str(body["kind"])
        said = set(body) - {"value", "kind", "destinations", "expires_at", "scopes"}
        missing = NEEDED[kind] - said
        another_forms = said - NEEDED[kind] - ALSO_TAKEN.get(kind, set())
        wrong = sorted(f"form.{kind}.{field}" for field in missing | another_forms)
        if wrong:
            return self._error(
                422,
                "validation_failed",
                "That is not a secret an agent identity can use; wrong at: "
                + ", ".join(wrong),
            )
        replaced = name in self.stored
        self.stored[name] = body
        return httpx.Response(
            200 if replaced else 201,
            json={"name": name, "written": "replaced" if replaced else "created"},
        )

    @staticmethod
    def _error(status: int, error: str, message: str) -> httpx.Response:
        return httpx.Response(status, json={"error": error, "message": message})


@pytest.fixture
def api() -> FakeAgentSecretsApi:
    return FakeAgentSecretsApi()


def _service(
    api: FakeAgentSecretsApi, tmp_path: Path, *, bearer: str = "sk_admin"
) -> PacificCliAgentSecretService:
    settings = PacificCliSettings(config_dir=tmp_path)
    http = httpx.Client(transport=httpx.MockTransport(api.handle))
    return PacificCliAgentSecretService(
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


def _request(
    kind: PacificCliSecretForm = PacificCliSecretForm.BEARER, **said: object
) -> PacificCliAgentSecretRequest:
    return PacificCliAgentSecretRequest.model_validate(
        {
            "value": VALUE,
            "kind": kind,
            "destinations": ["api.crm.example"],
            **said,
        }
    )


def test_a_secret_is_stored_then_replaced_and_only_what_was_said_is_sent(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    stored = _service(api, tmp_path)

    first = stored.put("crm_key", request=_request())
    again = stored.put("crm_key", request=_request(), replace=True)

    assert first.name == "crm_key"
    assert first.written is PacificCliAgentSecretWrite.CREATED
    assert again.written is PacificCliAgentSecretWrite.REPLACED
    assert api.stored["crm_key"] == {
        "value": VALUE,
        "kind": "bearer",
        "destinations": ["api.crm.example"],
    }
    assert api.calls == [("PUT", f"{PATH}/crm_key")] * 2
    # Only the write that was to replace left the server free to.
    assert api.asked_for_new_only == [True, False]


def test_a_name_that_is_taken_is_refused_and_what_is_stored_is_left(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    stored = _service(api, tmp_path)
    stored.put("crm_key", request=_request())
    was = dict(api.stored["crm_key"])

    with pytest.raises(PacificCliError) as refused:
        stored.put(
            "crm_key",
            request=_request(PacificCliSecretForm.BASIC, username="svc-agents"),
        )

    assert str(refused.value) == (
        "A secret is already stored as prn:secret:crm_key. Nothing was changed. "
        "To replace it, its value, form and addresses together, say so with "
        "--replace."
    )
    assert VALUE not in str(refused.value)
    assert api.stored["crm_key"] == was
    # A name nobody has taken is stored as before, with or without the word.
    assert (
        stored.put("erp_key", request=_request(), replace=True).written
        is PacificCliAgentSecretWrite.CREATED
    )


def test_a_server_that_cannot_yet_refuse_replaces_and_its_answer_says_so(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    api.refuses_a_taken_name = False
    stored = _service(api, tmp_path)
    stored.put("crm_key", request=_request())

    again = stored.put("crm_key", request=_request())

    # Asked to refuse, and it did not know how: the caller can tell.
    assert api.asked_for_new_only == [True, True]
    assert again.written is PacificCliAgentSecretWrite.REPLACED


def test_a_refusal_that_is_not_about_the_name_is_still_the_servers_own(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    api.set_up = False

    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path).put("crm_key", request=_request())

    assert refused.value.status_code == 503
    assert "--replace" not in str(refused.value)


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        (
            PacificCliSecretForm.HEADER,
            {"header": "X-Api-Key", "credential_prefix": "Token "},
        ),
        (PacificCliSecretForm.BASIC, {"username": "svc-agents"}),
        (
            PacificCliSecretForm.CLIENT_CREDENTIALS,
            {
                "client_id": "pacific-agents",
                "token_url": "https://login.crm.example/oauth/token",
                "scopes": ["contacts.read", "deals.read"],
            },
        ),
        (
            PacificCliSecretForm.GITHUB_APP,
            {
                "app_id": "123456",
                "installation_id": 7890123,
                "repositories": ["billing-service"],
                "permissions": {"contents": "read"},
            },
        ),
    ],
)
def test_each_form_sends_what_is_said_of_it(
    api: FakeAgentSecretsApi,
    tmp_path: Path,
    kind: PacificCliSecretForm,
    said: dict[str, JsonValue],
) -> None:
    _service(api, tmp_path).put("crm_key", request=_request(kind, **said))

    assert api.stored["crm_key"] == {
        "value": VALUE,
        "kind": kind.value,
        "destinations": ["api.crm.example"],
        **said,
    }


def test_when_it_lapses_is_sent_as_it_was_written(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    lapses = datetime(2031, 1, 1, 9, 0, tzinfo=UTC)

    _service(api, tmp_path).put("crm_key", request=_request(expires_at=lapses))

    assert api.stored["crm_key"]["expires_at"] == "2031-01-01T09:00:00Z"


def test_the_request_never_shows_its_value() -> None:
    request = _request()

    assert VALUE not in repr(request)
    assert VALUE not in str(request)
    assert VALUE not in request.model_dump_json()
    assert VALUE not in json.dumps(request.model_dump(mode="json"))
    # The one place it is written out is what is sent.
    assert request.body()["value"] == VALUE


@pytest.mark.parametrize(
    "name", ["CRM Key", "crm/key", "../crm", "-crm", "", "crm key"]
)
def test_a_name_the_server_would_not_take_is_refused_before_anything_is_sent(
    api: FakeAgentSecretsApi, tmp_path: Path, name: str
) -> None:
    stored = _service(api, tmp_path)

    with pytest.raises(PacificCliError, match="is not a secret's name"):
        stored.put(name, request=_request())
    with pytest.raises(PacificCliError, match="is not a secret's name"):
        stored.remove(name)

    assert api.calls == []


@pytest.mark.parametrize(
    ("bearer", "message"),
    [
        (
            "sk_member",
            "403 forbidden: This needs a current organization administrator",
        ),
        (
            "sk_agent",
            "403 forbidden: Agent credentials cannot change policy; switch to "
            "yourself and try again",
        ),
    ],
)
def test_a_member_and_an_agent_are_each_told_why(
    api: FakeAgentSecretsApi, tmp_path: Path, bearer: str, message: str
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path, bearer=bearer).put("crm_key", request=_request())

    assert refused.value.message == message
    assert api.stored == {}


def test_a_credential_without_the_scope_is_told_how_to_get_it(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path, bearer="sk_admin_reader").put(
            "crm_key", request=_request()
        )

    assert refused.value.message.startswith(
        "403 insufficient_scope: This credential lacks the admin:write scope."
    )
    assert "pacific login --scope admin:write" in refused.value.message


def test_a_full_access_sign_in_may_store_one(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    _service(api, tmp_path, bearer="pacific_oat_full").put(
        "crm_key", request=_request()
    )

    assert "crm_key" in api.stored


def test_a_secret_the_server_cannot_use_names_the_fields_and_the_options(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path).put(
            "crm_key", request=_request(PacificCliSecretForm.HEADER)
        )

    said = refused.value.message
    assert said.startswith(
        "422 validation_failed: That is not a secret an agent identity can use; "
        "wrong at: form.header.header"
    )
    assert "form.FORM.FIELD is that form's --FIELD option" in said
    assert VALUE not in said
    assert api.stored == {}


def test_a_deployment_that_stores_no_secrets_says_so(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    api.set_up = False

    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path).put("crm_key", request=_request())

    assert refused.value.status_code == 503
    assert refused.value.message.startswith(
        "503 secret_store_unavailable: This deployment is not set up to store "
        "secrets for agent identities"
    )
    assert "Nothing was stored or removed" in refused.value.message


#: A value JSON and HTML each spell with escapes, more often than every twelve characters.
ESCAPED_VALUE = "-".join(f'{secrets.token_urlsafe(6)}"\\<&' for _ in range(4))


def _spellings(value: str) -> set[str]:
    """The value as written, as JSON spells it, and as a page spells either."""
    in_json = json.dumps(value)[1:-1]
    return {value, in_json, html.escape(value), html.escape(in_json)}


def _echoed_as_text(sent: bytes) -> httpx.Response:
    return httpx.Response(502, text=f"bad gateway: {sent.decode()}")


def _echoed_cut_short(sent: bytes) -> httpx.Response:
    whole = sent.decode()
    return httpx.Response(502, text=whole[: whole.index("value") + 30])


def _echoed_as_a_validation_input(sent: bytes) -> httpx.Response:
    return httpx.Response(
        422,
        json={"detail": [{"loc": ["body"], "msg": "bad", "input": json.loads(sent)}]},
    )


def _echoed_in_a_page(sent: bytes) -> httpx.Response:
    return httpx.Response(
        502, html=f"<html><title>{html.escape(sent.decode())}</title></html>"
    )


def _echoed_in_a_refusal(sent: bytes) -> httpx.Response:
    return httpx.Response(
        400,
        json={"error": "validation_failed", "message": f"Not taken: {sent.decode()}"},
    )


def _echoed_as_the_detail(sent: bytes) -> httpx.Response:
    return httpx.Response(400, json={"detail": json.loads(sent)["value"]})


def _echoed_in_a_gate_refusal(sent: bytes) -> httpx.Response:
    return httpx.Response(
        403,
        json={"detail": {"reason": "refused", "message": html.escape(sent.decode())}},
    )


@pytest.mark.parametrize("value", [VALUE, ESCAPED_VALUE], ids=["plain", "escaped"])
@pytest.mark.parametrize(
    "echo",
    [
        _echoed_as_text,
        _echoed_cut_short,
        _echoed_as_a_validation_input,
        _echoed_in_a_page,
        _echoed_in_a_refusal,
        _echoed_as_the_detail,
        _echoed_in_a_gate_refusal,
    ],
)
def test_an_answer_that_repeats_the_value_in_any_spelling_is_not_shown(
    api: FakeAgentSecretsApi,
    tmp_path: Path,
    echo: Callable[[bytes], httpx.Response],
    value: str,
) -> None:
    api.echo = echo

    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path).put("crm_key", request=_request(value=value))

    shown = refused.value.message
    assert not any(spelled in shown for spelled in _spellings(value)), shown
    # Not even the part of it an answer that was cut short held.
    assert value[:12] not in shown and json.dumps(value)[1:13] not in shown, shown
    assert refused.value.body == b""
    assert refused.value.status_code == echo(b'{"value": "x"}').status_code
    assert f"from PUT {PATH}/crm_key: the answer " in shown
    assert shown.endswith("is not shown. Nothing here says the secret was stored.")
    # Nothing of the refusal that held the value rides along to be printed.
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


def test_a_sentence_from_something_on_the_way_is_still_shown(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    api.echo = lambda _sent: httpx.Response(429, json={"detail": "Slow down"})

    with pytest.raises(PacificCliApiError) as refused:
        _service(api, tmp_path).put("crm_key", request=_request())

    assert refused.value.message.endswith(f"from PUT {PATH}/crm_key: Slow down")


def test_an_answer_that_took_the_secret_and_is_not_this_routes_is_not_shown(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    api.echo = lambda sent: httpx.Response(200, content=sent)

    with pytest.raises(PacificCliError) as unread:
        _service(api, tmp_path).put("crm_key", request=_request(value=ESCAPED_VALUE))

    assert not any(
        spelled in str(unread.value) for spelled in _spellings(ESCAPED_VALUE)
    )
    assert f"200 from PUT {PATH}/crm_key" in str(unread.value)
    assert unread.value.__cause__ is None
    assert unread.value.__suppress_context__


def test_a_secret_is_removed_once(api: FakeAgentSecretsApi, tmp_path: Path) -> None:
    stored = _service(api, tmp_path)
    stored.put("crm_key", request=_request())

    removed = stored.remove("crm_key")
    with pytest.raises(PacificCliApiError) as gone:
        stored.remove("crm_key")

    assert removed.name == "crm_key"
    assert api.stored == {}
    assert gone.value.message == (
        "404 not_found: Your organization has no secret stored under that name"
    )


def test_a_server_without_the_routes_says_so(
    api: FakeAgentSecretsApi, tmp_path: Path
) -> None:
    api.routes_exist = False
    stored = _service(api, tmp_path)

    with pytest.raises(PacificCliApiError) as put:
        stored.put("crm_key", request=_request())
    with pytest.raises(PacificCliApiError) as removed:
        stored.remove("crm_key")

    for refused in (put, removed):
        assert refused.value.status_code == 404
        assert refused.value.message.endswith(
            "This server has no agent-secret routes; it predates them."
        )
        assert VALUE not in refused.value.message
