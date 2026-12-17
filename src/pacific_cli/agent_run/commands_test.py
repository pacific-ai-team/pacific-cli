"""``pacific agent-run`` as a script meets it: the exact ``--json`` shapes, what goes to which stream, and the exit codes."""

import base64
import json
import shlex
import stat
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner, Result

from pacific_cli.agent_run.commands import agent_run_group
from pacific_cli.agent_run.config import PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN
from pacific_cli.agent_run.fake_egress_test import (
    ACCOUNTABLE_USER_ID,
    ACTING_USER_ID,
    AGENT_IDENTITY_ID,
    AGENT_KEY,
    API,
    APPROVAL_ID,
    APPROVAL_URL,
    EGRESS,
    ISSUER_KEY_ID,
    NEEDS_APPROVAL,
    NOT_PERMITTED,
    ORGANIZATION_ID,
    OUTSIDE_BODY,
    OUTSIDE_URL,
    SECRET_NAME,
    SECRET_VALUE,
    STATUS_URL,
    FakeAgentRunDeployment,
    claims_of,
    digest,
    fake_runtime,
    proof_of,
)
from pacific_cli.agent_run.service_test import EDGE_PAGE, _browser_session
from pacific_cli.agent_run.types import PacificCliAgentRunRefusalCode
from pacific_cli.auth.commands import profile_group
from pacific_cli.auth.config import PacificCliEnvironment
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.main import pacific_cli

CURL = ("curl", "--secret", SECRET_NAME, OUTSIDE_URL)


@pytest.fixture
def deployment() -> FakeAgentRunDeployment:
    return FakeAgentRunDeployment()


@pytest.fixture
def runtime(tmp_path: Path, deployment: FakeAgentRunDeployment) -> PacificCliRuntime:
    return fake_runtime(tmp_path, deployment)


def _run(runtime: PacificCliRuntime, *args: str) -> Result:
    return CliRunner().invoke(agent_run_group, list(args), obj=runtime)


def _started(runtime: PacificCliRuntime) -> dict:
    started = _run(runtime, "start", "--json")
    assert started.exit_code == 0, started.output
    return json.loads(started.stdout)


def _run_file(tmp_path: Path) -> Path:
    return tmp_path / "config" / "agent-runs" / "agent.json"


def _seed(tmp_path: Path) -> str:
    return json.loads(_run_file(tmp_path).read_text(encoding="utf-8"))["private_key"]


