"""A run's key pair and its tokens: the published vectors, and a proof anyone holding the public key can check."""

import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import SecretStr

from pacific_cli.agent_run.config import PACIFIC_CLI_AGENT_RUN_EMPTY_DIGEST
from pacific_cli.agent_run.keys import (
    PacificCliAgentRunKeyPair,
    PacificCliAgentRunTokenReader,
)
from pacific_cli.agent_run.session import PacificCliAgentRunSession
from pacific_cli.agent_run.types import (
    PacificCliAgentRunIdentityToken,
    PacificCliAgentRunProofClaims,
    PacificCliAgentRunPublicJwk,
    pacific_cli_agent_run_digest,
)
from pacific_cli.auth.types import PacificCliError

#: RFC 8037 appendix A: an Ed25519 key pair (A.1, A.2) and its thumbprint (A.3).
RFC_8037_PRIVATE = "nWGxne_9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A"
RFC_8037_PUBLIC = "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo"
RFC_8037_THUMBPRINT = "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k"

TOKEN = PacificCliAgentRunIdentityToken("aGVhZGVy.Y2xhaW1z.c2lnbmF0dXJl")
_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
_MINUTE = timedelta(seconds=60)


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _claims(**given: object) -> PacificCliAgentRunProofClaims:
    return PacificCliAgentRunProofClaims.model_validate(
        {
            "aud": "https://egress.pacific.test/v1/identity",
            "exp": 1_800_000_000,
            "jti": "c2l4dGVlbi1ieXRlcy1oZXJl",
            "wth": pacific_cli_agent_run_digest(TOKEN.encode("ascii")),
            "htm": "GET",
            "pacific.app/query_sha256": pacific_cli_agent_run_digest(b""),
            "pacific.app/body_sha256": pacific_cli_agent_run_digest(b""),
            **given,
        }
    )


def test_a_run_id_is_the_rfc_7638_thumbprint_of_the_public_key() -> None:
    thumbprint = PacificCliAgentRunPublicJwk(x=RFC_8037_PUBLIC).thumbprint()

    assert thumbprint == RFC_8037_THUMBPRINT


def test_a_key_pair_from_the_rfc_8037_private_key_has_its_public_key_and_run_id() -> (
    None
):
    key = PacificCliAgentRunKeyPair.from_seed(SecretStr(RFC_8037_PRIVATE))

    assert key.public_jwk().model_dump() == {
        "kty": "OKP",
        "crv": "Ed25519",
        "x": RFC_8037_PUBLIC,
        "alg": "EdDSA",
    }
    assert key.run_id() == RFC_8037_THUMBPRINT
    assert key.seed().get_secret_value() == RFC_8037_PRIVATE


def test_the_digest_of_no_bytes_is_the_one_the_profile_names() -> None:
    assert pacific_cli_agent_run_digest(b"") == PACIFIC_CLI_AGENT_RUN_EMPTY_DIGEST
    assert (
        PACIFIC_CLI_AGENT_RUN_EMPTY_DIGEST
        == "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"
    )


def test_a_proof_verifies_with_the_public_key_and_carries_every_claim() -> None:
    key = PacificCliAgentRunKeyPair.generate()
    claims = _claims()

    proof = key.proof(claims)

    header, payload, signature = proof.split(".")
    public_key = Ed25519PublicKey.from_public_bytes(_unb64url(key.public_jwk().x))
    # Raises InvalidSignature unless the run's key signed exactly these two parts.
    public_key.verify(_unb64url(signature), f"{header}.{payload}".encode("ascii"))
    assert json.loads(_unb64url(header)) == {"alg": "EdDSA", "typ": "wpt+jwt"}
    assert json.loads(_unb64url(payload)) == {
        "aud": "https://egress.pacific.test/v1/identity",
        "exp": 1_800_000_000,
        "jti": "c2l4dGVlbi1ieXRlcy1oZXJl",
        "wth": pacific_cli_agent_run_digest(TOKEN.encode("ascii")),
        "htm": "GET",
        "pacific.app/query_sha256": PACIFIC_CLI_AGENT_RUN_EMPTY_DIGEST,
        "pacific.app/body_sha256": PACIFIC_CLI_AGENT_RUN_EMPTY_DIGEST,
    }
    assert "=" not in proof


def test_a_signature_is_the_rfc_8037_one_for_the_same_key_and_bytes() -> None:
    """Ed25519 signs deterministically, so RFC 8037 A.4's signature can be held to."""
    key = PacificCliAgentRunKeyPair.from_seed(SecretStr(RFC_8037_PRIVATE))
    public_key = Ed25519PublicKey.from_public_bytes(_unb64url(RFC_8037_PUBLIC))
    rfc_signing_input = b"eyJhbGciOiJFZERTQSJ9.RXhhbXBsZSBvZiBFZDI1NTE5IHNpZ25pbmc"
    rfc_signature = (
        "hgyY0il_MGCjP0JzlnLWG1PPOt7-09PGcvMg3AIbQR6dWbhijcNR4ki4iylGjg5B"
        "hVsPt9g7sVvpAr_MuM0KAg"
    )

    token = key.signed({"sub": "anything"}, token_type="wpt+jwt")

    header, payload, signature = token.split(".")
    public_key.verify(_unb64url(rfc_signature), rfc_signing_input)
    public_key.verify(_unb64url(signature), f"{header}.{payload}".encode("ascii"))


