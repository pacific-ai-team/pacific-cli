"""A Pacific deployment as an agent run meets it: an API that issues identity tokens, and an egress that checks every request.

Neither route is in ``openapi/public_api_openapi.json``, so this fake is what
holds the CLI to the profile. It checks a request the way pacific-server's
``AgentRunIdentityVerifierService`` and ``AgentEgressDoorService`` do
(pacific-server at 762209f), in the same order and with the same limits: the
identity token's signature against the issuer's key, the proof's against the
key that token confirms, and then that the proof names this token, address,
method, query and body, and was not used before. A wrong request is refused
with the server's code under the server's status, so a CLI that hashes other
bytes than it sends, or signs other claims than these, fails here.

It verifies with its own few lines over ``cryptography``, not with the code
under test.
"""

import base64
import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictInt, ValidationError

from pacific_cli.agent_run.commands import pacific_cli_agent_run_forgetter
from pacific_cli.agent_run.types import PacificCliAgentRunRefusalCode
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.runtime import PacificCliRuntime
from pacific_cli.auth.types import PacificCliApiKeyCredential, PacificCliCredential

API = "https://api.pacific.test"
EGRESS = "https://egress.pacific.test"
TRUST_DOMAIN = "pacific.test"
ISSUER_KEY_ID = "agent-run-identity-test"
#: The ids pacific-server's own agent run tests use.
ORGANIZATION_ID = UUID("019b0000-0000-7000-8000-000000000001")
AGENT_IDENTITY_ID = UUID("019b0000-0000-7000-8000-000000000002")
ACCOUNTABLE_USER_ID = UUID("019b0000-0000-7000-8000-000000000003")
ACTING_USER_ID = UUID("019b0000-0000-7000-8000-000000000004")

#: The agent's API key. No output of any command may contain it.
AGENT_KEY = "sk_agent_Zm9yLXRoZS1hZ2VudC1vbmx5"
#: A secret the egress holds and the run only names. No output may contain it.
SECRET_NAME = "crm_key"
SECRET_VALUE = "crm-live-0f6b1c7e9a2d4e53"
OUTSIDE_URL = "https://api.crm.example/v1/accounts/acme"
OUTSIDE_BODY = b'{"account":"acme","tier":"gold"}'

TOKEN_PATH = "/public/v1/agent-runs/identity-token"
APPROVAL_ID = "019b0000-0000-7000-8000-0000000000a1"
APPROVAL_URL = f"{API}/approvals/{APPROVAL_ID}"
STATUS_URL = f"{API}/v1/approvals/{APPROVAL_ID}/state"

#: The server's sentences (``pacific/agent_egress/config.py``).
REFUSED = (
    "This request did not prove which agent run sent it. Send the run's identity "
    "token in Workload-Identity-Token and a fresh proof in Authorization: WPT."
)
NOT_PERMITTED = "No policy allows this agent to use that secret for this request."
NEEDS_APPROVAL = (
    "A policy holds this use until the person who answers for this agent approves"
    " it. They decide at the approval link; then send the same request again."
)
SECRET_UNKNOWN = "No secret of that name is stored for this organization."

_COMPACT = r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
_DIGEST = r"^[A-Za-z0-9_-]{43}$"
_WORKLOAD = (
    r"^wimse://(?P<trust_domain>[a-z0-9.-]+)"
    r"/organizations/(?P<organization_id>[0-9a-f-]{36})"
    r"/agents/(?P<agent_identity_id>[0-9a-f-]{36})"
    r"/runs/(?P<run_key>[A-Za-z0-9_-]{43})$"
)
_CLOCK_SKEW = 30
_TOKEN_MAX_LIFETIME = 900
_PROOF_MAX_LIFETIME = 120
_FORWARDED = {
    "accept",
    "accept-language",
    "content-type",
    "idempotency-key",
    "if-match",
    "if-modified-since",
    "if-none-match",
    "if-unmodified-since",
    "user-agent",
}
_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def digest(data: bytes) -> str:
    return b64url(hashlib.sha256(data).digest())


