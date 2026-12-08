"""An agent's run: the identity it gets, the proofs it signs, and a stored secret used and never held.

The fake checks what the real identity token route and agent egress check, in
their order, and verifies each proof with the public key the run registered.
The stored secret's value exists only inside the fake, as it exists only
inside the real egress.
"""

import base64
import hashlib
import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import JsonValue, SecretStr

from pacific_cli.agent_run.config import PacificCliAgentRunSettings
from pacific_cli.agent_run.service import PacificCliAgentRunService
from pacific_cli.agent_run.types import (
    PacificCliAgentRunApproval,
    PacificCliAgentRunSecretRequest,
)
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliError,
)

BASE = "http://pacific.test"
EGRESS = "http://egress.test"
TOKEN_PATH = "/public/v1/agent-runs/identity-token"
ORGANIZATION = UUID("01a18801-0000-7000-8000-00000000000a")
AGENT = UUID("01a18801-0000-7000-8000-00000000000b")
OWNER = UUID("01a18801-0000-7000-8000-00000000000c")
CRM = "https://api.crm.example/v1/accounts"
ACCOUNTS = b'{"accounts": ["acme", "globex"]}'
# Made at run time: no credential, real or not, is committed.
STORED = f"crm-{secrets.token_urlsafe(18)}"
#: The longest a proof may be made to last.
PROOF_LIFETIME_CAP = timedelta(seconds=120)


