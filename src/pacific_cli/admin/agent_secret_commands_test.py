"""``pacific admin agent-secrets``: an administrator stores a secret and removes it,
and the value is typed or piped in, never printed and never an argument."""

import json
import secrets
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from pacific_cli.admin.agent_secrets_test import PATH, VALUE, FakeAgentSecretsApi
from pacific_cli.admin.commands import admin_group
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential

BASE = "http://pacific.test"
#: What a person types at the hidden prompt: the value, then the value again.
TYPED = f"{VALUE}\n{VALUE}\n"


@pytest.fixture
def api() -> FakeAgentSecretsApi:
    return FakeAgentSecretsApi()


def _runtime(
    tmp_path: Path, api: FakeAgentSecretsApi, *, bearer: str = "sk_admin"
) -> PacificCliRuntime:
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(api.handle)),
        requested_profile=None,
    )
    runtime.profiles.add("local", base_url=BASE, make_current=True)
    runtime.profiles.save_credential(
        "local", credential=PacificCliApiKeyCredential(api_key=SecretStr(bearer))
    )
    return runtime


def _run(runtime: PacificCliRuntime, *args: str, stdin: str | None = None) -> Result:
    return CliRunner().invoke(
        admin_group, ["agent-secrets", *args], obj=runtime, input=stdin
    )