def thumbprint(x: str) -> str:
    """RFC 7638, written out: the three required members in order, no spaces."""
    return digest(f'{{"crv":"Ed25519","kty":"OKP","x":"{x}"}}'.encode("ascii"))


def sign(private_key: Ed25519PrivateKey, *, header: dict, claims: dict) -> str:
    signing_input = ".".join(
        b64url(json.dumps(part, separators=(",", ":")).encode())
        for part in (header, claims)
    )
    return f"{signing_input}.{b64url(private_key.sign(signing_input.encode('ascii')))}"


class _Jwk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kty: str = Field(..., pattern="^OKP$")
    crv: str = Field(..., pattern="^Ed25519$")
    x: str = Field(..., pattern=r"^[A-Za-z0-9_-]{43}$")
    alg: str = Field("EdDSA", pattern="^EdDSA$")


class _TokenRequest(BaseModel):
    """``AgentRunIdentityTokenRequest``: any other member is refused."""

    model_config = ConfigDict(extra="forbid")

    public_key: _Jwk


class _Confirmation(BaseModel):
    jwk: _Jwk


class _IdentityClaims(BaseModel):
    """``AgentRunIdentityTokenClaims``."""

    iss: str
    sub: str
    iat: StrictInt
    exp: StrictInt
    jti: str = Field(..., min_length=1)
    cnf: _Confirmation
    accountable_user: UUID = Field(..., alias="pacific.app/accountable_user")
    acting_user: UUID = Field(..., alias="pacific.app/acting_user")


class _ProofClaims(BaseModel):
    """``AgentRunProofClaims``."""

    aud: str
    exp: StrictInt
    jti: str = Field(..., min_length=22)
    wth: str = Field(..., pattern=_DIGEST)
    htm: str
    query_sha256: str = Field(..., alias="pacific.app/query_sha256", pattern=_DIGEST)
    body_sha256: str = Field(..., alias="pacific.app/body_sha256", pattern=_DIGEST)


class _PresentRequest(BaseModel):
    """``AgentEgressPresentRequest``."""

    model_config = ConfigDict(extra="forbid")

    secret: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    method: str
    url: str = Field(..., pattern=r"^https://[^\s#@]+$")
    headers: dict[str, str] = Field(default_factory=dict)
    json_body: dict | None = None


class _Refused(Exception):
    def __init__(self, code: PacificCliAgentRunRefusalCode) -> None:
        super().__init__(code.value)
        self.code = code


