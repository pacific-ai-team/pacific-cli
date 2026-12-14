"""Every old command name still runs the command it became, and none of them shows in ``--help``."""

import pytest
from click.testing import CliRunner

from pacific_cli.aliases.commands import pacific_cli_command_at
from pacific_cli.aliases.config import PACIFIC_CLI_HIDDEN_ALIASES
from pacific_cli.aliases.types import PacificCliCommandAlias
from pacific_cli.main import pacific_cli


def _listed(*path: str) -> list[str]:
    """The command names ``pacific PATH --help`` lists; none when every one is hidden."""
    output = (
        CliRunner().invoke(pacific_cli, [*path, "--help"], prog_name="pacific").output
    )
    _, _, section = output.partition("Commands:\n")
    return [line.split()[0] for line in section.splitlines() if line.startswith("  ")]


@pytest.mark.parametrize(
    "alias", PACIFIC_CLI_HIDDEN_ALIASES, ids=lambda alias: " ".join(alias.old)
)
def test_an_old_name_runs_the_new_command_and_is_left_out_of_help(
    alias: PacificCliCommandAlias,
) -> None:
    old = pacific_cli_command_at(pacific_cli, alias.old)
    new = pacific_cli_command_at(pacific_cli, alias.new)

    shown = CliRunner().invoke(pacific_cli, [*alias.old, "--help"], prog_name="pacific")

    assert old.callback is new.callback
    assert old.params is new.params
    assert shown.exit_code == 0, shown.output
    assert f"Usage: pacific {' '.join(alias.old)}" in shown.output
    assert alias.old[-1] not in _listed(*alias.old[:-1])
    assert alias.new[-1] in _listed(*alias.new[:-1])


def test_the_root_help_lists_the_short_verbs_and_no_old_group() -> None:
    assert _listed() == [
        "access",
        "activity",
        "admin",
        "agent-run",
        "agents",
        "auth",
        "connectors",
        "job",
        "keys",
        "login",
        "logout",
        "ls",
        "monitors",
        "policy",
        "principals",
        "profile",
        "samples",
        "schemas",
        "search",
        "try",
        "upload",
        "whoami",
    ]
    assert "documents" in pacific_cli.commands, "still runs, only hidden"


def test_the_root_help_says_what_pacific_is_for_then_lists_every_command() -> None:
    shown = CliRunner().invoke(pacific_cli, ["--help"], prog_name="pacific").output
    description = shown.split("Options:")[0].split("\n\n", 1)[1]
    assert " ".join(description.split()) == (
        "Use Pacific to manage access and context for your team and their AI "
        "agents from the command line."
    ), "one sentence, no examples"
    assert "..." not in shown.split("Commands:")[1], "no command's summary is cut off"
