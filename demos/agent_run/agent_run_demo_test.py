"""The demo's files are what its README says they are, and every
``pacific agent-run`` line the two READMEs show is a command the CLI takes.

The walkthrough is prose around commands, so a renamed option would otherwise
leave it describing a CLI that no longer exists.
"""

import re
import shlex
from pathlib import Path

import click
import pytest
import yaml

from pacific_cli.agent_run.commands import agent_run_group

HERE = Path(__file__).resolve().parent
READMES = (HERE / "README.md", HERE.parent.parent / "README.md")
GROUP = "agent-run"
# What follows a command on its line without being part of it.
REDIRECTION = (">", "|", "&&")


def _yaml(name: str) -> dict:
    return yaml.safe_load((HERE / name).read_text(encoding="utf-8"))


def _shown_commands() -> list[list[str]]:
    """Each ``pacific ... agent-run ...`` line in a fenced block, as its arguments."""
    shown: list[list[str]] = []
    for readme in READMES:
        text = readme.read_text(encoding="utf-8").replace("\\\n", " ")
        for block in re.findall(r"```(?:bash|console)\n(.*?)```", text, flags=re.S):
            for line in block.splitlines():
                # A command, not a line of some command's output.
                if not line.removeprefix("$ ").startswith("pacific "):
                    continue
                words = shlex.split(line.removeprefix("$ "), comments=True)
                if GROUP not in words:
                    continue
                arguments = words[words.index(GROUP) + 1 :]
                for mark in REDIRECTION:
                    if mark in arguments:
                        arguments = arguments[: arguments.index(mark)]
                shown.append(arguments)
    return shown


def test_the_readmes_show_every_agent_run_command() -> None:
    shown = {arguments[0] for arguments in _shown_commands()}

    assert shown == set(agent_run_group.commands)


@pytest.mark.parametrize("arguments", _shown_commands(), ids=" ".join)
def test_each_agent_run_line_the_readmes_show_is_one_the_cli_takes(
    arguments: list[str],
) -> None:
    with click.Context(agent_run_group, info_name=GROUP) as group:
        command = agent_run_group.get_command(group, arguments[0])
        assert command is not None, arguments[0]

        parsed = command.make_context(arguments[0], arguments[1:], parent=group)

    assert parsed.args == []


def test_the_agent_file_makes_an_agent_only_its_admin_may_use() -> None:
    agent = _yaml("agents/agent.yaml")

    assert agent["kind"] == "Agent"
    assert agent["metadata"]["name"] == "crm_reader"
    assert agent["spec"]["acts_as"] == "prn:user:{{ADMIN}}"
    [statement] = agent["spec"]["trust"]["statements"]
    assert statement["principals"] == ["prn:user:{{ADMIN}}"]
    assert statement["actions"] == ["agent:Assume"]
    # The key's owner uses the agent without a step of their own to pass first.
    assert "require" not in statement


def test_the_policy_allows_the_secret_on_a_get_and_nothing_else() -> None:
    policy = _yaml("policies/crm-reads.yaml")

    assert policy["kind"] == "PermissionPolicy"
    assert policy["metadata"]["name"] == "crm-reads"
    assert policy["spec"]["mode"] == "allowlist"
    [reads] = policy["spec"]["statements"]
    assert reads["effect"] == "allow"
    assert reads["actions"] == ["secret:Use"]
    assert reads["resources"] == ["prn:secret:crm_key"]
    assert reads["when"] == [
        {"attr": "context.destination.method", "op": "in", "value": ["GET"]}
    ]
    assert "require" not in reads


def test_the_edit_adds_a_delete_the_accountable_person_approves() -> None:
    policy = _yaml("policies/crm-reads.yaml")
    edit = _yaml("policies/crm-reads.approve-deletes.yaml")

    assert edit["metadata"]["name"] == policy["metadata"]["name"]
    reads, deletes = edit["spec"]["statements"]
    assert reads == policy["spec"]["statements"][0]
    assert deletes["actions"] == ["secret:Use"]
    assert deletes["resources"] == ["prn:secret:crm_key"]
    assert deletes["when"] == [
        {"attr": "context.destination.method", "op": "in", "value": ["DELETE"]}
    ]
    assert deletes["require"] == {"step": "self_approval", "ttl_seconds": 900}


def test_the_readme_names_each_file_of_the_demo() -> None:
    readme = (HERE / "README.md").read_text(encoding="utf-8")

    for path in sorted(HERE.rglob("*.yaml")):
        assert path.relative_to(HERE).as_posix() in readme