class FakeAgentRunDeployment:
    """One deployment's API and egress, sharing an issuer key as a real one's do."""

    def __init__(self) -> None:
        self._issuer_key = Ed25519PrivateKey.generate()
        #: How long an identity token lasts. Under the CLI's refresh window, the
        #: next command renews it.
        self.token_lifetime = timedelta(seconds=_TOKEN_MAX_LIFETIME)
        #: Bearers the token route takes as an agent's own key.
        self.agent_keys: set[str] = {AGENT_KEY}
        #: Set to make the token route refuse: (status, the ``detail`` it answers).
        self.token_refusal: tuple[int, dict | str] | None = None
        #: Door checks this egress wrongly leaves out. A real one leaves out none.
        self.skipped: set[PacificCliAgentRunRefusalCode] = set()
        #: What the egress holds. A run never sees a value.
        self.secrets: dict[str, str] = {SECRET_NAME: SECRET_VALUE}
        #: Secrets no policy lets this agent use, and ones held for approval.
        self.not_permitted: set[str] = set()
        self.held_for_approval: set[str] = set()
        #: What was said of each secret when it was stored: (description, docs link).
        self.said: dict[str, tuple[str | None, str | None]] = {}
        #: Set to make an egress that predates the listing and the check.
        self.predates_discovery = False
        #: What each read of the approval's status answers, in turn; the last repeats.
        self.approval_states: list[str] = ["approved"]
        #: Set to make ``/v1/present`` refuse everything admitted: (status, code, message).
        self.present_refusal: tuple[int, str, str] | None = None
        #: Set to make the egress answer every request with this, whatever it
        #: carries: (status, content type, body). A door in a state the CLI
        #: cannot bring about by sending a right request, or a proxy in front.
        self.egress_answer: tuple[int, str, bytes] | None = None
        #: How many requests in a row the door finds the identity token lapsed,
        #: as an egress whose clock runs ahead of the CLI's does.
        self.lapsed_at_the_door = 0
        #: What the outside system answers.
        self.outside_status = 200
        self.outside_headers: dict[str, str] = {"content-type": "application/json"}
        self.outside_body = OUTSIDE_BODY

        self.requests: list[httpx.Request] = []
        self.issued: list[str] = []
        self.admitted: list[httpx.Request] = []
        #: Each request the egress made outside, with the credential it attached.
        self.outside_requests: list[dict] = []
        self.status_reads: list[httpx.Request] = []
        #: Each egress answer in turn: its refusal code, or its status when it accepted.
        self.answers: list[str] = []
        self._used_proofs: set[tuple[str, str]] = set()

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        origin = f"{request.url.scheme}://{request.url.netloc.decode('ascii')}"
        if origin == API:
            return self._api(request)
        if origin == EGRESS:
            return self._egress(request)
        raise httpx.ConnectError(f"nothing answers at {origin}", request=request)

    # --- the API -----------------------------------------------------------

    def _api(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == TOKEN_PATH:
            return self._identity_token(request)
        if (
            request.method == "GET"
            and str(request.url.copy_with(query=None)) == STATUS_URL
        ):
            self.status_reads.append(request)
            state = (
                self.approval_states.pop(0)
                if len(self.approval_states) > 1
                else self.approval_states[0]
            )
            if state == "approved":
                self.held_for_approval.clear()
            return httpx.Response(200, json={"state": state})
        return httpx.Response(404, json={"detail": "Not Found"})

    def _identity_token(self, request: httpx.Request) -> httpx.Response:
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if bearer not in self.agent_keys:
            return httpx.Response(401, json={"detail": "Invalid API key"})
        if self.token_refusal is not None:
            status, detail = self.token_refusal
            return httpx.Response(status, json={"detail": detail})
        try:
            asked = _TokenRequest.model_validate_json(request.content)
        except ValidationError as exc:
            return httpx.Response(
                422, json={"detail": exc.errors(include_input=False, include_url=False)}
            )
        now = datetime.now(UTC)
        workload = (
            f"wimse://{TRUST_DOMAIN}/organizations/{ORGANIZATION_ID}"
            f"/agents/{AGENT_IDENTITY_ID}/runs/{thumbprint(asked.public_key.x)}"
        )
        expires_at = now + self.token_lifetime
        token = sign(
            self._issuer_key,
            header={"alg": "EdDSA", "typ": "wit+jwt", "kid": ISSUER_KEY_ID},
            claims={
                "iss": API,
                "sub": workload,
                "iat": int(now.timestamp()),
                "exp": int(expires_at.timestamp()),
                "jti": secrets.token_urlsafe(16),
                "cnf": {"jwk": asked.public_key.model_dump()},
                "pacific.app/accountable_user": str(ACCOUNTABLE_USER_ID),
                "pacific.app/acting_user": str(ACTING_USER_ID),
            },
        )
        self.issued.append(token)
        return httpx.Response(
            200,
            json={
                "identity_token": token,
                "workload": workload,
                "expires_at": expires_at.isoformat(),
            },
        )

    # --- the egress --------------------------------------------------------

    def _egress(self, request: httpx.Request) -> httpx.Response:
        if self.egress_answer is not None:
            status, content_type, body = self.egress_answer
            return httpx.Response(
                status, headers={"content-type": content_type}, content=body
            )
        try:
            identity = self._admit(request)
        except _Refused as refused:
            self.answers.append(refused.code.value)
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": "WPT"},
                json={"detail": {"error_code": refused.code.value, "message": REFUSED}},
            )
        self.admitted.append(request)
        route = (request.method, request.url.path)
        if route == ("GET", "/v1/identity"):
            answer = httpx.Response(200, json=identity)
        elif route == ("POST", "/v1/present"):
            answer = self._present(request)
        elif route == ("GET", "/v1/secrets") and not self.predates_discovery:
            answer = httpx.Response(200, json=self._catalog())
        elif route == ("POST", "/v1/check") and not self.predates_discovery:
            answer = self._present(request, send=False)
        else:
            answer = httpx.Response(404, json={"detail": "Not Found"})
        detail = json.loads(answer.content).get("detail")
        self.answers.append(
            detail["error_code"]
            if isinstance(detail, dict)
            else str(answer.status_code)
        )
        return answer

    def _admit(self, request: httpx.Request) -> dict:
        """The door: who sent ``request``, or the first check that refuses it."""
        code = PacificCliAgentRunRefusalCode
        now = int(datetime.now(UTC).timestamp())

        tokens = request.headers.get_list("workload-identity-token")
        if not tokens:
            raise _Refused(code.IDENTITY_TOKEN_MISSING)
        if len(tokens) != 1:
            raise _Refused(code.IDENTITY_TOKEN_INVALID)
        token = tokens[0].strip()
        try:
            header, identity = self._signed(
                token,
                public_key=self._issuer_key.public_key(),
                token_type="wit+jwt",
                claims=_IdentityClaims,
            )
            if header.get("kid") != ISSUER_KEY_ID:
                raise ValueError("signed by no key this verifier holds")
        except (ValidationError, ValueError, InvalidSignature) as exc:
            if code.IDENTITY_TOKEN_INVALID not in self.skipped:
                raise _Refused(code.IDENTITY_TOKEN_INVALID) from exc
            # A broken egress that does not check the signature still reads the claims.
            identity = _IdentityClaims.model_validate_json(
                unb64url(token.split(".")[1])
            )
        if identity.iss != API:
            raise _Refused(code.IDENTITY_TOKEN_INVALID)
        if identity.exp + _CLOCK_SKEW <= now:
            raise _Refused(code.IDENTITY_TOKEN_EXPIRED)
        if self.lapsed_at_the_door > 0:
            self.lapsed_at_the_door -= 1
            raise _Refused(code.IDENTITY_TOKEN_EXPIRED)
        if (
            identity.iat - _CLOCK_SKEW > now
            or not 0 < identity.exp - identity.iat <= _TOKEN_MAX_LIFETIME
        ):
            raise _Refused(code.IDENTITY_TOKEN_INVALID)
        workload = re.fullmatch(_WORKLOAD, identity.sub)
        if (
            workload is None
            or workload["trust_domain"] != TRUST_DOMAIN
            or workload["run_key"] != thumbprint(identity.cnf.jwk.x)
        ):
            raise _Refused(code.IDENTITY_TOKEN_INVALID)

        authorizations = request.headers.get_list("authorization")
        if len(authorizations) > 1:
            raise _Refused(code.PROOF_INVALID)
        scheme, _, presented = (
            (authorizations[0] if authorizations else "").strip().partition(" ")
        )
        if scheme.upper() != "WPT" or not presented.strip():
            raise _Refused(code.PROOF_MISSING)
        try:
            _, proof = self._signed(
                presented.strip(),
                public_key=Ed25519PublicKey.from_public_bytes(
                    unb64url(identity.cnf.jwk.x)
                ),
                token_type="wpt+jwt",
                claims=_ProofClaims,
            )
        except (ValidationError, ValueError, InvalidSignature) as exc:
            if code.PROOF_INVALID not in self.skipped:
                raise _Refused(code.PROOF_INVALID) from exc
            proof = _ProofClaims.model_validate_json(
                unb64url(presented.strip().split(".")[1])
            )
        checks = (
            (code.PROOF_EXPIRED, proof.exp + _CLOCK_SKEW <= now),
            (code.PROOF_LIFETIME, proof.exp - _CLOCK_SKEW > now + _PROOF_MAX_LIFETIME),
            (code.PROOF_TOKEN_MISMATCH, proof.wth != digest(token.encode("ascii"))),
            (code.PROOF_AUDIENCE, proof.aud != f"{EGRESS}{request.url.path}"),
            (code.PROOF_METHOD, proof.htm != request.method.upper()),
            (code.PROOF_QUERY, proof.query_sha256 != digest(request.url.query)),
            (code.PROOF_BODY, proof.body_sha256 != digest(request.content)),
        )
        for refusal, failed in checks:
            if failed and refusal not in self.skipped:
                raise _Refused(refusal)
        used = (workload["run_key"], proof.jti)
        if used in self._used_proofs and code.PROOF_REPLAYED not in self.skipped:
            raise _Refused(code.PROOF_REPLAYED)
        self._used_proofs.add(used)
        return {
            "workload": identity.sub,
            "organization_id": workload["organization_id"],
            "agent_identity_id": workload["agent_identity_id"],
            "run_key": workload["run_key"],
            "accountable_user_id": str(identity.accountable_user),
            "acting_user_id": str(identity.acting_user),
            "expires_at": datetime.fromtimestamp(identity.exp, tz=UTC).isoformat(),
        }

    @staticmethod
    def _signed[ClaimsT: BaseModel](
        token: str,
        *,
        public_key: Ed25519PublicKey,
        token_type: str,
        claims: type[ClaimsT],
    ) -> tuple[dict, ClaimsT]:
        """A token's header and claims once ``public_key``'s signature and its ``typ`` check out."""
        if re.fullmatch(_COMPACT, token) is None:
            raise ValueError("not three base64url parts")
        header_part, claims_part, signature = token.split(".")
        public_key.verify(
            unb64url(signature), f"{header_part}.{claims_part}".encode("ascii")
        )
        header = json.loads(unb64url(header_part))
        if header.get("alg") != "EdDSA":
            raise ValueError("another algorithm")
        declared = header.get("typ")
        if (
            not isinstance(declared, str)
            or declared.lower().removeprefix("application/") != token_type
        ):
            raise ValueError(f"not a {token_type} token")
        return header, claims.model_validate_json(unb64url(claims_part))

    def _catalog(self) -> dict:
        """What the run may use: each stored secret a policy lets it use, and never a value."""
        host = httpx.URL(OUTSIDE_URL).host
        return {
            "secrets": [
                {
                    "name": name,
                    "description": self.said.get(name, (None, None))[0],
                    "docs_url": self.said.get(name, (None, None))[1],
                    "attached_as": "bearer",
                    "expires_at": None,
                    "destinations": [
                        {
                            "address": host,
                            "requests": [
                                {
                                    "method": "GET",
                                    "path": "/",
                                    "needs_approval": name in self.held_for_approval,
                                }
                            ],
                        }
                    ],
                }
                for name in sorted(self.secrets)
                if name not in self.not_permitted
            ],
            "complete": True,
        }

    def _present(self, request: httpx.Request, *, send: bool = True) -> httpx.Response:
        """One request to have a secret used. With ``send`` False it is the
        check: the same refusals in the same order, and nothing made or asked."""
        try:
            asked = _PresentRequest.model_validate_json(request.content)
            if asked.method not in _METHODS:
                raise ValueError("no such method")
            if any(name.lower() not in _FORWARDED for name in asked.headers):
                raise ValueError("a header the egress does not forward")
        except (ValidationError, ValueError) as exc:
            return self._refusal(
                400,
                "request_invalid",
                "This is not a request the egress can use a secret on: "
                f"{type(exc).__name__}.",
            )
        if self.present_refusal is not None:
            return self._refusal(*self.present_refusal)
        if asked.secret in self.not_permitted:
            return self._refusal(403, "not_permitted", NOT_PERMITTED)
        if asked.secret in self.held_for_approval and not send:
            return httpx.Response(200, json={"standing": "needs_approval"})
        if asked.secret in self.held_for_approval:
            return self._refusal(
                403,
                "needs_approval",
                NEEDS_APPROVAL,
                approval={
                    "approval_id": APPROVAL_ID,
                    "approval_url": APPROVAL_URL,
                    "status_url": STATUS_URL,
                    "expires_at": (
                        datetime.now(UTC) + timedelta(minutes=10)
                    ).isoformat(),
                    "step": "self_approval",
                },
            )
        if asked.secret not in self.secrets:
            return self._refusal(404, "secret_unknown", SECRET_UNKNOWN)
        if not send:
            return httpx.Response(200, json={"standing": "allowed"})
        # The request the egress makes outside: the run's, plus the credential.
        self.outside_requests.append(
            {
                "method": asked.method,
                "url": asked.url,
                "headers": {
                    **asked.headers,
                    "authorization": f"Bearer {self.secrets[asked.secret]}",
                },
                "json_body": asked.json_body,
            }
        )
        return httpx.Response(
            200,
            json={
                "status": self.outside_status,
                "headers": self.outside_headers,
                "body_base64": base64.b64encode(self.outside_body).decode("ascii"),
            },
        )

    @staticmethod
    def _refusal(
        status: int, code: str, message: str, *, approval: dict | None = None
    ) -> httpx.Response:
        detail: dict = {"error_code": code, "message": message}
        if approval is not None:
            detail["approval"] = approval
        return httpx.Response(status, json={"detail": detail})


