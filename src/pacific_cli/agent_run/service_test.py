"""A run from start to end against a deployment that checks every request, and every way it is told no."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_NEEDS_AGENT_KEY,
    PACIFIC_CLI_AGENT_RUN_NO_EGRESS,
    PACIFIC_CLI_AGENT_RUN_NOT_STARTED,
    PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN,
)
from pacific_cli.agent_run.fake_egress_test import (
    ACCOUNTABLE_USER_ID,
    ACTING_USER_ID,
    AGENT_IDENTITY_ID,
    AGENT_KEY,
    API,
    APPROVAL_URL,
    EGRESS,
    ISSUER_KEY_ID,
    NEEDS_APPROVAL,
    NOT_PERMITTED,
    ORGANIZATION_ID,
    OUTSIDE_BODY,
    OUTSIDE_URL,
    REFUSED,
    SECRET_NAME,
    SECRET_VALUE,
    STATUS_URL,
    TOKEN_PATH,
    FakeAgentRunDeployment,
    claims_of,
    digest,
    fake_runtime,
    proof_of,
    refusal_body,
)
from pacific_cli.agent_run.service import PacificCliAgentRunService
from pacific_cli.agent_run.store import PacificCliAgentRunStore
from pacific_cli.agent_run.types import (
    PacificCliAgentRunPresentRequest,
    PacificCliAgentRunRefusedError,
)
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliOAuthClientId,
    PacificCliOAuthCredential,
)

ASK = PacificCliAgentRunPresentRequest(
    secret=SECRET_NAME, method="GET", url=OUTSIDE_URL
)

#: How an edge in front of a hosted egress answers in place of the egress's own
#: 502: the opening of the page it shows, as it arrived.
EDGE_PAGE = (
    b'<!DOCTYPE html> <!--[if lt IE 7]> <html class="no-js ie6 oldie" lang="en-US">'
    b' <![endif]--> <!--[if gt IE 8]><!--> <html class="no-js" lang="en-US">'
    b" <!--<![endif]--> <head> <title>pacific.test | 502: Bad gateway</title>"
    b' <meta charset="UTF-8" /> </head> <body> <div id="cf-wrapper"> </div> </body>'
    b" </html>"
)


@pytest.fixture
def deployment() -> FakeAgentRunDeployment:
    return FakeAgentRunDeployment()


class Terminal:
    """What the service said on stderr, and how long it paused between status reads."""

    def __init__(self) -> None:
        self.said: list[str] = []
        self.slept: list[float] = []


def _service(
    runtime: PacificCliRuntime,
    *,
    egress_url: str | None = None,
    terminal: Terminal | None = None,
    approval_timeout: timedelta = timedelta(seconds=30),
) -> PacificCliAgentRunService:
    terminal = terminal or Terminal()
    return PacificCliAgentRunService(
        runtime.client(),
        http=runtime.http,
        store=PacificCliAgentRunStore.for_profile(
            runtime.resolved().name, settings=runtime.settings
        ),
        settings=runtime.settings.model_copy(
            update={"agent_approval_timeout": approval_timeout}
        ),
        egress_url=egress_url,
        notify=terminal.said.append,
        sleep=terminal.slept.append,
    )


def _run_file(tmp_path: Path) -> Path:
    return tmp_path / "config" / "agent-runs" / "agent.json"


def _seed(tmp_path: Path) -> str:
    return json.loads(_run_file(tmp_path).read_text(encoding="utf-8"))["private_key"]


def _browser_session() -> PacificCliOAuthCredential:
    return PacificCliOAuthCredential(
        access_token=SecretStr("person-access-token"),
        refresh_token=SecretStr("person-refresh-token"),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        client_id=PacificCliOAuthClientId("cli"),
        issuer=API,
        token_endpoint=f"{API}/oauth/token",
        revocation_endpoint=None,
        resource=API,
    )


def test_a_run_starts_is_recognised_by_the_egress_and_has_a_secret_used_for_it(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))

    started = service.start(ephemeral=False).description
    identity = service.whoami().parsed
    reply = service.present(ASK)

    assert started.workload == (
        f"wimse://pacific.test/organizations/{ORGANIZATION_ID}"
        f"/agents/{AGENT_IDENTITY_ID}/runs/{started.run_id}"
    )
    assert started.organization_id == ORGANIZATION_ID
    assert started.agent_identity_id == AGENT_IDENTITY_ID
    assert started.accountable_user == ACCOUNTABLE_USER_ID
    assert started.acting_user == ACTING_USER_ID
    assert (started.issuer, started.key_id) == (API, ISSUER_KEY_ID)
    assert (started.api_url, started.egress_url) == (API, EGRESS)
    assert started.run_file == _run_file(tmp_path)
    assert started.identity_token is None
    # The issuer answers `now + lifetime` to the microsecond; `iat` is whole seconds.
    assert timedelta(seconds=900) <= started.expires_at - started.issued_at
    assert started.expires_at - started.issued_at < timedelta(seconds=901)
    assert identity.workload == started.workload
    assert identity.run_key == started.run_id
    assert identity.accountable_user_id == ACCOUNTABLE_USER_ID
    assert (reply.status, reply.content()) == (200, OUTSIDE_BODY)
    assert deployment.answers == ["200", "200"]
    # The egress attached the secret; the run only named it.
    assert deployment.outside_requests == [
        {
            "method": "GET",
            "url": OUTSIDE_URL,
            "headers": {"authorization": f"Bearer {SECRET_VALUE}"},
            "json_body": None,
        }
    ]


def test_the_agent_key_goes_to_the_token_route_and_nowhere_else(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))

    service.start(ephemeral=False)
    service.whoami()
    service.present(ASK)

    token_request, *egress_requests = deployment.requests
    assert (token_request.method, token_request.url) == ("POST", f"{API}{TOKEN_PATH}")
    assert token_request.headers["Authorization"] == f"Bearer {AGENT_KEY}"
    asked = json.loads(token_request.content)
    assert set(asked) == {"public_key"}
    assert set(asked["public_key"]) == {"kty", "crv", "x", "alg"}
    assert len(egress_requests) == 2
    for request in egress_requests:
        sent = f"{request.url} {dict(request.headers)} {request.content!r}"
        assert AGENT_KEY not in sent
        assert SECRET_VALUE not in sent
        assert _seed(tmp_path) not in sent
        assert "Bearer" not in sent
        assert request.headers["Authorization"].startswith("WPT ")
        assert request.headers["Workload-Identity-Token"] == deployment.issued[0]
    assert _seed(tmp_path) not in token_request.content.decode()


def test_the_bytes_a_proof_hashes_are_the_bytes_that_are_sent(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    request = PacificCliAgentRunPresentRequest(
        secret=SECRET_NAME,
        method="POST",
        url="https://api.crm.example/v1/accounts?expand=owner&note=a%20b",
        headers={"Idempotency-Key": "k-1", "Accept": "application/json"},
        json_body={"name": "Acme — Zürich", "tiers": ["gold", 1, None], "open": True},
    )
    service.start(ephemeral=False)

    service.present(request)

    sent = deployment.admitted[-1]
    proof = proof_of(sent)
    assert sent.content == request.body()
    assert proof["pacific.app/body_sha256"] == digest(sent.content)
    assert proof["pacific.app/query_sha256"] == digest(b"")
    assert proof["aud"] == f"{EGRESS}/v1/present"
    assert proof["htm"] == "POST"
    assert proof["wth"] == digest(deployment.issued[0].encode("ascii"))
    assert sent.headers["Content-Type"] == "application/json"
    assert deployment.outside_requests[-1] == {
        "method": "POST",
        "url": "https://api.crm.example/v1/accounts?expand=owner&note=a%20b",
        "headers": {
            "Idempotency-Key": "k-1",
            "Accept": "application/json",
            "authorization": f"Bearer {SECRET_VALUE}",
        },
        "json_body": {
            "name": "Acme — Zürich",
            "tiers": ["gold", 1, None],
            "open": True,
        },
    }


def test_each_request_carries_a_proof_of_its_own(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)

    service.whoami()
    service.whoami()
    service.present(ASK)

    proofs = [proof_of(request) for request in deployment.admitted]
    now = int(datetime.now(UTC).timestamp())
    assert len({proof["jti"] for proof in proofs}) == 3
    assert all(len(proof["jti"]) >= 22 for proof in proofs)
    assert all(0 < proof["exp"] - now <= 60 for proof in proofs)
    assert deployment.answers == ["200", "200", "200"]


def test_a_lapsing_token_is_renewed_with_the_same_key_and_the_run_stays_the_run(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.token_lifetime = timedelta(seconds=45)
    service = _service(fake_runtime(tmp_path, deployment))
    started = service.start(ephemeral=False).description
    seed = _seed(tmp_path)
    deployment.token_lifetime = timedelta(seconds=900)

    identity = service.whoami().parsed
    again = service.whoami().parsed

    first, second = deployment.issued
    assert first != second
    assert claims_of(first)["sub"] == claims_of(second)["sub"] == started.workload
    assert claims_of(first)["cnf"] == claims_of(second)["cnf"]
    assert identity.run_key == again.run_key == started.run_id
    assert _seed(tmp_path) == seed
    saved = service.saved()
    assert saved.identity_token == second
    assert saved.expires_at - datetime.now(UTC) > timedelta(minutes=14)
    # Renewed once: the second command found the token the first one saved.
    assert [request.url.path for request in deployment.requests].count(TOKEN_PATH) == 2
    assert deployment.admitted[0].headers["Workload-Identity-Token"] == second


def test_a_token_that_is_not_lapsing_is_not_asked_for_again(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    _service(runtime).start(ephemeral=False)
    # Once started, the run needs no API key until its token lapses.
    runtime.profiles.clear_credential("agent")
    service = _service(runtime)

    service.whoami()
    service.present(ASK)
    service.proof("GET", target="/v1/identity")

    assert len(deployment.issued) == 1


def test_renewing_needs_the_agent_key_and_says_so_before_sending_anything(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.token_lifetime = timedelta(seconds=45)
    runtime = fake_runtime(tmp_path, deployment)
    _service(runtime).start(ephemeral=False)
    runtime.profiles.clear_credential("agent")
    sent_before = len(deployment.requests)

    with pytest.raises(PacificCliError) as raised:
        _service(runtime).whoami()

    assert raised.value.format_message() == PACIFIC_CLI_AGENT_RUN_NEEDS_AGENT_KEY
    assert len(deployment.requests) == sent_before


def test_a_run_is_not_renewed_as_another_agent_or_at_another_api(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.token_lifetime = timedelta(seconds=45)
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime)
    service.start(ephemeral=False)
    saved = service.saved()
    store = PacificCliAgentRunStore.for_profile("agent", settings=runtime.settings)

    store.save(
        saved.model_copy(
            update={"workload": saved.workload.replace("0002/runs", "0009/runs")}
        )
    )
    with pytest.raises(PacificCliError, match="no longer names the agent"):
        service.whoami()
    store.save(saved.model_copy(update={"api_url": "https://api.elsewhere.test"}))
    with pytest.raises(
        PacificCliError, match="started against https://api.elsewhere.test"
    ):
        service.whoami()

    assert deployment.admitted == []


OTHER_API = "https://api.elsewhere.test"
OTHER_EGRESS = "https://egress.elsewhere.test"


def _repointed(tmp_path: Path, deployment: FakeAgentRunDeployment) -> PacificCliRuntime:
    """The ``agent`` profile pointed at another server, with the run saved for the old one still on disk.

    Nothing forgets the run here, which is how an edited ``config.json`` or a
    run kept with ``--run-file`` leaves things. The new server's key is
    stored, so the server is all that stands between the old run and a send.
    """
    repointed = PacificCliRuntime(
        PacificCliSettings(config_dir=tmp_path / "config"),
        environment=PacificCliEnvironment(
            profile=None, api_key=None, base_url=None, mcp_url=None, egress_url=None
        ),
        http=httpx.Client(transport=httpx.MockTransport(deployment.handle)),
        requested_profile=None,
    )
    repointed.profiles.add(
        "agent", base_url=OTHER_API, egress_url=OTHER_EGRESS, make_current=True
    )
    repointed.profiles.save_credential(
        "agent", credential=PacificCliApiKeyCredential(api_key=SecretStr(AGENT_KEY))
    )
    return repointed


def test_a_run_is_not_used_once_its_profile_points_at_another_server(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    """The token has fifteen minutes left and the old egress would still take it: the CLI must not send it."""
    _service(fake_runtime(tmp_path, deployment)).start(ephemeral=False)
    assert _run_file(tmp_path).exists()
    service = _service(_repointed(tmp_path, deployment))
    sent_before = len(deployment.requests)

    refused = []
    for use in (
        service.whoami,
        lambda: service.present(ASK),
        lambda: service.present_once_approved(ASK),
        lambda: service.proof("GET", target="/v1/identity"),
        service.session,
    ):
        with pytest.raises(PacificCliError) as raised:
            use()
        refused.append(raised.value.format_message())

    assert len(deployment.requests) == sent_before
    assert deployment.admitted == []
    assert deployment.outside_requests == []
    for message in refused:
        assert f"was started against {API}" in message
        assert f"this profile points at {OTHER_API}" in message
        assert "nothing was sent" in message
        assert "`pacific agent-run start`" in message


def test_naming_the_old_egress_does_not_bring_a_repointed_run_back(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    _service(fake_runtime(tmp_path, deployment)).start(ephemeral=False)
    service = _service(_repointed(tmp_path, deployment), egress_url=EGRESS)
    sent_before = len(deployment.requests)

    with pytest.raises(PacificCliError, match="was started against"):
        service.whoami()

    assert len(deployment.requests) == sent_before


def test_a_repointed_run_can_still_be_read_and_ended_and_a_new_one_begun(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    """Reading and deleting send nothing; ``start`` puts a run for the new server in its place."""
    _service(fake_runtime(tmp_path, deployment)).start(ephemeral=False)
    old_seed = _seed(tmp_path)
    service = _service(_repointed(tmp_path, deployment))
    sent_before = len(deployment.requests)

    shown = service.described(service.saved())
    ended = service.end()

    assert (shown.api_url, shown.egress_url) == (API, EGRESS)
    assert ended.ended
    assert not _run_file(tmp_path).exists()
    assert len(deployment.requests) == sent_before
    assert old_seed not in shown.printed()


def test_a_run_is_used_only_as_the_profile_it_was_started_under(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    """``Agent`` and ``agent`` are two profiles and, on a volume that ignores case, one file."""
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime)
    service.start(ephemeral=False)
    store = PacificCliAgentRunStore.for_profile("agent", settings=runtime.settings)
    started = service.saved()
    sent_before = len(deployment.requests)

    store.save(started.model_copy(update={"profile": "Agent"}))
    with pytest.raises(PacificCliError) as raised:
        service.whoami()
    store.save(started.model_copy(update={"profile": None}))
    unnamed = service.whoami()

    assert started.profile == "agent"
    message = raised.value.format_message()
    assert "was started under the profile 'Agent', not 'agent'" in message
    assert "nothing was sent" in message
    assert "pacific -p Agent agent-run" in message
    assert len(deployment.requests) == sent_before + 1
    assert unnamed.parsed.workload == started.workload


def test_a_run_file_written_before_runs_named_their_profile_still_loads(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime)
    service.start(ephemeral=False)
    written = json.loads(_run_file(tmp_path).read_text(encoding="utf-8"))
    del written["profile"]
    _run_file(tmp_path).write_text(json.dumps(written), encoding="utf-8")

    assert service.saved().profile is None
    assert service.whoami().parsed.run_key == service.saved().public_key.thumbprint()


def test_starting_again_carries_on_the_run_with_its_key_and_a_new_token(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))

    first = service.start(ephemeral=False)
    first_seed = _seed(tmp_path)
    second = service.start(ephemeral=False)

    assert not first.resumed
    assert second.resumed
    assert second.description.run_id == first.description.run_id
    assert second.description.workload == first.description.workload
    assert _seed(tmp_path) == first_seed
    # Carrying on asks the API again, so the agent's key is checked once more.
    assert len(deployment.issued) == 2
    assert service.saved().identity_token == deployment.issued[-1]
    assert service.whoami().parsed.run_key == first.description.run_id


def test_starting_a_new_run_replaces_the_run_with_a_new_key(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))

    first = service.start(ephemeral=False)
    first_seed = _seed(tmp_path)
    second = service.start(ephemeral=False, new=True)

    assert not second.resumed
    assert first.description.run_id != second.description.run_id
    assert _seed(tmp_path) != first_seed
    assert service.whoami().parsed.run_key == second.description.run_id


def test_starting_when_the_key_names_another_agent_begins_a_new_run(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    terminal = Terminal()
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime, terminal=terminal)
    first = service.start(ephemeral=False)
    store = PacificCliAgentRunStore.for_profile("agent", settings=runtime.settings)
    saved = service.saved()
    store.save(
        saved.model_copy(
            update={"workload": saved.workload.replace("0002/runs", "0009/runs")}
        )
    )

    second = service.start(ephemeral=False)

    assert not second.resumed
    assert second.description.run_id != first.description.run_id
    assert any("no longer names the agent" in line for line in terminal.said)


def test_renew_gets_a_new_token_for_the_same_run_even_after_it_lapsed(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime)
    started = service.start(ephemeral=False).description
    store = PacificCliAgentRunStore.for_profile("agent", settings=runtime.settings)
    saved = service.saved()
    store.save(
        saved.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(hours=1)})
    )

    renewal = service.renew(only_if_due=False)

    assert renewal.renewed
    assert renewal.description.run_id == started.run_id
    assert renewal.description.workload == started.workload
    assert renewal.description.expires_at - datetime.now(UTC) > timedelta(minutes=14)
    assert service.whoami().parsed.run_key == started.run_id


def test_renew_if_due_asks_nothing_of_a_token_that_is_not_lapsing(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)

    renewal = service.renew(only_if_due=True)

    assert not renewal.renewed
    assert len(deployment.issued) == 1


def test_an_identity_token_the_egress_finds_lapsed_is_renewed_and_the_request_sent_once_more(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    terminal = Terminal()
    service = _service(fake_runtime(tmp_path, deployment), terminal=terminal)
    started = service.start(ephemeral=False).description
    # The egress's clock is ahead of this one: it finds the first token lapsed.
    deployment.lapsed_at_the_door = 1

    reply = service.present(ASK)

    assert reply.status == 200
    assert deployment.answers[-2:] == ["identity_token_expired", "200"]
    assert len(deployment.issued) == 2
    assert len(deployment.outside_requests) == 1
    assert service.whoami().parsed.run_key == started.run_id
    assert any("lapsed; renewing it" in line for line in terminal.said)


def test_an_identity_token_the_egress_still_finds_lapsed_is_refused_after_one_renewal(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    deployment.lapsed_at_the_door = 5

    with pytest.raises(PacificCliAgentRunRefusedError) as raised:
        service.present(ASK)

    assert raised.value.refused.error_code == "identity_token_expired"
    assert len(deployment.issued) == 2
    assert deployment.outside_requests == []


def test_an_ephemeral_start_writes_nothing(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))

    started = service.start(ephemeral=True).description

    assert started.run_file is None
    assert started.organization_id == ORGANIZATION_ID
    assert not _run_file(tmp_path).exists()
    assert not _run_file(tmp_path).parent.exists()
    with pytest.raises(PacificCliError) as raised:
        service.whoami()
    assert raised.value.format_message() == PACIFIC_CLI_AGENT_RUN_NOT_STARTED


def test_ending_deletes_the_run_and_nothing_can_be_sent_as_it(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)

    ended = service.end()
    again = service.end()

    assert (ended.ended, again.ended) == (True, False)
    assert ended.run_file == _run_file(tmp_path)
    assert not _run_file(tmp_path).exists()
    for use in (
        service.whoami,
        lambda: service.present(ASK),
        lambda: service.proof("GET", target="/v1/identity"),
        service.session,
    ):
        with pytest.raises(PacificCliError) as raised:
            use()
        assert raised.value.format_message() == PACIFIC_CLI_AGENT_RUN_NOT_STARTED


@pytest.mark.parametrize("signed_in_as", ["a person", "nobody"])
def test_a_browser_sign_in_or_no_credential_is_not_an_agent_key(
    tmp_path: Path, deployment: FakeAgentRunDeployment, signed_in_as: str
) -> None:
    runtime = (
        fake_runtime(tmp_path, deployment, credential=_browser_session())
        if signed_in_as == "a person"
        else fake_runtime(tmp_path, deployment, signed_out=True)
    )

    with pytest.raises(PacificCliError) as raised:
        _service(runtime).start(ephemeral=False)

    assert raised.value.format_message() == (
        "an agent run needs an agent's own API key; set PACIFIC_API_KEY or run "
        "`pacific auth set-key`"
    )
    assert deployment.requests == []
    assert not _run_file(tmp_path).exists()


@pytest.mark.parametrize(
    ("status", "detail", "says"),
    [
        (
            403,
            {
                "error_code": "agent_run_needs_agent_key",
                "message": "This key is not an agent's own.",
                "hint": "Mint the agent a key.",
                "suggested_tools": [],
            },
            "This API key is a person's, not an agent's own",
        ),
        (
            403,
            {
                "error_code": "agent_run_needs_accountable_person",
                "message": "Nobody owns this key.",
                "hint": "",
                "suggested_tools": [],
            },
            "This agent key has no owner, so nobody answers for what its runs do",
        ),
        (
            503,
            {
                "error_code": "agent_run_identity_unavailable",
                "message": "Not configured.",
                "hint": "",
                "suggested_tools": [],
            },
            "This server issues no run identity tokens",
        ),
        (
            403,
            {
                "reason": "insufficient_scope",
                "message": "This key lacks a scope.",
                "required": "tools:read",
            },
            "This API key does not hold tools:read",
        ),
        (404, "Not Found", "This server has no route that issues run identity tokens"),
        (500, "Internal Server Error", "500"),
    ],
)
def test_a_token_route_refusal_is_one_sentence_on_what_to_do(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    status: int,
    detail: dict | str,
    says: str,
) -> None:
    deployment.token_refusal = (status, detail)

    with pytest.raises(PacificCliError) as raised:
        _service(fake_runtime(tmp_path, deployment)).start(ephemeral=False)

    message = raised.value.format_message()
    assert says in message
    assert str(status) in message
    assert AGENT_KEY not in message
    assert raised.value.exit_code == 1
    assert not _run_file(tmp_path).exists()


def test_an_api_key_the_server_does_not_know_is_refused_without_repeating_it(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.agent_keys = set()

    with pytest.raises(PacificCliError) as raised:
        _service(fake_runtime(tmp_path, deployment)).start(ephemeral=False)

    message = raised.value.format_message()
    assert message.startswith("401")
    assert AGENT_KEY not in message
    assert AGENT_KEY not in repr(raised.value)


def test_a_token_for_another_key_is_not_kept(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    """An API that answers with some other run's token: the run could never prove it."""
    runtime = fake_runtime(tmp_path, deployment)
    other = _service(fake_runtime(tmp_path / "other", deployment))
    other.start(ephemeral=False)
    stolen = other.saved()
    answer = {
        "identity_token": stolen.identity_token,
        "workload": stolen.workload,
        "expires_at": stolen.expires_at.isoformat(),
    }

    def swapped(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json=answer)
        return deployment.handle(request)

    runtime.http = httpx.Client(transport=httpx.MockTransport(swapped))

    with pytest.raises(PacificCliError, match="names another key than this run's"):
        _service(runtime).start(ephemeral=False)

    assert not _run_file(tmp_path).exists()