def test_a_secret_is_typed_at_a_hidden_prompt_stored_replaced_and_removed(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    runtime = _runtime(tmp_path, api)
    put = ("put", "crm_key", "--destination", "api.crm.example")

    stored = _run(runtime, *put, stdin=TYPED)
    was_sent = dict(api.stored["crm_key"])
    replaced = _run(
        runtime,
        *put,
        "--destination",
        "files.crm.example:8443",
        "--replace",
        stdin=TYPED,
    )
    removed = _run(runtime, "remove", "crm_key", stdin="y\n")

    assert stored.exit_code == 0, stored.output
    assert was_sent == {
        "value": VALUE,
        "kind": "bearer",
        "destinations": ["api.crm.example"],
    }
    assert stored.stdout == (
        "Stored prn:secret:crm_key, to be sent only to api.crm.example.\n"
    )
    assert replaced.stdout == (
        "Replaced prn:secret:crm_key, to be sent only to api.crm.example, "
        "files.crm.example:8443.\n"
    )
    assert removed.exit_code == 0, removed.output
    assert removed.stdout == "Removed prn:secret:crm_key\n"
    assert api.stored == {}
    # Typed, and shown nowhere: not as it is typed, and not in what is printed.
    for result in (stored, replaced, removed):
        assert VALUE not in result.output


def test_a_name_that_is_taken_is_refused_until_replace_says_to(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    runtime = _runtime(tmp_path, api)
    put = ("put", "crm_key", "--destination", "api.crm.example", "--value-stdin")
    _run(runtime, *put, stdin=VALUE)
    was = dict(api.stored["crm_key"])

    refused = _run(runtime, *put, "--form", "basic", "--username", "svc", stdin=VALUE)
    after_the_refusal = dict(api.stored["crm_key"])
    replaced = _run(
        runtime, *put, "--form", "basic", "--username", "svc", "--replace", stdin=VALUE
    )

    assert refused.exit_code == 1
    assert refused.stdout == ""
    assert "A secret is already stored as prn:secret:crm_key" in refused.stderr
    assert "--replace" in refused.stderr
    assert after_the_refusal == was
    assert api.stored["crm_key"]["kind"] == "basic"
    # Said before anything is sent, and on standard error: a script that reads
    # what was stored reads only that.
    assert replaced.exit_code == 0, replaced.output
    assert replaced.stderr == (
        "Replacing whatever is stored as prn:secret:crm_key: its value, form "
        "and addresses together, for every agent that uses it.\n"
    )
    assert replaced.stdout == (
        "Replaced prn:secret:crm_key, to be sent only to api.crm.example.\n"
    )
    for result in (refused, replaced):
        assert VALUE not in result.output


def test_replace_on_a_name_nobody_has_taken_stores_it(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    stored = _run(
        _runtime(tmp_path, api),
        "put",
        "crm_key",
        "--destination",
        "api.crm.example",
        "--value-stdin",
        "--replace",
        stdin=VALUE,
    )

    assert stored.exit_code == 0, stored.output
    assert stored.stdout == (
        "Stored prn:secret:crm_key, to be sent only to api.crm.example.\n"
    )


@pytest.mark.parametrize("as_json", [False, True])
def test_a_server_that_cannot_yet_refuse_replaces_and_the_person_is_warned(
    tmp_path: Path, api: FakeAgentSecretsApi, *, as_json: bool
) -> None:
    api.refuses_a_taken_name = False
    runtime = _runtime(tmp_path, api)
    put = ["put", "crm_key", "--destination", "api.crm.example", "--value-stdin"]
    _run(runtime, *put, stdin=VALUE)

    again = _run(runtime, *put, *(["--json"] if as_json else []), stdin=VALUE)
    meant = _run(runtime, *put, "--replace", stdin=VALUE)

    assert again.exit_code == 0, again.output
    assert again.stderr.startswith(
        "WARNING: prn:secret:crm_key was already stored, and it has been replaced.\n"
    )
    assert "--replace" in again.stderr
    if as_json:
        assert json.loads(again.stdout) == {"name": "crm_key", "written": "replaced"}
    else:
        assert again.stdout == (
            "Replaced prn:secret:crm_key, to be sent only to api.crm.example.\n"
        )
    # Said to be meant: no warning, only what is about to happen.
    assert "WARNING" not in meant.stderr
    assert VALUE not in again.output


def test_the_prompt_asks_again_until_both_entries_match(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    runtime = _runtime(tmp_path, api)

    stored = _run(
        runtime,
        "put",
        "crm_key",
        "--destination",
        "api.crm.example",
        stdin=f"{VALUE}\nnot-the-same\n{TYPED}",
    )

    assert stored.exit_code == 0, stored.output
    assert "do not match" in stored.output
    assert api.stored["crm_key"]["value"] == VALUE
    assert api.calls == [("PUT", f"{PATH}/crm_key")]


@pytest.mark.parametrize("piped", [VALUE, f"{VALUE}\n", f"{VALUE}\r\n"])
def test_a_piped_value_is_stored_without_its_line_ending(
    tmp_path: Path, api: FakeAgentSecretsApi, piped: str
) -> None:
    stored = _run(
        _runtime(tmp_path, api),
        "put",
        "billing",
        "--form",
        "header",
        "--header",
        "X-Api-Key",
        "--credential-prefix",
        "Token ",
        "--destination",
        "billing.example",
        "--expires-at",
        "2031-01-01",
        "--value-stdin",
        "--json",
        stdin=piped,
    )

    assert stored.exit_code == 0, stored.output
    assert json.loads(stored.stdout) == {"name": "billing", "written": "created"}
    assert api.stored["billing"] == {
        "value": VALUE,
        "kind": "header",
        "destinations": ["billing.example"],
        "header": "X-Api-Key",
        "credential_prefix": "Token ",
        "expires_at": "2031-01-01T00:00:00Z",
    }
    assert VALUE not in stored.output


@pytest.mark.parametrize(
    ("written", "sent"),
    [
        # No offset is UTC, said in what is sent and not left to the server.
        ("2031-01-01", "2031-01-01T00:00:00Z"),
        ("2031-01-01T09:30:00", "2031-01-01T09:30:00Z"),
        ("2031-01-01T09:30:00Z", "2031-01-01T09:30:00Z"),
        # An offset that was written is the one that is sent.
        ("2031-01-01T09:30:00+02:00", "2031-01-01T09:30:00+02:00"),
        ("2031-01-01T09:30:00-08:00", "2031-01-01T09:30:00-08:00"),
    ],
)
def test_an_expiry_is_sent_with_its_offset(
    tmp_path: Path, api: FakeAgentSecretsApi, written: str, sent: str
) -> None:
    stored = _run(
        _runtime(tmp_path, api),
        "put",
        "billing",
        "--destination",
        "billing.example",
        "--expires-at",
        written,
        "--value-stdin",
        stdin=VALUE,
    )

    assert stored.exit_code == 0, stored.output
    assert api.stored["billing"]["expires_at"] == sent


def test_an_oauth_client_is_stored_with_its_token_endpoint_and_scopes(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    stored = _run(
        _runtime(tmp_path, api),
        "put",
        "crm_oauth",
        "--form",
        "client_credentials",
        "--client-id",
        "pacific-agents",
        "--token-url",
        "https://login.crm.example/oauth/token",
        "--scope",
        "contacts.read",
        "--scope",
        "deals.read",
        "--destination",
        "api.crm.example",
        "--value-stdin",
        stdin=VALUE,
    )

    assert stored.exit_code == 0, stored.output
    assert api.stored["crm_oauth"] == {
        "value": VALUE,
        "kind": "client_credentials",
        "destinations": ["api.crm.example"],
        "client_id": "pacific-agents",
        "token_url": "https://login.crm.example/oauth/token",
        "scopes": ["contacts.read", "deals.read"],
    }


#: The shape of the file GitHub gives, made at run time and no key: the server
#: is the one that reads it.
KEY_FILE = "\n".join(
    [
        "-----BEGIN RSA PRIVATE KEY-----",
        *(secrets.token_urlsafe(48) for _ in range(3)),
        "-----END RSA PRIVATE KEY-----",
    ]
)
GITHUB_APP = (
    "put",
    "github",
    "--form",
    "github_app",
    "--app-id",
    "123456",
    "--installation-id",
    "7890123",
    "--repository",
    "billing-service",
    "--permission",
    "contents=write",
    "--permission",
    "pull_requests=write",
    "--destination",
    "api.github.com",
)


def test_a_github_app_is_stored_with_its_whole_key_and_what_a_token_reaches(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    stored = _run(
        _runtime(tmp_path, api), *GITHUB_APP, "--value-stdin", stdin=f"{KEY_FILE}\n"
    )

    assert stored.exit_code == 0, stored.output
    assert api.stored["github"] == {
        "value": KEY_FILE,
        "kind": "github_app",
        "destinations": ["api.github.com"],
        "app_id": "123456",
        "installation_id": 7890123,
        "repositories": ["billing-service"],
        "permissions": {"contents": "write", "pull_requests": "write"},
    }
    assert not any(line in stored.output for line in KEY_FILE.splitlines())


def test_a_github_apps_key_is_not_asked_for_at_a_prompt(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    refused = _run(_runtime(tmp_path, api), *GITHUB_APP, stdin=KEY_FILE)

    assert refused.exit_code == 2
    assert "--value-stdin" in refused.output
    assert "Secret value" not in refused.output
    assert api.calls == []


@pytest.mark.parametrize("given", ["contents", "contents=", "=read", "contents=read"])
def test_a_permission_that_does_not_say_how_much_or_is_said_twice_sends_nothing(
    tmp_path: Path, api: FakeAgentSecretsApi, given: str
) -> None:
    refused = _run(
        _runtime(tmp_path, api),
        *GITHUB_APP,
        "--permission",
        given,
        "--value-stdin",
        stdin=KEY_FILE,
    )

    assert refused.exit_code == 2
    assert "--permission" in refused.output
    assert api.calls == []


@pytest.mark.parametrize(
    ("piped", "says"),
    [
        ("", "No value given"),
        ("\n", "No value given"),
        (f"{VALUE}\nand a second line\n", "more than one line"),
    ],
)
def test_piped_input_that_is_not_one_value_sends_nothing(
    tmp_path: Path, api: FakeAgentSecretsApi, piped: str, says: str
) -> None:
    refused = _run(
        _runtime(tmp_path, api),
        "put",
        "crm_key",
        "--destination",
        "api.crm.example",
        "--value-stdin",
        stdin=piped,
    )

    assert refused.exit_code == 1
    assert says in refused.output
    assert "Nothing was sent" in refused.output
    assert VALUE not in refused.output
    assert api.calls == []


@pytest.mark.parametrize(
    "args",
    [
        # The value is never an argument: a second positional is refused.
        ("put", "crm_key", VALUE, "--destination", "api.crm.example"),
        # A secret that may be sent nowhere is not one.
        ("put", "crm_key"),
        ("put", "crm_key", "--destination", "api.crm.example", "--form", "cookie"),
        ("put", "crm_key", "--destination", "api.crm.example", "--expires-at", "soon"),
    ],
)
def test_a_command_that_is_not_one_asks_for_nothing_and_sends_nothing(
    tmp_path: Path, api: FakeAgentSecretsApi, args: tuple[str, ...]
) -> None:
    refused = _run(_runtime(tmp_path, api), *args, stdin=TYPED)

    assert refused.exit_code == 2, refused.output
    assert "Secret value" not in refused.output
    assert api.calls == []


def test_a_refusal_is_said_in_the_servers_terms_and_without_the_value(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    member = _run(
        _runtime(tmp_path, api, bearer="sk_member"),
        "put",
        "crm_key",
        "--destination",
        "api.crm.example",
        stdin=TYPED,
    )
    wrong = _run(
        _runtime(tmp_path, api),
        "put",
        "crm_key",
        "--form",
        "basic",
        "--destination",
        "api.crm.example",
        stdin=TYPED,
    )

    assert member.exit_code == 1
    assert "403 forbidden: This needs a current organization administrator" in (
        member.output
    )
    assert wrong.exit_code == 1
    assert "wrong at: form.basic.username" in wrong.output
    assert "--FIELD option" in wrong.output
    for result in (member, wrong):
        assert VALUE not in result.output
    assert api.stored == {}


def test_remove_asks_first_and_no_removes_nothing(
    tmp_path: Path, api: FakeAgentSecretsApi
) -> None:
    runtime = _runtime(tmp_path, api)
    _run(runtime, "put", "crm_key", "--destination", "api.crm.example", stdin=TYPED)

    kept = _run(runtime, "remove", "crm_key", stdin="n\n")
    removed = _run(runtime, "remove", "crm_key", "--yes", "--json")
    gone = _run(runtime, "remove", "crm_key", "--yes")

    assert kept.exit_code == 1
    assert "Remove prn:secret:crm_key? It cannot be recovered." in kept.output
    assert removed.exit_code == 0, removed.output
    assert json.loads(removed.stdout) == {"name": "crm_key"}
    assert gone.exit_code == 1
    assert "404 not_found: Your organization has no secret stored under that name" in (
        gone.output
    )
    assert api.calls == [
        ("PUT", f"{PATH}/crm_key"),
        ("DELETE", f"{PATH}/crm_key"),
        ("DELETE", f"{PATH}/crm_key"),
    ]
