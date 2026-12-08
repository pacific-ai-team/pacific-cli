"""Constants and settings for ``pacific agent-run``."""

from __future__ import annotations

from datetime import timedelta

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

#: Where a run trades its agent identity's key for an identity token.
PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH = (
    f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/agent-runs/identity-token"
)
#: The agent egress's routes: who it found the caller to be, and one request
#: made with a stored secret.
PACIFIC_CLI_AGENT_EGRESS_IDENTITY_PATH = "/v1/identity"
PACIFIC_CLI_AGENT_EGRESS_REQUEST_PATH = "/v1/present"

#: How a request to the egress carries the run's identity token and its proof.
PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_HEADER = "Workload-Identity-Token"
PACIFIC_CLI_AGENT_RUN_PROOF_SCHEME = "WPT"
PACIFIC_CLI_AGENT_RUN_PROOF_TOKEN_TYPE = "wpt+jwt"
#: The one signature the server takes: Ed25519, under the name a JWT gives it.
PACIFIC_CLI_AGENT_RUN_SIGNATURE_ALGORITHM = "EdDSA"
PACIFIC_CLI_AGENT_RUN_KEY_TYPE = "OKP"
PACIFIC_CLI_AGENT_RUN_KEY_CURVE = "Ed25519"
#: A proof's claims beyond ``aud``, ``exp``, ``jti`` and ``wth``: the request's
#: method, and the hashes of its query string and body.
PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM = "htm"
PACIFIC_CLI_AGENT_RUN_QUERY_DIGEST_CLAIM = "pacific.app/query_sha256"
PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM = "pacific.app/body_sha256"
#: Random bytes in a proof's id: 128 bits, the least the egress takes.
PACIFIC_CLI_AGENT_RUN_PROOF_ID_BYTES = 16

#: What to run next, by the refusal's code, where this CLI has a command for
#: it. ``{secret}`` is the name the run asked for. Every other code is shown
#: with the server's own sentence alone.
PACIFIC_CLI_AGENT_RUN_NEXT_STEPS: dict[str, str] = {
    "agent_run_needs_agent_key": (
        "A run starts from an agent identity's own key, not a person's key or "
        "sign-in. Set PACIFIC_API_KEY to the agent identity's key for this "
        "command, or keep it on a profile of its own: `pacific profile add NAME "
        "--base-url URL`, then `pacific -p NAME auth set-key --stdin`."
    ),
    "not_enforcing": (
        "`pacific policy enforcement` shows the organization's mode; a stored "
        "secret is used only when it is `enforce`."
    ),
    "not_permitted": (
        "A policy attached to the agent identity has to allow `secret:Use` on "
        "`prn:secret:{secret}` for this host, method and path: `pacific policy "
        "attached agent NAME` lists what is attached."
    ),
    "secret_unknown": (
        "An administrator stores it with `pacific admin agent-secrets put "
        "{secret} --destination HOST`. One stored in the last minute may not "
        "be seen yet."
    ),
    "destination_not_listed": (
        "A secret lists every address it may be sent to. Storing it again with "
        "`pacific admin agent-secrets put {secret} --destination HOST` replaces "
        "the list."
    ),
    "proof_expired": (
        "A proof is good for about a minute by the server's clock: check this "
        "machine's."
    ),
}
PACIFIC_CLI_AGENT_RUN_NO_EGRESS = (
    "{profile} names no agent egress. Add one with `pacific profile add "
    "{name} --base-url {base_url} --egress-url URL` "
    "(https://agent-egress.pacific.app for Pacific's cloud), or set "
    "PACIFIC_EGRESS_URL."
)

#: The methods the egress makes a request with.
PACIFIC_CLI_AGENT_RUN_METHODS: tuple[str, ...] = (
    "GET",
    "HEAD",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
)
#: What separates a header's name from its value in ``--header NAME:VALUE``.
PACIFIC_CLI_AGENT_RUN_HEADER_SEPARATOR = ":"

#: Where a held use stands once the person has decided it.
PACIFIC_CLI_AGENT_RUN_APPROVAL_PENDING = "pending"
PACIFIC_CLI_AGENT_RUN_APPROVAL_APPROVED = "approved"
#: The query parameter that holds one status read open, in seconds.
PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT_PARAMETER = "wait"


class PacificCliAgentRunSettings(BaseSettings):
    """Tunables of ``pacific agent-run``, as ``PACIFIC_CLI_AGENT_RUN_*`` variables."""

    model_config = SettingsConfigDict(
        env_prefix="PACIFIC_CLI_AGENT_RUN_", extra="ignore", env_ignore_empty=True
    )

    proof_lifetime: timedelta = Field(
        timedelta(seconds=60),
        description="How long each request's proof is good for; the egress "
        "takes no more than two minutes",
    )
    approval_timeout: timedelta = Field(
        timedelta(minutes=5),
        description="How long to wait for the person who answers for the agent "
        "to approve a use a policy holds",
    )
    approval_poll_hold: timedelta = Field(
        timedelta(seconds=20),
        description="How long one read of an approval's status is held open",
    )
