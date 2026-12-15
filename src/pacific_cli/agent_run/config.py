"""Constants for ``pacific agent-run``: the agent run identity profile, as a run speaks it.

Header names, token types, claim names and lifetimes are pacific-server's wire
values (``pacific/auth/agent_run_identity/config.py`` and
``pacific/agent_egress/config.py``; the profile in prose is
``docs/identity/AGENT_RUN_IDENTITY.md`` there). The token route sits on the
server's agent-only router and the egress is an app of its own, so neither is
in ``openapi/public_api_openapi.json`` and ``contract_test.py`` cannot hold
them. ``types_test.py`` pins the models to fixtures copied from the server's
own tests instead, and ``fake_egress_test.py`` checks every request the CLI
sends the way the server's verifier does.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from pacific_cli.config import PACIFIC_CLI_PUBLIC_API_PREFIX

#: Where a run trades its agent's API key for an identity token.
PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_PATH = (
    f"{PACIFIC_CLI_PUBLIC_API_PREFIX}/agent-runs/identity-token"
)
#: The egress's two routes: who it takes the caller to be, and a request made
#: with a stored secret.
PACIFIC_CLI_AGENT_RUN_IDENTITY_PATH = "/v1/identity"
PACIFIC_CLI_AGENT_RUN_PRESENT_PATH = "/v1/present"
#: What the run may use, and whether one request would be made. Neither has
#: the egress send anything.
PACIFIC_CLI_AGENT_RUN_SECRETS_PATH = "/v1/secrets"
PACIFIC_CLI_AGENT_RUN_CHECK_PATH = "/v1/check"

#: Where a request carries each token: the identity token in a header of its
#: own, the proof as the request's credentials.
PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_HEADER = "Workload-Identity-Token"
PACIFIC_CLI_AGENT_RUN_PROOF_HEADER = "Authorization"
PACIFIC_CLI_AGENT_RUN_PROOF_SCHEME = "WPT"

#: The ``typ`` each token declares (WIMSE's Workload Identity Token and
#: Workload Proof Token).
PACIFIC_CLI_AGENT_RUN_IDENTITY_TOKEN_TYPE = "wit+jwt"
PACIFIC_CLI_AGENT_RUN_PROOF_TOKEN_TYPE = "wpt+jwt"

#: The one signature algorithm, for the issuer's key and a run's alike.
PACIFIC_CLI_AGENT_RUN_ALGORITHM = "EdDSA"
PACIFIC_CLI_AGENT_RUN_KEY_TYPE = "OKP"
PACIFIC_CLI_AGENT_RUN_KEY_CURVE = "Ed25519"
#: An Ed25519 key is 32 bytes, public or private: 43 base64url characters.
PACIFIC_CLI_AGENT_RUN_KEY_BYTES = 32
PACIFIC_CLI_AGENT_RUN_KEY_PATTERN = r"^[A-Za-z0-9_-]{43}$"
#: A SHA-256 digest, base64url without padding: a thumbprint, a token's hash,
#: a body's hash. The same length as a key by coincidence, not by rule.
PACIFIC_CLI_AGENT_RUN_DIGEST_PATTERN = r"^[A-Za-z0-9_-]{43}$"
#: The digest of no bytes: what a proof carries for a request with no query,
#: or no body.
PACIFIC_CLI_AGENT_RUN_EMPTY_DIGEST = "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"

#: A compact JWS: three base64url parts, none padded.
PACIFIC_CLI_AGENT_RUN_COMPACT_TOKEN_PATTERN = (
    r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
)

#: ``wimse://<trust domain>/organizations/<id>/agents/<id>/runs/<key thumbprint>``.
PACIFIC_CLI_AGENT_RUN_WORKLOAD_PATTERN = (
    r"^wimse://(?P<trust_domain>[a-z0-9.-]+)"
    r"/organizations/(?P<organization_id>[0-9a-f-]{36})"
    r"/agents/(?P<agent_identity_id>[0-9a-f-]{36})"
    r"/runs/(?P<run_key>[A-Za-z0-9_-]{43})$"
)

#: The claims the profile adds to the WIMSE drafts'. ``htm`` is RFC 9449's.
PACIFIC_CLI_AGENT_RUN_ACCOUNTABLE_USER_CLAIM = "pacific.app/accountable_user"
PACIFIC_CLI_AGENT_RUN_ACTING_USER_CLAIM = "pacific.app/acting_user"
PACIFIC_CLI_AGENT_RUN_METHOD_CLAIM = "htm"
PACIFIC_CLI_AGENT_RUN_QUERY_DIGEST_CLAIM = "pacific.app/query_sha256"
PACIFIC_CLI_AGENT_RUN_BODY_DIGEST_CLAIM = "pacific.app/body_sha256"

#: How long a proof lasts. The egress refuses one made to last more than 120
#: seconds, and allows 30 seconds of clock drift.
PACIFIC_CLI_AGENT_RUN_PROOF_LIFETIME = timedelta(seconds=60)
#: 128 bits of randomness in a proof's id: the least the egress takes.
PACIFIC_CLI_AGENT_RUN_PROOF_ID_BYTES = 16

#: What a request with a body tells the egress it is.
PACIFIC_CLI_AGENT_RUN_JSON_MEDIA_TYPE = "application/json"
#: The method `curl` asks for when none is named: a read, or a write when
#: there is a body to send, as curl chooses.
PACIFIC_CLI_AGENT_RUN_DEFAULT_METHOD = "GET"
PACIFIC_CLI_AGENT_RUN_DEFAULT_BODY_METHOD = "POST"
#: The headers the egress forwards to the outside system. It refuses a request
#: that names any other; this list is only what the help shows.
PACIFIC_CLI_AGENT_RUN_FORWARDED_HEADERS: tuple[str, ...] = (
    "accept",
    "accept-language",
    "content-type",
    "idempotency-key",
    "if-match",
    "if-modified-since",
    "if-none-match",
    "if-unmodified-since",
    "user-agent",
)
#: What `curl --fail` exits with when the outside system answered an error,
#: as curl itself does.
PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_EXIT_CODE = 22
PACIFIC_CLI_AGENT_RUN_OUTSIDE_FAILURE_STATUS = 400

#: One read of an approval's status holds this long while it is pending. The
#: server caps the hold; this stays well under the CLI's own request timeout.
PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT = timedelta(seconds=20)
PACIFIC_CLI_AGENT_RUN_APPROVAL_WAIT_PARAM = "wait"
#: The least time between two reads of an approval's status, for a server that
#: answers a pending one at once instead of holding the read.
PACIFIC_CLI_AGENT_RUN_APPROVAL_MIN_INTERVAL = timedelta(seconds=1)
#: How much of an answer that is not the egress's own shape an error quotes.
PACIFIC_CLI_AGENT_RUN_ERROR_TEXT_LIMIT = 500
#: A page is named by its title and never quoted: its markup says nothing.
PACIFIC_CLI_AGENT_RUN_ERROR_TITLE_LIMIT = 120
PACIFIC_CLI_AGENT_RUN_PAGE_MEDIA_TYPES: tuple[str, ...] = (
    "text/html",
    "application/xhtml+xml",
)
PACIFIC_CLI_AGENT_RUN_PAGE_OPENINGS: tuple[str, ...] = ("<!doctype html", "<html")
PACIFIC_CLI_AGENT_RUN_PAGE_TITLE_PATTERN = r"<title[^>]*>(.*?)</title>"
#: The least status that can stand where the egress's own answer was. The
#: egress ends four uses of a secret with a 502 (credential_unavailable,
#: destination_unreachable, destination_failed, reply_withheld), and a proxy
#: in front of it that shows its own page for a 502 hides which one it was. A
#: 4xx that is not the egress's was answered before the egress was asked.
PACIFIC_CLI_AGENT_RUN_SERVER_ERROR_STATUS = 500
PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN_ADVICE = (
    "Check before repeating a request that is not safe to send twice."
)
PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN = (
    "Whether the request was sent to the outside system is not known: "
    "something in front of the egress can answer in its place. "
    f"{PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN_ADVICE}"
)
#: Said when the connection to the egress ends after a request to have a
#: secret used was on its way: the egress may have acted on it all the same.
PACIFIC_CLI_AGENT_RUN_NO_ANSWER = (
    "No whole answer came back from {method} {url} ({error}). Whether the "
    "request was sent to the outside system is not known: the egress may have "
    f"sent it before the connection ended. {PACIFIC_CLI_AGENT_RUN_OUTCOME_UNKNOWN_ADVICE}"
)

#: Under the configuration directory: one file per profile, each holding a
#: run's private key.
PACIFIC_CLI_AGENT_RUN_DIR_NAME = "agent-runs"
PACIFIC_CLI_AGENT_RUN_FILE_SUFFIX = ".json"
PACIFIC_CLI_AGENT_RUN_LOCK_SUFFIX = ".lock"
#: The file's name when PACIFIC_BASE_URL stands in for a profile. No profile
#: can be named this: a profile's name starts with a letter or a digit.
PACIFIC_CLI_AGENT_RUN_ENVIRONMENT_FILE_STEM = "_environment"
#: Owner-only, as the credentials file is.
PACIFIC_CLI_AGENT_RUN_FILE_MODE = 0o600
PACIFIC_CLI_AGENT_RUN_DIR_MODE = 0o700

PACIFIC_CLI_AGENT_RUN_NEEDS_AGENT_KEY = (
    "an agent run needs an agent's own API key; set PACIFIC_API_KEY or run "
    "`pacific auth set-key`"
)
PACIFIC_CLI_AGENT_RUN_NOT_STARTED = (
    "There is no saved agent run; run `pacific agent-run start` first"
)
#: The second line of the token route's scope refusal. A person gets a scope
#: by signing in again; an agent's key holds what it was made with.
PACIFIC_CLI_AGENT_RUN_SCOPE_HINT = (
    "This API key does not hold {required}, the scope a run's identity token "
    "is issued under; the agent needs a key that does."
)
#: Said when an egress answers 404 to a route newer than it is.
PACIFIC_CLI_AGENT_RUN_ROUTE_MISSING = (
    "This egress has no {method} {path}; it may predate it. `pacific agent-run "
    "curl` still says, for one request, whether the egress makes it."
)
#: Where `agent-run skill --install` puts the skill, under the directory named.
PACIFIC_CLI_AGENT_RUN_SKILL_NAME = "pacific-agent-run"
PACIFIC_CLI_AGENT_RUN_SKILL_FILE = "SKILL.md"
PACIFIC_CLI_AGENT_RUN_SKILL_DIR = ".claude/skills"
PACIFIC_CLI_AGENT_RUN_NO_EGRESS = (
    "No agent egress is set. Name one with `pacific agent-run --egress-url URL`, "
    "with PACIFIC_EGRESS_URL, or on the profile: `pacific profile add NAME "
    "--base-url URL --egress-url URL`."
)

#: What the probe reports for a request the egress admitted, and for an answer
#: that is neither that nor one of the egress's refusals.
PACIFIC_CLI_AGENT_RUN_PROBE_ACCEPTED = "accepted"
PACIFIC_CLI_AGENT_RUN_PROBE_UNRECOGNIZED = "http_{status}"
#: Every refusal at the door is a 401; the request it admits is a 200.
PACIFIC_CLI_AGENT_RUN_PROBE_REFUSED_STATUS = 401
PACIFIC_CLI_AGENT_RUN_PROBE_ACCEPTED_STATUS = 200
#: Lifetimes the probe gives two proofs the egress must refuse: one made to
#: outlast what a proof may, one long past its end.
PACIFIC_CLI_AGENT_RUN_PROBE_LONG_LIFETIME = timedelta(seconds=600)
PACIFIC_CLI_AGENT_RUN_PROBE_EXPIRED_LIFETIME = timedelta(seconds=-3600)
#: A query the probe sends that its proof was not made for.
PACIFIC_CLI_AGENT_RUN_PROBE_QUERY = "x=1"
#: Two bodies for the probe's swapped-body request. Neither is a request the
#: egress could use a secret on, so an egress that wrongly admits the second
#: still sends nothing anywhere.
PACIFIC_CLI_AGENT_RUN_PROBE_PROVED_BODY = b'{"probe":"the body the proof was made for"}'
PACIFIC_CLI_AGENT_RUN_PROBE_SENT_BODY = b'{"probe":"the body sent in its place"}'


class PacificCliAgentRunEnvironment(BaseSettings):
    """What a shell or CI job sets for ``pacific agent-run`` alone, as ``PACIFIC_AGENT_RUN_*`` variables."""

    model_config = SettingsConfigDict(
        env_prefix="PACIFIC_AGENT_RUN_", extra="ignore", env_ignore_empty=True
    )

    file: Path | None = Field(
        None,
        description="Where the run is kept, instead of the profile's file "
        "under the configuration directory",
    )
