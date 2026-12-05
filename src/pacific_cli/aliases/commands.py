"""Registering old command names as hidden copies of the commands they now are.

A copy shares the command's callback and parameters, so an old name runs
exactly what the new one does; only ``hidden`` differs, which keeps it out of
``--help``.
"""

from __future__ import annotations

import copy
from collections.abc import Sequence

import click

from pacific_cli.aliases.types import PacificCliCommandAlias


def pacific_cli_add_hidden_aliases(
    root: click.Group, aliases: Sequence[PacificCliCommandAlias]
) -> None:
    """Add each alias's old name under its old parent, running its new command."""
    for alias in aliases:
        parent = pacific_cli_command_at(root, alias.old[:-1])
        if not isinstance(parent, click.Group):
            raise TypeError(f"`pacific {' '.join(alias.old[:-1])}` is not a group")
        hidden = copy.copy(pacific_cli_command_at(root, alias.new))
        hidden.hidden = True
        parent.add_command(hidden, alias.old[-1])


def pacific_cli_command_at(root: click.Group, path: Sequence[str]) -> click.Command:
    """The command at ``path`` below ``root``; an empty path is ``root`` itself."""
    command: click.Command = root
    for name in path:
        if not isinstance(command, click.Group) or name not in command.commands:
            raise LookupError(f"No command `pacific {' '.join(path)}`")
        command = command.commands[name]
    return command