def claims_of(token: str) -> dict:
    """What a compact token says, unverified: for a test to look at what the CLI signed."""
    return json.loads(unb64url(token.split(".")[1]))


def proof_of(request: httpx.Request) -> dict:
    """The claims of the proof ``request`` carries."""
    return claims_of(request.headers["Authorization"].removeprefix("WPT "))


def refusal_body(code: str, message: str) -> bytes:
    return json.dumps({"detail": {"error_code": code, "message": message}}).encode()


def fake_runtime(
    tmp_path: Path,
    deployment: FakeAgentRunDeployment,
    *,
    credential: PacificCliCredential | None = None,
    signed_out: bool = False,
    environment: PacificCliEnvironment | None = None,
) -> PacificCliRuntime:
    """A runtime whose ``agent`` profile is the deployment's API and egress, holding the agent's key."""
    settings = PacificCliSettings(config_dir=tmp_path / "config")
    runtime = PacificCliRuntime(
        settings,
        environment=environment
        or PacificCliEnvironment(
            profile=None,
            api_key=None,
            base_url=None,
            mcp_url=None,
            egress_url=None,
        ),
        http=httpx.Client(transport=httpx.MockTransport(deployment.handle)),
        requested_profile=None,
        # As the root command builds it: a profile's run goes when the profile does.
        profile_forgetters=(pacific_cli_agent_run_forgetter(settings),),
    )
    runtime.profiles.add("agent", base_url=API, egress_url=EGRESS, make_current=True)
    if not signed_out:
        runtime.profiles.save_credential(
            "agent",
            credential=credential
            or PacificCliApiKeyCredential(api_key=SecretStr(AGENT_KEY)),
        )
    return runtime


