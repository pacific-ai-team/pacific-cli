"""Every old command name, and the command it now runs."""

from __future__ import annotations

from pacific_cli.aliases.types import PacificCliCommandAlias

PACIFIC_CLI_HIDDEN_ALIASES: tuple[PacificCliCommandAlias, ...] = (
    PacificCliCommandAlias(old=("auth", "login"), new=("login",)),
    PacificCliCommandAlias(old=("auth", "logout"), new=("logout",)),
    PacificCliCommandAlias(old=("auth", "status"), new=("whoami",)),
    PacificCliCommandAlias(old=("documents", "upload"), new=("upload",)),
    PacificCliCommandAlias(old=("documents", "list"), new=("ls",)),
    PacificCliCommandAlias(old=("documents", "job"), new=("job",)),
    PacificCliCommandAlias(old=("policy", "access"), new=("access",)),
    PacificCliCommandAlias(old=("policy", "calls"), new=("activity",)),
    PacificCliCommandAlias(old=("policy", "principals"), new=("principals",)),
    PacificCliCommandAlias(old=("policy", "list"), new=("policy", "ls")),
    PacificCliCommandAlias(old=("policy", "delete"), new=("policy", "rm")),
    PacificCliCommandAlias(old=("keys", "list"), new=("keys", "ls")),
    PacificCliCommandAlias(old=("profile", "list"), new=("profile", "ls")),
    PacificCliCommandAlias(old=("profile", "remove"), new=("profile", "rm")),
)
