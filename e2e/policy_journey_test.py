"""The real CLI against a live server: one ordered policy journey in a disposable organization.

What it needs is in ``e2e/README.md``. In short, both of:

- ``PACIFIC_CLI_E2E_BASE_URL``: the server's API, e.g. ``http://localhost:5001``
  for a pacific-server on this machine (``make run-all``), or a review stack
  of the paired pacific-server build.
- ``PACIFIC_CLI_E2E_API_KEY``: a personal API key (``pacific_sk_...``, made
  with ``pacific keys create`` or on the Keys page) of a person who is an
  administrator of an organization made for this run, with the Policy API on
  (``access_policy_api_enabled``). Not an agent key: a policy write needs a
  person. The journey writes and then deletes objects named ``e2e-<run>``; it
  never touches anything else.

With neither set the journey is skipped; with only one it fails, so a
half-configured run never reads as a pass.

A third, optional, ``PACIFIC_CLI_E2E_SESSION_TOKEN`` (a browser-session access
token of the same administrator, signed in within the last five minutes) runs
the comparison of a policy-API edit with the equivalent settings edit: the
settings route (``PATCH /v1/agent-identities/{id}``), minting an agent key and
approving it are browser-session routes a personal API key cannot call.

Every command is the installed ``pacific`` entry point in a subprocess, with
its own empty config directory, so nothing on the machine running it is read
or written. The key goes in through ``PACIFIC_API_KEY`` only, and every
command's output is checked never to carry it. A failure prints the output
with the key blanked. A step the CLI has no command for is raw HTTP through
the CLI's own client (:class:`E2eApi`), which never prints the bearer.

Run: ``uv run pytest e2e -v``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from http import HTTPMethod
from pathlib import Path

import httpx
import pytest
import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr

from pacific_cli.auth.config import (
    PACIFIC_CLI_REQUEST_ID_HEADER,
    PacificCliEnvironment,
    PacificCliSettings,
)
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiError
from pacific_cli.policy.commands import policy_group

BASE_URL_ENV = "PACIFIC_CLI_E2E_BASE_URL"
API_KEY_ENV = "PACIFIC_CLI_E2E_API_KEY"
#: Optional: a fresh browser-session access token of the key's person.
SESSION_TOKEN_ENV = "PACIFIC_CLI_E2E_SESSION_TOKEN"
API_VERSION = "policy.pacific.app/v1alpha1"
REQUEST_ID = re.compile(r"^request id: (\S+)$", re.MULTILINE)
#: How long one command may take against a remote stack.
COMMAND_TIMEOUT_SECONDS = 120

#: Pacific's own tools' connector, as `prn:tool:<connector>/<tool>` names it.
PACIFIC_CONNECTOR = "pacific"
#: A tool every organization has, and a new agent that acts as its person holds.
SEARCH_TOOL_NAME = "search_content"
SEARCH_TOOL = f"prn:tool:{PACIFIC_CONNECTOR}/{SEARCH_TOOL_NAME}"
#: The route Pacific's search is called on as a tool of the API.
SEARCH_PATH = "/public/v1/search/content"
#: The settings route the Site saves an agent through (a fresh browser session).
AGENT_SETTINGS_PATH = "/v1/agent-identities"
#: Where an agent key's owner approves it to run (a browser session).
KEY_APPROVAL_PATH = "/v1/agent-assumptions/key-approvals"
#: The `widening` label a write that widens access carries in `/policy/changes`.
WIDENING = "widening"
#: How long a call takes to reach the call history (`pacific activity`).
ACTIVITY_WAIT_SECONDS = 60
#: The flag an organization needs on for the policy routes to answer at all.
POLICY_API_FLAG = "access_policy_api_enabled"
_CONFIGURED = [name for name in (BASE_URL_ENV, API_KEY_ENV) if os.environ.get(name)]
_GROUPS = ("read", "write", "destructive", "undeclared")

#: On each live test, not the module: the cleanup's own test needs no server.
_LIVE = pytest.mark.skipif(
    not _CONFIGURED,
    reason=f"set {BASE_URL_ENV} and {API_KEY_ENV} to run the live journey",
)


class E2eRun(BaseModel):
    """One command's outcome, with the key already checked absent."""

    model_config = ConfigDict(frozen=True)

    code: int = Field(..., description="Exit status")
    stdout: str = Field(..., description="Standard output")
    stderr: str = Field(..., description="Standard error")

    @property
    def request_id(self) -> str:
        """The request id the CLI printed for a write or a refusal."""
        found = REQUEST_ID.findall(self.stderr) or REQUEST_ID.findall(self.stdout)
        assert found, f"no request id printed:\n{self.stderr}"
        return found[-1]


