"""An agent run's key pair, and the two things done with it: signing a proof, and reading a token.

The compact JWS is written by hand (RFC 7515 section 3.1): two JSON objects
and an Ed25519 signature, each base64url without padding, joined by dots. It is
all this profile uses of JOSE, so no JWT library comes with it.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Self

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from pydantic import JsonValue, SecretStr, TypeAdapter, ValidationError

from pacific_cli.agent_run.config import (
    PACIFIC_CLI_AGENT_RUN_ALGORITHM,
    PACIFIC_CLI_AGENT_RUN_COMPACT_TOKEN_PATTERN,
    PACIFIC_CLI_AGENT_RUN_KEY_BYTES,
    PACIFIC_CLI_AGENT_RUN_PROOF_TOKEN_TYPE,
)
from pacific_cli.agent_run.types import (
    PacificCliAgentRunDecodedToken,
    PacificCliAgentRunId,
    PacificCliAgentRunProofClaims,
    PacificCliAgentRunProofToken,
    PacificCliAgentRunPublicJwk,
    pacific_cli_agent_run_base64url,
)
from pacific_cli.auth.types import PacificCliError

_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])


class PacificCliAgentRunKeyPair:
    """A run's Ed25519 key pair. The private half is used to sign here and never handed out as text
    except to the owner-only run file (``seed``)."""

    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._private_key = private_key

    @classmethod
    def generate(cls) -> Self:
        """A new key pair, made on this machine."""
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def from_seed(cls, seed: SecretStr) -> Self:
        """The key pair a run file holds. Raises ``ValueError`` for anything but a 32-byte seed;
        the error never repeats the value."""
        try:
            raw = _unpadded_base64url(seed.get_secret_value())
        except ValueError:
            raw = b""
        if len(raw) != PACIFIC_CLI_AGENT_RUN_KEY_BYTES:
            raise ValueError("not an Ed25519 private key's 32-byte seed")
        return cls(Ed25519PrivateKey.from_private_bytes(raw))

    def seed(self) -> SecretStr:
        """The private key as the run file keeps it: its 32-byte seed, base64url without padding."""
        raw = self._private_key.private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
        return SecretStr(pacific_cli_agent_run_base64url(raw))

    def public_jwk(self) -> PacificCliAgentRunPublicJwk:
        """The public half, as the JWK an identity token confirms."""
        raw = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        return PacificCliAgentRunPublicJwk(x=pacific_cli_agent_run_base64url(raw))

    def run_id(self) -> PacificCliAgentRunId:
        """The run this key pair is: its public key's thumbprint."""
        return self.public_jwk().thumbprint()

    def signed(
        self,
        claims: dict[str, JsonValue],
        *,
        token_type: str,
        key_id: str | None = None,
    ) -> str:
        """``claims`` as a compact JWS this key signed, declaring ``token_type``."""
        header: dict[str, JsonValue] = {
            "alg": PACIFIC_CLI_AGENT_RUN_ALGORITHM,
            "typ": token_type,
        }
        if key_id is not None:
            header["kid"] = key_id
        signing_input = ".".join(
            pacific_cli_agent_run_base64url(
                json.dumps(part, separators=(",", ":")).encode("utf-8")
            )
            for part in (header, claims)
        )
        signature = self._private_key.sign(signing_input.encode("ascii"))
        return f"{signing_input}.{pacific_cli_agent_run_base64url(signature)}"

    def proof(
        self, claims: PacificCliAgentRunProofClaims
    ) -> PacificCliAgentRunProofToken:
        """A proof: ``claims`` signed as a ``wpt+jwt``."""
        return PacificCliAgentRunProofToken(
            self.signed(
                claims.wire(), token_type=PACIFIC_CLI_AGENT_RUN_PROOF_TOKEN_TYPE
            )
        )


class PacificCliAgentRunTokenReader:
    """Reads a compact JWS without checking who signed it.

    The CLI holds no issuer key, so what it shows of an identity token is what
    the token says, not what anyone vouched for. The egress checks the
    signature on every request.
    """

    @staticmethod
    def parts(token: str) -> list[str]:
        """The token's three parts. Raises ``PacificCliError`` unless it is a compact JWS."""
        if re.fullmatch(PACIFIC_CLI_AGENT_RUN_COMPACT_TOKEN_PATTERN, token) is None:
            raise PacificCliError("Not a signed token: not three base64url parts")
        return token.split(".")

    @classmethod
    def decoded(cls, token: str) -> PacificCliAgentRunDecodedToken:
        """The header and claims ``token`` carries. Raises ``PacificCliError`` when either is not a JSON object."""
        header, claims, _signature = cls.parts(token)
        try:
            return PacificCliAgentRunDecodedToken(
                header=_JSON_OBJECT.validate_json(_unpadded_base64url(header)),
                claims=_JSON_OBJECT.validate_json(_unpadded_base64url(claims)),
            )
        except (ValidationError, ValueError) as exc:
            raise PacificCliError(
                "Not a signed token: its header and claims are not JSON objects"
            ) from exc


def _unpadded_base64url(text: str) -> bytes:
    """The bytes ``text`` spells in base64url without padding. Raises ``ValueError`` otherwise."""
    try:
        return base64.b64decode(
            text + "=" * (-len(text) % 4), altchars=b"-_", validate=True
        )
    except binascii.Error as exc:
        raise ValueError("not base64url") from exc