def test_start_prints_the_run_and_json_prints_exactly_its_shape(
    tmp_path: Path, runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    result = _run(runtime, "start", "--json")

    printed = json.loads(result.stdout)
    claims = claims_of(deployment.issued[0])
    assert result.exit_code == 0
    assert result.stderr == ""
    assert list(printed) == [
        "workload",
        "run_id",
        "organization_id",
        "agent_identity_id",
        "accountable_user",
        "acting_user",
        "issuer",
        "key_id",
        "issued_at",
        "expires_at",
        "api_url",
        "egress_url",
        "run_file",
    ]
    assert printed == {
        "workload": claims["sub"],
        "run_id": claims["sub"].rsplit("/", 1)[1],
        "organization_id": str(ORGANIZATION_ID),
        "agent_identity_id": str(AGENT_IDENTITY_ID),
        "accountable_user": str(ACCOUNTABLE_USER_ID),
        "acting_user": str(ACTING_USER_ID),
        "issuer": API,
        "key_id": ISSUER_KEY_ID,
        "issued_at": printed["issued_at"],
        "expires_at": printed["expires_at"],
        "api_url": API,
        "egress_url": EGRESS,
        "run_file": str(_run_file(tmp_path)),
    }
    assert datetime.fromisoformat(printed["issued_at"]).timestamp() == claims["iat"]
    assert (
        int(datetime.fromisoformat(printed["expires_at"]).timestamp()) == claims["exp"]
    )
    assert stat.S_IMODE(_run_file(tmp_path).stat().st_mode) == 0o600
    assert stat.S_IMODE(_run_file(tmp_path).parent.stat().st_mode) == 0o700


def test_start_in_words_says_who_answers_for_the_run_and_where_it_is_kept(
    tmp_path: Path, runtime: PacificCliRuntime
) -> None:
    result = _run(runtime, "start")

    assert result.exit_code == 0
    assert result.stdout.startswith("Started an agent run.\n")
    assert f"answers for it:  {ACCOUNTABLE_USER_ID}" in result.stdout
    assert f"organization:    {ORGANIZATION_ID}" in result.stdout
    assert f"issued by:       {API} (key {ISSUER_KEY_ID})" in result.stdout
    assert f"egress:          {EGRESS}" in result.stdout
    assert f"run file:        {_run_file(tmp_path)} (owner-only" in result.stdout
    assert "UTC" in result.stdout


def test_starting_again_carries_on_the_run_and_new_begins_another(
    tmp_path: Path, runtime: PacificCliRuntime
) -> None:
    first = _started(runtime)

    again = _run(runtime, "start")
    replaced = _run(runtime, "start", "--new", "--json")

    assert again.exit_code == 0, again.output
    assert again.stdout.startswith(
        "Carried on the saved agent run; its run id is unchanged.\n"
    )
    assert f"run id:          {first['run_id']}" in again.stdout
    assert replaced.exit_code == 0, replaced.output
    assert json.loads(replaced.stdout)["run_id"] != first["run_id"]


def test_renew_keeps_the_run_id_and_says_whether_it_asked(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    first = _started(runtime)

    renewed = _run(runtime, "renew", "--json")
    not_due = _run(runtime, "renew", "--if-due")

    assert renewed.exit_code == 0, renewed.output
    assert json.loads(renewed.stdout)["run_id"] == first["run_id"]
    assert len(deployment.issued) == 2
    assert not_due.exit_code == 0, not_due.output
    assert not_due.stdout.startswith(
        "The run's identity token is not due for renewal, so nothing was asked.\n"
    )
    assert len(deployment.issued) == 2


def test_renew_with_no_saved_run_says_to_start(runtime: PacificCliRuntime) -> None:
    result = _run(runtime, "renew")

    assert result.exit_code != 0
    assert "pacific agent-run start" in result.output


def test_an_ephemeral_start_keeps_nothing_and_says_so(
    tmp_path: Path, runtime: PacificCliRuntime
) -> None:
    in_words = _run(runtime, "start", "--ephemeral")
    as_json = _run(runtime, "start", "--ephemeral", "--json")

    assert (in_words.exit_code, as_json.exit_code) == (0, 0)
    assert "Nothing was kept" in in_words.stdout
    assert "run file:" not in in_words.stdout
    assert json.loads(as_json.stdout)["run_file"] is None
    assert "identity_token" not in json.loads(as_json.stdout)
    assert not _run_file(tmp_path).parent.exists()


def test_show_prints_the_saved_run_and_the_token_only_when_asked(
    tmp_path: Path, runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    started = _started(runtime)
    sent_before = len(deployment.requests)

    plain = _run(runtime, "show", "--json")
    with_token = _run(runtime, "show", "--token", "--json")
    in_words = _run(runtime, "show")
    in_words_with_token = _run(runtime, "show", "--token")

    assert json.loads(plain.stdout) == started
    assert json.loads(with_token.stdout) == {
        **started,
        "identity_token": deployment.issued[0],
    }
    assert list(json.loads(with_token.stdout))[-1] == "identity_token"
    assert deployment.issued[0] not in plain.stdout
    assert deployment.issued[0] not in in_words.stdout
    assert in_words_with_token.stdout.rstrip().endswith(deployment.issued[0])
    # The header and claims, decoded, as the issuer signed them.
    assert '"typ": "wit+jwt"' in in_words.stdout
    assert f'"kid": "{ISSUER_KEY_ID}"' in in_words.stdout
    assert f'"pacific.app/accountable_user": "{ACCOUNTABLE_USER_ID}"' in in_words.stdout
    assert f'"sub": "{started["workload"]}"' in in_words.stdout
    # It reads the file and sends nothing.
    assert len(deployment.requests) == sent_before


def test_whoami_json_is_the_egresss_body_unchanged(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    started = _started(runtime)

    as_json = _run(runtime, "whoami", "--json")
    in_words = _run(runtime, "whoami")

    assert as_json.exit_code == 0
    assert as_json.stderr == ""
    assert json.loads(as_json.stdout) == {
        "workload": started["workload"],
        "organization_id": str(ORGANIZATION_ID),
        "agent_identity_id": str(AGENT_IDENTITY_ID),
        "run_key": started["run_id"],
        "accountable_user_id": str(ACCOUNTABLE_USER_ID),
        "acting_user_id": str(ACTING_USER_ID),
        "expires_at": json.loads(as_json.stdout)["expires_at"],
    }
    assert f"run id:          {started['run_id']}" in in_words.stdout
    assert f"answers for it:  {ACCOUNTABLE_USER_ID}" in in_words.stdout
    assert deployment.answers == ["200", "200"]


def test_curl_prints_the_outside_body_to_the_byte_and_json_prints_its_shape(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)

    body = _run(runtime, *CURL)
    as_json = _run(runtime, *CURL, "--json")
    included = _run(runtime, *CURL, "-i")

    assert (body.exit_code, as_json.exit_code, included.exit_code) == (0, 0, 0)
    assert body.stdout_bytes == OUTSIDE_BODY
    assert body.stderr == ""
    assert json.loads(as_json.stdout) == {
        "status": 200,
        "headers": {"content-type": "application/json"},
        "body": OUTSIDE_BODY.decode(),
        "body_base64": base64.b64encode(OUTSIDE_BODY).decode(),
    }
    assert list(json.loads(as_json.stdout)) == [
        "status",
        "headers",
        "body",
        "body_base64",
    ]
    assert included.stdout_bytes == (
        b"HTTP 200 OK\ncontent-type: application/json\n\n" + OUTSIDE_BODY
    )
    assert [request["method"] for request in deployment.outside_requests] == ["GET"] * 3


def test_curl_sends_the_method_headers_and_json_body_it_was_given(
    tmp_path: Path, runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    body_file = tmp_path / "account.json"
    body_file.write_text('{"name": "Acme", "seats": 3}', encoding="utf-8")

    written = _run(
        runtime,
        *CURL,
        "--json-body",
        '{"name": "Acme"}',
        "-H",
        "Idempotency-Key: k-1",
        "-H",
        "accept:application/json",
    )
    from_file = _run(runtime, *CURL, "-X", "put", "--json-body", f"@{body_file}")
    deleted = _run(runtime, *CURL, "-X", "DELETE")

    assert (written.exit_code, from_file.exit_code, deleted.exit_code) == (0, 0, 0)
    posted, put, removed = deployment.outside_requests
    assert (posted["method"], posted["json_body"]) == ("POST", {"name": "Acme"})
    assert posted["headers"] == {
        "Idempotency-Key": "k-1",
        "accept": "application/json",
        "authorization": f"Bearer {SECRET_VALUE}",
    }
    assert (put["method"], put["json_body"]) == ("PUT", {"name": "Acme", "seats": 3})
    assert (removed["method"], removed["json_body"]) == ("DELETE", None)
    # What was proved is what was sent, each time.
    for request in deployment.admitted:
        assert proof_of(request)["pacific.app/body_sha256"] == digest(request.content)


def test_curl_shows_a_body_that_is_not_text_as_bytes_and_as_null(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.outside_body = b"\xff\xd8\xff\xe0\x00\x10JFIF"
    deployment.outside_headers = {"content-type": "image/jpeg"}

    raw = _run(runtime, *CURL)
    as_json = _run(runtime, *CURL, "--json")

    assert raw.stdout_bytes == b"\xff\xd8\xff\xe0\x00\x10JFIF"
    assert json.loads(as_json.stdout) == {
        "status": 200,
        "headers": {"content-type": "image/jpeg"},
        "body": None,
        "body_base64": base64.b64encode(b"\xff\xd8\xff\xe0\x00\x10JFIF").decode(),
    }


def test_curl_exits_0_whatever_the_outside_system_answered_unless_told_to_fail(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.outside_status = 404
    deployment.outside_body = b'{"error":"no such account"}'

    plain = _run(runtime, *CURL)
    included = _run(runtime, *CURL, "-i")
    failing = _run(runtime, *CURL, "--fail")
    failing_json = _run(runtime, *CURL, "--fail", "--json")
    deployment.outside_status = 399
    just_under = _run(runtime, *CURL, "--fail")

    assert plain.exit_code == 0
    assert plain.stdout == '{"error":"no such account"}'
    assert included.stdout.startswith("HTTP 404 Not Found\n")
    assert failing.exit_code == 22
    assert failing.stdout == ""
    assert failing.stderr == "Error: The outside system answered 404\n"
    assert failing_json.exit_code == 22
    assert json.loads(failing_json.stdout)["status"] == 404
    assert json.loads(failing_json.stdout)["body"] == '{"error":"no such account"}'
    assert just_under.exit_code == 0


@pytest.mark.parametrize(
    ("command", "http_status"),
    [(CURL, 403), (("whoami",), 401)],
)
def test_a_refusal_is_one_line_on_stderr_exit_1_and_with_json_its_shape_on_stdout(
    runtime: PacificCliRuntime,
    deployment: FakeAgentRunDeployment,
    command: tuple[str, ...],
    http_status: int,
) -> None:
    _started(runtime)
    code, message = "not_permitted", NOT_PERMITTED
    deployment.not_permitted = {SECRET_NAME}
    if command == ("whoami",):
        code, message = "proof_replayed", "Sent before."
        deployment.egress_answer = (
            401,
            "application/json",
            json.dumps({"detail": {"error_code": code, "message": message}}).encode(),
        )

    in_words = _run(runtime, *command)
    as_json = _run(runtime, *command, "--json")

    for result in (in_words, as_json):
        assert result.exit_code == 1
        assert result.stderr == f"{code}: {message}\n"
    assert in_words.stdout == ""
    assert json.loads(as_json.stdout) == {
        "refused": {
            "http_status": http_status,
            "error_code": code,
            "message": message,
            "approval": None,
        }
    }
    assert deployment.outside_requests == []


def test_a_page_shown_in_place_of_the_egresss_answer_is_one_plain_line(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    """What a hosted egress's edge sends for the egress's own 502, a withheld reply included."""
    _started(runtime)
    deployment.egress_answer = (502, "text/html; charset=UTF-8", EDGE_PAGE)

    in_words = _run(runtime, *CURL)
    as_json = _run(runtime, *CURL, "--json")

    for result in (in_words, as_json):
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            f"Error: 502 from POST {EGRESS}/v1/present, which did not answer as "
            'the agent egress does: an HTML page titled "pacific.test | 502: Bad '
            f'gateway". {PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN}\n'
        )


def test_a_held_use_names_where_it_is_decided_and_json_carries_the_approval(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.held_for_approval = {SECRET_NAME}

    in_words = _run(runtime, *CURL)
    as_json = _run(runtime, *CURL, "--json")

    assert (in_words.exit_code, as_json.exit_code) == (1, 1)
    assert in_words.stderr.splitlines()[0] == f"needs_approval: {NEEDS_APPROVAL}"
    assert APPROVAL_URL in in_words.stderr
    refused = json.loads(as_json.stdout)["refused"]
    assert list(refused) == ["http_status", "error_code", "message", "approval"]
    assert refused["approval"] == {
        "approval_id": APPROVAL_ID,
        "approval_url": APPROVAL_URL,
        "status_url": STATUS_URL,
        "expires_at": refused["approval"]["expires_at"],
        "step": "self_approval",
    }
    assert (refused["http_status"], refused["error_code"]) == (403, "needs_approval")
    assert deployment.status_reads == []


def test_curl_wait_shows_the_link_waits_and_prints_only_the_reply_on_stdout(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.held_for_approval = {SECRET_NAME}

    result = _run(runtime, *CURL, "--wait", "--json")

    assert result.exit_code == 0
    assert json.loads(result.stdout)["body"] == OUTSIDE_BODY.decode()
    assert APPROVAL_URL in result.stderr
    assert "Approved; sending the request again." in result.stderr
    assert deployment.answers == ["needs_approval", "200"]
    assert len(deployment.status_reads) == 1


def test_curl_wait_that_is_denied_stays_refused(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.held_for_approval = {SECRET_NAME}
    deployment.approval_states = ["denied"]

    result = _run(runtime, *CURL, "--wait", "--json")

    assert result.exit_code == 1
    assert json.loads(result.stdout)["refused"]["error_code"] == "needs_approval"
    assert result.stderr.rstrip().endswith("The approval request is denied.")
    assert deployment.outside_requests == []


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ((*CURL, "-H", "no-colon"), "-H takes 'name: value'"),
        ((*CURL, "-H", ": value"), "-H takes 'name: value'"),
        ((*CURL, "--json-body", "[1, 2]"), "--json-body takes a JSON object"),
        ((*CURL, "--json-body", "{not json"), "--json-body takes a JSON object"),
        ((*CURL, "--json-body", "@/no/such/file.json"), "--json-body could not read"),
        (("curl", OUTSIDE_URL), "Missing option '--secret'"),
        (
            ("proof", "GET", "/v1/identity", "--curl", "--json"),
            "two forms of one answer",
        ),
        (
            ("proof", "GET", "/v1/identity", "--body-file", "/no/such/file"),
            "does not exist",
        ),
        (("probe", "--only", "no_such_case"), "is not one of"),
    ],
)
def test_a_command_that_is_written_wrong_is_a_usage_error_and_sends_nothing(
    runtime: PacificCliRuntime,
    deployment: FakeAgentRunDeployment,
    arguments: tuple[str, ...],
    says: str,
) -> None:
    _started(runtime)
    sent_before = len(deployment.requests)

    result = _run(runtime, *arguments)

    assert result.exit_code == 2
    assert says in result.stderr
    assert result.stdout == ""
    assert len(deployment.requests) == sent_before


def test_secrets_lists_what_the_run_may_use_and_json_is_the_egresss_body_unchanged(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.secrets["billing"] = "billing-live-0123456789abcdef"
    deployment.said[SECRET_NAME] = (
        "Acme's CRM: accounts and contacts",
        "https://docs.crm.example/api",
    )
    deployment.held_for_approval = {"billing"}
    host = httpx.URL(OUTSIDE_URL).host

    in_words = _run(runtime, "secrets")
    as_json = _run(runtime, "secrets", "--json")

    assert in_words.exit_code == 0, in_words.output
    assert in_words.stdout == (
        "billing\n"
        "  sent as   bearer\n"
        f"  {host}\n"
        "    GET /  (needs approval)\n"
        "\n"
        f"{SECRET_NAME}: Acme's CRM: accounts and contacts\n"
        "  docs      https://docs.crm.example/api\n"
        "  sent as   bearer\n"
        f"  {host}\n"
        "    GET /\n"
    )
    assert in_words.stderr == ""
    listed = json.loads(as_json.stdout)
    assert listed == deployment._catalog()
    assert [secret["name"] for secret in listed["secrets"]] == ["billing", SECRET_NAME]
    for result in (in_words, as_json):
        assert SECRET_VALUE not in result.output
        assert "billing-live" not in result.output
    assert deployment.outside_requests == []


def test_secrets_says_so_when_nothing_is_the_runs_to_use_or_the_list_stopped_short(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.not_permitted = {SECRET_NAME}

    nothing = _run(runtime, "secrets")
    deployment.egress_answer = (
        200,
        "application/json",
        json.dumps({"secrets": [], "complete": False}).encode(),
    )
    short = _run(runtime, "secrets")

    assert nothing.exit_code == 0
    assert nothing.stdout == "No stored secret is this run's to use.\n"
    assert nothing.stderr == ""
    assert short.exit_code == 0
    assert "this list may be missing some" in short.stderr


def test_a_dry_run_says_where_a_request_stands_and_sends_nothing(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    dry = (*CURL, "--dry-run")

    allowed = _run(runtime, *dry)
    as_json = _run(runtime, *dry, "--json")
    deployment.held_for_approval = {SECRET_NAME}
    held = _run(runtime, *dry, "-X", "DELETE")
    held_json = _run(runtime, *dry, "--json")

    assert allowed.exit_code == 0, allowed.output
    assert allowed.stdout == (
        f"allowed: the egress would send GET {OUTSIDE_URL} with {SECRET_NAME}.\n"
    )
    assert json.loads(as_json.stdout) == {"standing": "allowed"}
    assert held.exit_code == 0, held.output
    assert held.stdout.startswith(
        f"needs_approval: the egress would hold DELETE {OUTSIDE_URL} until"
    )
    assert json.loads(held_json.stdout) == {"standing": "needs_approval"}
    # Nothing was made outside, and nobody was asked: no status link was read.
    assert deployment.outside_requests == []
    assert deployment.status_reads == []
    for result in (allowed, as_json, held, held_json):
        assert result.stderr == ""
        assert SECRET_VALUE not in result.output


def test_a_dry_run_is_refused_as_the_request_itself_would_be(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.not_permitted = {SECRET_NAME}

    in_words = _run(runtime, *CURL, "--dry-run")
    as_json = _run(runtime, *CURL, "--dry-run", "--json")

    for result in (in_words, as_json):
        assert result.exit_code == 1
        assert result.stderr == f"not_permitted: {NOT_PERMITTED}\n"
    assert in_words.stdout == ""
    assert json.loads(as_json.stdout)["refused"]["error_code"] == "not_permitted"
    assert deployment.outside_requests == []


@pytest.mark.parametrize("flag", ["--wait", "-i", "--fail"])
def test_a_dry_run_takes_no_option_that_acts_on_a_reply(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment, flag: str
) -> None:
    _started(runtime)
    sent_before = len(deployment.requests)

    result = _run(runtime, *CURL, "--dry-run", flag)

    assert result.exit_code == 2
    assert "--dry-run sends nothing" in result.stderr
    assert len(deployment.requests) == sent_before


@pytest.mark.parametrize(
    ("command", "route"),
    [(("secrets",), "GET /v1/secrets"), ((*CURL, "--dry-run"), "POST /v1/check")],
)
def test_an_egress_that_predates_a_route_is_said_to_and_curl_still_works(
    runtime: PacificCliRuntime,
    deployment: FakeAgentRunDeployment,
    command: tuple[str, ...],
    route: str,
) -> None:
    _started(runtime)
    deployment.predates_discovery = True

    asked = _run(runtime, *command)
    used = _run(runtime, *CURL)

    assert asked.exit_code == 1
    assert asked.stdout == ""
    assert f"This egress has no {route}; it may predate it." in asked.stderr
    assert used.exit_code == 0, used.output
    assert used.stdout_bytes == OUTSIDE_BODY


def test_skill_prints_the_instructions_and_installs_them_where_a_project_keeps_skills(
    tmp_path: Path,
) -> None:
    """It needs no profile, no run and no egress: nothing is sent."""
    printed = CliRunner().invoke(pacific_cli, ["agent-run", "skill"])
    here = tmp_path / "project"
    here.mkdir()
    installed = CliRunner().invoke(
        pacific_cli, ["agent-run", "skill", "--install", str(here)]
    )
    target = here / ".claude" / "skills" / "pacific-agent-run" / "SKILL.md"

    assert printed.exit_code == 0, printed.output
    assert printed.stdout.startswith("---\nname: pacific-agent-run\ndescription: ")
    for command in ("secrets --json", "--dry-run", "whoami", "start", "--wait"):
        assert f"{command}" in printed.stdout
    assert installed.exit_code == 0, installed.output
    assert installed.stdout == f"Wrote the skill to {target}.\n"
    assert target.read_text(encoding="utf-8") == printed.stdout


def test_every_agent_run_command_the_skill_shows_is_one_the_cli_takes() -> None:
    """The skill is instructions an agent follows to the letter."""
    skill = CliRunner().invoke(pacific_cli, ["agent-run", "skill"]).stdout
    shown = [
        line.strip().removesuffix("\\").strip()
        for line in skill.splitlines()
        if line.strip().startswith("pacific agent-run ")
    ]

    assert len(shown) >= 5
    for line in shown:
        words = shlex.split(line)[2:]
        command = agent_run_group.commands[words[0]]
        # Parsing alone: a wrong flag or a missing argument fails here.
        command.make_context(words[0], words[1:], resilient_parsing=False)


def test_proof_prints_two_headers_another_client_can_send_once(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)

    result = _run(runtime, "proof", "GET", "/v1/identity")

    token_line, proof_line = result.stdout.splitlines()
    assert result.exit_code == 0
    assert token_line == f"Workload-Identity-Token: {deployment.issued[0]}"
    assert proof_line.startswith("Authorization: WPT ")
    assert result.stderr.startswith(f"Good for one GET of {EGRESS}/v1/identity until ")
    another = httpx.Client(transport=httpx.MockTransport(deployment.handle))
    headers = dict(line.split(": ", 1) for line in (token_line, proof_line))
    assert another.get(f"{EGRESS}/v1/identity", headers=headers).status_code == 200
    assert another.get(f"{EGRESS}/v1/identity", headers=headers).status_code == 401


def test_proof_json_prints_exactly_its_shape_with_the_claims_as_they_are_signed(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)

    result = _run(runtime, "proof", "get", "/v1/identity?x=1", "--json")

    printed = json.loads(result.stdout)
    signed = claims_of(printed["headers"]["Authorization"].removeprefix("WPT "))
    assert result.exit_code == 0
    assert result.stderr == ""
    assert list(printed) == ["method", "url", "headers", "claims", "expires_at"]
    assert (printed["method"], printed["url"]) == ("GET", f"{EGRESS}/v1/identity?x=1")
    assert list(printed["headers"]) == ["Workload-Identity-Token", "Authorization"]
    assert printed["headers"]["Workload-Identity-Token"] == deployment.issued[0]
    assert printed["claims"] == signed
    assert list(printed["claims"]) == [
        "aud",
        "exp",
        "jti",
        "wth",
        "htm",
        "pacific.app/query_sha256",
        "pacific.app/body_sha256",
    ]
    assert printed["claims"]["aud"] == f"{EGRESS}/v1/identity"
    assert printed["claims"]["pacific.app/query_sha256"] == digest(b"x=1")
    assert datetime.fromisoformat(printed["expires_at"]).timestamp() == signed["exp"]


def test_proof_curl_prints_a_command_that_sends_the_body_it_proved(
    tmp_path: Path, runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    body_file = tmp_path / "ask it.json"
    body = json.dumps({"secret": SECRET_NAME, "method": "GET", "url": OUTSIDE_URL})
    body_file.write_bytes(body.encode())

    result = _run(
        runtime, "proof", "POST", "/v1/present", "--body-file", str(body_file), "--curl"
    )

    words = shlex.split(result.stdout)
    assert result.exit_code == 0
    assert words[:4] == ["curl", "-X", "POST", f"{EGRESS}/v1/present"]
    assert words[-2:] == ["--data-binary", f"@{body_file}"]
    headers = dict(
        words[index + 1].split(": ", 1)
        for index, word in enumerate(words)
        if word == "-H"
    )
    assert set(headers) == {"Workload-Identity-Token", "Authorization", "Content-Type"}
    # What curl would send, sent: the egress takes it, and uses the secret.
    answered = httpx.Client(transport=httpx.MockTransport(deployment.handle)).post(
        words[3], headers=headers, content=body_file.read_bytes()
    )
    assert answered.status_code == 200
    assert base64.b64decode(answered.json()["body_base64"]) == OUTSIDE_BODY


def test_probe_lists_every_case_and_json_prints_exactly_its_shape(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)

    as_json = _run(runtime, "probe", "--json")
    in_words = _run(runtime, "probe")

    printed = json.loads(as_json.stdout)
    assert (as_json.exit_code, in_words.exit_code) == (0, 0)
    assert as_json.stderr == ""
    assert list(printed) == ["cases", "passed"]
    assert printed["passed"] is True
    assert len(printed["cases"]) == 13
    assert all(
        list(case) == ["case", "expected", "got", "http_status", "passed"]
        for case in printed["cases"]
    )
    assert printed["cases"][0] == {
        "case": "no_identity_token",
        "expected": "identity_token_missing",
        "got": "identity_token_missing",
        "http_status": 401,
        "passed": True,
    }
    assert printed["cases"][3] == {
        "case": "valid",
        "expected": "accepted",
        "got": "accepted",
        "http_status": 200,
        "passed": True,
    }
    lines = in_words.stdout.splitlines()
    assert lines[0].split() == ["case", "expected", "got", "http"]
    assert lines[5].split() == [
        "replayed_proof",
        "proof_replayed",
        "proof_replayed",
        "401",
        "ok",
    ]
    assert lines[-1] == "13 of 13 answered as they must be."


def test_probe_exits_1_against_an_egress_that_takes_a_proof_twice(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)
    deployment.skipped = {PacificCliAgentRunRefusalCode.PROOF_REPLAYED}

    as_json = _run(runtime, "probe", "--json")
    in_words = _run(runtime, "probe")
    only = _run(runtime, "probe", "--only", "valid", "--only", "no_proof", "--json")

    printed = json.loads(as_json.stdout)
    assert (as_json.exit_code, in_words.exit_code, only.exit_code) == (1, 1, 0)
    assert printed["passed"] is False
    assert [case["case"] for case in printed["cases"] if not case["passed"]] == [
        "replayed_proof"
    ]
    assert as_json.stderr == (
        "Error: The egress answered 1 of 13 probe requests otherwise than it must\n"
    )
    assert [
        line.split() for line in in_words.stdout.splitlines() if "DIFFERS" in line
    ] == [["replayed_proof", "proof_replayed", "accepted", "200", "DIFFERS"]]
    assert "12 of 13 answered as they must be." in in_words.stdout
    assert [case["case"] for case in json.loads(only.stdout)["cases"]] == [
        "no_proof",
        "valid",
    ]


def test_end_deletes_the_run_and_the_commands_that_need_one_say_to_start(
    tmp_path: Path, runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    _started(runtime)

    ended = _run(runtime, "end", "--json")
    again = _run(runtime, "end")
    sent_before = len(deployment.requests)
    after = [
        _run(runtime, *command)
        for command in (
            ("whoami",),
            CURL,
            ("probe",),
            ("show",),
            ("proof", "GET", "/v1/identity"),
            ("whoami", "--json"),
        )
    ]

    assert json.loads(ended.stdout) == {
        "ended": True,
        "run_file": str(_run_file(tmp_path)),
    }
    assert again.stdout == f"There was no saved run at {_run_file(tmp_path)}.\n"
    assert not _run_file(tmp_path).exists()
    for result in after:
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            "Error: There is no saved agent run; run `pacific agent-run start` first\n"
        )
    assert len(deployment.requests) == sent_before


def test_a_browser_sign_in_is_told_it_is_not_an_agent_key_before_anything_is_sent(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment, credential=_browser_session())

    result = _run(runtime, "start", "--json")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Error: an agent run needs an agent's own API key; set PACIFIC_API_KEY or "
        "run `pacific auth set-key`\n"
    )
    assert deployment.requests == []


def test_the_run_file_is_where_the_option_or_the_environment_puts_it(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    by_option = tmp_path / "elsewhere" / "run.json"
    by_environment = tmp_path / "from-env" / "run.json"
    environment = {"PACIFIC_AGENT_RUN_FILE": str(by_environment)}

    started = _run(runtime, "--run-file", str(by_option), "start", "--json")
    whoami = _run(runtime, "--run-file", str(by_option), "whoami", "--json")
    without = _run(runtime, "whoami")
    env_started = CliRunner().invoke(
        agent_run_group, ["start", "--json"], obj=runtime, env=environment
    )
    option_wins = CliRunner().invoke(
        agent_run_group,
        ["--run-file", str(by_option), "show", "--json"],
        obj=runtime,
        env=environment,
    )

    assert json.loads(started.stdout)["run_file"] == str(by_option)
    assert stat.S_IMODE(by_option.stat().st_mode) == 0o600
    assert stat.S_IMODE(by_option.parent.stat().st_mode) == 0o700
    assert json.loads(whoami.stdout)["run_key"] == json.loads(started.stdout)["run_id"]
    assert without.exit_code == 1
    assert not _run_file(tmp_path).exists()
    assert json.loads(env_started.stdout)["run_file"] == str(by_environment)
    assert by_environment.exists()
    assert (
        json.loads(option_wins.stdout)["run_id"] == json.loads(started.stdout)["run_id"]
    )


def test_the_egress_is_the_option_then_the_environment_then_the_runs_then_the_profiles(
    tmp_path: Path, deployment: FakeAgentRunDeployment
) -> None:
    runtime = fake_runtime(tmp_path, deployment)
    runtime.profiles.add(
        "agent",
        base_url=API,
        egress_url="https://profile.egress.test",
        make_current=True,
    )
    from_environment = fake_runtime(
        tmp_path,
        deployment,
        environment=PacificCliEnvironment(
            profile=None,
            api_key=None,
            base_url=None,
            mcp_url=None,
            egress_url="https://environment.egress.test",
            agent_run_file=None,
        ),
    )
    from_environment.profiles.add(
        "agent",
        base_url=API,
        egress_url="https://profile.egress.test",
        make_current=True,
    )

    by_profile = _run(runtime, "start", "--ephemeral", "--json")
    by_environment = _run(from_environment, "start", "--ephemeral", "--json")
    by_option = _run(from_environment, "--egress-url", f"{EGRESS}/", "start", "--json")
    by_run = _run(runtime, "whoami", "--json")
    shown = _run(runtime, "show", "--json")

    assert json.loads(by_profile.stdout)["egress_url"] == "https://profile.egress.test"
    assert (
        json.loads(by_environment.stdout)["egress_url"]
        == "https://environment.egress.test"
    )
    assert json.loads(by_option.stdout)["egress_url"] == EGRESS
    # The profile names another egress; the saved run keeps the one it began with.
    assert by_run.exit_code == 0
    assert json.loads(shown.stdout)["egress_url"] == EGRESS


@pytest.mark.parametrize(
    "url", ["egress.pacific.test", "ftp://egress.test", "https://e.test/?x=1"]
)
def test_an_egress_url_that_is_not_an_origin_is_a_usage_error(
    runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment, url: str
) -> None:
    result = _run(runtime, "--egress-url", url, "start")

    assert result.exit_code == 2
    assert "--egress-url" in result.stderr
    assert deployment.requests == []


def test_no_command_prints_the_private_key_the_agent_key_or_the_secret(
    tmp_path: Path, runtime: PacificCliRuntime, deployment: FakeAgentRunDeployment
) -> None:
    """Every command, in words and as JSON, accepted and refused: none of the three is in any of it."""
    body_file = tmp_path / "body.json"
    body_file.write_text("{}", encoding="utf-8")
    printed: list[Result] = [_run(runtime, "start"), _run(runtime, "start", "--json")]
    seed = _seed(tmp_path)
    commands: list[tuple[str, ...]] = [
        ("show",),
        ("show", "--token"),
        ("show", "--token", "--json"),
        ("whoami",),
        ("whoami", "--json"),
        CURL,
        (*CURL, "-i"),
        (*CURL, "--json"),
        (*CURL, "--json-body", '{"a": 1}', "-H", "Accept: */*", "--json"),
        ("proof", "GET", "/v1/identity"),
        ("proof", "GET", "/v1/identity", "--json"),
        ("proof", "POST", "/v1/present", "--body-file", str(body_file), "--curl"),
        ("probe",),
        ("probe", "--json"),
        ("secrets",),
        ("secrets", "--json"),
        (*CURL, "--dry-run"),
        (*CURL, "--dry-run", "--json"),
        ("skill",),
    ]
    printed += [_run(runtime, *command) for command in commands]
    deployment.not_permitted = {SECRET_NAME}
    printed += [_run(runtime, *CURL), _run(runtime, *CURL, "--json")]
    printed += [_run(runtime, "secrets"), _run(runtime, *CURL, "--dry-run", "--json")]
    deployment.not_permitted = set()
    deployment.held_for_approval = {SECRET_NAME}
    printed += [_run(runtime, *CURL, "--json"), _run(runtime, *CURL, "--wait")]
    printed += [_run(runtime, "secrets", "--json"), _run(runtime, *CURL, "--dry-run")]
    deployment.egress_answer = (500, "text/plain", b"upstream fell over")
    printed += [_run(runtime, "whoami"), _run(runtime, "probe", "--json")]
    deployment.egress_answer = None
    deployment.token_lifetime = deployment.token_lifetime / 60
    deployment.agent_keys = set()
    printed += [_run(runtime, "start"), _run(runtime, "start", "--json")]
    _run_file(tmp_path).write_text(
        _run_file(tmp_path).read_text(encoding="utf-8").replace('"workload"', '"work"'),
        encoding="utf-8",
    )
    printed += [_run(runtime, "show"), _run(runtime, "whoami", "--json")]
    printed += [_run(runtime, "end"), _run(runtime, "end", "--json")]

    assert len(printed) == 37
    assert {result.exit_code for result in printed} == {0, 1}
    for result in printed:
        shown = result.output + result.stdout + result.stderr + repr(result.exception)
        assert seed not in shown
        assert AGENT_KEY not in shown
        assert SECRET_VALUE not in shown
    # The identity token and a proof may be printed, and are.
    assert any(
        token in result.stdout for token in deployment.issued for result in printed
    )
    assert any("Authorization: WPT " in result.stdout for result in printed)


def test_removing_a_profile_deletes_the_run_saved_for_it(
    tmp_path: Path, runtime: PacificCliRuntime
) -> None:
    _started(runtime)
    seed = _seed(tmp_path)

    removed = CliRunner().invoke(profile_group, ["rm", "agent"], obj=runtime)
    nothing_saved = fake_runtime(tmp_path / "other", FakeAgentRunDeployment())
    quiet = CliRunner().invoke(profile_group, ["rm", "agent"], obj=nothing_saved)

    assert removed.exit_code == 0, removed.output
    assert "Deleted the agent run saved for agent." in removed.output
    assert "Removed agent" in removed.output
    assert not _run_file(tmp_path).exists()
    # The lock stays: a command waiting on it must not be left holding a file
    # that another command has since made anew.
    assert [path.name for path in _run_file(tmp_path).parent.iterdir()] == [
        "agent.json.lock"
    ]
    assert seed not in removed.output
    assert "agent run" not in quiet.output
    assert not (tmp_path / "other" / "config" / "agent-runs").exists()


def test_the_root_command_has_the_group_and_its_ten_commands() -> None:
    listed = CliRunner().invoke(pacific_cli, ["agent-run", "--help"])
    root = CliRunner().invoke(pacific_cli, ["--help"])

    assert listed.exit_code == 0
    assert "agent-run" in root.stdout
    commands = [
        line.split()[0]
        for line in listed.stdout.split("Commands:\n", 1)[1].splitlines()
        if line.startswith("  ") and not line.startswith("   ")
    ]
    assert commands == [
        "curl",
        "end",
        "probe",
        "proof",
        "renew",
        "secrets",
        "show",
        "skill",
        "start",
        "whoami",
    ]
    for name in commands:
        helped = CliRunner().invoke(pacific_cli, ["agent-run", name, "--help"])
        assert helped.exit_code == 0
        # `skill` prints one document; every other command answers in JSON on request.
        assert ("--json" in helped.stdout) == (name != "skill")
    assert "--egress-url" in listed.stdout
    assert "--run-file" in listed.stdout