def test_two_proofs_for_one_request_differ_in_their_id() -> None:
    def fresh() -> PacificCliAgentRunProofClaims:
        return PacificCliAgentRunProofClaims.for_request(
            identity_token=TOKEN,
            method="get",
            audience="https://egress.pacific.test/v1/identity",
            query=b"",
            body=b"",
            now=_NOW,
            lifetime=_MINUTE,
        )

    first, second = fresh(), fresh()

    assert first.jti != second.jti
    assert len(first.jti) >= 22 and len(second.jti) >= 22
    assert first.model_dump(exclude={"jti"}) == second.model_dump(exclude={"jti"})
    assert first.method == "GET"
    assert first.exp == int(_NOW.timestamp()) + 60


def test_a_proof_binds_the_token_the_query_and_the_body_it_was_made_for() -> None:
    claims = PacificCliAgentRunProofClaims.for_request(
        identity_token=TOKEN,
        method="POST",
        audience="https://egress.pacific.test/v1/present",
        query=b"x=1&y=two",
        body=b'{"secret":"crm_key"}',
        now=_NOW,
        lifetime=_MINUTE,
    )

    assert claims.wth == pacific_cli_agent_run_digest(TOKEN.encode("ascii"))
    assert claims.query_sha256 == pacific_cli_agent_run_digest(b"x=1&y=two")
    assert claims.body_sha256 == pacific_cli_agent_run_digest(b'{"secret":"crm_key"}')
    assert claims.wire()["htm"] == "POST"


@pytest.mark.parametrize(
    ("url", "audience", "query"),
    [
        (
            "https://egress.pacific.test/v1/identity",
            "https://egress.pacific.test/v1/identity",
            b"",
        ),
        (
            "http://localhost:5003/v1/identity?x=1&y=a%20b",
            "http://localhost:5003/v1/identity",
            b"x=1&y=a%20b",
        ),
    ],
)
def test_a_proofs_address_is_origin_and_path_and_its_query_is_hashed_as_sent(
    url: str, audience: str, query: bytes
) -> None:
    parsed = httpx.URL(url)

    assert PacificCliAgentRunSession.audience(parsed) == audience
    assert parsed.query == query


@pytest.mark.parametrize(
    "seed",
    ["", "too-short", RFC_8037_PRIVATE + "AA", RFC_8037_PRIVATE[:-1] + "=", "!" * 43],
)
def test_a_seed_that_is_not_a_private_key_is_refused_without_repeating_it(
    seed: str,
) -> None:
    with pytest.raises(ValueError) as raised:
        PacificCliAgentRunKeyPair.from_seed(SecretStr(seed))

    assert str(raised.value) == "not an Ed25519 private key's 32-byte seed"


def test_a_key_pair_does_not_show_its_private_half() -> None:
    key = PacificCliAgentRunKeyPair.from_seed(SecretStr(RFC_8037_PRIVATE))

    shown = f"{key!r} {key} {key.seed()!r} {key.seed()} {vars(key)}"

    assert RFC_8037_PRIVATE not in shown


def test_a_public_jwk_never_carries_a_private_member() -> None:
    jwk = PacificCliAgentRunPublicJwk.model_validate(
        {
            "kty": "OKP",
            "crv": "Ed25519",
            "x": RFC_8037_PUBLIC,
            "alg": "EdDSA",
            "d": RFC_8037_PRIVATE,
        }
    )

    assert RFC_8037_PRIVATE not in jwk.model_dump_json()
    assert set(jwk.model_dump()) == {"kty", "crv", "x", "alg"}


def test_a_token_is_read_without_a_key_and_as_it_was_signed() -> None:
    key = PacificCliAgentRunKeyPair.generate()
    token = key.signed(
        {"iss": "https://api.pacific.test", "exp": 1_800_000_000},
        token_type="wit+jwt",
        key_id="agent-run-identity-test",
    )

    decoded = PacificCliAgentRunTokenReader.decoded(token)

    assert decoded.header == {
        "alg": "EdDSA",
        "typ": "wit+jwt",
        "kid": "agent-run-identity-test",
    }
    assert decoded.claims == {"iss": "https://api.pacific.test", "exp": 1_800_000_000}


@pytest.mark.parametrize(
    "token",
    [
        "",
        "one.two",
        "a.b.c.d",
        "aGVhZGVy.Y2xhaW1z.c2ln=",
        "bm90IGpzb24.bm90IGpzb24.c2ln",
    ],
)
def test_what_is_not_a_signed_token_is_refused(token: str) -> None:
    with pytest.raises(PacificCliError, match="Not a signed token"):
        PacificCliAgentRunTokenReader.decoded(token)