def test_the_fake_refuses_what_the_servers_verifier_refuses() -> None:
    """The fake itself, held to the profile with tokens made here and not by the CLI."""
    deployment = FakeAgentRunDeployment()
    http = httpx.Client(transport=httpx.MockTransport(deployment.handle))
    run_key = Ed25519PrivateKey.generate()
    x = b64url(run_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    issued = http.post(
        f"{API}{TOKEN_PATH}",
        headers={"Authorization": f"Bearer {AGENT_KEY}"},
        json={"public_key": {"kty": "OKP", "crv": "Ed25519", "x": x, "alg": "EdDSA"}},
    ).json()
    token = issued["identity_token"]

    def proof(**changed: object) -> str:
        claims = {
            "aud": f"{EGRESS}/v1/identity",
            "exp": int(datetime.now(UTC).timestamp()) + 60,
            "jti": secrets.token_urlsafe(16),
            "wth": digest(token.encode("ascii")),
            "htm": "GET",
            "pacific.app/query_sha256": digest(b""),
            "pacific.app/body_sha256": digest(b""),
            **changed,
        }
        return sign(run_key, header={"alg": "EdDSA", "typ": "wpt+jwt"}, claims=claims)

    def asked(proved: str | None, *, sent_token: str | None = token) -> httpx.Response:
        headers = {}
        if sent_token is not None:
            headers["Workload-Identity-Token"] = sent_token
        if proved is not None:
            headers["Authorization"] = f"WPT {proved}"
        return http.get(f"{EGRESS}/v1/identity", headers=headers)

    def code(response: httpx.Response) -> str:
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "WPT"
        return response.json()["detail"]["error_code"]

    once = proof()
    accepted = asked(once)

    assert issued["workload"].endswith(f"/runs/{thumbprint(x)}")
    assert accepted.status_code == 200
    assert accepted.json()["run_key"] == thumbprint(x)
    assert accepted.json()["accountable_user_id"] == str(ACCOUNTABLE_USER_ID)
    assert code(asked(once)) == "proof_replayed"
    assert code(asked(proof(), sent_token=None)) == "identity_token_missing"
    assert code(asked(None)) == "proof_missing"
    assert code(asked(proof(wth=digest(b"another")))) == "proof_token_mismatch"
    assert code(asked(proof(aud=f"{EGRESS}/v1/present"))) == "proof_audience"
    assert (
        code(asked(proof(aud="https://elsewhere.test/v1/identity"))) == "proof_audience"
    )
    assert code(asked(proof(htm="POST"))) == "proof_method"
    assert (
        code(asked(proof(**{"pacific.app/query_sha256": digest(b"x=1")})))
        == "proof_query"
    )
    assert (
        code(asked(proof(**{"pacific.app/body_sha256": digest(b"{}")}))) == "proof_body"
    )
    assert (
        code(asked(proof(exp=int(datetime.now(UTC).timestamp()) + 600)))
        == "proof_lifetime"
    )
    assert (
        code(asked(proof(exp=int(datetime.now(UTC).timestamp()) - 3600)))
        == "proof_expired"
    )
    assert code(asked(proof(jti="short"))) == "proof_invalid"
    stranger = Ed25519PrivateKey.generate()
    forged = sign(
        stranger,
        header={"alg": "EdDSA", "typ": "wpt+jwt"},
        claims=json.loads(unb64url(proof().split(".")[1])),
    )
    assert code(asked(forged)) == "proof_invalid"
    self_issued = sign(
        stranger,
        header={"alg": "EdDSA", "typ": "wit+jwt", "kid": ISSUER_KEY_ID},
        claims=json.loads(unb64url(token.split(".")[1])),
    )
    assert code(asked(proof(), sent_token=self_issued)) == "identity_token_invalid"


def test_the_fake_token_route_takes_only_an_agent_key_and_exactly_a_public_key() -> (
    None
):
    deployment = FakeAgentRunDeployment()
    http = httpx.Client(transport=httpx.MockTransport(deployment.handle))
    jwk = {"kty": "OKP", "crv": "Ed25519", "x": "A" * 43, "alg": "EdDSA"}

    stranger = http.post(
        f"{API}{TOKEN_PATH}",
        headers={"Authorization": "Bearer sk_someone_else"},
        json={"public_key": jwk},
    )
    private = http.post(
        f"{API}{TOKEN_PATH}",
        headers={"Authorization": f"Bearer {AGENT_KEY}"},
        json={"public_key": {**jwk, "d": "A" * 43}},
    )
    extra = http.post(
        f"{API}{TOKEN_PATH}",
        headers={"Authorization": f"Bearer {AGENT_KEY}"},
        json={"public_key": jwk, "run_file": "/somewhere"},
    )

    assert (stranger.status_code, private.status_code, extra.status_code) == (
        401,
        422,
        422,
    )
    assert deployment.issued == []