def _decoded(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _digest(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def _refusal(status: int, code: str, **more: JsonValue) -> httpx.Response:
    return httpx.Response(
        status, json={"detail": {"error_code": code, "message": f"{code}.", **more}}
    )


class FakeAgentRunServer:
    """The identity token route at ``BASE`` and the agent egress at ``EGRESS``.

    Each bearer is one caller. ``sk_agent`` is an agent identity's key that a
    person owns, which is the only one a token is issued for.
    """

    def __init__(self) -> None:
        #: The address the egress knows itself by: a proof's audience starts with it.
        self.audience_origin = EGRESS
        self.enforcing = True
        #: The methods a policy attached to the agent allows ``crm_key`` for.
        self.allowed = {"GET"}
        #: The methods a policy holds until the accountable person approves.
        self.held: set[str] = set()
        #: What each read of the approval's status answers, in turn; the last repeats.
        self.approval_states = ["pending", "approved"]
        self.approved_runs: set[str] = set()
        #: The server an approval's status link names.
        self.status_origin = BASE
        #: Set: something in front of the egress answers instead of it.
        self.gateway_down = False
        self.destinations = {"crm_key": {"api.crm.example"}}
        self.runs: dict[str, Ed25519PublicKey] = {}
        self.workloads: dict[str, str] = {}
        self.proofs_seen: set[str] = set()
        self.token_requests: list[httpx.Request] = []
        self.egress_requests: list[httpx.Request] = []
        self.status_reads: list[httpx.Request] = []
        #: What the outside system received: method, URL and the credential attached.
        self.outside: list[tuple[str, str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == urlsplit(EGRESS).hostname:
            self.egress_requests.append(request)
            if self.gateway_down:
                return httpx.Response(502, text="Bad Gateway")
            return self._egress(request)
        if request.url.path == TOKEN_PATH:
            self.token_requests.append(request)
            return self._token(request)
        if request.url.path.startswith("/approvals/status/"):
            self.status_reads.append(request)
            at = min(len(self.status_reads), len(self.approval_states)) - 1
            state = self.approval_states[at]
            if state == "approved":
                self.approved_runs.update(self.runs)
            return httpx.Response(200, json={"state": state})
        return httpx.Response(404, json={"detail": "Not Found"})

    @staticmethod
    def _workload(run_key: str) -> str:
        return (
            f"wimse://pacific.test/organizations/{ORGANIZATION}/agents/{AGENT}"
            f"/runs/{run_key}"
        )

    def _token(self, request: httpx.Request) -> httpx.Response:
        bearer = request.headers["authorization"].removeprefix("Bearer ")
        if bearer == "sk_no_tools":
            return httpx.Response(
                403,
                json={
                    "detail": {
                        "reason": "insufficient_scope",
                        "message": "This credential lacks tools:read.",
                        "required": "tools:read",
                    }
                },
            )
        if bearer == "sk_person":
            return _refusal(
                403, "agent_run_needs_agent_key", hint="Call this with an agent's key."
            )
        if bearer == "sk_ownerless":
            return _refusal(403, "agent_run_needs_accountable_person")
        jwk = json.loads(request.content)["public_key"]
        assert set(jwk) == {"kty", "crv", "x", "alg"}, "no private member is sent"
        assert (jwk["kty"], jwk["crv"], jwk["alg"]) == ("OKP", "Ed25519", "EdDSA")
        token = f"identity.{secrets.token_urlsafe(24)}"
        self.runs[token] = Ed25519PublicKey.from_public_bytes(_decoded(jwk["x"]))
        self.workloads[token] = self._workload(jwk["x"])
        return httpx.Response(
            200,
            json={
                "identity_token": token,
                "workload": self._workload(jwk["x"]),
                "expires_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
            },
        )

    def _egress(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("workload-identity-token", "")
        key = self.runs.get(token)
        if key is None:
            return _refusal(401, "identity_token_invalid")
        refused = self._proof_refusal(request, token=token, key=key)
        if refused is not None:
            return _refusal(401, refused)
        if request.url.path == "/v1/identity":
            return httpx.Response(
                200,
                json={
                    "workload": self.workloads[token],
                    "organization_id": str(ORGANIZATION),
                    "agent_identity_id": str(AGENT),
                    "run_key": token[-8:],
                    "accountable_user_id": str(OWNER),
                    "acting_user_id": str(OWNER),
                    "expires_at": (
                        datetime.now(UTC) + timedelta(minutes=15)
                    ).isoformat(),
                },
            )
        return self._present(json.loads(request.content), token=token)

    def _proof_refusal(
        self, request: httpx.Request, *, token: str, key: Ed25519PublicKey
    ) -> str | None:
        """The first check a proof fails, as the egress names it; None when it passes them all."""
        scheme, _, proof = request.headers.get("authorization", "").partition(" ")
        if scheme != "WPT" or proof.count(".") != 2:
            return "proof_missing"
        signed, _, signature = proof.rpartition(".")
        header, claims = (json.loads(_decoded(part)) for part in signed.split("."))
        try:
            key.verify(_decoded(signature), signed.encode("ascii"))
        except InvalidSignature:
            return "proof_invalid"
        if header != {"alg": "EdDSA", "typ": "wpt+jwt"}:
            return "proof_invalid"
        now = datetime.now(UTC).timestamp()
        if claims["exp"] <= now:
            return "proof_expired"
        if claims["exp"] > now + PROOF_LIFETIME_CAP.total_seconds():
            return "proof_lifetime"
        if claims["wth"] != _digest(token.encode("ascii")):
            return "proof_token_mismatch"
        if claims["aud"] != f"{self.audience_origin}{request.url.path}":
            return "proof_audience"
        if claims["htm"] != request.method:
            return "proof_method"
        if claims["pacific.app/query_sha256"] != _digest(request.url.query):
            return "proof_query"
        if claims["pacific.app/body_sha256"] != _digest(request.content):
            return "proof_body"
        if len(claims["jti"]) < 22 or claims["jti"] in self.proofs_seen:
            return "proof_replayed"
        self.proofs_seen.add(claims["jti"])
        return None

    def _present(self, asked: dict[str, JsonValue], *, token: str) -> httpx.Response:
        assert set(asked) <= {"secret", "method", "url", "headers", "json_body"}
        secret, method, url = str(asked["secret"]), str(asked["method"]), asked["url"]
        if not self.enforcing:
            return _refusal(403, "not_enforcing")
        if method in self.held and token not in self.approved_runs:
            return _refusal(
                403,
                "needs_approval",
                approval={
                    "approval_id": str(OWNER),
                    "approval_url": "http://app.pacific.test/approve/abc",
                    "status_url": f"{self.status_origin}/approvals/status/abc",
                    "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                    "step": "self_approval",
                },
            )
        if method not in self.allowed | self.held:
            return _refusal(403, "not_permitted")
        if secret not in self.destinations:
            return _refusal(404, "secret_unknown")
        if urlsplit(str(url)).netloc not in self.destinations[secret]:
            return _refusal(403, "destination_not_listed")
        self.outside.append((method, str(url), f"Bearer {STORED}"))
        return httpx.Response(
            200,
            json={
                "status": 200,
                "headers": {"content-type": "application/json"},
                "body_base64": base64.b64encode(ACCOUNTS).decode(),
            },
        )


@pytest.fixture
def server() -> FakeAgentRunServer:
    return FakeAgentRunServer()


def agent_run_runtime(
    directory: Path,
    server: FakeAgentRunServer,
    *,
    bearer: str = "sk_agent",
    egress_url: str | None = EGRESS,
) -> PacificCliRuntime:
    """A profile at the fake's server and egress, holding ``bearer`` as its key."""
    runtime = PacificCliRuntime(
        PacificCliSettings(config_dir=directory),
        environment=PacificCliEnvironment(profile=None, api_key=None, base_url=None),
        http=httpx.Client(transport=httpx.MockTransport(server.handle)),
        requested_profile=None,
    )
    runtime.profiles.add(
        "test", base_url=BASE, egress_url=egress_url, make_current=True
    )
    runtime.profiles.save_credential(
        "test", credential=PacificCliApiKeyCredential(api_key=SecretStr(bearer))
    )
    return runtime


def _started(
    runtime: PacificCliRuntime, settings: PacificCliAgentRunSettings | None = None
) -> PacificCliAgentRunService:
    return PacificCliAgentRunService.started(
        runtime.client(),
        http=runtime.http,
        settings=settings or PacificCliAgentRunSettings(),
    )


def _asked(method: str = "GET", *, url: str = CRM, secret: str = "crm_key"):
    return PacificCliAgentRunSecretRequest(secret=secret, method=method, url=url)


def _not_held(approval: PacificCliAgentRunApproval) -> None:
    raise AssertionError(f"nothing holds this use, yet it was told of {approval}")


def test_a_run_trades_the_agent_key_for_an_identity_the_egress_confirms(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    run = _started(agent_run_runtime(tmp_path, server))

    identity = run.identity().parsed

    (asked,) = server.token_requests
    assert asked.headers["authorization"] == "Bearer sk_agent"
    assert run.issued.identity_token in server.runs
    assert identity.agent_identity_id == AGENT
    assert identity.organization_id == ORGANIZATION
    assert identity.accountable_user_id == OWNER
    assert identity.workload == run.issued.workload, "one run, named one way"
    (sent,) = server.egress_requests
    assert (sent.method, sent.url.path, sent.content) == ("GET", "/v1/identity", b"")


def test_a_request_is_made_with_the_secret_and_the_run_never_holds_it(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    run = _started(agent_run_runtime(tmp_path, server))

    outcome = run.request(_asked(), held=_not_held)

    (sent,) = server.egress_requests
    assert json.loads(sent.content) == {
        "secret": "crm_key",
        "method": "GET",
        "url": CRM,
    }, "no header and no body is sent as neither"
    assert server.outside == [("GET", CRM, f"Bearer {STORED}")]
    assert outcome.reply.status == 200
    assert outcome.reply.text().encode() == ACCOUNTS
    assert outcome.workload == run.issued.workload
    assert STORED not in outcome.model_dump_json()
    assert STORED not in sent.content.decode()


def test_headers_and_a_json_body_are_sent_and_covered_by_the_proof(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    server.allowed = {"POST"}
    run = _started(agent_run_runtime(tmp_path, server))

    run.request(
        PacificCliAgentRunSecretRequest(
            secret="crm_key",
            method="POST",
            url=CRM,
            headers={"Accept": "application/json"},
            json_body={"name": "acme"},
        ),
        held=_not_held,
    )

    (sent,) = server.egress_requests
    assert json.loads(sent.content) == {
        "secret": "crm_key",
        "method": "POST",
        "url": CRM,
        "headers": {"Accept": "application/json"},
        "json_body": {"name": "acme"},
    }
    assert sent.headers["content-type"] == "application/json"


def test_each_request_of_one_run_carries_its_own_proof(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    run = _started(agent_run_runtime(tmp_path, server))

    run.request(_asked(), held=_not_held)
    run.request(_asked(), held=_not_held)
    run.identity()

    proofs = {request.headers["authorization"] for request in server.egress_requests}
    assert len(proofs) == 3, "a proof is accepted once, so none is sent twice"
    assert len(server.token_requests) == 1, "one identity token serves the whole run"


def test_a_proof_is_made_for_the_address_the_profile_names(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    """The control for the fake's own checks: a proof for another address is refused."""
    server.audience_origin = "http://another-egress.test"
    run = _started(agent_run_runtime(tmp_path, server))

    with pytest.raises(PacificCliApiError) as refused:
        run.identity()

    assert refused.value.status_code == 401
    assert "401 proof_audience" in refused.value.message


def test_a_proof_that_has_lapsed_points_at_this_machines_clock(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    run = _started(
        agent_run_runtime(tmp_path, server),
        PacificCliAgentRunSettings(proof_lifetime=timedelta(seconds=-5)),
    )

    with pytest.raises(PacificCliApiError) as refused:
        run.identity()

    assert "401 proof_expired" in refused.value.message
    assert "check this machine's" in refused.value.message


def test_a_proof_made_to_last_too_long_is_refused(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    run = _started(
        agent_run_runtime(tmp_path, server),
        PacificCliAgentRunSettings(proof_lifetime=timedelta(minutes=10)),
    )

    with pytest.raises(PacificCliApiError, match="401 proof_lifetime"):
        run.identity()


@pytest.mark.parametrize(
    ("bearer", "shown"),
    [
        (
            "sk_person",
            [
                "403 agent_run_needs_agent_key: agent_run_needs_agent_key.",
                "Call this with an agent's key.",
                "Set PACIFIC_API_KEY to the agent identity's key",
            ],
        ),
        ("sk_ownerless", ["403 agent_run_needs_accountable_person"]),
        ("sk_no_tools", ["403 insufficient_scope", "does not hold tools:read"]),
    ],
)
def test_only_an_agent_key_a_person_owns_starts_a_run(
    tmp_path: Path, server: FakeAgentRunServer, bearer: str, shown: list[str]
) -> None:
    with pytest.raises(PacificCliApiError) as refused:
        _started(agent_run_runtime(tmp_path, server, bearer=bearer))

    for text in shown:
        assert text in refused.value.message
    assert server.egress_requests == [], "nothing is sent the egress without a run"


def test_a_profile_with_no_agent_egress_starts_no_run(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    with pytest.raises(PacificCliError, match="names no agent egress") as refused:
        _started(agent_run_runtime(tmp_path, server, egress_url=None))

    assert "--egress-url URL" in refused.value.message
    assert server.token_requests == [], "no identity token is asked for"


def _not_enforcing(server: FakeAgentRunServer) -> None:
    server.enforcing = False


def _as_attached(server: FakeAgentRunServer) -> None:
    """The fake as it starts: a policy allows GET with crm_key, to the CRM alone."""


@pytest.mark.parametrize(
    ("arrange", "asked", "shown"),
    [
        (
            _not_enforcing,
            _asked(),
            ["403 not_enforcing", "`pacific policy enforcement`"],
        ),
        (
            _as_attached,
            _asked("DELETE"),
            ["403 not_permitted", "`secret:Use` on `prn:secret:crm_key`"],
        ),
        (
            _as_attached,
            _asked(secret="billing"),
            ["404 secret_unknown", "pacific admin agent-secrets put billing"],
        ),
        (
            _as_attached,
            _asked(url="https://other.example/v1/accounts"),
            ["403 destination_not_listed", "agent-secrets put crm_key --destination"],
        ),
    ],
)
def test_a_refused_use_says_which_check_refused_it_and_what_to_run(
    tmp_path: Path,
    server: FakeAgentRunServer,
    arrange: Callable[[FakeAgentRunServer], None],
    asked: PacificCliAgentRunSecretRequest,
    shown: list[str],
) -> None:
    arrange(server)
    run = _started(agent_run_runtime(tmp_path, server))

    with pytest.raises(PacificCliApiError) as refused:
        run.request(asked, held=_not_held)

    for text in shown:
        assert text in refused.value.message
    assert server.outside == [], "a refused use sends the outside system nothing"


def test_an_answer_that_is_no_coded_refusal_is_shown_as_it_came(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    run = _started(agent_run_runtime(tmp_path, server))
    server.gateway_down = True

    with pytest.raises(PacificCliApiError) as refused:
        run.identity()

    assert refused.value.message == "502 from GET /v1/identity: Bad Gateway"


def test_a_held_use_waits_for_its_person_then_is_sent_again(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    server.held = {"DELETE"}
    told: list[PacificCliAgentRunApproval] = []
    run = _started(agent_run_runtime(tmp_path, server))

    outcome = run.request(_asked("DELETE"), held=told.append)

    (approval,) = told
    assert approval.approval_url == "http://app.pacific.test/approve/abc"
    assert approval.step == "self_approval"
    assert [read.url.params["wait"] for read in server.status_reads] == ["20", "20"]
    assert all("authorization" not in read.headers for read in server.status_reads), (
        "the status link takes no credential, so none is sent it"
    )
    assert outcome.reply.status == 200
    assert server.outside == [("DELETE", CRM, f"Bearer {STORED}")]
    assert len(server.egress_requests) == 2, "held, then sent again once approved"


def test_a_use_its_person_denies_is_not_sent_again(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    server.held = {"DELETE"}
    server.approval_states = ["denied"]
    run = _started(agent_run_runtime(tmp_path, server))

    with pytest.raises(PacificCliError, match="The approval is denied") as refused:
        run.request(_asked("DELETE"), held=lambda approval: None)

    assert "the secret was not used" in refused.value.message
    assert server.outside == []
    assert len(server.egress_requests) == 1


def test_the_wait_for_an_approval_ends(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    server.held = {"DELETE"}
    server.approval_states = ["pending"]
    run = _started(
        agent_run_runtime(tmp_path, server),
        PacificCliAgentRunSettings(approval_timeout=timedelta(seconds=0)),
    )

    with pytest.raises(PacificCliError, match="The approval is pending"):
        run.request(_asked("DELETE"), held=lambda approval: None)

    assert server.status_reads == [], "no time to wait means no read"


def test_a_status_link_on_another_server_is_not_followed(
    tmp_path: Path, server: FakeAgentRunServer
) -> None:
    server.held = {"DELETE"}
    server.status_origin = "http://elsewhere.test"
    run = _started(agent_run_runtime(tmp_path, server))

    with pytest.raises(PacificCliError, match="status link is not on") as refused:
        run.request(_asked("DELETE"), held=lambda approval: None)

    assert BASE in refused.value.message
    assert server.status_reads == []
    assert len(server.egress_requests) == 1, "nothing is sent again"
