"""Constants and settings for the Pacific CLI's profiles and sign-in."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from pacific_cli.auth.types import (
    PacificCliBaseUrl,
    PacificCliProfile,
    PacificCliProfileName,
)

PACIFIC_CLI_CONFIG_DIR_NAME = "pacific"
PACIFIC_CLI_CONFIG_FILE_NAME = "config.json"
PACIFIC_CLI_CREDENTIALS_FILE_NAME = "credentials.json"
#: Held by every command that reads a credential to replace it, so two commands
#: never rotate one browser session at once (the broker revokes a session whose
#: refresh token is presented twice) nor lose each other's writes.
PACIFIC_CLI_CREDENTIALS_LOCK_FILE_NAME = "credentials.lock"
#: Owner-only: the credentials file holds bearer tokens and API keys.
PACIFIC_CLI_CREDENTIALS_FILE_MODE = 0o600
PACIFIC_CLI_CONFIG_FILE_MODE = 0o600
PACIFIC_CLI_CONFIG_DIR_MODE = 0o700

#: Pacific's cloud: the profile a command runs as when nothing else chooses one,
#: so a new install can sign in without adding a profile first. A stored profile
#: of the same name replaces it.
PACIFIC_CLI_DEFAULT_PROFILE_NAME = "prod"
PACIFIC_CLI_DEFAULT_PROFILE = PacificCliProfile(
    base_url="https://api.pacific.app", mcp_url="https://mcp.pacific.app"
)

#: RFC 8252 loopback redirect. An IP literal rather than ``localhost``, which a
#: resolver can point elsewhere.
PACIFIC_CLI_LOOPBACK_HOST = "127.0.0.1"
PACIFIC_CLI_CALLBACK_PATH = "/callback"
PACIFIC_CLI_OAUTH_CLIENT_NAME = "Pacific CLI"
#: RFC 8414 discovery at the server root, where Pacific serves its broker's document.
PACIFIC_CLI_OAUTH_DISCOVERY_PATH = "/.well-known/oauth-authorization-server"
#: RFC 9728: where a protected resource (the MCP endpoint) names its authorization server.
PACIFIC_CLI_PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"
PACIFIC_CLI_OAUTH_GRANT_TYPES: tuple[str, ...] = ("authorization_code", "refresh_token")
PACIFIC_CLI_OAUTH_RESPONSE_TYPE = "code"
#: What the broker grants a request that names no scope. Sent beside the API
#: scopes of a scoped sign-in, so it differs from a full one only in those.
PACIFIC_CLI_OAUTH_IDENTITY_SCOPES: tuple[str, ...] = (
    "openid",
    "profile",
    "email",
    "offline_access",
)
#: The only method the broker takes; ``plain`` would put the verifier in the URL.
PACIFIC_CLI_PKCE_METHOD = "S256"
#: A native client holds no secret; PKCE is what protects the code.
PACIFIC_CLI_OAUTH_TOKEN_ENDPOINT_AUTH_METHOD = "none"
PACIFIC_CLI_OAUTH_STATE_ENTROPY_BYTES = 32
PACIFIC_CLI_OAUTH_INVALID_GRANT = "invalid_grant"

#: The root command's help; ``\b`` keeps click from rewrapping the examples.
PACIFIC_CLI_HELP = """Upload documents, write access policies, and attach them to people and
agents on Pacific.

Commands run against Pacific's cloud (https://api.pacific.app) until you pick
another server with `pacific profile`.

\b
pacific auth login
pacific documents upload deck.pdf -l board -a deal_stage=diligence --wait
pacific policy apply -f board-readers.yaml
pacific policy attach board-readers user alice@acme.com
pacific keys create -s documents:write --name "CI deploy" --expires 90d
pacific admin dummy-users create "Test Analyst"
pacific search "board deck budget" --as-agent demo_reader
pacific profile add local --base-url http://localhost:5001 --use
"""

PACIFIC_CLI_LOGIN_SUCCESS_PAGE = (
    "<!doctype html><title>Pacific CLI</title>"
    "<p>Signed in. You can close this tab and return to your terminal.</p>"
)
PACIFIC_CLI_LOGIN_FAILURE_PAGE = (
    "<!doctype html><title>Pacific CLI</title>"
    "<p>Sign-in did not complete. Your terminal says why.</p>"
)


class PacificCliSettings(BaseSettings):
    """Tunables of the CLI itself, as ``PACIFIC_CLI_*`` variables."""

    model_config = SettingsConfigDict(
        env_prefix="PACIFIC_CLI_", extra="ignore", env_ignore_empty=True
    )

    config_dir: Path | None = Field(
        None,
        description="Where profiles and credentials live; unset is "
        "$XDG_CONFIG_HOME/pacific, or ~/.config/pacific without it",
    )
    xdg_config_home: Path | None = Field(
        None,
        validation_alias="XDG_CONFIG_HOME",
        description="The XDG base directory for configuration",
    )
    http_timeout: timedelta = Field(
        timedelta(minutes=5),
        description="How long one request may take; an upload is one request",
    )
    login_timeout: timedelta = Field(
        timedelta(minutes=5), description="How long to wait for the browser sign-in"
    )
    token_refresh_window: timedelta = Field(
        timedelta(minutes=1),
        description="Refresh an access token this long before it expires",
    )
    agent_approval_timeout: timedelta = Field(
        timedelta(minutes=10),
        description="How long to wait for you to approve acting as an agent",
    )
    credentials_lock_timeout: timedelta = Field(
        timedelta(seconds=30),
        description="How long to wait for another pacific command to finish "
        "renewing or saving a credential",
    )

    def resolved_config_dir(self) -> Path:
        """The configuration directory these settings name."""
        if self.config_dir is not None:
            return self.config_dir
        if self.xdg_config_home is not None:
            return self.xdg_config_home / PACIFIC_CLI_CONFIG_DIR_NAME
        return Path.home() / ".config" / PACIFIC_CLI_CONFIG_DIR_NAME


class PacificCliEnvironment(BaseSettings):
    """What a shell or CI job sets instead of, or on top of, a stored profile.

    The same names Pacific's public API examples read.
    ``PACIFIC_API_KEY`` replaces the selected profile's credential;
    ``PACIFIC_BASE_URL`` stands in for a profile when none is selected.
    """

    model_config = SettingsConfigDict(
        env_prefix="PACIFIC_", extra="ignore", env_ignore_empty=True
    )

    profile: PacificCliProfileName | None = Field(
        None, description="The profile to use when --profile is not given"
    )
    api_key: SecretStr | None = Field(None, description="An API key to send")
    base_url: PacificCliBaseUrl | None = Field(
        None, description="The server, when no profile is selected"
    )
    mcp_url: PacificCliBaseUrl | None = Field(
        None, description="The MCP endpoint, when no profile is selected"
    )