def test_a_renewal_answered_with_a_token_for_another_key_is_not_kept(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    """The answer names this run's workload beside a token that is some other run's."""
    deployment.token_lifetime = timedelta(seconds=45)
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime)
    service.start(ephemeral=False)
    started = service.saved()
    other = _service(fake_runtime(tmp_path / "other", deployment))
    other.start(ephemeral=False)
    stolen = other.saved()
    answer = {
        "identity_token": stolen.identity_token,
        "workload": started.workload,
        "expires_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
    }

    def swapped(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json=answer)
        return deployment.handle(request)

    runtime.http = httpx.Client(transport=httpx.MockTransport(swapped))
    renewing = _service(runtime)
    admitted_before = len(deployment.admitted)

    with pytest.raises(PacificCliError, match="names another key than this run's"):
        renewing.whoami()

    assert renewing.saved() == started
    assert len(deployment.admitted) == admitted_before


def test_no_egress_anywhere_names_the_three_ways_to_set_one(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    runtime.profiles.add("bare", base_url="https://api.bare.test", make_current=True)
    runtime.profiles.save_credential(
        "bare", credential=runtime.profiles.credentials().profiles["agent"]
    )

    with pytest.raises(PacificCliError) as raised:
        _service(runtime).start(ephemeral=False)

    message = raised.value.format_message()
    assert message == PACIFIC_CLI_AGENT_RUN_NO_EGRESS
    assert "--egress-url" in message
    assert "PACIFIC_EGRESS_URL" in message
    assert "pacific profile add" in message
    assert deployment.requests == []


def test_a_run_keeps_talking_to_the_egress_it_was_started_for(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    runtime.profiles.add(
        "agent", base_url=API, egress_url="https://old.egress.test", make_current=True
    )
    started = _service(runtime, egress_url=EGRESS).start(ephemeral=False).description

    # No flag now, and the profile names another egress: the run's own wins.
    identity = _service(runtime).whoami().parsed
    described = _service(runtime).described(_service(runtime).saved())
    with pytest.raises(
        httpx.ConnectError, match="nothing answers at https://other.test"
    ):
        _service(runtime, egress_url="https://other.test").whoami()

    assert started.egress_url == EGRESS
    assert identity.run_key == started.run_id
    assert described.egress_url == EGRESS
    assert deployment.admitted[0].url == f"{EGRESS}/v1/identity"


def test_a_proof_is_good_for_whoever_sends_exactly_that_request_once(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime)
    service.start(ephemeral=False)
    body = ASK.body()

    read = service.proof("get", target="/v1/identity")
    write = service.proof("POST", target=f"{EGRESS}/v1/present", body=body)
    another = httpx.Client(transport=httpx.MockTransport(deployment.handle))
    first = another.get(read.url, headers=read.headers)
    second = another.get(read.url, headers=read.headers)
    presented = another.post(write.url, headers=write.headers, content=body)

    assert (read.method, read.url) == ("GET", f"{EGRESS}/v1/identity")
    assert set(read.headers) == {"Workload-Identity-Token", "Authorization"}
    assert read.claims.aud == f"{EGRESS}/v1/identity"
    assert read.expires_at - datetime.now(UTC) <= timedelta(seconds=60)
    assert first.status_code == 200
    assert second.json()["detail"]["error_code"] == "proof_replayed"
    assert presented.status_code == 200
    assert write.claims.body_sha256 == digest(body)


def test_a_proof_for_a_path_with_a_query_binds_the_query_and_not_the_address(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)

    proof = service.proof("GET", target="/v1/identity?x=1")
    answered = httpx.Client(transport=httpx.MockTransport(deployment.handle)).get(
        proof.url, headers=proof.headers
    )

    assert proof.url == f"{EGRESS}/v1/identity?x=1"
    assert proof.claims.aud == f"{EGRESS}/v1/identity"
    assert proof.claims.query_sha256 == digest(b"x=1")
    assert answered.status_code == 200


@pytest.mark.parametrize("target", ["v1/identity", "ftp://egress.pacific.test/x", ""])
def test_a_proof_is_for_a_path_or_an_http_address(
    tmp_path: Path, deployment: FakeAgentRunDeployment, target: str
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)

    with pytest.raises(PacificCliError, match="neither a path on the egress"):
        service.proof("GET", target=target)


def test_a_use_held_for_approval_is_shown_waited_on_and_asked_again_with_a_new_proof(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.held_for_approval = {SECRET_NAME}
    deployment.approval_states = ["pending", "pending", "approved"]
    terminal = Terminal()
    service = _service(fake_runtime(tmp_path, deployment), terminal=terminal)
    service.start(ephemeral=False)

    reply = service.present_once_approved(ASK)

    assert reply.content() == OUTSIDE_BODY
    assert deployment.answers == ["needs_approval", "200"]
    held, approved = (proof_of(request) for request in deployment.admitted)
    assert held["jti"] != approved["jti"]
    assert deployment.admitted[0].content == deployment.admitted[1].content
    assert APPROVAL_URL in terminal.said[0]
    assert terminal.said[0].startswith(f"needs_approval: {NEEDS_APPROVAL}")
    assert terminal.said[1:] == [
        "Still waiting for approval...",
        "Still waiting for approval...",
        "Approved; sending the request again.",
    ]
    # The status link is read by holding it: no key, no token and no proof go with it.
    assert len(deployment.status_reads) == 3
    for read in deployment.status_reads:
        assert str(read.url) == f"{STATUS_URL}?wait=20"
        assert "authorization" not in read.headers
        assert "workload-identity-token" not in read.headers
    # A server that answers at once is not asked again straight away.
    assert len(terminal.slept) == 2
    assert all(0 < pause <= 1 for pause in terminal.slept)
    assert len(deployment.outside_requests) == 1


@pytest.mark.parametrize(
    ("states", "timeout", "note"),
    [
        (["denied"], timedelta(seconds=30), "The approval request is denied."),
        (
            ["pending", "expired"],
            timedelta(seconds=30),
            "The approval request is expired.",
        ),
        (["escalated"], timedelta(seconds=30), "The approval request is escalated."),
        (["pending"], timedelta(0), "Nobody decided it within 0:00:00."),
    ],
)
def test_a_use_that_is_not_approved_stays_refused_and_says_how_the_wait_ended(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    states: list[str],
    timeout: timedelta,
    note: str,
) -> None:
    deployment.held_for_approval = {SECRET_NAME}
    deployment.approval_states = states
    service = _service(fake_runtime(tmp_path, deployment), approval_timeout=timeout)
    service.start(ephemeral=False)

    with pytest.raises(PacificCliAgentRunRefusedError) as raised:
        service.present_once_approved(ASK)

    lines = raised.value.format_message().splitlines()
    assert lines[0] == f"needs_approval: {NEEDS_APPROVAL}"
    assert APPROVAL_URL in lines[1]
    assert lines[2].strip() == note
    assert raised.value.exit_code == 1
    assert raised.value.refused.approval is not None
    assert deployment.answers == ["needs_approval"]
    assert deployment.outside_requests == []


def test_without_waiting_a_held_use_is_refused_with_where_it_is_decided(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.held_for_approval = {SECRET_NAME}
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)

    with pytest.raises(PacificCliAgentRunRefusedError) as raised:
        service.present(ASK)

    refused = raised.value.refused
    assert (refused.http_status, refused.error_code) == (403, "needs_approval")
    assert refused.approval is not None
    assert refused.approval.approval_url == APPROVAL_URL
    assert refused.approval.status_url == STATUS_URL
    assert refused.approval.step == "self_approval"
    assert deployment.status_reads == []


def test_waiting_changes_nothing_for_a_refusal_that_no_approval_lifts(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.not_permitted = {SECRET_NAME}
    terminal = Terminal()
    service = _service(fake_runtime(tmp_path, deployment), terminal=terminal)
    service.start(ephemeral=False)

    with pytest.raises(PacificCliAgentRunRefusedError) as raised:
        service.present_once_approved(ASK)

    assert raised.value.format_message() == f"not_permitted: {NOT_PERMITTED}"
    assert terminal.said == []
    assert deployment.status_reads == []


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "identity_token_missing"),
        (401, "identity_token_invalid"),
        (401, "identity_token_expired"),
        (401, "proof_missing"),
        (401, "proof_invalid"),
        (401, "proof_expired"),
        (401, "proof_lifetime"),
        (401, "proof_token_mismatch"),
        (401, "proof_audience"),
        (401, "proof_method"),
        (401, "proof_query"),
        (401, "proof_body"),
        (401, "proof_replayed"),
        (400, "request_invalid"),
        (403, "not_enforcing"),
        (403, "not_permitted"),
        (403, "secret_expired"),
        (403, "destination_not_listed"),
        (403, "destination_blocked"),
        (404, "secret_unknown"),
        (413, "body_too_large"),
        (429, "too_many_in_flight"),
        (502, "credential_unavailable"),
        (502, "destination_unreachable"),
        (502, "destination_failed"),
        (502, "reply_withheld"),
        (503, "replay_guard_unavailable"),
        (503, "policy_unavailable"),
        (503, "secret_store_unavailable"),
        (418, "a_code_added_later"),
    ],
)
def test_every_egress_refusal_is_its_code_and_sentence_and_exits_1(
    tmp_path: Path, deployment: FakeAgentRunDeployment, status: int, code: str
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    deployment.egress_answer = (
        status,
        "application/json",
        refusal_body(code, f"The egress's sentence for {code}."),
    )

    with pytest.raises(PacificCliAgentRunRefusedError) as identified:
        service.whoami()
    with pytest.raises(PacificCliAgentRunRefusedError) as presented:
        service.present(ASK)

    for raised in (identified, presented):
        assert raised.value.format_message() == (
            f"{code}: The egress's sentence for {code}."
        )
        assert raised.value.exit_code == 1
        assert raised.value.output().model_dump(mode="json") == {
            "refused": {
                "http_status": status,
                "error_code": code,
                "message": f"The egress's sentence for {code}.",
                "approval": None,
            }
        }


def test_a_real_door_refusal_reaches_the_person_as_the_door_worded_it(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    """Not a canned answer: the fake's door refuses a token it did not sign."""
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    store = PacificCliAgentRunStore.for_profile(
        "agent", settings=fake_runtime(tmp_path, deployment).settings
    )
    saved = service.saved()
    header, claims, signature = saved.identity_token.split(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    store.save(
        saved.model_copy(update={"identity_token": f"{header}.{claims}.{flipped}"})
    )

    with pytest.raises(PacificCliAgentRunRefusedError) as raised:
        service.whoami()

    assert raised.value.format_message() == f"identity_token_invalid: {REFUSED}"
    assert raised.value.refused.http_status == 401


@pytest.mark.parametrize(
    ("status", "content_type", "body", "says"),
    [
        (
            502,
            "text/html",
            b"<html><title>502 Bad Gateway</title><body>nginx</body></html>",
            "502 from GET https://egress.pacific.test/v1/identity, which did not "
            'answer as the agent egress does: an HTML page titled "502 Bad Gateway"',
        ),
        (
            502,
            "text/html; charset=UTF-8",
            EDGE_PAGE,
            'does: an HTML page titled "pacific.test | 502: Bad gateway"',
        ),
        (
            503,
            "text/plain",
            b"<!DOCTYPE html><html><body><h1>Unavailable</h1></body></html>",
            "which did not answer as the agent egress does: an HTML page",
        ),
        (
            504,
            "text/html",
            b"<html><title>Tom &amp; Jerry&#39;s\n   gateway</title></html>",
            'an HTML page titled "Tom & Jerry\'s gateway"',
        ),
        (
            502,
            "text/plain",
            b"upstream connect error or disconnect/reset before headers",
            "does: upstream connect error or disconnect/reset before headers",
        ),
        (404, "application/json", b'{"detail":"Not Found"}', "404 from GET"),
        (200, "application/json", b'{"status":"ok"}', "200 from GET"),
        (200, "text/plain", b"", "200 from GET"),
    ],
)
def test_an_answer_that_is_not_the_egresss_is_one_line_naming_the_request(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    status: int,
    content_type: str,
    body: bytes,
    says: str,
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    deployment.egress_answer = (status, content_type, body)

    with pytest.raises(PacificCliError) as raised:
        service.whoami()

    message = raised.value.format_message()
    assert says in message
    assert "\n" not in message
    assert "<" not in message
    assert not isinstance(raised.value, PacificCliAgentRunRefusedError)
    # Asking who the run is has nothing sent anywhere, whatever answered.
    assert PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN not in message


@pytest.mark.parametrize(
    ("status", "content_type", "body"),
    [
        (502, "text/html; charset=UTF-8", EDGE_PAGE),
        (504, "text/html", b"<html><title>504 Gateway Time-out</title></html>"),
        (500, "text/plain", b"Internal Server Error"),
        (502, "application/json", b'{"detail":"Bad Gateway"}'),
    ],
)
def test_a_secret_use_answered_by_something_else_says_it_may_have_been_sent(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    status: int,
    content_type: str,
    body: bytes,
) -> None:
    """A proxy that shows its own page for the egress's 502 hides a use that was sent."""
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    deployment.egress_answer = (status, content_type, body)

    with pytest.raises(PacificCliError) as raised:
        service.present(ASK)

    message = raised.value.format_message()
    assert message.startswith(
        f"{status} from POST https://egress.pacific.test/v1/present, which did "
        "not answer as the agent egress does"
    )
    assert message.endswith(f". {PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN}")
    assert "\n" not in message
    assert "<" not in message
    assert raised.value.exit_code == 1
    assert not isinstance(raised.value, PacificCliAgentRunRefusedError)


@pytest.mark.parametrize(
    ("status", "content_type", "body"),
    [
        (403, "text/html", b"<html><title>Attention Required!</title></html>"),
        (404, "application/json", b'{"detail":"Not Found"}'),
        (429, "text/plain", b"rate limited"),
    ],
)
def test_a_secret_use_turned_away_before_the_egress_is_not_said_to_be_unknown(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    status: int,
    content_type: str,
    body: bytes,
) -> None:
    """The egress words every 4xx of its own, so another's came from in front of it."""
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    deployment.egress_answer = (status, content_type, body)

    with pytest.raises(PacificCliError) as raised:
        service.present(ASK)

    message = raised.value.format_message()
    assert message.startswith(f"{status} from POST")
    assert PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN not in message
    assert "\n" not in message


@pytest.mark.parametrize(
    "broken",
    [
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
    ],
)
def test_a_secret_use_whose_connection_ends_says_it_may_have_been_sent(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    broken: type[httpx.TransportError],
) -> None:
    """The egress had the request, or part of it, and may have forwarded it before the connection went."""
    runtime = fake_runtime(tmp_path, deployment)
    _service(runtime).start(ephemeral=False)

    def dropped(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/present":
            raise broken("The read operation timed out", request=request)
        return deployment.handle(request)

    runtime.http = httpx.Client(transport=httpx.MockTransport(dropped))

    with pytest.raises(PacificCliError) as raised:
        _service(runtime).present(ASK)

    message = raised.value.format_message()
    assert message == (
        f"No whole answer came back from POST {EGRESS}/v1/present (The read "
        "operation timed out). Whether the request was sent to the outside "
        "system is not known: the egress may have sent it before the "
        "connection ended. Check before repeating a request that is not safe "
        "to send twice."
    )
    assert "\n" not in message
    assert not isinstance(raised.value, PacificCliAgentRunRefusedError)


@pytest.mark.parametrize(
    "broken", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]
)
def test_a_secret_use_that_never_connected_is_not_said_to_be_unknown(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    broken: type[httpx.TransportError],
) -> None:
    """No connection, no request: the root command says it could not reach the egress."""
    runtime = fake_runtime(tmp_path, deployment)
    _service(runtime).start(ephemeral=False)

    def unreachable(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/present":
            raise broken("All connection attempts failed", request=request)
        return deployment.handle(request)

    runtime.http = httpx.Client(transport=httpx.MockTransport(unreachable))

    with pytest.raises(broken):
        _service(runtime).present(ASK)


def test_a_renewal_that_times_out_is_the_apis_failure_and_nothing_was_asked_of_the_egress(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    deployment.token_lifetime = timedelta(seconds=45)
    runtime = fake_runtime(tmp_path, deployment)
    _service(runtime).start(ephemeral=False)

    def api_hangs(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        return deployment.handle(request)

    runtime.http = httpx.Client(transport=httpx.MockTransport(api_hangs))

    with pytest.raises(httpx.ReadTimeout):
        _service(runtime).present(ASK)

    assert deployment.outside_requests == []


def test_the_egresss_own_502_is_still_its_refusal_and_not_an_unknown_outcome(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    service = _service(fake_runtime(tmp_path, deployment))
    service.start(ephemeral=False)
    deployment.egress_answer = (
        502,
        "application/json",
        refusal_body("reply_withheld", "The reply is withheld."),
    )

    with pytest.raises(PacificCliAgentRunRefusedError) as raised:
        service.present(ASK)

    assert raised.value.format_message() == "reply_withheld: The reply is withheld."


def test_no_error_of_a_run_repeats_the_private_key_or_the_agent_key(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    service = _service(runtime)
    service.start(ephemeral=False)
    seed = _seed(tmp_path)
    store = PacificCliAgentRunStore.for_profile("agent", settings=runtime.settings)
    saved = service.saved()
    failures: list[PacificCliError] = []

    def failing(broken: dict, use) -> None:
        store.save(saved.model_copy(update=broken))
        with pytest.raises(PacificCliError) as raised:
            use()
        failures.append(raised.value)
        store.save(saved)

    other = _service(fake_runtime(tmp_path / "other", deployment))
    other.start(ephemeral=False)
    failing({"public_key": other.saved().public_key}, service.whoami)
    failing({"private_key": SecretStr(seed[:-3])}, service.whoami)
    failing({"private_key": SecretStr(seed + "AAAA")}, lambda: service.present(ASK))
    failing(
        {"identity_token": "not-a-token"}, lambda: service.described(service.saved())
    )
    failing({"workload": "wimse://nowhere"}, lambda: service.described(service.saved()))
    deployment.egress_answer = (500, "text/plain", b"boom")
    failing({}, service.whoami)
    deployment.egress_answer = None
    deployment.not_permitted = {SECRET_NAME}
    failing({}, lambda: service.present(ASK))

    assert len(failures) == 7
    for failure in failures:
        shown = f"{failure.format_message()} {failure!r} {failure.__cause__!r}"
        assert seed not in shown
        assert seed[:-3] not in shown
        assert AGENT_KEY not in shown
        assert SECRET_VALUE not in shown
