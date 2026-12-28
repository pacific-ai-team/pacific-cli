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

Every command is the installed ``pacific`` entry point in a subprocess, with
its own empty config directory, so nothing on the machine running it is read
or written. The key goes in through ``PACIFIC_API_KEY`` only, and every
command's output is checked never to carry it. A failure prints the output
with the key blanked.

Run: ``uv run pytest e2e -v``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr

BASE_URL_ENV = "PACIFIC_CLI_E2E_BASE_URL"
API_KEY_ENV = "PACIFIC_CLI_E2E_API_KEY"
API_VERSION = "policy.pacific.app/v1alpha1"
REQUEST_ID = re.compile(r"^request id: (\S+)$", re.MULTILINE)
#: How long one command may take against a remote stack.
COMMAND_TIMEOUT_SECONDS = 120

#: A tool every organization has: Pacific's own search.
SEARCH_TOOL = "prn:tool:pacific/search_content"
#: The flag an organization needs on for the policy routes to answer at all.
POLICY_API_FLAG = "access_policy_api_enabled"
_CONFIGURED = [name for name in (BASE_URL_ENV, API_KEY_ENV) if os.environ.get(name)]

pytestmark = pytest.mark.skipif(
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
def run_name() -> str:
    """Unique per run, so two runs in one organization never meet."""
    return f"e2e-{secrets.token_hex(4)}"


def test_the_policy_journey(cli: E2eCli, run_name: str, tmp_path: Path) -> None:
    agent_id = run_name.replace("-", "_")
    set_name = f"{run_name}-set"
    grant_name = f"{run_name}-grant"
    written: list[tuple[str, str]] = []
    try:
        _journey(
            cli,
            files=tmp_path,
            agent_id=agent_id,
            set_name=set_name,
            grant_name=grant_name,
            written=written,
        )
    finally:
        for name, kind in reversed(written):
            cli("policy", "rm", name, "--kind", kind, ok=False)


def _journey(
    cli: E2eCli,
    *,
    files: Path,
    agent_id: str,
    set_name: str,
    grant_name: str,
    written: list[tuple[str, str]],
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
    whoami = cli("whoami").stdout
    assert "acting:  you" in whoami
    user_match = re.search(r"^user:\s+(\S+)$", whoami, re.MULTILINE)
    assert user_match is not None
    user = user_match.group(1)

    # List: each kind the CLI is pinned to answers.
    for kind in ("permission-policies", "agents", "principal-sets"):
        cli("policy", "ls", "--kind", kind)

    agent: dict[str, JsonValue] = {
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
    agent_file = _write(files, agent)

    # Dry run: the server's verdict, and nothing written.
    verdict = cli.json(
        "policy", "apply", "-f", agent_file, "--dry-run", "--accept-mcp-terms"
    )
    assert isinstance(verdict, dict) and verdict["valid"] is True, verdict
    missing = cli("policy", "get", agent_id, "--kind", "agents", ok=False)
    assert missing.code != 0 and "404" in missing.stderr + missing.stdout

    # Apply, then read back.
    created = cli("policy", "apply", "-f", agent_file, "--accept-mcp-terms")
    written.append((agent_id, "agents"))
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
    written.append((set_name, "principal-sets"))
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
    written.append((grant_name, "permission-policies"))
    attached = cli("policy", "attach", grant_name, "principal_set", set_name)
    assert f"Attached prn:policy:{grant_name}" in attached.stdout
    listed = cli("policy", "attached", "principal_set", set_name).stdout
    assert grant_name in listed

    # Change one of the agent's inline grants through the policy API.
    current = cli.json("policy", "get", agent_id, "--kind", "agents")
    assert isinstance(current, dict)
    spec = current["spec"]
    assert isinstance(spec, dict)
    inline = spec.get("inline_policies")
    assert isinstance(inline, list) and inline, "a new agent has its allowlist"
    first = inline[0]
    assert isinstance(first, dict) and isinstance(first["statements"], list)
    first["statements"].append(
        {
            "sid": "E2eInline",
            "effect": "allow",
            "actions": ["tool:Read"],
            "resources": [SEARCH_TOOL],
        }
    )
    current_metadata = current["metadata"]
    assert isinstance(current_metadata, dict)
    current_metadata["change_note"] = "e2e: one inline grant"
    current.pop("status", None)
    (files / "changed").mkdir()
    changed_file = _write(files / "changed", current)
    changed = cli("policy", "apply", "-f", changed_file)
    change_request = changed.request_id
    assert _versions(cli, agent_id, kind="agents") == [2, 1]

    # A write from the stale base version conflicts, with the latest named.
    stale = cli("policy", "apply", "-f", changed_file, ok=False)
    assert stale.code == 1
    assert "409" in stale.stderr and "version_conflict" in stale.stderr
    assert stale.request_id
    assert _versions(cli, agent_id, kind="agents") == [2, 1]

    # The change history names each write by the request id the CLI printed.
    history = cli.json("policy", "changes", "--json", "--limit", "200")
    assert isinstance(history, dict) and isinstance(history["items"], list)
    by_request = {
        str(item["request_id"]): item
        for item in history["items"]
        if isinstance(item, dict) and item.get("request_id")
    }
    for request_id, version in ((create_request, 1), (change_request, 2)):
        entry = by_request.get(request_id)
        assert entry is not None, f"no change recorded under request {request_id}"
        assert (entry["kind"], entry["name"], entry["version"]) == (
            "Agent",
            agent_id,
            version,
        )