class E2eCli(BaseModel):
    """The ``pacific`` command, run as the fixture credential."""

    model_config = ConfigDict(frozen=True)

    base_url: str = Field(..., description="The server")
    api_key: SecretStr = Field(..., description="The fixture credential")
    config_dir: Path = Field(..., description="An empty config directory")

    def __call__(self, *arguments: str, ok: bool = True) -> E2eRun:
        environment = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith("PACIFIC_")
        }
        environment |= {
            "PACIFIC_BASE_URL": self.base_url,
            "PACIFIC_API_KEY": self.api_key.get_secret_value(),
            "PACIFIC_CLI_CONFIG_DIR": str(self.config_dir),
        }
        done = subprocess.run(
            [sys.executable, "-m", "pacific_cli", *arguments],
            env=environment,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
        secret = self.api_key.get_secret_value()
        stdout = done.stdout.replace(secret, "[credential]")
        stderr = done.stderr.replace(secret, "[credential]")
        command = " ".join(("pacific", *arguments))
        assert stdout == done.stdout and stderr == done.stderr, (
            f"`{command}` printed the credential:\n{stdout}\n{stderr}"
        )
        if ok:
            assert done.returncode == 0, f"`{command}` failed:\n{stdout}\n{stderr}"
        return E2eRun(code=done.returncode, stdout=stdout, stderr=stderr)

    def json(self, *arguments: str) -> JsonValue:
        return json.loads(self(*arguments).stdout)


class E2eObject(BaseModel):
    """One object the journey wrote."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(..., description="Its metadata.name")
    kind: str = Field(..., description="Its --kind segment")


class E2eAttachment(BaseModel):
    """One policy the journey attached, and where."""

    model_config = ConfigDict(frozen=True)

    policy: str = Field(..., description="The attached policy's name")
    target_kind: str = Field(..., description="e.g. principal_set")
    target: str = Field(..., description="The principal it is attached to")


class E2eCleanup(BaseModel):
    """What a run wrote, undone in the order the server accepts.

    Attachments go first, because an attached policy cannot be deleted; then
    each object, newest first. Every delete passes ``--yes``: a prompt with no
    terminal behind it aborts, and the object would outlive the run.
    """

    objects: list[E2eObject] = Field(default_factory=list, description="Written")
    attachments: list[E2eAttachment] = Field(
        default_factory=list, description="Attached"
    )

    def commands(self) -> list[list[str]]:
        detaches = [
            ["policy", "detach", item.policy, item.target_kind, item.target]
            for item in reversed(self.attachments)
        ]
        deletes = [
            ["policy", "rm", item.name, "--kind", item.kind, "--yes"]
            for item in reversed(self.objects)
        ]
        return detaches + deletes

    def run(self, cli: E2eCli) -> None:
        """Every command, each tried even after one fails; then any failure, loudly."""
        failed = [
            f"`pacific {' '.join(arguments)}` (exit {done.code}):\n{done.stderr}"
            for arguments in self.commands()
            if (done := cli(*arguments, ok=False)).code != 0
        ]
        assert not failed, "cleanup left objects behind:\n" + "\n".join(failed)


class E2eReply(BaseModel):
    """One raw request's answer."""

    model_config = ConfigDict(frozen=True)

    status: int = Field(..., description="HTTP status")
    body: JsonValue = Field(..., description="The JSON body; null when empty")
    request_id: str | None = Field(..., description="The server's X-Request-Id")


class E2eApi:
    """Raw HTTP through the CLI's own client, for a step the CLI has no command for.

    The bearer goes in the client's header and nowhere else: a refusal raises
    the client's error, whose message never repeats it.
    """

    def __init__(self, *, base_url: str, bearer: SecretStr, config_dir: Path) -> None:
        self.base_url = base_url
        self._bearer = bearer
        self._http = httpx.Client(timeout=COMMAND_TIMEOUT_SECONDS)
        self._client = PacificCliRuntime(
            PacificCliSettings(config_dir=config_dir),
            environment=PacificCliEnvironment(
                profile=None,
                api_key=bearer,
                base_url=base_url,
                mcp_url=None,
                egress_url=None,
            ),
            http=self._http,
            requested_profile=None,
        ).client()

    def send(
        self, method: HTTPMethod, path: str, *, body: JsonValue | None = None
    ) -> E2eReply:
        """Send one request; a refusal is an answer too (its status and body)."""
        try:
            response = self._client.request(method, path=path, json_body=body)
        except PacificCliApiError as exc:
            status, raw, request_id = exc.status_code, exc.body, exc.request_id
        else:
            status, raw = response.status_code, response.content
            request_id = response.headers.get(PACIFIC_CLI_REQUEST_ID_HEADER)
        text = raw.decode("utf-8", "replace")
        assert self._bearer.get_secret_value() not in text, (
            f"{method} {path} answered with the bearer in its body"
        )
        try:
            parsed: JsonValue = json.loads(text) if text else None
        except ValueError:
            parsed = text[:500]
        return E2eReply(status=status, body=parsed, request_id=request_id)

    def ok(
        self, method: HTTPMethod, path: str, *, body: JsonValue | None = None
    ) -> E2eReply:
        reply = self.send(method, path, body=body)
        assert reply.status < 400, (
            f"{method} {path} answered {reply.status}: {reply.body}"
        )
        return reply

    def close(self) -> None:
        self._http.close()


def _write(directory: Path, document: dict[str, JsonValue]) -> str:
    kind = str(document["kind"]).lower()
    metadata = document["metadata"]
    assert isinstance(metadata, dict)
    path = directory / f"{kind}-{metadata['name']}.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return str(path)


def _versions(cli: E2eCli, name: str, *, kind: str) -> list[int]:
    listed = cli.json("policy", "versions", name, "--kind", kind, "--json")
    assert isinstance(listed, dict) and isinstance(listed["items"], list)
    return [
        int(str(item["version"])) for item in listed["items"] if isinstance(item, dict)
    ]


def _object(value: JsonValue) -> dict[str, JsonValue]:
    assert isinstance(value, dict), value
    return value


def _items(value: JsonValue, key: str = "items") -> list[dict[str, JsonValue]]:
    listed = _object(value)[key]
    assert isinstance(listed, list), value
    return [_object(item) for item in listed]


def _eventually[FoundT](find: Callable[[], FoundT | None], *, what: str) -> FoundT:
    """``find()`` once it finds something: a call reaches the history shortly after it answers."""
    deadline = time.monotonic() + ACTIVITY_WAIT_SECONDS
    while (found := find()) is None:
        assert time.monotonic() < deadline, (
            f"{what} did not appear within {ACTIVITY_WAIT_SECONDS}s"
        )
        time.sleep(2)
    return found


def _call_record(cli: E2eCli, request_id: str, *filters: str) -> dict[str, JsonValue]:
    """The call history row (`pacific activity`, `GET /policy/calls`) of one request."""

    def find() -> dict[str, JsonValue] | None:
        page = cli.json("activity", *filters, "--limit", "200", "--json")
        return next(
            (row for row in _items(page) if row.get("request_id") == request_id),
            None,
        )

    return _eventually(find, what=f"the call history row of request {request_id}")


def _change(cli: E2eCli, request_id: str) -> dict[str, JsonValue]:
    """The `/policy/changes` entry written under one request."""
    history = cli.json("policy", "changes", "--json", "--limit", "200")
    entry = next(
        (row for row in _items(history) if row.get("request_id") == request_id), None
    )
    assert entry is not None, f"no change recorded under request {request_id}"
    return entry


def _access(cli: E2eCli, kind: str, principal: str) -> dict[str, JsonValue]:
    """`pacific access`: the effective decision on every tool (`.../effective-access`)."""
    return _object(cli.json("access", kind, principal, "--json"))


def _pacific_tools(access: dict[str, JsonValue]) -> dict[str, dict[str, JsonValue]]:
    """Pacific's own tools in an effective-access answer, by name."""
    tools: dict[str, dict[str, JsonValue]] = {}
    for connector in _items(access, "connectors"):
        if connector["connector_id"] != PACIFIC_CONNECTOR:
            continue
        for group in _GROUPS:
            for view in _items(connector, group):
                tools[str(view["name"])] = view
    return tools


def _decision(access: dict[str, JsonValue], tool: str) -> JsonValue:
    view = _pacific_tools(access).get(tool)
    assert view is not None, f"{tool} is not in the effective access"
    return view["decision"]


def _ungranted_read_tool(access: dict[str, JsonValue]) -> str:
    """A Pacific read tool the agent lacks only because its own grant leaves it out.

    Granting it is a widening both ways can make; search, which the journey's
    calls use, is never picked.
    """
    for connector in _items(access, "connectors"):
        if connector["connector_id"] != PACIFIC_CONNECTOR:
            continue
        for view in _items(connector, "read"):
            refused = _items(view, "refused_by")
            if (
                view["name"] != SEARCH_TOOL_NAME
                and view["decision"] != "allowed"
                and refused
                and all(
                    (row["identity"], row["outcome"]) == ("agent", "not_granted")
                    for row in refused
                )
            ):
                return str(view["name"])
    pytest.fail(
        "a new agent lacks no Pacific read tool by its own grant alone, so there "
        f"is no inline grant to widen:\n{json.dumps(access, indent=2)[:2000]}"
    )


def _agent_document(agent_id: str, *, user: str) -> dict[str, JsonValue]:
    """An agent that acts as the fixture's person, who may assume it."""
    return {
        "api_version": API_VERSION,
        "kind": "Agent",
        "metadata": {"name": agent_id, "change_note": "e2e: create"},
        "spec": {
            "credential_mode": "delegated",
            "acts_as": f"prn:user:{user}",
            "trust": {
                "statements": [
                    {
                        "sid": "E2eAdmin",
                        "effect": "allow",
                        "principals": [f"prn:user:{user}"],
                        "actions": ["agent:Assume"],
                    }
                ]
            },
        },
    }


def _with_inline_grant(
    current: dict[str, JsonValue], *, sid: str, resource: str, note: str
) -> dict[str, JsonValue]:
    """The agent as read, one allow added to its default allowlist, ready to apply."""
    spec = _object(current["spec"])
    inline = spec.get("inline_policies")
    assert isinstance(inline, list) and inline, "a new agent has its allowlist"
    statements = _object(inline[0])["statements"]
    assert isinstance(statements, list)
    statements.append(
        {
            "sid": sid,
            "effect": "allow",
            "actions": ["tool:Read"],
            "resources": [resource],
        }
    )
    _object(current["metadata"])["change_note"] = note
    current.pop("status", None)
    return current


def _whoami_user(cli: E2eCli) -> str:
    """The fixture credential's person, acting as themselves."""
    whoami = cli("whoami").stdout
    assert "acting:  you" in whoami
    user_match = re.search(r"^user:\s+(\S+)$", whoami, re.MULTILINE)
    assert user_match is not None
    return user_match.group(1)


@pytest.fixture
def cli(tmp_path: Path) -> E2eCli:
    missing = {BASE_URL_ENV, API_KEY_ENV} - set(_CONFIGURED)
    if missing:
        pytest.fail(f"set {' and '.join(sorted(missing))} too; see e2e/README.md")
    return E2eCli(
        base_url=os.environ[BASE_URL_ENV].rstrip("/"),
        api_key=SecretStr(os.environ[API_KEY_ENV]),
        config_dir=tmp_path / "config",
    )


@pytest.fixture
def api(cli: E2eCli, tmp_path: Path) -> Iterator[E2eApi]:
    """Raw HTTP as the fixture key, through the CLI's own client."""
    client = E2eApi(
        base_url=cli.base_url, bearer=cli.api_key, config_dir=tmp_path / "api-config"
    )
    yield client
    client.close()


@pytest.fixture
def session_api(cli: E2eCli, tmp_path: Path) -> Iterator[E2eApi]:
    """Raw HTTP as the key's person in a browser session: the settings routes."""
    token = os.environ.get(SESSION_TOKEN_ENV)
    if not token:
        pytest.skip(
            f"set {SESSION_TOKEN_ENV} (a browser session of the key's person, from "
            "the last five minutes) to compare a settings edit; see e2e/README.md"
        )
    client = E2eApi(
        base_url=cli.base_url,
        bearer=SecretStr(token),
        config_dir=tmp_path / "session-config",
    )
    yield client
    client.close()


@pytest.fixture
def run_name() -> str:
    """Unique per run, so two runs in one organization never meet."""
    return f"e2e-{secrets.token_hex(4)}"


@_LIVE
def test_the_policy_journey(
    cli: E2eCli, api: E2eApi, run_name: str, tmp_path: Path
) -> None:
    agent_id = run_name.replace("-", "_")
    set_name = f"{run_name}-set"
    grant_name = f"{run_name}-grant"
    written = E2eCleanup()
    try:
        _journey(
            cli,
            api,
            files=tmp_path,
            agent_id=agent_id,
            set_name=set_name,
            grant_name=grant_name,
            written=written,
        )
    finally:
        written.run(cli)


def _journey(
    cli: E2eCli,
    api: E2eApi,
    *,
    files: Path,
    agent_id: str,
    set_name: str,
    grant_name: str,
    written: E2eCleanup,
) -> None:
    # The fixture is what the journey needs: an administrator, Policy API on.
    me = cli("policy", "me", ok=False)
    assert me.code == 0, (
        "`pacific policy me` failed: is the Policy API on for the organization "
        f"({POLICY_API_FLAG})?\n{me.stdout}\n{me.stderr}"
    )
    assert "admin: yes" in me.stdout, (
        f"the fixture key's person must administer the organization:\n{me.stdout}"
    )

    # Who the fixture credential is: a person, acting as themselves.
    user = _whoami_user(cli)

    # List: each kind the CLI is pinned to answers.
    for kind in ("permission-policies", "agents", "principal-sets"):
        cli("policy", "ls", "--kind", kind)

    agent_file = _write(files, _agent_document(agent_id, user=user))

    # Dry run: the server's verdict, and nothing written.
    verdict = cli.json(
        "policy", "apply", "-f", agent_file, "--dry-run", "--accept-mcp-terms"
    )
    assert isinstance(verdict, dict) and verdict["valid"] is True, verdict
    missing = cli("policy", "get", agent_id, "--kind", "agents", ok=False)
    assert missing.code != 0 and "404" in missing.stderr + missing.stdout

    # Apply, then read back.
    created = cli("policy", "apply", "-f", agent_file, "--accept-mcp-terms")
    written.objects.append(E2eObject(name=agent_id, kind="agents"))
    create_request = created.request_id
    assert _versions(cli, agent_id, kind="agents") == [1]

    # Reapply the same file: a no-op writes no version.
    cli("policy", "apply", "-f", agent_file, "--overwrite")
    assert _versions(cli, agent_id, kind="agents") == [1], "a no-op is no version"

    # A PrincipalSet holding the agent, and a grant attached to it.
    principal_set: dict[str, JsonValue] = {
        "api_version": API_VERSION,
        "kind": "PrincipalSet",
        "metadata": {"name": set_name},
        "spec": {"entries": [f"prn:agent:{agent_id}"]},
    }
    cli("policy", "apply", "-f", _write(files, principal_set))
    written.objects.append(E2eObject(name=set_name, kind="principal-sets"))
    read_set = cli.json("policy", "get", set_name, "--kind", "principal-sets")
    assert isinstance(read_set, dict) and read_set["spec"] == principal_set["spec"]

    grant: dict[str, JsonValue] = {
        "api_version": API_VERSION,
        "kind": "PermissionPolicy",
        "metadata": {"name": grant_name},
        "spec": {
            "role": "grant",
            "mode": "allowlist",
            "statements": [
                {
                    "sid": "E2eRead",
                    "effect": "allow",
                    "actions": ["tool:Read"],
                    "resources": [SEARCH_TOOL],
                }
            ],
        },
    }
    cli("policy", "apply", "-f", _write(files, grant))
    written.objects.append(E2eObject(name=grant_name, kind="permission-policies"))
    attached = cli("policy", "attach", grant_name, "principal_set", set_name)
    written.attachments.append(
        E2eAttachment(policy=grant_name, target_kind="principal_set", target=set_name)
    )
    assert f"Attached prn:policy:{grant_name}" in attached.stdout
    listed = cli("policy", "attached", "principal_set", set_name).stdout
    assert grant_name in listed

    # Change one of the agent's inline grants through the policy API: a tool
    # its default allowlist leaves out, so the write widens what it may do.
    access = _access(cli, "agent", agent_id)
    tool = _ungranted_read_tool(access)
    before = _decision(access, tool)
    current = _object(cli.json("policy", "get", agent_id, "--kind", "agents"))
    (files / "changed").mkdir()
    changed_file = _write(
        files / "changed",
        _with_inline_grant(
            current,
            sid="E2eInline",
            resource=f"prn:tool:{PACIFIC_CONNECTOR}/{tool}",
            note="e2e: one inline grant",
        ),
    )
    changed = cli("policy", "apply", "-f", changed_file)
    change_request = changed.request_id
    assert _versions(cli, agent_id, kind="agents") == [2, 1]
    assert _decision(_access(cli, "agent", agent_id), tool) != before

    # A write from the stale base version conflicts, with the latest named.
    stale = cli("policy", "apply", "-f", changed_file, ok=False)
    assert stale.code == 1
    assert "409" in stale.stderr and "version_conflict" in stale.stderr
    assert stale.request_id
    assert _versions(cli, agent_id, kind="agents") == [2, 1]

    # The change history names each write by the request id the CLI printed,
    # and labels the inline grant a widening: the write that retires approvals.
    for request_id, version in ((create_request, 1), (change_request, 2)):
        entry = _change(cli, request_id)
        assert (entry["kind"], entry["name"], entry["version"]) == (
            "Agent",
            agent_id,
            version,
        )
    assert _change(cli, change_request)["widening"] == WIDENING

    # Its Observe entry, under the same request id: the person who wrote,
    # with their own key, so no agent and no initiating person.
    write = _call_record(cli, change_request, "--user-id", user)
    assert (write["kind"], write["user_id"]) == ("api_call", user), write
    assert write["agent_id"] is None and write["initiated_by_user_id"] is None, write
    request = _object(write["request"])
    assert request["method"] == HTTPMethod.PUT, write

    # A tool call is judged at a policy revision, which Observe keeps: the one
    # effective access reports now, or none when no policy decided the call.
    revision = _access(cli, "user", user)["policy_revision"]
    searched = api.ok(
        HTTPMethod.POST,
        SEARCH_PATH,
        body={"query": "e2e policy journey", "top_n_results": 1},
    )
    assert searched.request_id, "the server names every request"
    assert _access(cli, "user", user)["policy_revision"] == revision
    call = _call_record(cli, searched.request_id, "--user-id", user)
    assert (call["kind"], call["tool"], call["user_id"]) == (
        "tool_call",
        SEARCH_TOOL_NAME,
        user,
    ), call
    assert call["agent_id"] is None and call["initiated_by_user_id"] is None, call
    assert call["policy_revision"] in (None, revision), call


@_LIVE
def test_a_settings_edit_matches_the_policy_edit(
    cli: E2eCli, session_api: E2eApi, run_name: str, tmp_path: Path
) -> None:
    """One inline grant, written through the policy API on one agent and through
    the settings route on its twin, comes to the same decision and retires the
    approval each agent's key held before it."""
    user = _whoami_user(cli)
    stem = run_name.replace("-", "_")
    agents = (f"{stem}_policy", f"{stem}_settings")
    written = E2eCleanup()
    try:
        for agent_id in agents:
            cli(
                "policy",
                "apply",
                "-f",
                _write(tmp_path, _agent_document(agent_id, user=user)),
                "--accept-mcp-terms",
            )
            written.objects.append(E2eObject(name=agent_id, kind="agents"))
        _compare_edits(
            cli,
            session_api,
            files=tmp_path,
            user=user,
            by_policy=agents[0],
            by_settings=agents[1],
        )
    finally:
        written.run(cli)


def _summary(session_api: E2eApi, agent_id: str) -> dict[str, JsonValue]:
    """The agent as the settings page reads it (`GET /v1/agent-identities`)."""
    listed = session_api.ok(HTTPMethod.GET, AGENT_SETTINGS_PATH).body
    found = next(
        (row for row in _items(listed, "data") if row["agent_id"] == agent_id), None
    )
    assert found is not None, f"{agent_id} is not among the organization's agents"
    return found


def _approval_url(reply: E2eReply) -> str:
    """The approval link a held key call answers with."""
    assert reply.status == 403, f"the key's call was not held: {reply.status}"
    detail = _object(_object(reply.body)["detail"])
    url = detail.get("approval_url")
    assert isinstance(url, str) and url, f"a held call names its approval: {detail}"
    return url


def _approved_key(
    session_api: E2eApi, *, summary: dict[str, JsonValue], user: str, files: Path
) -> E2eApi:
    """A key for the agent, owned by the fixture's person and approved by them to run."""
    path = f"{AGENT_SETTINGS_PATH}/{summary['id']}"
    session_api.ok(HTTPMethod.PATCH, path, body={"key_approval": "SELF_APPROVAL"})
    minted = session_api.ok(
        HTTPMethod.POST,
        f"{path}/keys",
        body={"owner_user_id": user, "expires_in": "30m", "accepts_mcp_tos": True},
    )
    token = _object(minted.body)["token"]
    assert isinstance(token, str)
    key = E2eApi(
        base_url=session_api.base_url,
        bearer=SecretStr(token),
        config_dir=files / f"key-{summary['agent_id']}",
    )
    link = _approval_url(key.send(HTTPMethod.POST, SEARCH_PATH, body=_SEARCH))
    link_token = link.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    session_api.ok(
        HTTPMethod.POST, f"{KEY_APPROVAL_PATH}/{link_token}/approve", body=_REASON
    )
    assert key.send(HTTPMethod.POST, SEARCH_PATH, body=_SEARCH).status == 200, (
        "an approved key's call runs"
    )
    return key


_SEARCH: JsonValue = {"query": "e2e settings edit", "top_n_results": 1}
_REASON: JsonValue = {"reason": "e2e: approve before the edit"}


def _compare_edits(
    cli: E2eCli,
    session_api: E2eApi,
    *,
    files: Path,
    user: str,
    by_policy: str,
    by_settings: str,
) -> None:
    agents = (by_policy, by_settings)
    tool = _ungranted_read_tool(_access(cli, "agent", by_policy))
    before = _decision(_access(cli, "agent", by_policy), tool)
    assert _decision(_access(cli, "agent", by_settings), tool) == before

    # An approval granted before the edit: each agent's key, approved to run.
    keys = {
        agent_id: _approved_key(
            session_api,
            summary=_summary(session_api, agent_id),
            user=user,
            files=files,
        )
        for agent_id in agents
    }
    try:
        revisions = {
            agent_id: _summary(session_api, agent_id)["permission_revision"]
            for agent_id in agents
        }

        # The same grant, two ways: the policy API's inline statement...
        current = _object(cli.json("policy", "get", by_policy, "--kind", "agents"))
        (files / "widened").mkdir()
        widened = cli(
            "policy",
            "apply",
            "-f",
            _write(
                files / "widened",
                _with_inline_grant(
                    current,
                    sid="E2eWiden",
                    resource=f"prn:tool:{PACIFIC_CONNECTOR}/{tool}",
                    note="e2e: the policy API's edit",
                ),
            ),
        )
        # ...and the settings route's Pacific tool, from the version it read.
        settings = _summary(session_api, by_settings)
        allowlist = _object(settings["allowlist"])
        named = allowlist["pacific_tools"]
        assert isinstance(named, list) and tool not in named
        saved = session_api.ok(
            HTTPMethod.PATCH,
            f"{AGENT_SETTINGS_PATH}/{settings['id']}",
            body={
                "pacific_tools": [*named, tool],
                "base_version": settings["policy_version"],
            },
        )
        assert saved.request_id, "the server names every request"
        requests = {by_policy: widened.request_id, by_settings: saved.request_id}

        # The same effective decision, and not the one before.
        after = {
            agent_id: _decision(_access(cli, "agent", agent_id), tool)
            for agent_id in agents
        }
        assert after[by_policy] == after[by_settings] != before, (before, after)

        for agent_id in agents:
            # Both writes are widenings in the history, under their request id...
            change = _change(cli, requests[agent_id])
            assert (change["kind"], change["name"], change["widening"]) == (
                "Agent",
                agent_id,
                WIDENING,
            ), change
            # ...each moved the revision approvals are pinned to, so none is live...
            summary = _summary(session_api, agent_id)
            revision, earlier = summary["permission_revision"], revisions[agent_id]
            assert isinstance(revision, int) and isinstance(earlier, int)
            assert revision > earlier, (agent_id, earlier, summary)
            assert summary["active_grant_count"] == 0, summary
            # ...and the key approved before the edit is held for approval again.
            held = keys[agent_id].send(HTTPMethod.POST, SEARCH_PATH, body=_SEARCH)
            _approval_url(held)
            assert held.request_id, "the server names every request"

            # Its Observe entry: the agent, the person it ran as, the person who
            # started it (the key's owner), and the revision it was judged at.
            call = _call_record(cli, held.request_id, "--agent-id", agent_id)
            assert (
                call["agent_id"],
                call["user_id"],
                call["initiated_by_user_id"],
            ) == (
                agent_id,
                user,
                user,
            ), call
            judged = _access(cli, "agent", agent_id)["policy_revision"]
            assert call["policy_revision"] in (None, judged), call
    finally:
        for key in keys.values():
            key.close()


def test_the_cleanup_detaches_first_and_deletes_without_a_prompt() -> None:
    cleanup = E2eCleanup(
        objects=[
            E2eObject(name="e2e_run", kind="agents"),
            E2eObject(name="e2e-run-grant", kind="permission-policies"),
        ],
        attachments=[
            E2eAttachment(
                policy="e2e-run-grant", target_kind="principal_set", target="e2e-set"
            )
        ],
    )

    commands = cleanup.commands()

    assert [arguments[:3] for arguments in commands] == [
        ["policy", "detach", "e2e-run-grant"],
        ["policy", "rm", "e2e-run-grant"],
        ["policy", "rm", "e2e_run"],
    ]
    # Parsing runs the confirmation option: a delete without --yes would stop
    # here to read a terminal pytest does not give it.
    for _, name, *rest in commands:
        with policy_group.commands[name].make_context(name, rest):
            pass
